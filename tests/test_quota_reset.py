import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/aops"
NOTICE = "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in "
HINT = "101h20m30s"
HINT_SECONDS = 101 * 3600 + 20 * 60 + 30
GENERIC_SECONDS = 30 * 60
FAKE = """\
import os, sys, time
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("fixture 1")
    sys.exit(0)
account = sys.argv[1]
prompt = sys.stdin.read().strip()
home = Path.home()
with (home / "calls").open("a") as calls:
    calls.write(account + "\\n")
if prompt == "Reply with exactly: AOPS_OK" and os.environ.get("FIXTURE_HEALTH"):
    (home / "health-started").touch()
    deadline = time.monotonic() + 15
    while not (home / "health-release").exists():
        if time.monotonic() >= deadline:
            sys.exit("timed out waiting to release the health probe")
        time.sleep(0.01)
    print("AOPS_OK")
    sys.exit(0)
if account == "secondary":
    print("fixture finished")
    sys.exit(0)
print(os.environ.get("FIXTURE_OUT", ""), flush=True)
print(os.environ["FIXTURE_ERR"], file=sys.stderr, flush=True)
if os.environ.get("FIXTURE_TIMEOUT"):
    time.sleep(10)
sys.exit(int(os.environ.get("FIXTURE_RC", "3")))
"""


def record(duration):
    return "AGY_ERROR: " + json.dumps({
        "short_error": f"RESOURCE_EXHAUSTED (code 429): {NOTICE}{duration}.",
        "other_field": "fixture metadata",
    })


class QuotaResetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.work = self.home / "work"
        self.work.mkdir()
        (self.home / "python3").symlink_to(sys.executable)
        fake = self.home / "fixture-worker"
        fake.write_text("#!/usr/bin/env python3\n" + FAKE)
        fake.chmod(0o700)
        self.env = dict(HOME=str(self.home), AOPS_HOME=str(self.home), AOPS_NO_DISCOVER="1",
                        PATH=str(self.home), TZ="UTC", FIXTURE_ERR="error: " + NOTICE + HINT + ".\n" + record(HINT))
        self.state = self.home / "state.json"
        self.registry()

    def registry(self, keyed=True, operator="antigravity"):
        key = "        account_key: login\n" if keyed else ""
        (self.home / "operators.yaml").write_text(f"""operators:
  {operator}:
    enabled: true
    cli: fixture-worker
    invoke:
      argv: []
      stdin: prompt
      access:
        read: []
    models:
      - id: local
    accounts:
      - name: primary
        args: [primary]
{key}      - name: alias
        args: [alias]
{key}      - name: secondary
        args: [secondary]
""")
        (self.home / "routing.yaml").write_text(f"""task_types:
  lookup:
    access: read
    route:
      - operator: {operator}
        model: local
""")

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, CLI, *args], cwd=self.work, env=self.env,
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return proc

    def dispatch(self, *args, code=0, max_wait="0"):
        return self.cli("run", "--task-type", "lookup", "--prompt", "Check the fixture.",
                        "--max-wait", max_wait, "--json", *args, code=code)

    def cooldowns(self):
        return json.loads(self.state.read_text()).get("cooldowns", {})

    def assert_deadline(self, key, since, seconds):
        cooldown = self.cooldowns()[key]
        self.assertEqual(set(cooldown), {"until", "reason"})
        self.assertEqual(cooldown["reason"], "quota")
        self.assertGreaterEqual(cooldown["until"], since + seconds)
        self.assertLessEqual(cooldown["until"], time.time() + seconds)
        return cooldown["until"]

    def test_dispatch_falls_back_and_skips_the_account_and_alias_on_a_second_run(self):
        since = time.time()
        first = self.dispatch()
        out = json.loads(first.stdout)
        self.assertEqual([(a["account"], a["outcome"]) for a in out["attempts"]],
                         [("primary", "quota"), ("secondary", "ok")])
        self.assertEqual(out["answer"], "fixture finished")
        self.assertNotIn("AGY_ERROR", first.stdout + first.stderr)
        self.assertNotIn(HINT, first.stdout + first.stderr)
        self.assertNotIn("quota_reset_at", first.stdout)
        deadline = self.assert_deadline("antigravity/key:login", since, HINT_SECONDS)
        reset = datetime.datetime.fromtimestamp(deadline, datetime.timezone.utc)

        second = self.dispatch()
        self.assertEqual([a["account"] for a in json.loads(second.stdout)["attempts"]], ["secondary"])
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["primary", "secondary", "secondary"])
        for account in ("primary", "alias"):
            self.assertIn(f"skip antigravity/{account}: cooling down (quota until {reset:%Y-%m-%d %H:%M})",
                          second.stderr)
        rows = json.loads(self.cli("accounts", "--json").stdout)
        self.assertEqual([r["cooldown_until"] for r in rows], [reset.isoformat(timespec="minutes")] * 2 + [None])
        self.assertIn(f"cooldown=quota until {reset:%Y-%m-%d %H:%M}", self.cli("list").stdout)
        enabled = self.cli("account", "enable", "antigravity", "alias")
        self.assertEqual(enabled.stdout.strip(), "enabled account alias on antigravity")
        self.assertNotIn("antigravity/key:login", self.cooldowns())

    def test_health_sets_the_shared_deadline_and_shorter_quota_preserves_it(self):
        since = time.time()
        health = self.cli("health", "--operator", "antigravity", "--account", "primary", "--json", code=1)
        row, = json.loads(health.stdout)
        self.assertEqual(row["status"], "quota")
        self.assertEqual(set(row), {"operator", "account", "status", "detail", "seconds", "log"})
        self.assertNotIn(HINT, health.stdout + health.stderr)
        deadline = self.assert_deadline("antigravity/key:login", since, HINT_SECONDS)
        self.env["FIXTURE_ERR"] = "quota exhausted"
        override = self.dispatch("--account", "alias", "--no-fallback", code=4, max_wait="2h")
        attempt, = json.loads(override.stdout)["attempts"]
        self.assertEqual((attempt["account"], attempt["outcome"]), ("alias", "quota"))
        self.assertEqual(self.cooldowns()["antigravity/key:login"]["until"], deadline)
        self.env["FIXTURE_ERR"] = "authentication failed"
        override = self.dispatch("--account", "alias", "--no-fallback", code=4)
        self.assertEqual(json.loads(override.stdout)["outcome"], "auth")
        rows = json.loads(self.cli("accounts", "--json").stdout)
        self.assertEqual([r["cooldown_reason"] for r in rows], ["quota", "quota", None])
        self.assertEqual(rows[0]["cooldown_until"], rows[1]["cooldown_until"])

    def test_shorter_auth_does_not_replace_unkeyed_quota(self):
        self.registry(keyed=False)
        self.dispatch("--account", "primary", "--no-fallback", code=4)
        cooldown = self.cooldowns()["antigravity/primary"]
        self.env["FIXTURE_ERR"] = "authentication failed"
        override = self.dispatch("--account", "primary", "--no-fallback", code=4)
        self.assertEqual(json.loads(override.stdout)["outcome"], "auth")
        self.assertEqual(self.cooldowns()["antigravity/primary"], cooldown)

    def assert_stale_health_preserves_reset(self, keyed, shorter_quota=False):
        self.registry(keyed=keyed)
        if not keyed:
            self.cli("account", "disable", "antigravity", "alias")
        account = "alias" if keyed else "primary"
        key = "antigravity/key:login" if keyed else "antigravity/primary"
        self.env["FIXTURE_HEALTH"] = "1"
        health_args = ("health", "--operator", "antigravity", "--account", account, "--json")
        started = self.home / "health-started"
        release = self.home / "health-release"
        calls = self.home / "calls"

        def record_long_reset():
            since = time.time()
            first = json.loads(self.dispatch().stdout)
            self.assertEqual([(a["account"], a["outcome"]) for a in first["attempts"]],
                             [("primary", "quota"), ("secondary", "ok")])
            self.assert_deadline(key, since, HINT_SECONDS)
            return self.cooldowns()[key]

        if shorter_quota:
            saved = record_long_reset()

        with subprocess.Popen([sys.executable, CLI, *health_args], cwd=self.work, env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as health:
            try:
                deadline = time.monotonic() + 5
                while not started.exists() and health.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(started.exists(), "health probe did not signal that it started")
                if shorter_quota:
                    self.env["FIXTURE_ERR"] = "quota exhausted"
                    forced = self.dispatch("--account", "primary", "--no-fallback", code=4)
                    attempt, = json.loads(forced.stdout)["attempts"]
                    self.assertEqual((attempt["account"], attempt["outcome"]), ("primary", "quota"))
                    self.assertEqual(self.cooldowns()[key], saved)
                else:
                    if self.state.exists():
                        self.assertEqual(self.cooldowns(), {})
                    saved = record_long_reset()
                release.touch()
                stdout, stderr = health.communicate(timeout=10)
            finally:
                release.touch()
                if health.poll() is None:
                    health.kill()
                    health.communicate(timeout=10)

        self.assertEqual(health.returncode, 0, stderr)
        row, = json.loads(stdout)
        self.assertEqual((row["account"], row["status"]), (account, "ok"))
        calls.write_text("")
        second = self.dispatch()
        self.assertIn("skip antigravity/primary: cooling down (quota until ", second.stderr)
        self.assertEqual([a["account"] for a in json.loads(second.stdout)["attempts"]], ["secondary"])
        self.assertEqual(calls.read_text().splitlines(), ["secondary"])
        self.assertEqual(self.cooldowns()[key], saved)

        fresh, = json.loads(self.cli(*health_args).stdout)
        self.assertEqual(fresh["status"], "ok")
        self.assertNotIn(key, self.cooldowns())
        self.env.update(FIXTURE_RC="0", FIXTURE_OUT="fixture recovered", FIXTURE_ERR="")
        calls.write_text("")
        recovered = json.loads(self.dispatch().stdout)
        self.assertEqual(recovered["answer"], "fixture recovered")
        self.assertEqual(calls.read_text().splitlines(), ["primary"])

    def test_stale_health_preserves_shared_reset(self):
        self.assert_stale_health_preserves_reset(keyed=True)

    def test_stale_health_preserves_unkeyed_reset(self):
        self.assert_stale_health_preserves_reset(keyed=False)

    def test_stale_health_preserves_shared_reset_after_shorter_quota_report(self):
        self.assert_stale_health_preserves_reset(keyed=True, shorter_quota=True)

    def test_stale_health_preserves_unkeyed_reset_after_shorter_quota_report(self):
        self.assert_stale_health_preserves_reset(keyed=False, shorter_quota=True)

    def test_reports_the_retry_date_when_the_reset_exceeds_max_wait(self):
        result = self.dispatch("--account", "primary", "--no-fallback", code=4, max_wait="2h")
        self.assertNotIn("waiting for capacity", result.stderr)
        date = datetime.datetime.fromtimestamp(self.cooldowns()["antigravity/key:login"]["until"],
                                               datetime.timezone.utc)
        self.assertIn(f"at {date:%Y-%m-%d %H:%M} (--max-wait 7200s)", json.loads(result.stdout)["reason"])

    def test_only_a_valid_structured_stderr_record_changes_the_default_wait(self):
        hint = record(HINT)
        cases = {
            "generic": ("usage limit reached", "", 3),
            "plain text": ("error: " + NOTICE + HINT + ".", "", 3),
            "quoted record": ("> " + hint, "", 3),
            "fenced example": ("Example diagnostic:\n```\n" + hint + "\n```", "", 3),
            "malformed JSON": (hint[:-1], "", 3),
            "duplicate key": (hint[:-1] + ', "short_error": "quota exhausted"}', "", 3),
            "conflicting records": (hint + "\n" + record("23h"), "", 3),
            "quoted recommendation": (hint.replace("RESOURCE_EXHAUSTED", "Example: RESOURCE_EXHAUSTED"), "", 3),
            "wrong diagnostic": (hint.replace("429", "403"), "", 3),
            "extra text": (hint + " for example", "", 3),
            "stdout": ("usage limit reached", hint, 3),
            "wrong exit": (hint, "", 1),
            "oversized record": (hint.replace("fixture metadata", "x" * 4096), "", 3),
            "oversized stderr": ("x" * 65536 + "\n" + hint, "", 3),
            "out of range": (record("168h1s"), "", 3),
            "zero": (record("0s"), "", 3),
            "fractional": (record("101.5h"), "", 3),
            "non-ASCII digits": (record("１０１h"), "", 3),
            "oversized digits": (record("0000101h"), "", 3),
            "shorter than default": (record("1m3s"), "", 3),
        }
        for case, (stderr, stdout, rc) in cases.items():
            with self.subTest(case=case):
                self.state.unlink(missing_ok=True)
                self.env.update(FIXTURE_ERR=stderr, FIXTURE_OUT=stdout, FIXTURE_RC=str(rc))
                since = time.time()
                out = json.loads(self.dispatch("--account", "primary", "--no-fallback", code=4).stdout)
                self.assertEqual(out["outcome"], "quota")
                self.assert_deadline("antigravity/key:login", since, GENERIC_SECONDS)

    def test_compact_durations_allow_omitted_units(self):
        for duration, seconds in (("168h", 7 * 86400), ("78h6s", 78 * 3600 + 6),
                                  ("90m", 90 * 60), ("4000s", 4000)):
            with self.subTest(duration=duration):
                self.env["FIXTURE_ERR"] = "\033[31m" + record(duration) + "\033[0m"
                since = time.time()
                self.dispatch("--account", "primary", "--no-fallback", code=4)
                self.assert_deadline("antigravity/key:login", since, seconds)
                self.state.unlink()

    def test_other_operators_success_and_timeout_do_not_use_the_hint(self):
        self.registry(operator="other")
        since = time.time()
        self.dispatch("--account", "primary", "--no-fallback", code=4)
        self.assert_deadline("other/key:login", since, GENERIC_SECONDS)

        self.registry()
        self.env.update(FIXTURE_RC="0", FIXTURE_OUT="fixture finished")
        success = self.dispatch("--account", "primary", "--no-fallback")
        self.assertEqual(json.loads(success.stdout)["outcome"], "ok")
        self.env.update(FIXTURE_RC="3", FIXTURE_OUT="", FIXTURE_TIMEOUT="1")
        timeout = self.dispatch("--account", "primary", "--no-fallback", "--timeout", "1", code=4)
        self.assertEqual(json.loads(timeout.stdout)["outcome"], "timeout")
        self.assertNotIn("antigravity/key:login", self.cooldowns())


if __name__ == "__main__":
    unittest.main()
