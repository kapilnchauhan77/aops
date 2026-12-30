"""Exercise the public CLI with isolated providers. No accounts or network needed."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "bin/aops"
OPERATORS = ("codex", "claude", "antigravity")

WORKER = r"""
import fcntl, json, os, sys
from pathlib import Path

root = Path(__file__).parent
case = os.environ.get("CASE", "fix")
who = Path(__file__).name
role = os.environ["AOPS_ROLE"]
prompt = sys.stdin.read()
calls = root / "calls"
with calls.open("a+") as stream:
    # Parallel sections share this log. Keep each record and its history together.
    fcntl.flock(stream, fcntl.LOCK_EX)
    print(json.dumps([who, role, prompt, sys.argv[1:]]), file=stream)
    stream.seek(0)
    records = stream.readlines()
history = [json.loads(line)[1] for line in records]
target = Path("price.css" if case in ("css", "proof") else "price.py")
if case == "legacy":
    print("VERDICT: APPROVE\nNo findings.")
    sys.exit(0)
if case == "tokens":
    target = Path("tokens.css")
if role == "build" and "Return only a JSON object with verdict" not in prompt:
    if case == "resume" and len(history) == 1:
        target.write_text("changed in earlier attempt\n")
        print("CANNOT: interrupted")
    elif case == "resume" or case == "none":
        print("done")
    elif history.count("build") == 1:
        target.write_text("amount = 0\n")
        if case == "unsafe":
            Path("credentials.json").write_text("{}")
        if case == "header":
            target.write_text("Authorization: " + "Bearer " + "x" * 22)
        print("private builder reasoning")
    elif case == "failed":
        print("CANNOT: inspect current changes first")
    elif case == "stuck":
        print("I made no changes")
    else:
        target.write_text("amount = %d\n" % len(history))
        if case == "proof":
            Path("extra.py").write_text("amount = 3\n")
        print("private fix reasoning")
else:
    assert os.environ["AOPS_ACCESS"] == "read"
    if case == "interrupt":
        import signal
        os.kill(os.getppid(), signal.SIGINT)
        import time
        time.sleep(30)
    if case == "race":
        target.write_text("concurrent edit\n")
    if case == "invalid":
        print('{"verdict":"APPROVE","strengths":[],"findings":[],"verdict":"APPROVE"}')
        sys.exit(0)
    n = history.count("review")
    location = target.name + ":1"
    def issue(level, problem):
        return dict(severity=level, location=location, problem=problem,
                    impact="The customer sees a zero balance.", fix="Keep the value and test a positive amount.")
    problems = [issue("Nit", "Legacy identifier")]
    if (n == 1 and case not in ("nit", "resume", "css", "tokens")) or case in ("repeat", "limit", "proof", "conflict"):
        problems += [issue("Should fix", "Wrong displayed amount"), issue("Blocker", "Lost saved work " + str(n if case == "limit" else 1))]
    result = dict(verdict="APPROVE" if len(problems) == 1 or case == "conflict" else "REQUEST_CHANGES",
                  strengths=[dict(location=location, strength="Handles missing input.")], findings=problems)
    if case == "missing":
        del problems[0]["fix"]
    if "--json-schema" in sys.argv:
        schema = json.loads(sys.argv[sys.argv.index("--json-schema") + 1])
        assert set(schema["required"]) == set(result)
        print(json.dumps(dict(type="result", is_error=False, subtype="success", result="", structured_output=result)))
    else:
        print(json.dumps(result))
"""


class ReviewFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cwd = self.root / "project"
        self.cwd.mkdir()
        self.home = self.root / "registry"
        self.home.mkdir()
        self.env = dict(
            HOME=str(self.root), PATH=os.environ["PATH"], AOPS_HOME=str(self.home), AOPS_NO_DISCOVER="1"
        )
        for name in OPERATORS:
            exe = self.root / name
            exe.write_text(f"#!{sys.executable}\n" + WORKER)
            exe.chmod(0o700)
        (self.root / "other").symlink_to(self.root / "codex")
        (self.cwd / "existing.py").write_text("unrelated earlier edit\n")
        self.register()

    def register(self, reviewers=OPERATORS, schema=False, access="write"):
        ops = "auto_discover: false\noperators:\n"
        for op in (*OPERATORS, "other"):
            fmt = "format: json\n      review_schema: claude" if schema and op == "claude" else "format: text"
            ops += f"""  {op}:
    enabled: true
    cli: {self.root / op}
    invoke:
      argv: []
      stdin: prompt
      access:
        read: ["--read-only"]
        write: []
    output:
      {fmt}
    models:
      - id: demo
    accounts:
      - name: fixture
"""
        (self.home / "operators.yaml").write_text(ops)
        routes = "task_types:\n"
        for key in ("backend-build", "frontend-build", "ui-check", "writing", "research", "code-review"):
            review = key == "code-review"
            routes += f"  {key}:\n    access: {'read' if review else access}\n    route:\n"
            for op in reviewers if review else OPERATORS:
                routes += f"      - operator: {op}\n        model: demo\n"
        (self.home / "routing.yaml").write_text(routes)

    def cli(self, *args, case="fix", code=0, **env):
        proc = subprocess.run(
            [sys.executable, CLI, *args, "--json", "--quiet", "--max-wait", "0", "--cwd", str(self.cwd)],
            cwd=self.cwd,
            capture_output=True,
            text=True,
            env={**self.env, "CASE": case, **env},
            timeout=45,
        )
        self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout[:450])
        return json.loads(proc.stdout)

    def run_task(
        self, *options, task="backend-build", operator="codex", prompt="Preserve the price.", **kwargs
    ):
        return self.cli(
            "run",
            "--task-type",
            task,
            "--operator",
            operator,
            "--no-fallback",
            "--prompt",
            prompt,
            *options,
            **kwargs,
        )

    def calls(self):
        return [json.loads(x) for x in (self.root / "calls").read_text().splitlines()]

    def reset(self):
        for f in (self.root / "calls", self.cwd / "price.py", self.cwd / "price.css"):
            f.unlink(missing_ok=True)

    def test_automatic_review_each_operator(self):
        for builder, task in zip(OPERATORS, ("backend-build", "frontend-build", "ui-check")):
            with self.subTest(builder=builder):
                self.reset()
                result = self.run_task(operator=builder, task=task)
                self.assertTrue(result["ok"])
                self.assertEqual((self.cwd / "price.py").read_text(), "amount = 3\n")
                review = result["review"]
                self.assertEqual(review["status"], "approved")
                self.assertEqual(len(review["repairs"]), 1)
                self.assertEqual([r["verdict"] for r in review["rounds"]], ["REQUEST_CHANGES", "APPROVE"])
                calls = self.calls()
                self.assertEqual([x[1] for x in calls], ["build", "review", "build", "review"])
                self.assertEqual([calls[i][0] for i in (0, 2)], [builder, builder])
                for i in (1, 3):
                    name, _, prompt, args = calls[i]
                    self.assertNotEqual(name, builder)
                    self.assertIn("--read-only", args)
                    self.assertIn("Preserve the price.", prompt)
                    self.assertIn("Prashanth", prompt)
                    self.assertNotIn("private builder reasoning", prompt)
                    self.assertNotIn("private fix reasoning", prompt)
                    self.assertNotIn("unrelated earlier edit", prompt)
                self.assertIn("+amount = 0", calls[1][2])
                self.assertIn("+amount = 3", calls[3][2])
                self.assertNotIn("Lost saved work", calls[3][2])
                self.assertIn("Lost saved work", calls[2][2])
                self.assertIn("Wrong displayed amount", calls[2][2])
                self.assertNotIn("Legacy identifier", calls[2][2])
                self.assertIn("Do not perform the original task again", calls[2][2])
                self.assertEqual(review["rounds"][0]["files"], ["price.py"])

    def test_ranked_report_and_structured_provider(self):
        self.register(schema=True)
        report = self.run_task()["review"]["rounds"][0]
        self.assertEqual(report["operator"], "claude")
        self.assertEqual([item["severity"] for item in report["findings"]], ["Blocker", "Should fix", "Nit"])
        for part in (
            "What’s done well",
            "Handles missing input.",
            "| # | Issue | Where | Severity |",
            "**Problem**",
            "**Impact**",
            "**Fix**",
            "price.py:1",
            "### F1",
        ):
            self.assertIn(part, report["markdown"])
        self.reset()
        result = self.cli(
            "review", "--builder", "codex", "--prashanth", "--artifact", str(self.cwd / "existing.py")
        )
        self.assertEqual(result["verdict"], "REQUEST_CHANGES")
        self.assertIn("### F1", result["answer"])
        self.assertTrue(result["answer"].startswith("VERDICT: REQUEST_CHANGES\n"))
        self.assertEqual(len(self.calls()), 1)

    def test_refuses_invalid_reports(self):
        for case in ("conflict", "missing", "invalid"):
            with self.subTest(case=case):
                self.reset()
                result = self.run_task(case=case, code=4)
                self.assertFalse(result["ok"])
                self.assertEqual(result["outcome"], "review_required")
                self.assertEqual(result["operator_answer"], "private builder reasoning")
                self.assertEqual(result["review"]["repairs"], [])
                self.assertEqual(sum(c[1] == "build" for c in self.calls()), 1)

    def test_stops_after_two_repairs_or_no_progress(self):
        for case, count, status in (
            ("limit", 6, "changes_requested"),
            ("repeat", 4, "stalled"),
            ("stuck", 3, "stalled"),
            ("failed", 3, "repair_failed"),
        ):
            with self.subTest(case=case):
                self.reset()
                out = self.run_task(case=case, code=4)
                self.assertEqual(out["review"]["status"], status)
                self.assertEqual(len(self.calls()), count)

    def test_alias_unavailable_and_changed_inputs(self):
        self.register(reviewers=("other", "codex", "claude"))
        out = self.run_task("--exclude", "antigravity", "--exclude", "claude", code=4)
        self.assertEqual(out["review"]["status"], "unavailable")
        self.assertEqual(len(self.calls()), 1)
        self.reset()
        out = self.run_task(case="race", code=4)
        self.assertEqual(out["review"]["status"], "inputs_changed")
        self.assertEqual((self.cwd / "price.py").read_text(), "concurrent edit\n")
        self.assertEqual(len(self.calls()), 2)

    def test_review_scope_and_opt_out(self):
        for flags, kwargs in (
            ((), dict(task="writing")),
            ((), dict(task="research")),
            (("--raw",), {}),
            (("--no-review",), {}),
            ((), dict(AOPS_NO_TOOLS="1")),
            ((), dict(prompt="No verification.")),
            ((), dict(prompt="No tools, please.")),
        ):
            with self.subTest(options=kwargs, flags=flags):
                self.reset()
                self.assertNotIn("review", self.run_task(*flags, **kwargs))
                self.assertEqual(len(self.calls()), 1)
        self.reset()
        self.assertEqual(self.run_task(case="none")["review"]["status"], "no_changes")
        self.reset()
        self.assertEqual(self.run_task(case="header", code=4)["review"]["status"], "unavailable")
        self.assertEqual(len(self.calls()), 1)
        self.reset()
        self.assertEqual(self.run_task(case="unsafe", code=4)["review"]["status"], "unavailable")
        self.assertEqual(len(self.calls()), 1)

    def test_preexisting_edits_and_nits(self):
        (self.cwd / "price.py").write_text("prior = 9\n")
        out = self.run_task(case="nit")
        self.assertEqual(out["review"]["status"], "approved")
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("-prior = 9", self.calls()[-1][2])
        self.assertNotIn("existing.py", self.calls()[-1][2])
        self.reset()
        self.assertEqual(
            self.run_task(case="css", task="frontend-build")["review"]["rounds"][0]["files"], ["price.css"]
        )

    def test_resume_uses_initial_scope(self):
        flags = ("--task-key", "interrupted")
        first = self.run_task(*flags, case="resume", code=4)
        self.assertTrue(first["resume_available"])
        out = self.run_task(*flags, "--resume", case="resume")
        self.assertEqual(out["review"]["status"], "approved")
        self.assertEqual(out["review"]["rounds"][0]["files"], ["price.py"])
        self.assertIn("changed in earlier attempt", self.calls()[-1][2])

    def test_interrupted_review_preserves_completed_build(self):
        result = self.run_task(case="interrupt", code=130)
        self.assertEqual(result["review"]["status"], "interrupted")
        self.assertFalse(result["shipment"]["ready"])
        self.assertIn("private builder reasoning", result["operator_answer"])
        self.assertEqual([row[1] for row in self.calls()], ["build", "review"])
        pending = Path(result["log_dir"]) / "review-pending.json"
        self.assertEqual(json.loads(pending.read_text())["build"], "completed")
        self.assertNotIn("private builder reasoning", pending.read_text())
        self.assertEqual((self.cwd / "price.py").read_text(), "amount = 0\n")

    def test_read_only_run_never_repairs(self):
        self.register(access="read")
        out = self.run_task(code=4)
        self.assertEqual(out["review"]["status"], "changes_requested")
        self.assertEqual(len(self.calls()), 2)

    def test_legacy_and_explicit_review_opt_out_keep_the_original_scale(self):
        artifact = str(self.cwd / "existing.py")
        flags = ("review", "--builder", "codex", "--round", "R2", "--artifact", artifact)
        for configured in (False, True):
            self.reset()
            options = []
            if configured:
                route = self.home / "routing.yaml"
                route.write_text(
                    route.read_text().replace("  code-review:\n", "  code-review:\n    prashanth: true\n")
                )
                options = ["--no-prashanth"]
            result = self.cli(*flags, *options, case="legacy")
            self.assertEqual(result["verdict"], "APPROVE")
            prompt = self.calls()[0][2]
            self.assertNotIn("Prashanth", prompt)
            self.assertIn("critical|major|minor", prompt)
            self.assertIn("Assigned round R2", prompt)
        self.register()
        self.reset()
        self.run_task(task="code-review", case="legacy")
        self.assertNotIn("Prashanth", self.calls()[0][2])

    def test_design_tokens_are_reviewable(self):
        result = self.run_task(case="tokens", task="frontend-build")
        self.assertEqual(result["review"]["status"], "approved")
        self.assertEqual(result["review"]["rounds"][0]["files"], ["tokens.css"])

    def test_configured_standalone_review_never_dispatches_a_repair(self):
        routing = self.home / "routing.yaml"
        routing.write_text(
            routing.read_text().replace("  code-review:\n", "  code-review:\n    prashanth: true\n")
        )
        result = self.cli("review", "--builder", "codex", "--artifact", str(self.cwd / "existing.py"))
        self.assertEqual(result["verdict"], "REQUEST_CHANGES")
        self.assertEqual(result["report"]["findings"][0]["severity"], "Blocker")
        self.assertEqual(len(self.calls()), 1)
        self.reset()
        result = self.run_task(
            "--prashanth", task="code-review", prompt="Review the supplied diff.", case="nit"
        )
        self.assertEqual(result["verdict"], "APPROVE")
        self.assertEqual(json.loads(result["answer"])["verdict"], "APPROVE")
        self.assertIn("### F1", result["markdown"])
        self.assertEqual(len(self.calls()), 1)
        self.assertNotIn("review", result)

    def assert_quick_retry(self, message):
        self.assertIn("Only after a timeout", message)
        self.assertIn("Replace --quick with --review-budget 55", message)
        self.assertIn("same key, scope, checks, round and walkthrough", message)
        self.assertIn("Never repeat the build or external actions", message)
        self.assertIn("no new approval", message)

    def test_freeform_review_preserves_caller_format_and_task_rules(self):
        routing = self.home / "routing.yaml"
        routing.write_text(
            routing.read_text().replace("  code-review:\n", "  code-review:\n    prashanth: true\n")
        )
        for flags in ((), ("--no-prashanth",), ("--raw",)):
            with self.subTest(flags=flags):
                self.reset()
                brief = "Return the VERDICT line and No findings. Use critical, major or minor."
                result = self.run_task(*flags, task="code-review", prompt=brief, case="legacy")
                self.assertEqual(result["answer"].strip(), "VERDICT: APPROVE\nNo findings.")
                self.assertNotIn("report", result)
                self.assertEqual(len(self.calls()), 1)
                prompt = self.calls()[0][2]
                self.assertIn(brief, prompt)
                self.assertNotIn("Return only a JSON object with verdict", prompt)
                if "--raw" in flags:
                    self.assertEqual(prompt.strip(), brief)
                else:
                    self.assertIn("A1.", prompt)
                    self.assertIn("aops review --quick --round R1, R2 or R3", prompt)
                    self.assertIn("--task-key", prompt)
                    self.assert_quick_retry(prompt)
                if flags:
                    self.assertNotIn("Prashanth", prompt)
                else:
                    self.assertIn("Prashanth", prompt)

    @unittest.skipUnless(os.environ.get("AOPS_TEST_100X_CHECKOUT"), "requires a pinned 100x checkout")
    def test_repair_rechecks_real_100x_and_preserves_the_failure(self):
        subprocess.run(
            [
                sys.executable,
                CLI,
                "tools",
                "100x",
                "setup",
                "--from-checkout",
                os.environ["AOPS_TEST_100X_CHECKOUT"],
            ],
            cwd=self.cwd,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        out = self.run_task(task="frontend-build", case="proof", code=4)
        self.assertEqual([c[1] for c in self.calls()], ["build", "review", "build"])
        self.assertEqual(out["outcome"], "verification_required")
        self.assertEqual(out["review"]["status"], "verification_required")
        self.assertEqual(out["review"]["repairs"][0]["proof"][0]["result"]["unverified"], ["extra.py"])
        self.assertIn("100x evidence", self.calls()[1][2])
        self.assertIn("[100x Engineer |", self.calls()[2][2])
        self.assertEqual((self.cwd / "extra.py").read_text(), "amount = 3\n")
        for name in ("codex", "claude", "antigravity"):
            ag = name == "antigravity"

            def hook(event, **fields):
                payload = (
                    {"conversationId": name, "hookEventName": event}
                    if ag
                    else {"session_id": name, "hook_event_name": event}
                )
                payload.update(cwd=str(self.cwd), **fields)
                p = subprocess.run(
                    [sys.executable, CLI, "tools", "100x", "hook"],
                    cwd=self.cwd,
                    env=self.env,
                    text=True,
                    capture_output=True,
                    input=json.dumps(payload),
                    check=True,
                    timeout=25,
                )
                return json.loads(p.stdout)

            if ag:
                hook("PostToolUse", toolCall=dict(name="edit_file", args=dict(Path="extra.py")))
            elif name == "codex":
                hook(
                    "PostToolUse",
                    tool_name="apply_patch",
                    tool_input=dict(command="*** Update File: extra.py\n"),
                )
            else:
                hook("PostToolUse", tool_name="Edit", tool_input=dict(file_path="extra.py"))
            result = hook("Stop")
            self.assertEqual(result["decision"], "continue" if ag else "block")
            self.assertIn("100x", result["reason"])
            self.assertIn("aops review --quick --prashanth --builder NAME --task-key KEY", result["reason"])
            self.assert_quick_retry(result["reason"])
            self.assertNotIn("reason", hook("Stop"))
        (self.cwd / "card.css").write_text(".card { color: black }")
        hook("PostToolUse", toolCall=dict(name="edit_file", args=dict(Path="card.css")))
        reminder = hook("Stop")["reason"]
        self.assertIn("aops review --quick --prashanth", reminder)
        self.assertNotIn("incomplete verification", reminder)
        (self.cwd / "newsletter.html").write_text("<p>April news</p>")
        hook("UserPromptSubmit", lastUserInput="Please write an HTML newsletter.")
        hook("PostToolUse", toolCall=dict(name="edit_file", args=dict(Path="newsletter.html")))
        self.assertNotIn("reason", hook("Stop"))
        hook("UserPromptSubmit", task_type="writing")
        hook("PostToolUse", toolCall=dict(name="edit_file", args=dict(Path="card.css")))
        self.assertNotIn("reason", hook("Stop"))


if __name__ == "__main__":
    unittest.main()
