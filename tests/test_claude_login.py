from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/aops"
NOTICE = (
    "Failed to authenticate: this login reached its time limit and cannot be renewed. "
    "Run `claude auth login` to sign in again, or use `claude setup-token` and set "
    "CLAUDE_CODE_OAUTH_TOKEN for unattended jobs"
)
NOW = datetime(2026, 12, 14, 10, tzinfo=timezone.utc).timestamp()
CLOCKED_CLI = (
    "import runpy, sys, time; sys.argv.pop(0); now = float(sys.argv.pop(0)); "
    "time.time = lambda: now; runpy.run_path(sys.argv[0], run_name='__main__')"
)
PROVIDER = r'''
import json, os, sys, time
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("fixture 1")
    sys.exit(0)

profile = sys.argv[2]
prompt = sys.stdin.read().strip()
health = prompt == "Reply with exactly: AOPS_OK"
with (Path.home() / "calls").open("a") as calls:
    print(f"{profile} {'health' if health else 'task'}", file=calls)

if health and os.environ.get("HOLD_HEALTH"):
    (Path.home() / "health-started").touch()
    deadline = time.monotonic() + 10
    while not (Path.home() / "release-health").exists():
        if time.monotonic() >= deadline:
            sys.exit("health fixture timed out")
        time.sleep(0.01)

if profile == "sibling" or os.environ.get("FIXTURE_HEALTHY"):
    record = {"result": "AOPS_OK" if health else "VERDICT: APPROVE", "is_error": False}
    if not health:
        record["structured_output"] = {"verdict": "APPROVE", "findings": []}
    print(json.dumps(record))
else:
    sys.stdout.buffer.write(os.environ["FIXTURE_OUT"].encode().replace(b"INVALID_UTF8_BYTE", b"\xff"))
    sys.stdout.buffer.flush()
    print(os.environ.get("FIXTURE_ERR", ""), file=sys.stderr, flush=True)
    if os.environ.get("FIXTURE_TIMEOUT"):
        time.sleep(10)
    sys.exit(int(os.environ.get("FIXTURE_RC", "1")))
'''


def envelope(**changes):
    record = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": None,
              "result": NOTICE, "metadata": {"message": "private fixture text"}}
    record.update(changes)
    return json.dumps(record)


class ClaudeLoginTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.work = self.home / "work"
        self.work.mkdir()
        self.env = dict(HOME=str(self.home), AOPS_HOME=str(self.home), PATH=str(self.home),
                        AOPS_NO_DISCOVER="1", AOPS_NO_TOOLS="1", TZ="UTC", FIXTURE_OUT=envelope())
        for name in ("claude", "other"):
            cli = self.home / name
            cli.write_text(f"#!{sys.executable}\n" + PROVIDER.lstrip())
            cli.chmod(0o700)
        self.configure()

    def configure(self, *, operator="claude", fmt="json", minutes=30):
        review_schema = "      review_schema: claude\n" if operator == "claude" and fmt == "json" else ""
        (self.home / "operators.yaml").write_text(f"""\
defaults:
  cooldown_minutes: {minutes}
  weekly_limit_cooldown_minutes: 2880
operators:
  {operator}:
    enabled: true
    cli: {operator}
    invoke:
      prefix: ["-p"]
      argv: ["--output-format", "{fmt}"]
      stdin: prompt
      access:
        read: ["--tools", "Read"]
    output:
      format: {fmt}
      error_field: is_error
{review_schema}    models:
      - id: local
    accounts:
      - name: affected
        args: [affected]
        account_key: shared
        logged_in: true
      - name: sibling
        args: [sibling]
        account_key: shared
        logged_in: true
""")
        (self.home / "routing.yaml").write_text("task_types:\n" + "".join(
            f"  {task}:\n    access: read\n    route:\n      - operator: {operator}\n        model: local\n"
            for task in ("lookup", "code-review")
        ))

    def command(self, args, now):
        return [sys.executable, "-B", "-c", CLOCKED_CLI, str(now), str(CLI), *args]

    def cli(self, *args, code=0, now=NOW, env=None):
        proc = subprocess.run(self.command(args, now), cwd=self.work, env={**self.env, **(env or {})},
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout)
        return proc

    def run_task(self, *args, **kwargs):
        return self.cli("run", "--task-type", "lookup", "--prompt", "Check the fixture.",
                        "--raw", "--max-wait", "0", "--json", *args, **kwargs)

    def review(self, **kwargs):
        diff = self.work / "fixture.diff"
        diff.write_text("+review fixture\n")
        return self.cli("review", "--builder", "human", "--allow-unknown-builder", "--diff-file", str(diff),
                        "--max-wait", "0", "--json", **kwargs)

    def health(self, account, *args, **kwargs):
        return self.cli("health", "--operator", "claude", "--account", account, "--json", *args, **kwargs)

    def accounts(self, now=NOW):
        return {row["account"]: row for row in json.loads(self.cli("accounts", "--json", now=now).stdout)}

    def attempts(self, proc):
        return [(a["account"], a["outcome"]) for a in json.loads(proc.stdout)["attempts"]]

    def assert_safe_guidance(self, proc):
        output = proc.stdout + proc.stderr
        self.assertIn("sign in", output.lower())
        self.assertIn("aops health --operator claude --account=affected", output)
        for private in ("cannot be renewed", "setup-token", "CLAUDE_CODE_OAUTH_TOKEN", "private fixture text"):
            self.assertNotIn(private, output)

    def test_run_falls_back_to_shared_sibling_and_targeted_health_recovers(self):
        healthy_sibling = self.accounts()["sibling"]
        first = self.run_task()
        self.assertEqual(self.attempts(first), [("affected", "auth"), ("sibling", "ok")])
        self.assert_safe_guidance(first)
        rows = self.accounts()
        self.assertEqual(rows["sibling"], healthy_sibling)
        self.assertFalse(rows["affected"]["logged_in"])
        self.assertTrue(rows["affected"]["sign_in_required"])
        self.assertEqual(rows["affected"]["cooldown_reason"], "auth")
        self.assertEqual(rows["affected"]["cooldown_until"], "2026-12-14T16:00+00:00")
        table = self.cli("accounts").stdout
        self.assertIn("sign in again", next(line for line in table.splitlines() if "affected" in line))
        self.assertNotIn("sign in again", next(line for line in table.splitlines() if "sibling" in line))

        later = NOW + 31 * 60
        ordinary = {"FIXTURE_OUT": envelope(result="Login required")}
        forced = self.run_task("--account", "affected", "--no-fallback", code=4, now=later, env=ordinary)
        self.assertEqual(self.attempts(forced), [("affected", "auth")])
        self.assertEqual(self.accounts(later)["affected"]["cooldown_until"], "2026-12-14T16:00+00:00")
        self.health("affected", "--quick", now=later)
        self.health("sibling", now=later)
        self.assertEqual(self.attempts(self.run_task(now=later)), [("sibling", "ok")])

        self.env["FIXTURE_HEALTHY"] = "1"
        self.assertEqual(json.loads(self.health("affected", now=later).stdout)[0]["status"], "ok")
        row = self.accounts(later)["affected"]
        self.assertTrue(row["logged_in"])
        self.assertNotIn("sign_in_required", row)
        self.assertIsNone(row["cooldown_until"])
        self.assertEqual(self.attempts(self.run_task(now=later)), [("affected", "ok")])
        calls = (self.home / "calls").read_text().splitlines()
        self.assertEqual(calls[:5], ["affected task", "sibling task", "affected task", "sibling health", "sibling task"])
        self.assertEqual(calls[5:], ["affected health", "affected task"])

    def test_run_falls_back_then_a_live_sweep_restores_the_profile_it_checked(self):
        self.assertEqual(self.attempts(self.run_task()), [("affected", "auth"), ("sibling", "ok")])
        self.assertTrue(self.accounts()["affected"]["sign_in_required"])
        checked = self.cli("health", "--operator", "claude", "--json", env={"FIXTURE_HEALTHY": "1"})
        self.assertEqual([(r["account"], r["status"]) for r in json.loads(checked.stdout)],
                         [("affected", "ok"), ("sibling", "ok")])
        row = self.accounts()["affected"]
        self.assertNotIn("sign_in_required", row)
        self.assertIsNone(row["cooldown_until"])
        self.assertEqual(self.attempts(self.run_task(env={"FIXTURE_HEALTHY": "1"})), [("affected", "ok")])

    def test_run_falls_back_with_a_copyable_command_for_the_affected_profile(self):
        profile = "-dev team"
        registry = self.home / "operators.yaml"
        registry.write_text(registry.read_text().replace("name: affected", 'name: "-dev team"'))
        result = json.loads(self.run_task().stdout)
        failure = result["attempts"][0]
        self.assertEqual((failure["account"], failure["outcome"]), (profile, "auth"))
        prefix = "aops health "
        self.assertIn(prefix, failure["reason"])
        command = shlex.split(prefix + failure["reason"].split(prefix, 1)[1])
        self.assertEqual(command, ["aops", "health", "--operator", "claude", "--account=" + profile])
        checked = self.cli(*command[1:], "--json", env={"FIXTURE_HEALTHY": "1"})
        self.assertEqual([r["account"] for r in json.loads(checked.stdout)], [profile])
        self.assertIsNone(self.accounts()[profile]["cooldown_until"])

    def test_run_falls_back_to_instructions_when_the_quoted_name_would_be_cut_off(self):
        profile = "qa " + "x" * 76
        registry = self.home / "operators.yaml"
        registry.write_text(registry.read_text().replace("name: affected", "name: " + json.dumps(profile)))
        proc = self.run_task()
        failure = json.loads(proc.stdout)["attempts"][0]
        self.assertEqual((failure["account"], failure["outcome"]), (profile, "auth"))
        reason = failure["reason"]
        self.assertIn(reason, proc.stderr)
        self.assertIn("Replace PROFILE", reason)
        self.assertTrue(reason.endswith("aops health --operator claude --account=PROFILE"))

    def test_review_sets_pause_and_expiry_returns_to_normal_eligibility(self):
        first = self.review()
        self.assertEqual(json.loads(first.stdout)["verdict"], "APPROVE")
        self.assertEqual(self.attempts(first), [("affected", "auth"), ("sibling", "ok")])
        self.assert_safe_guidance(first)
        end = NOW + 6 * 3600
        self.assertEqual(self.attempts(self.review(now=end - 1)), [("sibling", "ok")])
        row = self.accounts(end)["affected"]
        self.assertTrue(row["logged_in"])
        self.assertIsNone(row["cooldown_until"])
        self.assertEqual(self.attempts(self.review(now=end)), [("affected", "auth"), ("sibling", "ok")])

    def test_replacing_or_reenabling_a_profile_clears_its_old_login_pause(self):
        self.health("affected", code=1)
        self.assertTrue(self.accounts()["affected"]["sign_in_required"])
        self.cli("account", "remove", "claude", "affected")
        self.cli("account", "add", "claude", "affected", "--arg", "affected")
        replaced = self.accounts()["affected"]
        self.assertNotIn("sign_in_required", replaced)
        self.assertIsNone(replaced["cooldown_until"])

        self.health("affected", code=1)
        self.cli("account", "disable", "claude", "affected")
        self.assertTrue(self.accounts()["affected"]["sign_in_required"])
        self.cli("account", "enable", "claude", "affected")
        restored = self.accounts()["affected"]
        self.assertNotIn("sign_in_required", restored)
        self.assertIsNone(restored["cooldown_until"])
        self.assertEqual(self.attempts(self.run_task("--account", "affected", env={"FIXTURE_HEALTHY": "1"})),
                         [("affected", "ok")])

    def test_health_extends_to_configured_floor_and_keeps_longer_shared_quota(self):
        quota = envelope(result="Weekly usage limit reached", api_error_status=429)
        quota_check = self.health("affected", code=1, env={"FIXTURE_OUT": quota})
        self.assertEqual(json.loads(quota_check.stdout)[0]["status"], "quota")
        self.configure(minutes=480)
        failure = self.health("affected", code=1, env={"FIXTURE_OUT": envelope().ljust(65536), "FIXTURE_RC": "0"})
        self.assertEqual(json.loads(failure.stdout)[0]["status"], "auth")
        self.assert_safe_guidance(failure)
        rows = self.accounts(NOW + 7 * 3600)
        for name in ("affected", "sibling"):
            self.assertEqual(rows[name]["cooldown_reason"], "quota")
            self.assertEqual(rows[name]["cooldown_until"], "2026-12-16T10:00+00:00")
        self.assertFalse(rows["affected"]["logged_in"])
        self.assertTrue(rows["sibling"]["logged_in"])
        self.assertTrue(self.accounts(NOW + 8 * 3600)["affected"]["logged_in"])

    def test_earlier_successful_probe_cannot_clear_new_failure_with_same_deadline(self):
        self.health("affected", code=1)
        args = ("health", "--operator", "claude", "--account", "affected", "--json")
        env = {**self.env, "HOLD_HEALTH": "1", "FIXTURE_HEALTHY": "1"}
        with subprocess.Popen(self.command(args, NOW), cwd=self.work, env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as probe:
            try:
                deadline = time.monotonic() + 5
                started = self.home / "health-started"
                while not started.exists() and probe.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(started.exists(), "health fixture did not start")
                self.assertEqual(self.attempts(self.run_task("--account", "affected", code=4)),
                                 [("affected", "auth")])
            finally:
                (self.home / "release-health").touch()
                stdout, stderr = probe.communicate(timeout=10)
        self.assertEqual(probe.returncode, 0, stderr)
        self.assertEqual(json.loads(stdout)[0]["status"], "ok")
        self.assertFalse(self.accounts()["affected"]["logged_in"])
        self.assertEqual(self.attempts(self.run_task()), [("sibling", "ok")])

    def test_only_the_exact_single_json_error_gets_the_login_pause(self):
        valid = envelope()
        cases = {
            "ordinary auth": (envelope(result="Login required"), "", "auth"),
            "extra text": ("Example:\n" + valid, "", "auth"),
            "quoted example": (envelope(result=f"Example: {NOTICE}"), "", "auth"),
            "partial": (envelope(result=NOTICE.split(". Run")[0] + ". Sign in"), "", "auth"),
            "trailing space in message": (envelope(result=NOTICE + " "), "", "auth"),
            "missing null": (valid.replace('"api_error_status": null, ', ""), "", "auth"),
            "non-null": (envelope(api_error_status=401), "", "auth"),
            "wrong type": (envelope(type="message"), "", "auth"),
            "wrong subtype": (envelope(subtype="error"), "", "auth"),
            "numeric error flag": (envelope(is_error=1), "", "auth"),
            "duplicate key": (valid.replace('"type": "result"', '"type": "other", "type": "result"'), "", "auth"),
            "duplicate nested key": (valid.replace('"metadata": {', '"metadata": {"message": "example", '), "", "auth"),
            "invalid JSON": (valid[:-1] + ",}", "", "auth"),
            "nonfinite constant": (envelope(extra=float("nan")), "", "auth"),
            "nonfinite exponent": (envelope(extra="EXPONENT").replace('"EXPONENT"', "1e1000"), "", "auth"),
            "invalid UTF-8": (envelope(extra="INVALID_UTF8_BYTE"), "", "auth"),
            "array": ("[" + valid + "]", "", "auth"),
            "multiple objects": (valid + "\n" + valid, "", "auth"),
            "oversized": (valid + " " * (65537 - len(valid)), "", "auth"),
            "only stderr": ("", valid, "auth"),
            "success": (envelope(is_error=False), "", "ok"),
        }
        for label, (stdout, stderr, outcome) in cases.items():
            with self.subTest(label=label):
                (self.home / "state.json").unlink(missing_ok=True)
                proc = self.run_task("--account", "affected", "--no-fallback", code=0 if outcome == "ok" else 4,
                                     env={"FIXTURE_OUT": stdout, "FIXTURE_ERR": stderr,
                                          "FIXTURE_RC": "0" if outcome == "ok" else "1"})
                self.assertEqual(self.attempts(proc), [("affected", outcome)])
                self.assertNotIn("aops health --operator claude --account", proc.stdout + proc.stderr)
                row = self.accounts()["affected"]
                self.assertTrue(row["logged_in"])
                self.assertEqual(row["cooldown_until"], "2026-12-14T10:30+00:00" if outcome == "auth" else None)

    def test_text_mode_other_operator_and_timeout_keep_normal_handling(self):
        for operator, fmt, flags, env, outcome in (
            ("claude", "text", (), {}, "auth"),
            ("other", "json", (), {}, "auth"),
            ("claude", "json", ("--timeout", "1"), {"FIXTURE_TIMEOUT": "1"}, "timeout"),
        ):
            with self.subTest(operator=operator, fmt=fmt, outcome=outcome):
                (self.home / "state.json").unlink(missing_ok=True)
                self.configure(operator=operator, fmt=fmt)
                proc = self.run_task("--account", "affected", "--no-fallback", *flags, code=4, env=env)
                self.assertEqual(self.attempts(proc), [("affected", outcome)])
                self.assertNotIn("aops health --operator claude --account", proc.stdout + proc.stderr)
                row = self.accounts()["affected"]
                self.assertTrue(row["logged_in"])
                self.assertEqual(row["cooldown_until"], "2026-12-14T10:30+00:00" if outcome == "auth" else None)
