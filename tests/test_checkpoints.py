import datetime
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/aops"
BRIEF = "Check the pending change in fixture-817."
REVIEW_ARTIFACT = "Check this review artifact."
TIMEOUT_REPLY = "private-timeout-reply-817"
FAKE = r"""#!/usr/bin/env python3
import json, os, signal, sys, time
from pathlib import Path

prompt = sys.stdin.read()
note = os.environ.get("AOPS_CHECKPOINT_FILE")
base = Path(__file__).parent
index = len(list(base.glob("prompt-*")))
(base / ("prompt-%d" % index)).write_text(prompt)
stop = os.environ.get("STOP")
if stop == "metadata":
    keys = ("AOPS_ROLE", "AOPS_ACCESS", "AOPS_RUN_ID", "AOPS_OPERATOR", "AOPS_DEPTH")
    print(json.dumps({key: os.environ.get(key) for key in keys}))
    if "VERDICT: APPROVE" in prompt:
        print("VERDICT: APPROVE")
elif index == 0 and stop in ("timeout-output", "timeout-answer-file", "timeout-changed-inputs", "timeout-whitespace"):
    response = "VERDICT: APPROVE\nprivate-timeout-reply-817"
    if stop == "timeout-answer-file":
        Path(sys.argv[sys.argv.index("--answer-file") + 1]).write_text(response)
    else:
        print(" \t" if stop == "timeout-whitespace" else response, flush=True)
    if stop == "timeout-changed-inputs":
        Path("review.txt").write_text("Updated review artifact.")
    time.sleep(10)
elif "VERDICT: APPROVE" in prompt and stop == "timeout-output":
    print("VERDICT: REQUEST_CHANGES")
elif "VERDICT: APPROVE" in prompt:
    print("unexpected note" if note else "VERDICT: APPROVE")
elif "raw" in sys.argv or not note:
    print("no note" if not note else "unexpected note")
elif os.environ.get("STOP") == "fail":
    Path(note).write_text("Milestone %d" % index)
    sys.exit("429: usage limit reached")
elif os.environ.get("STOP") == "success":
    print("finished")
elif index == 0:
    Path(note).write_text("Finished parser. Next run tests. token=test-only-secret password=abc")
    Path("result.py").write_text("ok = True")
    Path(".env").write_text("private")
    if os.environ.get("STOP") == "interrupt":
        os.kill(os.getppid(), signal.SIGTERM)
        time.sleep(10)
    if os.environ.get("STOP") == "timeout":
        time.sleep(10)
    if os.environ.get("STOP") == "auth":
        print("Failed to authenticate: OAuth session expired and could not be refreshed")
    else:
        sys.exit("429: usage limit reached")
else:
    print("finished")
"""


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        subprocess.run(["git", "init", "-q", self.work], check=True)
        self.env = dict(HOME=str(self.root), PATH=str(self.root) + ":" + os.environ["PATH"],
                        AOPS_HOME=str(self.root), AOPS_NO_DISCOVER="1")
        fake = self.root / "fixture-worker"
        fake.write_text(FAKE)
        fake.chmod(0o700)
        (self.root / "operators.yaml").write_text("""operators:
  mock:
    enabled: true
    cli: fixture-worker
    invoke:
      argv: []
      stdin: prompt
      access:
        write: []
        read: []
    models:
      - id: local
    accounts:
      - name: alpha
        args: [alpha]
      - name: beta
        args: [beta]
""")
        (self.root / "routing.yaml").write_text("""task_types:
  demo:
    access: write
    route:
      - operator: mock
        model: local
  lookup:
    access: read
    route:
      - operator: mock
        model: local
""")

    def cli_process(self, *args, text="", code=0):
        p = subprocess.run([sys.executable, CLI, *args], cwd=self.work, env=self.env,
                           input=text, capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, code, p.stderr)
        return p

    def cli(self, *args, **kwargs):
        return self.cli_process(*args, **kwargs).stdout

    def route_process(self, *args, task="demo", brief=BRIEF, code=0):
        return self.cli_process("run", "--task-type", task, "--max-wait", "0", "--json",
                                "--prompt", brief, *args, code=code)

    def route(self, *args, **kwargs):
        return self.route_process(*args, **kwargs).stdout

    def set_auto_checkpoint(self, value="true", task="demo"):
        routing = self.root / "routing.yaml"
        routing.write_text(routing.read_text().replace(f"  {task}:\n", f"  {task}:\n    auto_checkpoint: {value}\n"))

    def checkpoint_records(self):
        return list((self.root / "checkpoints").glob("*/*.json"))

    def add_route(self, task, access, operators):
        routing = self.root / "routing.yaml"
        with routing.open("a") as f:
            f.write(f"  {task}:\n    access: {access}\n    route:\n")
            for operator in operators:
                f.write(f"      - operator: {operator}\n        model: local\n")

    def add_backup_operator(self):
        fake = self.root / "fixture-backup"
        fake.write_text(FAKE)
        fake.chmod(0o700)
        registry = self.root / "operators.yaml"
        entry = registry.read_text().split("operators:\n", 1)[1]
        with registry.open("a") as f:
            f.write(entry.replace("  mock:\n", "  backup:\n").replace("fixture-worker", "fixture-backup"))

    def review_process(self, *args, code=0):
        artifact = self.work / "review.txt"
        artifact.write_text(REVIEW_ARTIFACT)
        return self.cli_process("review", "--builder", "human", "--allow-unknown-builder",
                                "--artifact", str(artifact), "--json", "--max-wait", "0", *args, code=code)

    def assert_timeout_flags(self, result, *flags):
        ledger = (self.root / "ledger.jsonl").read_text()
        for text in (TIMEOUT_REPLY, "VERDICT: APPROVE"):
            self.assertNotIn(text, ledger)
        rows = [json.loads(line) for line in ledger.splitlines()]
        rows = [row for row in rows if row["run_id"] == result["run_id"] and row["outcome"] != "fallback"]
        attempts = result["attempts"]
        self.assertEqual(len(attempts), len(flags))
        self.assertEqual(len(rows), len(flags))
        for number, (attempt, row, flag) in enumerate(zip(attempts, rows, flags), 1):
            self.assertEqual((row["attempt"], row["operator"], row["outcome"]),
                             (number, attempt["operator"], attempt["outcome"]))
            for source, record in (("JSON", attempt), ("ledger", row)):
                with self.subTest(attempt=number, source=source):
                    if flag:
                        self.assertIs(record.get("timeout_with_output"), True)
                    else:
                        self.assertNotIn("timeout_with_output", record)

    def assert_handoff(self):
        prompt = (self.root / "prompt-1").read_text()
        self.assertIn("Finished parser. Next run tests.", prompt)
        self.assertNotIn("test-only-secret", prompt)
        self.assertNotIn("password=abc", prompt)
        self.assertNotIn(".env", prompt)
        self.assertTrue(prompt.endswith(BRIEF))
        return prompt

    def test_retry_budget_zero_stops_account_rotation_and_preserves_checkpoint(self):
        self.set_auto_checkpoint()
        self.add_backup_operator()
        blocked = json.loads(self.route("--retry-budget", "0", "--max-wait", "30m", code=4))
        self.assertEqual((blocked["outcome"], blocked["retry_budget_seconds"]), ("quota", 0))
        self.assertTrue(blocked["retry_budget_reached"])
        self.assertIn("retry budget", blocked["reason"].lower())
        self.assertTrue(blocked["resume_available"])
        first, = blocked["attempts"]
        self.assertEqual(blocked["failed_attempt_seconds"], first["duration_s"])
        self.assertFalse((self.root / "prompt-1").exists())
        self.assertIn("mock/alpha", json.loads((self.root / "state.json").read_text())["cooldowns"])
        ledger = (self.root / "ledger.jsonl").read_text()
        self.assertNotIn('"fallback"', ledger)
        resumed = json.loads(self.route("--task-key", blocked["checkpoint_key"], "--resume",
                                        "--retry-budget", "0"))
        self.assertTrue(resumed["ok"])
        self.assertEqual(resumed["failed_attempt_seconds"], 0)
        self.assertFalse(resumed["retry_budget_reached"])
        self.assertIn("Finished parser. Next run tests.", (self.root / "prompt-1").read_text())

    def test_retry_budget_does_not_count_success_or_interrupt_an_attempt(self):
        worker = self.root / "fixture-worker"
        worker.write_text(FAKE.replace('elif os.environ.get("STOP") == "success":',
                                       'elif os.environ.get("STOP") == "success":\n    time.sleep(1.1)'))
        self.env["STOP"] = "success"
        out = json.loads(self.route("--retry-budget", "1s", "--timeout", "10"))
        self.assertTrue(out["ok"])
        self.assertGreaterEqual(out["attempts"][0]["duration_s"], 1)
        self.assertEqual(out["failed_attempt_seconds"], 0)
        self.assertFalse(out["retry_budget_reached"])

    def test_retry_budget_keeps_recovery_below_the_limit(self):
        out = json.loads(self.route("--retry-budget", "3m"))
        self.assertEqual([a["outcome"] for a in out["attempts"]], ["quota", "ok"])
        self.assertEqual(out["retry_budget_seconds"], 180)
        self.assertFalse(out["retry_budget_reached"])
        self.assertEqual(out["failed_attempt_seconds"], out["attempts"][0]["duration_s"])

    def test_retry_budget_prevents_review_after_timeout_with_output(self):
        self.add_backup_operator()
        self.add_route("code-review", "read", ["mock", "backup"])
        self.env["STOP"] = "timeout-output"
        proc = self.review_process("--retry-budget", "1s", "--timeout", "1", code=4)
        out = json.loads(proc.stdout)
        self.assertEqual(out["outcome"], "timeout")
        self.assertIsNone(out["verdict"])
        self.assertTrue(out["retry_budget_reached"])
        self.assertEqual(len(out["attempts"]), 1)
        self.assertNotIn(TIMEOUT_REPLY, proc.stdout + proc.stderr)
        self.assertNotIn("VERDICT: APPROVE", proc.stdout + proc.stderr)
        self.assert_timeout_flags(out, True)
        self.assertFalse((self.root / "prompt-1").exists())

    def test_retry_budget_adds_failed_attempts_before_trying_another_provider(self):
        self.add_backup_operator()
        self.add_route("cumulative", "write", ["mock", "backup"])
        fake = self.root / "fixture-worker"
        fake.write_text(FAKE.replace('elif os.environ.get("STOP") == "fail":',
                                     'elif os.environ.get("STOP") == "fail":\n    time.sleep(1.05)'))
        self.env["STOP"] = "fail"
        out = json.loads(self.route("--retry-budget", "2s", task="cumulative", code=4))
        failed = out["attempts"]
        self.assertTrue(out["retry_budget_reached"])
        self.assertEqual(out["outcome"], "quota")
        self.assertEqual([a["operator"] for a in failed], ["mock"] * len(failed))
        self.assertAlmostEqual(out["failed_attempt_seconds"], sum(a["duration_s"] for a in failed))
        self.assertGreaterEqual(out["failed_attempt_seconds"], 2)
        # A very slow first process can cross the limit on its own.
        self.assertEqual(len(failed), 1 if failed[0]["duration_s"] >= 2 else 2)
        self.assertFalse((self.root / "prompt-2").exists())

    def test_retry_budget_rejects_invalid_durations_before_dispatch(self):
        for value in ("-1", "1.5", "1d", "5seconds"):
            with self.subTest(value=value):
                error = self.route_process("--retry-budget", value, code=2)
                self.assertIn("--retry-budget", error.stderr)
                self.assertIn("expected whole seconds", error.stderr)
        self.assertFalse((self.root / "prompt-0").exists())


    def test_quota_switch_keeps_note_and_git_paths(self):
        for i in range(201):
            (self.work / f"existing-{i}").touch()
        out = json.loads(self.route("--task-key", "parser"))
        self.assertEqual([(a["account"], a["outcome"]) for a in out["attempts"]],
                         [("alpha", "quota"), ("beta", "ok")])
        self.assertFalse(out["resume_available"])
        prompt = self.assert_handoff()
        self.assertIn("result.py", prompt)
        facts = json.loads(prompt.split("[checkpoint]", 1)[1].splitlines()[1])
        for stamp in (facts["note_updated_at"], facts["history"][0]["recorded_at"]):
            self.assertEqual(datetime.datetime.fromisoformat(stamp).utcoffset(), datetime.timedelta(0))
        path, = (self.root / "checkpoints").glob("*/parser.json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertFalse(list(path.parent.glob(".note-*")))
        for value in (BRIEF, "test-only-secret", "alpha", "beta"):
            self.assertNotIn(value, path.read_text())
        self.route("--task-key", "parser", "--resume", code=2)
        self.cli("checkpoint", "save", "parser", text="overwrite", code=2)

    def test_unkeyed_auth_switch(self):
        self.env["STOP"] = "auth"
        out = json.loads(self.route())
        self.assertEqual([a["outcome"] for a in out["attempts"]], ["auth", "ok"])
        self.assertIn("auth", self.assert_handoff())
        self.assertFalse((self.root / "checkpoints").exists())
        self.assertFalse(list(self.root.rglob(".note-*")))
        self.assert_timeout_flags(out, False, False)

    def test_interrupt_resume_and_mismatches(self):
        self.env["STOP"] = "interrupt"
        key = ("--task-key", "parser")
        self.route(*key, code=130)
        self.assertIn("interrupted", self.cli("checkpoint", "list"))
        self.route(*key, code=2)
        self.route(*key, "--resume", brief="Different brief", code=2)
        self.route(*key, "--resume", task="lookup", code=2)
        self.route(*key, "--resume", "--cwd", str(self.root), code=2)
        self.assertTrue(json.loads(self.route(*key, "--resume"))["ok"])
        self.assertIn("interrupted", self.assert_handoff())

    def test_timeout_can_resume(self):
        self.env["STOP"] = "timeout"
        key = ("--task-key", "parser")
        out = json.loads(self.route(*key, "--timeout", "1", "--no-fallback", code=4))
        self.assertTrue(out["resume_available"])
        self.assertEqual(out["outcome"], "timeout")
        self.assertEqual(out["attempts"][0]["reason"], "no answer within the time limit")
        self.assert_timeout_flags(out, False)
        saved = json.loads(self.cli("checkpoint", "show", "parser"))
        self.assertNotIn("timeout_with_output", saved["history"][0])
        self.route(*key, "--resume")
        prompt = self.assert_handoff()
        self.assertIn("timeout", prompt)
        self.assertNotIn("Output was captured", prompt)

    def test_timeout_with_answer_file_warns_on_resume_without_releasing_answer(self):
        registry = self.root / "operators.yaml"
        registry.write_text(registry.read_text().replace("argv: []", 'argv: ["--answer-file", "{out_file}"]')
                            .replace("    models:", "    output:\n      answer_file: true\n    models:"))
        self.env["STOP"] = "timeout-answer-file"
        key = ("--task-key", "parser")
        p = self.route_process(*key, "--timeout", "1", "--no-fallback", code=4)
        out = json.loads(p.stdout)
        self.assertEqual((out["ok"], out["outcome"], out["answer"]), (False, "timeout", ""))
        self.assertTrue(out["resume_available"])
        attempt, = out["attempts"]
        reason = attempt["reason"]
        self.assertIn("Output was captured", reason)
        self.assertIn("completion could not be confirmed", reason)
        self.assertIn("Verify the workspace and any side effects before retrying", reason)
        saved = self.cli("checkpoint", "show", "parser")
        entry, = json.loads(saved)["history"]
        self.assertEqual(set(entry), {"operator", "outcome", "recorded_at", "timeout_with_output"})
        self.assertIs(entry["timeout_with_output"], True)
        resumed = json.loads(self.route(*key, "--resume"))
        self.assertEqual(resumed["answer"], "finished")
        prompt = (self.root / "prompt-1").read_text()
        self.assertIn(reason, prompt)
        saved_after_resume = self.cli("checkpoint", "show", "parser")
        first, second = json.loads(saved_after_resume)["history"]
        self.assertIs(first["timeout_with_output"], True)
        self.assertNotIn("timeout_with_output", second)
        self.assertNotIn(TIMEOUT_REPLY, p.stdout + p.stderr + saved + saved_after_resume + prompt)
        self.assertNotIn("VERDICT: APPROVE", p.stdout + p.stderr + saved + saved_after_resume + prompt)
        self.assert_timeout_flags(out, True)
        self.assert_timeout_flags(resumed, False)

    def test_timeout_with_stdout_warns_in_fallback_handoff(self):
        self.add_backup_operator()
        self.env["STOP"] = "timeout-output"
        p = self.route_process("--timeout", "1")
        out = json.loads(p.stdout)
        timed_out, successful = out["attempts"]
        self.assertEqual((timed_out["outcome"], successful["operator"], out["answer"]),
                         ("timeout", "backup", "finished"))
        prompt = (self.root / "prompt-1").read_text()
        handoff = prompt.split("[handoff]", 1)[1].split("[checkpoint]", 1)[0]
        self.assertIn("Verify the workspace and any side effects before retrying", timed_out["reason"])
        self.assertIn(timed_out["reason"], handoff)
        self.assertNotIn(TIMEOUT_REPLY, p.stdout + p.stderr + prompt)
        self.assertNotIn("VERDICT: APPROVE", p.stdout + p.stderr + prompt)
        self.assertFalse(self.checkpoint_records())
        self.assert_timeout_flags(out, True, False)

    def test_review_timeout_cannot_approve_or_influence_fallback(self):
        self.add_backup_operator()
        self.add_route("code-review", "read", ["mock", "backup"])
        self.env["STOP"] = "timeout-output"
        p = self.review_process("--timeout", "1")
        out = json.loads(p.stdout)
        timed_out, successful = out["attempts"]
        self.assertEqual((timed_out["outcome"], successful["operator"], out["verdict"]),
                         ("timeout", "backup", "REQUEST_CHANGES"))
        self.assertIn("Output was captured", timed_out["reason"])
        prompt = (self.root / "prompt-1").read_text()
        self.assertNotIn(timed_out["reason"], prompt)
        self.assertNotIn(TIMEOUT_REPLY, p.stdout + p.stderr + prompt)
        self.assertNotIn("VERDICT: APPROVE", p.stdout + p.stderr)
        self.assertFalse(self.checkpoint_records())
        self.assert_timeout_flags(out, True, False)

    def test_review_inputs_changed_preserves_timeout_flag(self):
        self.add_backup_operator()
        self.add_route("code-review", "read", ["mock", "backup"])
        self.env["STOP"] = "timeout-changed-inputs"
        digest = hashlib.sha256(REVIEW_ARTIFACT.encode()).hexdigest()
        p = self.review_process("--timeout", "1", "--expect-file", f"review.txt={digest}", code=4)
        out = json.loads(p.stdout)
        self.assertEqual((out["outcome"], out["verdict"], out["answer"]), ("inputs_changed", None, ""))
        attempt, = out["attempts"]
        self.assertEqual(attempt["outcome"], "error")
        self.assertFalse((self.root / "prompt-1").exists())
        self.assertNotIn(TIMEOUT_REPLY, p.stdout + p.stderr)
        self.assertNotIn("VERDICT: APPROVE", p.stdout + p.stderr)
        self.assert_timeout_flags(out, True)

    def test_timeout_with_whitespace_has_no_flag(self):
        self.env["STOP"] = "timeout-whitespace"
        out = json.loads(self.route("--raw", "--timeout", "1", "--no-fallback", code=4))
        self.assertEqual((out["outcome"], out["answer"]), ("timeout", ""))
        self.assertEqual(out["attempts"][0]["reason"], "no answer within the time limit")
        self.assertFalse(self.checkpoint_records())
        self.assert_timeout_flags(out, False)

    def test_child_environment_uses_task_metadata(self):
        self.add_route("code-review", "read", ["mock"])
        registry = self.root / "operators.yaml"
        registry.write_text(registry.read_text().replace("        args: [alpha]", """        args: [alpha]
        env:
          AOPS_ROLE: stale-account-role
        env_file: """ + str(self.root / "account.env")))
        (self.root / "account.env").write_text("AOPS_ACCESS=stale-account-access\n")
        self.env.update(STOP="metadata", AOPS_ROLE="stale-parent-role", AOPS_ACCESS="stale-parent-access")
        for run, role, access in ((self.route, "build", "write"),
                                  (lambda: self.route(task="lookup"), "build", "read"),
                                  (lambda: self.review_process().stdout, "review", "read")):
            with self.subTest(role=role, access=access):
                out = json.loads(run())
                actual = json.loads(out["answer"].splitlines()[0])
                self.assertEqual(actual, {"AOPS_ROLE": role, "AOPS_ACCESS": access, "AOPS_DEPTH": "1",
                                          "AOPS_RUN_ID": out["run_id"], "AOPS_OPERATOR": "mock"})

    def test_files_warning_when_tracked_path_leaves_status(self):
        tracked = self.work / "tracked.py"
        tracked.write_text("baseline")
        subprocess.run(["git", "add", "tracked.py"], cwd=self.work, env=self.env, check=True)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "-c", "commit.gpgsign=false", "commit", "-qm", "baseline"],
                       cwd=self.work, env=self.env, check=True)
        tracked.write_text("prior change")
        self.check_unlisted_path('Path("tracked.py").write_text("baseline")')

    def test_files_warning_when_later_scan_fails(self):
        self.check_unlisted_path('Path(".git").rename(".unavailable")')

    def check_unlisted_path(self, action):
        worker = self.root / "fixture-worker"
        worker.write_text(FAKE.replace('Path("result.py").write_text("ok = True")', action))
        self.route("--task-key", "lost", "--operator", "mock", "--account", "alpha", "--no-fallback", code=4)
        saved = json.loads(self.cli("checkpoint", "show", "lost"))
        self.assertIn("git status", saved["files_warning"])
        if (self.work / ".unavailable").exists():
            (self.work / ".unavailable").rename(self.work / ".git")
        self.route("--task-key", "lost", "--resume")
        prompt = self.assert_handoff()
        facts = json.loads(prompt.split("[checkpoint]", 1)[1].splitlines()[1])
        self.assertNotIn("files", facts)
        self.assertEqual(facts["files_warning"], saved["files_warning"])
        for value in ("tracked.py", "prior change", ".unavailable"):
            self.assertNotIn(value, prompt + json.dumps(saved))

    def test_files_warning_hook_limit_and_reload(self):
        def hook(event, **fields):
            payload = dict(cwd=str(self.work), hook_event_name=event, **fields)
            return self.cli("checkpoint", "hook", "limit", text=json.dumps(payload))

        names = ["file%d.py" % i for i in range(21)]
        patch = "*** Begin Patch\n" + "".join("*** Add File: %s\n+sample\n" % path
                                               for path in names[:20] + [".env"]) + "*** End Patch"
        hook("PostToolUse", tool_name="apply_patch", tool_input={"command": patch})
        hook("PostToolUse", tool_name="Edit", tool_input={"file_path": names[0]})
        saved = json.loads(self.cli("checkpoint", "show", "limit"))
        self.assertEqual(saved["files"], names[:20])
        self.assertNotIn("files_warning", saved)
        hook("PostToolUse", tool_name="Edit", tool_input={"file_path": names[20]})
        saved = json.loads(self.cli("checkpoint", "show", "limit"))
        self.assertEqual(saved["files"], names[1:])
        self.assertIn("files_warning", saved)
        hook("PostToolUse", tool_name="Edit", tool_input={"file_path": names[20]})
        context = json.loads(hook("SessionStart"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn(saved["files_warning"], context)
        for private in (".env", "+sample", names[0]):
            self.assertNotIn(private, context + json.dumps(saved))

    def test_files_warning_ignores_unchanged_dirty_paths(self):
        for i in range(21):
            (self.work / ("file%d.py" % i)).write_text("baseline")
        self.env["STOP"] = "fail"
        self.route("--task-key", "unchanged", "--operator", "mock", "--account", "alpha", "--no-fallback", code=4)
        saved = json.loads(self.cli("checkpoint", "show", "unchanged"))
        self.assertNotIn("files_warning", saved)
        self.assertEqual(saved["files"], [])

    def test_auto_timeout_resume_skips_git_and_cleans_up(self):
        self.set_auto_checkpoint()
        git_probe = self.root / "git-invoked"
        git = self.root / "git"
        git.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(git_probe))}\nexit 1\n")
        git.chmod(0o700)
        self.env["STOP"] = "timeout"
        p = self.route_process("--timeout", "1", "--no-fallback", code=4)
        out = json.loads(p.stdout)
        self.assertEqual(out["outcome"], "timeout")
        self.assertTrue(out["resume_available"])
        key = out["checkpoint_key"]
        self.assertRegex(key, r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
        self.assertLess(p.stderr.index(key), p.stderr.index("attempt 1"))
        path, = self.checkpoint_records()
        self.assertEqual(path.stem, key)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(str(self.work), path.read_text())
        self.assertNotIn("result.py", path.read_text())
        self.route("--task-key", key, "--resume", brief="Different brief", code=2)
        self.route("--task-key", key, "--resume")
        prompt = self.assert_handoff()
        self.assertIn("timeout", prompt)
        self.assertNotIn("result.py", prompt)
        self.assertFalse(git_probe.exists())
        self.assertFalse(self.checkpoint_records())
        self.assertFalse(list(self.root.rglob(".note-*")))

    def test_auto_exhaustion_retains_latest_note(self):
        self.set_auto_checkpoint()
        self.env["STOP"] = "fail"
        p = self.route_process("--quiet", code=4)
        out = json.loads(p.stdout)
        self.assertEqual(p.stderr, "")
        self.assertTrue(out["resume_available"])
        self.assertEqual([attempt["outcome"] for attempt in out["attempts"]], ["quota", "quota"])
        key = out["checkpoint_key"]
        saved = json.loads(self.cli("checkpoint", "show", key))
        self.assertEqual(saved["note"], "Milestone 1")
        self.assertEqual([entry["outcome"] for entry in saved["history"]], ["quota", "quota"])

    def test_auto_interrupt_is_resumable_and_no_operator_preserves_state(self):
        self.set_auto_checkpoint()
        self.env["STOP"] = "interrupt"
        p = self.route_process(code=130)
        path, = self.checkpoint_records()
        self.assertIn(path.stem, p.stderr)
        saved = path.read_bytes()
        data = json.loads(saved)
        self.assertEqual(data["status"], "interrupted")
        self.assertIn("Finished parser. Next run tests.", data["note"])

        # Model a process killed before it could incorporate its pending note.
        data.update(status="running", pending="f" * 32)
        pending = path.parent / (".note-" + data["pending"])
        pending.write_text("Recovered milestone")
        path.write_text(json.dumps(data))
        saved = path.read_bytes()
        registry = self.root / "operators.yaml"
        enabled = registry.read_text()
        registry.write_text(enabled.replace("enabled: true", "enabled: false"))
        resume = ("--task-key", path.stem, "--resume")
        out = json.loads(self.route(*resume, code=4))
        self.assertTrue(out["resume_available"])
        self.assertEqual(out["outcome"], "no_operator")
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(pending.read_text(), "Recovered milestone")
        registry.write_text(enabled)
        self.assertNotIn("checkpoint_key", json.loads(self.route(*resume)))
        self.assertIn("Recovered milestone", (self.root / "prompt-1").read_text())
        self.assertFalse(pending.exists())
        self.assertFalse(self.checkpoint_records())

    def test_auto_success_and_no_attempt_leave_no_checkpoint(self):
        self.set_auto_checkpoint()
        self.env["STOP"] = "success"
        p = self.route_process()
        self.assertTrue(json.loads(p.stdout)["ok"])
        self.assertNotIn("checkpoint_key", json.loads(p.stdout))
        self.assertIn("generated checkpoint key", p.stderr)
        self.assertFalse(self.checkpoint_records())
        registry = self.root / "operators.yaml"
        registry.write_text(registry.read_text().replace("enabled: true", "enabled: false"))
        out = json.loads(self.route(code=4))
        self.assertEqual(out["outcome"], "no_operator")
        self.assertFalse(out.get("resume_available"))
        self.assertNotIn("checkpoint_key", out)
        self.assertFalse(self.checkpoint_records())

    def test_explicit_key_on_opted_in_route_keeps_legacy_checkpoint(self):
        self.set_auto_checkpoint()
        key = "auto-" + "a" * 32
        self.route("--task-key", key, "--operator", "mock", "--account", "alpha", "--no-fallback", code=4)
        self.route("--task-key", key, "--resume")
        self.assertIn("result.py", self.assert_handoff())
        path, = self.checkpoint_records()
        self.assertEqual(path.stem, key)
        self.assertEqual(json.loads(path.read_text())["status"], "ok")

    def test_auto_key_collision_preserves_completed_explicit_checkpoint(self):
        self.env["STOP"] = "success"
        key = "auto-" + "a" * 32
        self.route("--task-key", key)
        path, = self.checkpoint_records()
        saved = path.read_bytes()
        self.set_auto_checkpoint()
        script = """
import runpy, sys, uuid
from unittest.mock import patch
cli, *args = sys.argv[1:]
aops = runpy.run_path(cli)
real_uuid = uuid.uuid4
keys = iter([uuid.UUID(hex="a" * 32)])
def next_uuid():
    return next(keys, None) or real_uuid()
with patch.object(uuid, "uuid4", next_uuid):
    sys.exit(aops["main"](args))
"""
        p = subprocess.run([sys.executable, "-c", script, CLI, "run", "--task-type", "demo",
                            "--prompt", BRIEF, "--max-wait", "0"], cwd=self.work, env=self.env,
                           capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, 5, p.stderr)
        self.assertEqual(path.read_bytes(), saved)
        self.assertFalse((self.root / "prompt-1").exists())

    def test_auto_checkpoint_requires_boolean_true(self):
        routing = self.root / "routing.yaml"
        original = routing.read_text()
        self.env["STOP"] = "fail"
        for value in ('"true"', "1", "null", "[true]", "yes", "false"):
            with self.subTest(value=value):
                routing.write_text(original)
                self.set_auto_checkpoint(value)
                validation = self.cli("validate", code=0 if value == "false" else 2)
                if value != "false":
                    self.assertIn("task type demo: auto_checkpoint", validation)
                out = json.loads(self.route("--no-fallback", code=4))
                self.assertNotIn("checkpoint_key", out)
                self.assertFalse(self.checkpoint_records())
                (self.root / "state.json").unlink()

    def test_opt_in_does_not_apply_to_read_raw_or_review(self):
        for task in ("demo", "lookup"):
            self.set_auto_checkpoint(task=task)
        routing = self.root / "routing.yaml"
        routing.write_text(routing.read_text() + """  code-review:
    access: write
    auto_checkpoint: true
    route:
      - operator: mock
        model: local
""")
        artifact = self.work / "review.txt"
        artifact.write_text("VERDICT: APPROVE")
        for p in (self.route_process("--raw"), self.route_process(task="lookup"),
                  self.cli_process("review", "--builder", "human", "--allow-unknown-builder",
                                   "--artifact", str(artifact), "--json", "--max-wait", "0")):
            self.assertNotIn("generated checkpoint key", p.stderr)
            self.assertNotIn("checkpoint_key", json.loads(p.stdout))
        self.assertEqual((self.root / "prompt-0").read_text(), BRIEF)
        self.assertFalse((self.root / "checkpoints").exists())

    def test_read_and_raw_have_no_note_file(self):
        self.env["AOPS_CHECKPOINT_FILE"] = "/must-not-propagate"
        self.assertEqual(json.loads(self.route("--raw"))["answer"], "no note")
        self.assertEqual((self.root / "prompt-0").read_text(), BRIEF)
        self.assertEqual(json.loads(self.route(task="lookup"))["answer"], "no note")
        self.route("--raw", "--resume", "--task-key", "parser", code=2)
        self.route("--resume", code=2)

    def test_claude_hooks_share_only_project_progress(self):
        hooks = json.loads((ROOT / "examples/claude-checkpoints.json").read_text())["hooks"]

        def hook(event, **kwargs):
            cmd = shlex.split(hooks[event][0]["hooks"][0]["command"])
            self.assertEqual(cmd[0], "aops")
            return self.cli(*cmd[1:], text=json.dumps(dict(hook_event_name=event, cwd=str(self.work),
                                                          transcript_path="private.jsonl", **kwargs)))

        self.assertFalse(hook("SessionStart"))
        self.env["AOPS_CHECKPOINT_KEY"] = "release-notes"
        self.assertIn("checkpoint save release-notes", hook("SessionStart"))
        self.cli("checkpoint", "save", "release-notes", text="Check the links")
        saved = json.loads(self.cli("checkpoint", "show", "release-notes"))
        for path in ("guide.md", ".env", "../outside.md", "credentials.txt"):
            hook("PostToolUse", tool_name="Edit", tool_input={"file_path": path, "content": "private"})
        ctx = json.loads(hook("SessionStart"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Check the links", ctx)
        self.assertIn("guide.md", ctx)
        self.assertIn(saved["note_updated_at"], ctx)
        for secret in ("outside.md", "credentials.txt", "private", ".env"):
            self.assertNotIn(secret, ctx)
        self.env["AOPS_DEPTH"] = "1"
        self.assertFalse(hook("SessionStart"))
        del self.env["AOPS_DEPTH"]
        self.env["AOPS_CHECKPOINT_KEY"] = "separate-thread"
        self.assertNotIn("Check the links", hook("SessionStart"))
        self.env["AOPS_CHECKPOINT_KEY"] = "release-notes"
        self.cli("checkpoint", "clear", "release-notes")
        self.assertNotIn("Check the links", hook("SessionStart"))

    def test_codex_patch_handoff_to_claude(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        self.env.update(CLAUDE_PLUGIN_ROOT=str(ROOT), AOPS_CHECKPOINT_KEY="parser")
        (self.work / "out").symlink_to(self.root)
        patch = """*** Begin Patch
*** Add File: new file.py
+private content
+*** Update File: fake.py
*** Update File: old.py
*** Move to: src/moved.py
@@
-some text
+more text
*** Delete File: gone.py
*** Add File: .env
+hidden
*** Update File: out/outside.py
*** Update File: ../other.py
*** Update File: credentials.txt
*** End Patch"""
        def invoke(kind, **fields):
            command = hooks[kind][0]["hooks"][0]["command"]
            payload = dict(cwd=str(self.work), hook_event_name=kind, **fields)
            return subprocess.run(["sh", "-c", command], cwd=self.work, env=self.env,
                                  input=json.dumps(payload), capture_output=True, text=True,
                                  timeout=10, check=True).stdout

        self.cli("checkpoint", "save", "parser", text="Test the parser next.")
        invoke("PostToolUse", tool_name="apply_patch", tool_input={"command": patch})
        invoke("PostToolUse", tool_name="Edit", tool_input={"file_path": "notes.md"})
        saved = self.cli("checkpoint", "show", "parser")
        self.assertEqual(json.loads(saved)["files"],
                         ["new file.py", "old.py", "src/moved.py", "gone.py", "notes.md"])
        ctx = json.loads(invoke("SessionStart"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("src/moved.py", ctx)
        self.assertIn("Test the parser next.", ctx)
        for excluded in ("private content", "fake.py", ".env", "outside.py", "credentials.txt"):
            self.assertNotIn(excluded, saved + ctx)
        self.env["AOPS_CHECKPOINT_KEY"] = "separate"
        self.assertNotIn("src/moved.py", invoke("SessionStart"))

    def test_codex_ignores_unrelated_input(self):
        for tool, command in (("apply_patch", 42), ("apply_patch", "*** Update File: incomplete"),
                              ("Bash", "*** Begin Patch\n*** Add File: nope\n*** End Patch")):
            event = dict(cwd=str(self.work), hook_event_name="PostToolUse",
                         tool_name=tool, tool_input={"command": command})
            self.assertFalse(self.cli("checkpoint", "hook", "demo", text=json.dumps(event)))
        self.assertFalse(self.cli("checkpoint", "list"))

    def test_unreadable_record_does_not_block_claude(self):
        self.cli("checkpoint", "save", "test", text="progress")
        path, = (self.root / "checkpoints").glob("*/test.json")
        path.write_text("{")
        event = dict(cwd=str(self.work), hook_event_name="PostToolUse",
                     tool_name="Edit", tool_input={"file_path": "report.md"})
        self.assertFalse(self.cli("checkpoint", "hook", "test", text=json.dumps(event)))
        self.assertEqual(path.read_text(), "{")
        self.cli("checkpoint", "show", "test", code=2)

    def test_invalid_notes_and_hooks(self):
        for note in ("", "x" * 4097, "\0"):
            self.cli("checkpoint", "save", "bad", text=note, code=2)
        self.cli("checkpoint", "save", "../bad", text="note", code=2)
        self.assertFalse(self.cli("checkpoint", "hook", "test", text="{"))
        self.assertFalse(self.cli("checkpoint", "list"))
