import datetime
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError


CLI = Path(__file__).resolve().parents[1] / "bin/aops"
UTC = datetime.timezone.utc
FIVE_HOUR = "You've hit your 5-hour limit · resets "
WEEKLY = "You've hit your weekly limit · resets "
SPEND = ("You've hit your individual spend limit · run /usage-credits to ask your admin "
         "for a higher limit · your weekly limit resets ")
SHARED = "claude/key:login"
FAKE = """\
import json, os, sys, time
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("fixture 1")
    sys.exit(0)

account = sys.argv[2]
prompt = sys.stdin.read().strip()
with (Path.home() / "calls").open("a") as calls:
    calls.write(account + "\\n")

if prompt == "Reply with exactly: AOPS_OK" and os.environ.get("FIXTURE_HEALTH_OK"):
    print(json.dumps({"result": "AOPS_OK", "is_error": False}))
elif account == "secondary":
    print(json.dumps({"result": "VERDICT: APPROVE", "is_error": False}))
else:
    if os.environ["FIXTURE_OUT"]:
        print(os.environ["FIXTURE_OUT"], flush=True)
    print(os.environ.get("FIXTURE_ERR", ""), file=sys.stderr, flush=True)
    if os.environ.get("FIXTURE_TIMEOUT"):
        time.sleep(10)
    sys.exit(int(os.environ.get("FIXTURE_RC", "1")))
"""


def envelope(message, **fields):
    return json.dumps({
        "type": "result", "subtype": "success", "is_error": True,
        "api_error_status": 429, "result": message,
        "metadata": {"example": "private fixture detail"},
        **fields,
    })


def instant(iso):
    return datetime.datetime.fromisoformat(iso).replace(tzinfo=UTC)


class ClaudeResetParsingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("aops_claude_reset", str(CLI))
        cls.aops = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(cls.aops)

    def test_converts_complete_notices_to_utc_with_their_own_time_windows(self):
        cases = [
            (FIVE_HOUR + "1:50am (Asia/Calcutta)", "2026-12-13T18:00", "2026-12-13T20:20"),
            (FIVE_HOUR + "12am (Asia/Calcutta)", "2026-12-13T17:00", "2026-12-13T18:30"),
            (FIVE_HOUR + "12pm (America/New_York)", "2026-12-13T12:00", "2026-12-13T17:00"),
            (WEEKLY + "Dec 17 at 6:30am (Asia/Calcutta)", "2026-12-13T18:00", "2026-12-17T01:00"),
            (SPEND + "Dec 17 at 9:30am (Asia/Calcutta)", "2026-12-13T18:00", "2026-12-17T04:00"),
            (WEEKLY + "10:30pm (Asia/Calcutta)", "2026-12-13T08:00", "2026-12-13T17:00"),
            (WEEKLY + "Jan 3 at 1am (Etc/GMT+5)", "2026-12-30T06:00", "2027-01-03T06:00"),
            (WEEKLY + "Feb 29 at 12pm (UTC)", "2028-02-22T12:00", "2028-02-29T12:00"),
            (FIVE_HOUR + "4am (America/New_York)", "2026-03-08T03:00", "2026-03-08T08:00"),
        ]
        for message, now, expected in cases:
            with self.subTest(message=message, now=now):
                self.assertEqual(self.aops._claude_reset_at(envelope(message), instant(now)),
                                 instant(expected).timestamp())

    def test_refuses_past_invalid_ambiguous_nonexistent_and_out_of_window_times(self):
        cases = [
            (FIVE_HOUR + "12:01pm (America/New_York)", "2026-12-13T12:00"),
            (FIVE_HOUR + "1:50am (Asia/Calcutta)", "2026-12-13T15:19"),
            (FIVE_HOUR + "2:30am (America/New_York)", "2026-03-08T04:00"),
            (FIVE_HOUR + "1:30am (America/New_York)", "2026-11-01T03:00"),
            (WEEKLY + "Mar 8 at 2:30am (America/New_York)", "2026-03-07T15:00"),
            (WEEKLY + "Nov 1 at 1:30am (America/New_York)", "2026-10-31T15:00"),
            (WEEKLY + "1am (Asia/Calcutta)", "2026-12-13T20:00"),
            (WEEKLY + "1am (Asia/Calcutta)", "2026-12-13T19:30"),
            (WEEKLY + "Jan 7 at 12:01pm (UTC)", "2026-12-31T12:00"),
            (WEEKLY + "Dec 31 at 11pm (UTC)", "2027-01-01T00:00"),
            (WEEKLY + "Feb 29 at 12pm (UTC)", "2027-02-26T00:00"),
            (WEEKLY + "Dec 17 at 0am (UTC)", "2026-12-13T00:00"),
            (WEEKLY + "Dec 17 at 13am (UTC)", "2026-12-13T00:00"),
            (WEEKLY + "Dec 17 at 9:60am (UTC)", "2026-12-13T00:00"),
            (WEEKLY + "Dec 17 at 9:3am (UTC)", "2026-12-13T00:00"),
            (WEEKLY + "Dec 17 at ９am (UTC)", "2026-12-13T00:00"),
            (WEEKLY + "December 17 at 9am (UTC)", "2026-12-13T00:00"),
            (WEEKLY + "Dec 17 at 9am (Asia/Unknown)", "2026-12-13T00:00"),
            (WEEKLY + "Dec 17 at 9am (localtime)", "2026-12-13T00:00"),
            (FIVE_HOUR + "Dec 13 at 3am (UTC)", "2026-12-13T00:00"),
            (SPEND + "9am (UTC)", "2026-12-13T00:00"),
        ]
        for message, now in cases:
            with self.subTest(message=message, now=now):
                self.assertIsNone(self.aops._claude_reset_at(envelope(message), instant(now)))

    def test_refuses_untrusted_json_and_messages(self):
        message = WEEKLY + "Dec 17 at 6:30am (Asia/Calcutta)"
        valid = envelope(message)
        cases = {
            "status string": envelope(message, api_error_status="429"),
            "status float": envelope(message, api_error_status=429.0),
            "status other": envelope(message, api_error_status=403),
            "error integer": envelope(message, is_error=1),
            "success": envelope(message, is_error=False),
            "type": envelope(message, type="assistant"),
            "subtype": envelope(message, subtype="error"),
            "result shape": envelope({"result": message}),
            "duplicate field": valid[:-1] + ', "api_error_status": 429}',
            "duplicate nested field": valid[:-1] + ', "extra": {"value": 1, "value": 2}}',
            "non-finite constant": valid[:-1] + ', "extra": [NaN]}',
            "non-finite exponent": valid[:-1] + ', "extra": [1e1000]}',
            "multiple results": valid + "\n" + valid,
            "array": "[" + valid + "]",
            "quoted": json.dumps(valid),
            "fenced": "```json\n" + valid + "\n```",
            "extra stdout": "Provider diagnostic\n" + valid,
            "truncated": valid[:-1],
            "oversized": " " * 65536 + valid,
            "invalid UTF-8 replacement": valid.replace("fixture detail", "fixture \ufffd detail"),
            "assistant prose": envelope("The previous reviewer said: " + message),
            "message suffix": envelope(message + "\n"),
        }
        for label, stdout in cases.items():
            with self.subTest(label=label):
                self.assertIsNone(self.aops._claude_reset_at(stdout, instant("2026-12-13T00:00")))

    def test_missing_zone_database_cannot_extend_the_cooldown(self):
        stdout = envelope(WEEKLY + "Dec 17 at 6:30am (Asia/Calcutta)")
        with patch.object(self.aops, "ZoneInfo", side_effect=ZoneInfoNotFoundError):
            self.assertIsNone(self.aops._claude_reset_at(stdout, instant("2026-12-13T00:00")))


class ClaudeResetRoutingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.work = self.home / "work"
        self.work.mkdir()
        self.state = self.home / "state.json"
        self.diff = self.work / "fixture.diff"
        self.diff.write_text("+review fixture\n")
        for name in ("claude", "other"):
            fake = self.home / name
            fake.write_text(f"#!{sys.executable}\n" + FAKE)
            fake.chmod(0o700)
        self.reset = (datetime.datetime.now(UTC) + datetime.timedelta(days=2)).replace(
            hour=1, minute=0, second=0, microsecond=0)
        self.message = WEEKLY + f"{self.reset:%b} {self.reset.day} at 6:30am (Asia/Calcutta)"
        self.env = dict(HOME=str(self.home), AOPS_HOME=str(self.home), AOPS_NO_DISCOVER="1",
                        PATH=str(self.home), TZ="UTC", FIXTURE_OUT=envelope(self.message))
        self.configure()

    def configure(self, operator="claude", fmt="json", defaults=""):
        (self.home / "operators.yaml").write_text(f"""{defaults}operators:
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
    models:
      - id: local
    accounts:
      - name: primary
        args: [primary]
        account_key: login
      - name: alias
        args: [alias]
        account_key: login
      - name: secondary
        args: [secondary]
""")
        (self.home / "routing.yaml").write_text(f"""task_types:
  lookup:
    access: read
    route:
      - operator: {operator}
        model: local
  code-review:
    access: read
    route:
      - operator: {operator}
        model: local
""")

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, CLI, *args], cwd=self.work, env=self.env,
                              capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout)
        return proc

    def review(self):
        return self.cli("review", "--builder", "human", "--allow-unknown-builder",
                        "--diff-file", str(self.diff), "--max-wait", "0", "--json")

    def dispatch(self, *args, code=4):
        proc = self.cli("run", "--task-type", "lookup", "--prompt", "Check the fixture.",
                        "--raw", "--account", "primary", "--no-fallback", "--max-wait", "0",
                        "--json", *args, code=code)
        return json.loads(proc.stdout)

    def health(self, account, code=0):
        proc = self.cli("health", "--operator", "claude", "--account", account, "--json", code=code)
        row, = json.loads(proc.stdout)
        self.assertNotIn("quota_reset_at", proc.stdout)
        return row["status"]

    def cooldowns(self):
        return json.loads(self.state.read_text()).get("cooldowns", {})

    def assert_floor(self, key, started, seconds):
        row = self.cooldowns()[key]
        self.assertEqual(row["reason"], "quota")
        self.assertGreaterEqual(row["until"], started + seconds)
        self.assertLessEqual(row["until"], time.time() + seconds)

    def test_review_skips_shared_login_until_reset_and_fresh_health_clears_it(self):
        first = self.review()
        result = json.loads(first.stdout)
        self.assertEqual(result["verdict"], "APPROVE")
        self.assertEqual([(a["account"], a["outcome"]) for a in result["attempts"]],
                         [("primary", "quota"), ("secondary", "ok")])
        self.assertNotIn("quota_reset_at", first.stdout)
        self.assertNotIn("private fixture detail", first.stdout + first.stderr)
        self.assertEqual(self.cooldowns(), {SHARED: {"reason": "quota", "until": self.reset.timestamp()}})

        rows = json.loads(self.cli("accounts", "--json").stdout)
        reset = self.reset.isoformat(timespec="minutes")
        self.assertEqual([(r["account"], r["cooldown_until"]) for r in rows],
                         [("primary", reset), ("alias", reset), ("secondary", None)])
        second = self.review()
        self.assertEqual([a["account"] for a in json.loads(second.stdout)["attempts"]], ["secondary"])
        for account in ("primary", "alias"):
            self.assertIn(f"skip claude/{account}: cooling down (quota until {self.reset:%Y-%m-%d %H:%M})",
                          second.stderr)
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["primary", "secondary", "secondary"])

        self.env["FIXTURE_HEALTH_OK"] = "1"
        self.assertEqual(self.health("alias"), "ok")
        self.assertEqual(self.cooldowns(), {})
        self.env["FIXTURE_RC"] = "0"
        self.env["FIXTURE_OUT"] = envelope("VERDICT: APPROVE", is_error=False)
        self.assertEqual(self.dispatch(code=0)["account"], "primary")

    def test_health_records_a_reset_and_keeps_a_longer_configured_floor(self):
        self.env["FIXTURE_RC"] = "0"
        self.assertEqual(self.health("primary", code=1), "quota")
        self.assertEqual(self.cooldowns(), {SHARED: {"reason": "quota", "until": self.reset.timestamp()}})
        self.configure(defaults="defaults:\n  weekly_limit_cooldown_minutes: 4320\n")
        started = time.time()
        self.assertEqual(self.health("alias", code=1), "quota")
        self.assert_floor(SHARED, started, 3 * 86400)

    def test_untrusted_notice_keeps_the_existing_quota_wait(self):
        cases = [
            ("wrong status", "claude", "json", envelope(self.message, api_error_status="429"), "", 21600),
            ("stderr only", "claude", "json", "", envelope(self.message), 21600),
            ("blank stdout", "claude", "json", " ", envelope(self.message), 21600),
            ("text mode", "claude", "text", envelope(self.message), "", 21600),
            ("different operator", "other", "json", envelope(self.message), "", 21600),
            ("generic", "claude", "json", envelope("Too many requests"), "", 1800),
        ]
        for label, operator, fmt, stdout, stderr, seconds in cases:
            with self.subTest(label=label):
                self.state.unlink(missing_ok=True)
                self.configure(operator=operator, fmt=fmt)
                self.env.update(FIXTURE_OUT=stdout, FIXTURE_ERR=stderr)
                started = time.time()
                self.assertEqual(self.dispatch()["outcome"], "quota")
                self.assert_floor(f"{operator}/key:login", started, seconds)

    def test_success_and_timeout_do_not_record_a_reset(self):
        self.env.update(FIXTURE_RC="0", FIXTURE_OUT=envelope(self.message, is_error=False))
        self.assertEqual(self.dispatch(code=0)["outcome"], "ok")
        self.env.update(FIXTURE_OUT=envelope(self.message), FIXTURE_TIMEOUT="1")
        self.assertEqual(self.dispatch("--timeout", "1")["outcome"], "timeout")
        self.assertEqual(self.cooldowns(), {})


if __name__ == "__main__":
    unittest.main()
