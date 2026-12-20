"""Exercise time and scope through the public CLI against isolated fake operators."""
import hashlib
import itertools
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import time
import unittest

import test_auto_review as fixtures


class FastReview(unittest.TestCase):
    setUp = fixtures.ReviewFlow.setUp
    register = fixtures.ReviewFlow.register
    cli = fixtures.ReviewFlow.cli
    calls = fixtures.ReviewFlow.calls
    run_task = fixtures.ReviewFlow.run_task

    def standalone(self, *opts, **kw):
        return self.cli("review", "--builder", "codex", "--prashanth", *opts, case="nit", **kw)

    def git(self, *opts):
        cmd = ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
               "-c", "commit.gpgSign=false", *opts]
        return subprocess.check_output(cmd, cwd=self.cwd, text=True, env=self.env).strip()

    def install_wait(self):
        for op in fixtures.OPERATORS:
            worker = self.root / op
            worker.write_text(worker.read_text().replace(
                'n = history.count("review")',
                'import time\n    print("VERDICT: APPROVE", flush=True)\n    time.sleep(20)\n    n = 1',
            ))

    def test_shared_deadline_discards_partial_verdict(self):
        self.install_wait()
        output = self.root / "approved.txt"
        output.write_text("older review\n")
        start = time.monotonic()
        result = self.standalone("--diff-file", str(self.cwd / "existing.py"), "--out", str(output),
                                 "--review-budget", "1s", "--timeout", "12", code=4)
        self.assertLess(time.monotonic() - start, 5)
        self.assertFalse(result["ok"])
        self.assertEqual(result["outcome"], "review_timeout")
        self.assertIsNone(result["verdict"])
        self.assertEqual(output.read_text(), "older review\n")
        self.assertEqual(len(self.calls()), 1)
        self.assertTrue(result["attempts"][0]["timeout_with_output"])

    def test_deadline_after_build_keeps_the_work(self):
        self.install_wait()
        result = self.run_task("--review-budget", "1s", case="nit", code=4)
        self.assertEqual(result["review"]["status"], "timeout")
        self.assertFalse(result["shipment"]["ready"])
        self.assertIn("private builder reasoning", result["operator_answer"])
        self.assertEqual((self.cwd / "price.py").read_text(), "amount = 0\n")
        self.assertEqual([c[1] for c in self.calls()], ["build", "review"])

    def test_deadline_does_not_start_more_git_processes_after_timeout(self):
        self.tracked()
        self.install_wait()
        marker = self.root / "running"
        worker = self.root / "claude"
        worker.write_text(worker.read_text().replace(
            "time.sleep(20)", 'Path(' + repr(str(marker)) + ').touch()\n    time.sleep(20)'))
        wrapper = self.root / "git"
        late = self.root / "late-inspection"
        wrapper.write_text(f'#!/bin/sh\nif [ -f "{marker}" ]; then echo git >> "{late}"; fi\n'
                           f'exec "{shutil.which("git")}" "$@"\n')
        wrapper.chmod(0o700)
        out = self.standalone("--working-tree", "--guard-worktree", "--reviewer", "claude",
                              "--review-budget", "3", code=4,
                              PATH=str(self.root) + os.pathsep + self.env["PATH"])
        self.assertTrue(marker.exists())
        self.assertEqual(out["outcome"], "review_timeout")
        self.assertFalse(late.exists())

    def test_approved_range_only_moves_after_approval(self):
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        base = self.git("rev-parse", "HEAD")
        args = ("--git-range", base + "..HEAD", "--task-key", "change-42")
        def commit(text):
            with (self.cwd / "existing.py").open("a") as w:
                print(text, file=w)
            self.git("commit", "-am", text, "-q")
            return self.git("rev-parse", "HEAD")

        first = commit("first_change")
        approved = self.standalone(*args)
        self.assertEqual(approved["verdict"], "APPROVE")
        commit("second_change")
        rejected = self.cli("review", "--builder", "codex", "--prashanth", *args, case="repeat")
        self.assertEqual(rejected["verdict"], "REQUEST_CHANGES")
        self.assertNotIn("+first_change", self.calls()[-1][2])
        self.assertIn("+second_change", self.calls()[-1][2])
        commit("third_change")
        approved = self.standalone(*args)
        self.assertEqual(approved["review_input"]["range"]["from"], first)
        self.assertIn("+second_change", self.calls()[-1][2])
        self.assertIn("+third_change", self.calls()[-1][2])
        no_changes = self.standalone(*args)
        self.assertEqual(no_changes["outcome"], "no_changes")
        self.assertIsNone(no_changes["verdict"])
        self.assertEqual(len(self.calls()), 3)
        self.standalone(*args, "--walkthrough")
        self.assertIn("+first_change", self.calls()[-1][2])
        self.standalone(*args, "--focus", "Check the changed requirement.")
        self.assertIn("+first_change", self.calls()[-1][2])

    def test_last_file_of_large_change_can_veto(self):
        patch = self.root / "large.diff"
        a = "diff --git a/a.py b/a.py\n@@ -0,0 +1 @@\n+" + "a" * 210000 + "\n"
        b = "diff --git a/b.py b/b.py\n@@ -0,0 +1 @@\n+" + "b" * 210000 + "\n+bad_tail\n"
        patch.write_text(a + b)
        for op in fixtures.OPERATORS:
            worker = self.root / op
            # Each process must read its own complete receipt, never a sibling's partial JSON line.
            source = worker.read_text().replace('calls = root / "calls"',
                                                 'calls = root / ("part-" + os.environ["AOPS_RUN_ID"])')
            worker.write_text(source.replace('n = history.count("review")',
                                             'case = "repeat" if "bad_tail" in prompt else "nit"\n    n = 1'))
        result = self.standalone("--diff-file", str(patch))
        self.assertEqual(result["verdict"], "REQUEST_CHANGES")
        self.assertEqual(len(result["parts"]), 2)
        prompts = [json.loads((self.root / ("part-" + item["run_id"])).read_text())[2]
                   for item in result["parts"]]
        for block in (a, b):
            self.assertEqual(sum(block in prompt for prompt in prompts), 1)
        self.assertNotIn("[truncated by aops", "".join(prompts))

    def test_large_partition_keeps_files_intact_and_refuses_oversize_items(self):
        cli = runpy.run_path(str(fixtures.CLI))
        split = cli["split_review"]
        files = [f"diff --git a/f{i} b/f{i}\n@@ -0,0 +1 @@\n+" + "é" * 36000 + "\n" for i in range(8)]
        data = "Diff:\n" + "".join(files)
        parts = split(data)
        self.assertEqual("".join(parts), data)
        self.assertLess(max(len(p.encode()) for p in parts), 150000)
        for block in files:
            self.assertEqual(sum(block in part for part in parts), 1)
        # At the limit a second paid reviewer would be redundant.
        exact = "".join(files[:2])
        exact += "x" * (400000 - len(exact.encode()))
        self.assertEqual(split(exact), [exact])
        with self.assertRaisesRegex(cli["AopsError"], "One review item"):
            split(files[0] + ("+" * 400000))
        with self.assertRaisesRegex(cli["AopsError"], "four parts"):
            split(data * 3)

    def plan(self, *rows):
        file = self.root / "approved-checks.json"
        file.write_text(json.dumps({"version": 1, "checks": rows}))
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        return ("--check-plan", str(file), "--check-sha256", digest)

    def tracked(self):
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        (self.cwd / "existing.py").write_text("amount = 42\n")

    def test_check_plan_binds_execution_and_approval(self):
        self.tracked()
        # This test executes the actual candidate, with a clean, deleted and then changed file.
        row = dict(id="balance", kind="test", covers=["existing.py"], claim="Price is positive",
                   argv=[sys.executable, "-B", "-c", "from existing import amount; assert amount > 0"])
        other = dict(row, id="skipped", covers=["client/**"], argv=["/missing-check"])
        plan = self.plan(row, other)
        tested = self.check_cli("--working-tree", *plan)
        self.assertEqual([(r["id"], r["status"]) for r in tested["checks"]], [("balance", "passed")])
        self.assertEqual(tested["plan_sha256"], plan[-1])
        (self.cwd / "existing.py").write_text("amount = -1\n")
        denied = self.standalone("--working-tree", *plan, code=4)
        self.assertIsNone(denied["verdict"])
        self.assertEqual(denied["outcome"], "checks_failed")
        self.assertEqual(denied["checks"]["status"], "failed")
        self.assertNotIn("argv", json.dumps(denied["checks"]))
        (self.cwd / "existing.py").unlink()
        self.assertEqual(self.check_cli("--working-tree", *plan, code=4)["checks"][0]["status"], "failed")

    def check_cli(self, *args, code=0):
        child = subprocess.run([sys.executable, fixtures.CLI, "check", *args, "--json"], cwd=self.cwd,
                               env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(child.returncode, code, child.stderr)
        return json.loads(child.stdout)

    def test_plan_replacement_blocks_checks_and_reviewer(self):
        self.tracked()
        plan = self.plan(dict(id="one", kind="test", covers=["**"], claim="Selected",
                              argv=[sys.executable, "-c", "open('ran', 'w').close()"]))
        file = Path(plan[1])
        file.write_text(file.read_text() + "\n")
        child = subprocess.run([sys.executable, fixtures.CLI, "review", "--builder", "codex",
                                "--working-tree", *plan], env=self.env, cwd=self.cwd,
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(child.returncode, 2)
        self.assertIn("Check plan changed", child.stderr)
        self.assertFalse((self.cwd / "ran").exists())
        self.assertFalse((self.root / "calls").exists())

    def test_check_mutation_invalidates_approval(self):
        self.tracked()
        plan = self.plan(dict(id="edit", kind="test", covers=["existing.py"], claim="Cannot review drift",
                              argv=[sys.executable, "-c", "open('existing.py','w').write('changed')"]))
        out = self.standalone("--working-tree", *plan, code=4)
        self.assertEqual(out["outcome"], "inputs_changed")
        self.assertIsNone(out["verdict"])
        self.assertFalse(out["ok"])
        self.assertNotIn("findings", out)

    def test_review_plugin_state_does_not_dirty_guarded_checkout(self):
        self.tracked()
        self.env.pop("OMC_STATE_DIR", None)
        worker = self.root / "claude"
        worker.write_text(worker.read_text().replace(
            'n = history.count("review")',
            'state = Path(os.environ.get("OMC_STATE_DIR", ".omc"))\n'
            '    state.mkdir(parents=True, exist_ok=True)\n'
            '    (state / "plugin-state").write_text("ok")\n    n = 1',
        ))
        outcome = self.standalone("--working-tree", "--guard-worktree", "--reviewer", "claude")
        self.assertEqual(outcome["verdict"], "APPROVE")
        self.assertFalse((self.cwd / ".omc").exists())
        self.assertEqual(len(list(self.home.rglob("plugin-state"))), 1)

    def test_repair_time_is_outside_review_deadline(self):
        worker = self.root / "codex"
        worker.write_text(worker.read_text().replace(
            'target.write_text("amount = %d',
            'import time\n        time.sleep(3.1)\n        target.write_text("amount = %d',
        ))
        outcome = self.run_task("--review-budget", "3")
        review = outcome["review"]
        self.assertEqual(review["status"], "approved")
        self.assertLess(review["review_seconds"], 3)
        self.assertGreaterEqual(review["elapsed_s"] - review["review_seconds"], 3)

    def test_auto_repair_keeps_scope_without_repeating_untouched_file(self):
        worker = self.root / "codex"
        worker.write_text(worker.read_text().replace(
            'target.write_text("amount = 0\\n")',
            'target.write_text("amount = 0\\n")\n        Path("unit.py").write_text("CURRENCY = 1\\n")',
        ))
        result = self.run_task()
        self.assertEqual([p["files"] for p in result["review"]["rounds"]],
                         [["price.py", "unit.py"], ["price.py"]])
        self.assertNotIn("CURRENCY = 1", self.calls()[-1][2])
        self.assertIn("+amount = 3", self.calls()[-1][2])

    def test_automatic_uncovered_check_preserves_build(self):
        plan = self.plan(dict(id="only-web", kind="test", covers=["web/**"], claim="UI test",
                              argv=["/missing-check"]))
        out = self.run_task(*plan, case="nit", code=4)
        self.assertEqual(out["review"]["status"], "checks_failed")
        self.assertEqual(out["review"]["rounds"][0]["checks"]["uncovered"], ["price.py"])
        self.assertNotIn("verdict", out["review"]["rounds"][0])
        self.assertNotIn("markdown", out["review"]["rounds"][0])
        self.assertFalse(out["shipment"]["ready"])
        self.assertEqual([v[1] for v in self.calls()], ["build", "review"])
        self.assertTrue((self.cwd / "price.py").exists())

    def test_named_patch_reuses_only_unchanged_approved_files(self):
        patch = self.root / "range.diff"
        first = "diff --git a/unit.py b/unit.py\n@@ -1 +1 @@\n-first\n+new_first\n"
        tail = "diff --git a/two.py b/two.py\n@@ -1 +1 @@\n-other\n+value\n"
        patch.write_text(first + tail)
        flags = ("--diff-file", str(patch), "--task-key", "same-patch")
        self.standalone(*flags)
        patch.write_text(first + tail.replace("+value", "+fixed"))
        again = self.standalone(*flags)
        self.assertEqual(again["review_input"]["prior_files"], 1)
        self.assertIn("+fixed", self.calls()[-1][2])
        self.assertNotIn("new_first", self.calls()[-1][2])
        self.assertEqual(self.standalone(*flags)["outcome"], "no_changes")
        self.assertEqual(len(self.calls()), 2)
        patch.write_text(first)
        self.standalone(*flags)
        self.assertIn("new_first", self.calls()[-1][2])
        saved = next((self.home / "review-cursors").glob("*.json")).read_text()
        self.assertNotIn("unit.py", saved)
        self.assertNotIn("new_first", saved)

    def test_named_patch_follows_head_and_brief_in_both_output_formats(self):
        self.tracked()
        patch = self.root / "feature.diff"
        patch.write_text(self.git("diff", "HEAD") + "\n")
        brief = self.root / "feature.txt"
        brief.write_text("Preserve the price.\n")
        flags = ("--task-key", "feature", "--task-file", str(brief), "--diff-file", str(patch))
        command = [sys.executable, fixtures.CLI, "review", "--builder", "codex", "--prashanth", *flags]
        subprocess.run(command, cwd=self.cwd, env={**self.env, "CASE": "nit"}, capture_output=True,
                       timeout=10, check=True)
        self.assertEqual(self.standalone(*flags)["outcome"], "no_changes")
        self.git("commit", "--allow-empty", "-qm", "moved baseline")
        for op in fixtures.OPERATORS:
            worker = self.root / op
            worker.write_text(worker.read_text().replace(
                'n = history.count("review")',
                'Path(' + repr(str(brief)) + ').write_text("new requirement")\n    n = 1',
            ))
        changed = self.standalone(*flags, code=4)
        self.assertEqual(changed["outcome"], "inputs_changed")
        self.assertIsNone(changed["verdict"])

    def test_code_review_run_has_no_build_deadline_or_implicit_second_attempt(self):
        self.install_wait()
        result = self.run_task("--review-budget", "1s", "--prashanth", task="code-review", code=4)
        self.assertEqual(result["outcome"], "review_timeout")
        self.assertNotIn("report", result)
        self.assertEqual(len(self.calls()), 1)

    def test_approved_range_revoked_by_rejected_walkthrough(self):
        self.tracked()
        self.git("commit", "-qam", "first")
        args = ("--git-range", "HEAD~1..HEAD", "--task-key", "final-review")
        self.standalone(*args)
        decision = self.cli("review", "--builder", "codex", "--prashanth", *args,
                            "--walkthrough", case="repeat")
        self.assertEqual(decision["verdict"], "REQUEST_CHANGES")
        self.assertEqual(self.standalone(*args)["verdict"], "APPROVE")
        self.assertEqual(len(self.calls()), 3)

    def test_auto_repair_preserves_separate_builder_and_reviewer_effort(self):
        operators = self.home / "operators.yaml"
        operators.write_text(operators.read_text().replace(
            "      argv: []", '      effort_args: ["--effort", "{effort}"]\n      argv: []'))
        out = self.run_task("--effort", "high", "--review-effort", "low")
        self.assertEqual(out["review"]["status"], "approved")
        self.assertEqual([(c[1], c[3][-2:]) for c in self.calls()],
                         [("build", ["--effort", "high"]), ("review", ["--effort", "low"]),
                          ("build", ["--effort", "high"]), ("review", ["--effort", "low"])])

    def test_clean_tip_required_for_range_checks(self):
        self.tracked()
        base = self.git("rev-parse", "HEAD")
        self.git("commit", "-qam", "second")
        plan = self.plan(dict(id="amount", kind="test", covers=["existing.py"], claim="Price available",
                              argv=[sys.executable, "-B", "-c", "import existing"]))
        args = ("--git-range", base + "...HEAD", *plan)
        ok = self.standalone(*args)
        self.assertEqual(ok["checks"]["status"], "passed")
        (self.cwd / "other").touch()
        child = subprocess.run([sys.executable, fixtures.CLI, "review", "--builder", "codex", *args],
                               env=self.env, cwd=self.cwd, capture_output=True, text=True, timeout=15)
        self.assertEqual(child.returncode, 2)
        self.assertIn("clean checkout", child.stderr)
        self.assertEqual(len(self.calls()), 1)

    def test_gate_exhaustive(self):
        gate = runpy.run_path(str(fixtures.CLI))["review_disposition"]
        eligible, observed = [], []
        labels = {"APPROVE": "yes", "REQUEST_CHANGES": "no", None: "missing"}
        for verdict, *flags in itertools.product(labels, *([(False, True)] * 4)):
            result = gate(verdict, *flags)
            bits = ", ".join(str(flag).lower() for flag in flags)
            observed.append(f"  | .{labels[verdict]}, {bits} => .{result}")
            if result == "APPROVE":
                eligible.append((verdict, *flags))
            if result == "REQUEST_CHANGES":
                self.assertEqual(verdict, "REQUEST_CHANGES")
        self.assertEqual(eligible, [("APPROVE", True, True, True, True)])
        lean = (fixtures.CLI.parents[1] / "verify/lean/ReviewGate.lean").read_text()
        self.assertEqual(lean.split(" → Outcome\n", 1)[1].split("\n\n", 1)[0], "\n".join(observed))
