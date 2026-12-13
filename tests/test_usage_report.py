import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "bin" / "aops"
MINUTES = (0, 5, 10, 20, 30, 40, 60, 90, 120)


class UsageReportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name) / "home"
        self.aops_home = Path(directory.name) / "aops"
        self.home.mkdir()
        self.aops_home.mkdir()
        self.ledger = self.aops_home / "ledger.jsonl"
        self.env = {"HOME": str(self.home), "AOPS_HOME": str(self.aops_home)}
        self.recent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)

    def row(self, run_id, attempt, **fields):
        return dict(dict(ts=self.recent.isoformat(), run_id=run_id, attempt=attempt,
                         operator="codex", task_type="backend-build", role="build",
                         outcome="timeout", duration_s=1, account="private-account",
                         log="/private/log", prompt="private-prompt", reason="private-reason"), **fields)

    def write(self, *rows):
        self.ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def usage(self, *flags, error=False, audit=None):
        cli = [str(SOURCE), "usage", *flags]
        if audit is not None:
            cli = ["-c", audit, *cli]
        result = subprocess.run([sys.executable, *cli], env=self.env, capture_output=True,
                                encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 2 if error else 0, result.stderr)
        if error:
            self.assertEqual(result.stdout, "")
            return result.stderr
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_report_matches_legacy_aggregates_and_counts_skipped_work(self):
        old = (self.recent - datetime.timedelta(days=3)).isoformat()
        self.write(
            self.row("private-cross", 1, duration_s=2399.9, list_cost_usd=0.25),
            self.row("private-near", 1, duration_s=2399.9),
            self.row("private-cross", 2, duration_s=0.1, list_cost_usd=40, list_cost_scope="session"),
            self.row("private-near", 2, outcome="ok"),
            self.row("private-cross", 3, outcome="fallback", duration_s=60000, operator="fallback-only"),
            self.row("private-cross", 3, duration_s=3851.2, list_cost_usd=50, claude_session="private-session"),
            self.row("private-cross", 4, outcome="ok", duration_s=700),
            self.row("private-first-ok", 1, outcome="ok"),
            self.row("private-review", 1, role="review", operator="claude", duration_s=5400),
            self.row("private-review", 2, role="review", operator="claude", duration_s=7.3),
            self.row("private-review", 3, role="review", operator="claude", outcome="ok"),
            self.row("private-health", 2, role="health", operator="health-only", duration_s=60000),
            self.row("private-partial", 1, ts=old, operator="outside-window"),
            self.row("private-partial", 2, outcome="ok"),
            self.row("private-invalid-role", 1, role=3, task_type="research"),
            self.row(None, 1, task_type="planning"),
        )
        ledger_before = self.ledger.read_bytes()
        output = self.usage("--report", "--days", "2", "--json")
        report = json.loads(output)
        self.assertEqual(report, {
            "schema": "aops.report.v1", "days": 2,
            "groups": json.loads(self.usage("--friction", "--days", "2", "--json")),
            "replays": [json.loads(self.usage("--retry-budget", f"{minutes}m", "--days", "2", "--json"))
                        for minutes in MINUTES],
        })
        self.assertEqual([replay["retry_budget_seconds"] for replay in report["replays"]],
                         [0, 300, 600, 1200, 1800, 2400, 3600, 5400, 7200])
        self.assertEqual([replay["excluded_runs"] for replay in report["replays"]], [3] * 9)
        for minutes, expected in {
            0: [(2, 2, 3851.3, 2), (1, 1, 7.3, 1)],
            40: [(1, 1, 3851.2, 1), (1, 1, 7.3, 1)],
            60: [(1, 0, 0, 1), (1, 1, 7.3, 1)],
            90: [(1, 0, 0, 1), (1, 1, 7.3, 1)],
            120: [(0, 0, 0, 0), (0, 0, 0, 0)],
        }.items():
            with self.subTest(minutes=minutes):
                groups = {group["role"]: group for group in report["replays"][MINUTES.index(minutes)]["groups"]}
                self.assertEqual(groups, {
                    role: dict(task_type="backend-build", role=role, runs=runs,
                               affected_runs=affected, later_failed_attempts=failures,
                               later_failed_seconds=seconds, later_ok_runs=replies)
                    for (role, runs), (affected, failures, seconds, replies) in zip(
                        (("build", 3), ("review", 1)), expected)
                })
        group = next(group for group in report["groups"] if
                     (group["operator"], group["task_type"], group["issue"]) == ("codex", "backend-build", "timeout"))
        seconds = group.pop("attempt_seconds")
        self.assertAlmostEqual(seconds, 8651.1)
        self.assertEqual(group, dict(operator="codex", task_type="backend-build", issue="timeout",
                                     attempts=4, runs=2, runs_with_later_ok=2, total_list_cost_usd=None,
                                     list_cost_reported_attempts=1, reported_list_cost_usd=0.25))
        for marker in ("private-", "/private/log", '"run_id"', '"account"', '"reason"', '"attempt"',
                       "fallback-only", "health-only", "outside-window"):
            self.assertNotIn(marker, output)
        self.assertEqual(self.ledger.read_bytes(), ledger_before)
        self.assertEqual(list(self.aops_home.iterdir()), [self.ledger])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_reads_ledger_once_for_the_entire_report(self):
        self.write(self.row("private-run", 1), self.row("private-run", 2, outcome="ok"))
        audit = """
import os
import runpy
import sys

ledger = os.path.join(os.environ["AOPS_HOME"], "ledger.jsonl")
opens = []

def audit(event, args):
    if event == "open" and args[0] == ledger:
        opens.append(args[1])

sys.addaudithook(audit)
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
finally:
    if len(opens) != 1:
        sys.exit(f"expected one ledger open, got {len(opens)}")
"""
        report = json.loads(self.usage("--report", audit=audit))
        self.assertEqual(report["groups"][0]["runs_with_later_ok"], 1)
        self.assertEqual([replay["groups"][0]["later_ok_runs"] for replay in report["replays"]],
                         [1, 0, 0, 0, 0, 0, 0, 0, 0])

    def test_empty_and_success_only_reports_are_json_by_default(self):
        expected = {
            "schema": "aops.report.v1", "days": 7, "groups": [],
            "replays": [dict(retry_budget_seconds=minutes * 60, excluded_runs=0, groups=[])
                        for minutes in MINUTES],
        }
        self.assertEqual(json.loads(self.usage("--report")), expected)
        role = 'review "<tag>" réponse'
        self.write(self.row("private-ok", 1, outcome="ok", task_type="code-review", role=role))
        for replay in expected["replays"]:
            replay["groups"] = [dict(task_type="code-review", role=role, runs=1, affected_runs=0,
                                     later_failed_attempts=0, later_failed_seconds=0, later_ok_runs=0)]
        self.assertEqual(json.loads(self.usage("--report")), expected)

    def test_report_refuses_unreadable_ledger_but_legacy_treats_it_as_empty(self):
        self.ledger.mkdir()
        error = self.usage("--report", error=True)
        self.assertIn("cannot read the ledger", error)
        self.assertNotIn(str(self.ledger), error)
        for mode in (("--friction",), ("--by-model",), ("--retry-budget", "0")):
            with self.subTest(mode=mode):
                flags = (*mode, "--json")
                unreadable = self.usage(*flags)
                self.ledger.rmdir()
                self.assertEqual(unreadable, self.usage(*flags))
                self.ledger.mkdir()

    def test_report_refuses_unsafe_labels_in_either_group_list(self):
        for field, label in (
            ("operator", "\u2003"),
            ("task_type", "private\u200d"),
            ("outcome", "private\ud800"),
            ("role", 'review "<tag>"\nréponse'),
            ("role", "private\u2028"),
            ("role", "private\u2029"),
        ):
            with self.subTest(field=field, label=label):
                row = self.row("private-run", 1, outcome="ok" if field == "role" else "timeout")
                row[field] = label
                self.write(row)
                error = self.usage("--report", error=True)
                self.assertIn("invalid label", error)
                self.assertNotIn("private", error)
                self.assertNotIn("<tag>", error)

    def test_report_limits_groups_per_list(self):
        summary_rows = [self.row(None, 1, operator=f"operator-{i}") for i in range(2001)]
        self.write(*summary_rows[:2000])
        self.assertEqual(len(json.loads(self.usage("--report"))["groups"]), 2000)
        retry_rows = [self.row(f"run-{i}", 1, outcome="ok", role=f"role-{i}") for i in range(2001)]
        for rows in (summary_rows, retry_rows):
            with self.subTest(outcome=rows[0]["outcome"]):
                self.write(*rows)
                error = self.usage("--report", error=True)
                self.assertIn("2,000 groups", error)
                self.assertIn("shorter --days window", error)

    def test_report_byte_limit_includes_final_newline(self):
        row = self.row(None, 1, operator="a")
        self.write(row)
        remaining = 2 * 1024 * 1024 - len(self.usage("--report").encode("utf-8"))
        # The existing JSON format escapes é as six ASCII bytes.
        row["operator"] += "é" * (remaining // 6) + "a" * (remaining % 6)
        self.write(row)
        output = self.usage("--report")
        self.assertTrue(output.endswith("\n"))
        self.assertEqual(len(output.encode("utf-8")), 2 * 1024 * 1024)
        row["operator"] += "a"
        self.write(row)
        error = self.usage("--report", error=True)
        self.assertIn("2 MiB", error)
        self.assertIn("shorter --days window", error)

    def test_report_refuses_retry_duration_above_safe_integer(self):
        safe_seconds = 2**53 - 1
        rows = (self.row("first", 1), self.row("first", 2, duration_s=safe_seconds),
                self.row("second", 1, task_type="other"))
        self.write(*rows)
        group = json.loads(self.usage("--report"))["replays"][0]["groups"][0]
        self.assertEqual(group["later_failed_seconds"], safe_seconds)
        self.write(*rows, self.row("second", 2, duration_s=0.1, task_type="other"))
        self.assertIn("retry duration", self.usage("--report", error=True))
        groups = json.loads(self.usage("--retry-budget", "0", "--json"))["groups"]
        self.assertEqual(sum(g["later_failed_attempts"] for g in groups), 2)

    def test_report_rejects_conflicting_modes_in_either_order(self):
        for mode in (("--friction",), ("--health",), ("--by-model",), ("--retry-budget", "0")):
            for flags in (("--report", *mode), (*mode, "--report")):
                with self.subTest(flags=flags):
                    error = self.usage(*flags, error=True).splitlines()[-1]
                    self.assertIn("not allowed", error)
                    self.assertIn("--report", error)
                    self.assertIn(mode[0], error)

    def test_existing_retry_budget_abbreviations_still_work(self):
        expected = self.usage("--retry-budget", "0", "--json")
        for alias in ("--r", "--re"):
            with self.subTest(alias=alias):
                self.assertEqual(self.usage(alias, "0", "--json"), expected)

    def test_report_day_range_does_not_change_legacy_day_parsing(self):
        for days in ("1", "36500"):
            with self.subTest(days=days):
                self.assertEqual(json.loads(self.usage("--report", "--days", days))["days"], int(days))
        for days in ("-1", "0", "36501", "1.5"):
            with self.subTest(days=days):
                error = self.usage("--days", days, "--report", error=True)
                self.assertIn("--days", error)
                self.assertIn("36500" if days != "1.5" else "invalid int value", error)
        for days in ("-1", "0", "36501"):
            with self.subTest(legacy_days=days):
                self.assertEqual(json.loads(self.usage("--friction", "--days", days, "--json")), [])

    def test_report_refuses_nonfinite_totals_before_printing(self):
        self.write(self.row("private-overflow", 1, duration_s=1e308),
                   self.row("private-overflow", 2, duration_s=1e308))
        self.assertIn("valid JSON", self.usage("--report", error=True))
        self.write(self.row("a", 1, duration_s=1e308), self.row("b", 1, duration_s=1e308, operator="other"))
        self.assertIn("valid JSON", self.usage("--report", error=True))


if __name__ == "__main__":
    unittest.main()
