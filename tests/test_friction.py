import contextlib
import datetime
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "bin" / "aops"
LOADER = importlib.machinery.SourceFileLoader("aops_usage", str(SOURCE))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
AOPS = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(AOPS)


class FrictionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(directory.cleanup)
        self.ledger = Path(directory.name) / "ledger.jsonl"
        self.recent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)

    def row(self, **fields):
        row = dict(ts=self.recent.isoformat(), operator="codex", task_type="backend-build",
                   outcome="error", duration_s=2, run_id="private-run")
        row.update(fields)
        return row

    def write(self, *rows):
        self.ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def usage(self, *flags):
        output = io.StringIO()
        with patch.object(AOPS, "LEDGER_FILE", self.ledger), contextlib.redirect_stdout(output):
            args = AOPS.build_parser().parse_args(["usage", *flags])
            self.assertEqual(args.fn(args), 0)
        return output.getvalue()

    def friction(self, *flags):
        return json.loads(self.usage("--friction", "--json", *flags))

    def test_timeout_with_output_is_separate(self):
        self.write(self.row(outcome="timeout", timeout_with_output=True))
        self.assertEqual(self.friction()[0]["issue"], "timeout_with_output")

    def test_timeout_markers_report_subtotals_and_later_success(self):
        self.write(
            self.row(outcome="timeout", timeout_with_output=True, duration_s=12, list_cost_usd=0.25,
                     reason="private-answer", prompt="private-prompt", log="/private/log"),
            self.row(outcome="timeout", timeout_with_output=True, duration_s=8),
            self.row(outcome="timeout", duration_s=1, list_cost_usd=0.5),
            *(self.row(outcome="timeout", timeout_with_output=flag, duration_s=2)
              for flag in (False, None, "true", 1, 0)),
            self.row(outcome="error", timeout_with_output=True, duration_s=3),
            self.row(outcome="fallback", operator="claude"),
            self.row(outcome="ok", operator="claude"),
        )
        original = self.ledger.read_bytes()
        machine = self.usage("--friction", "--json")
        groups = json.loads(machine)
        self.assertEqual([(g["issue"], g["attempts"], g["runs"], g["runs_with_later_ok"],
                           g["attempt_seconds"], g["list_cost_reported_attempts"],
                           g["reported_list_cost_usd"], g["total_list_cost_usd"]) for g in groups], [
            ("timeout_with_output", 2, 1, 1, 20, 1, 0.25, None),
            ("timeout", 6, 1, 1, 11, 1, 0.5, None),
            ("error", 1, 1, 1, 3, 0, None, None),
        ])
        report_text = self.usage("--report", "--json")
        report = json.loads(report_text)
        self.assertEqual(report["schema"], "aops.report.v1")
        self.assertEqual(report["groups"], groups)
        human = self.usage("--friction")
        self.assertIn("Before retrying a timeout with output", human)
        self.assertRegex(human, r"timeout_with_output\s+2\s+1\s+1\s+20\.0\s+1/2\s+\$0\.25")
        for output in (machine, report_text, human):
            for private in ("private-run", "private-answer", "private-prompt", "/private/log"):
                self.assertNotIn(private, output)
        self.assertEqual(self.ledger.read_bytes(), original)
        self.write(self.row(outcome="timeout", timeout_with_output=False))
        self.assertNotIn("Before retrying", self.usage("--friction"))

    def test_deduplicates_runs_and_only_counts_oks_after_a_group_failure(self):
        self.write(
            self.row(run_id="early-ok", outcome="ok"),
            self.row(run_id="early-ok", outcome="quota"),
            self.row(outcome="quota"),
            self.row(outcome="quota", duration_s=3.5),
            self.row(operator="claude", outcome="fallback", duration_s=90),
            self.row(operator="claude", outcome="ok"),
            self.row(operator="claude", outcome="ok"),
            self.row(outcome="timeout", duration_s=1),
        )
        self.assertEqual(self.friction(), [
            dict(operator="codex", task_type="backend-build", issue="quota",
                 attempts=3, runs=2, runs_with_later_ok=1, attempt_seconds=7.5,
                 total_list_cost_usd=None, list_cost_reported_attempts=0, reported_list_cost_usd=None),
            dict(operator="codex", task_type="backend-build", issue="timeout",
                 attempts=1, runs=1, runs_with_later_ok=0, attempt_seconds=1,
                 total_list_cost_usd=None, list_cost_reported_attempts=0, reported_list_cost_usd=None),
        ])

    def test_reports_list_cost_and_receipt_coverage_for_failed_attempts(self):
        self.write(
            self.row(outcome="quota", list_cost_usd=0.125),
            self.row(outcome="quota", list_cost_usd=0),
            self.row(outcome="quota"),
            self.row(outcome="quota", list_cost_usd=True),
            self.row(outcome="timeout", list_cost_usd=0.25),
            self.row(outcome="timeout", list_cost_usd=0.5),
            self.row(outcome="auth", list_cost_usd=0),
            self.row(outcome="error"),
            self.row(outcome="ok", list_cost_usd=10),
            self.row(outcome="fallback", list_cost_usd=20),
        )
        self.assertEqual([
            (r["issue"], r.get("total_list_cost_usd"), r.get("list_cost_reported_attempts"),
             r.get("reported_list_cost_usd")) for r in self.friction()
        ], [
            ("quota", None, 2, 0.125),
            ("timeout", 0.75, 2, 0.75),
            ("auth", 0, 1, 0),
            ("error", None, 0, None),
        ])

        human = self.usage("--friction")
        self.assertIn("receipts", human)
        self.assertIn("list cost USD", human)
        self.assertRegex(human, r"quota[^\n]*\b2/4\s+\$0\.125 \(partial\)")
        self.assertRegex(human, r"timeout[^\n]*\b2/2\s+\$0\.75\s*\n")
        self.assertRegex(human, r"auth[^\n]*\b1/1\s+\$0\s*\n")
        self.assertRegex(human, r"error[^\n]*\b0/1\s+n/a\s*\n")
        self.assertNotRegex(human.lower(), r"\b(?:paid|saved)\b")

    def test_rejects_invalid_costs_and_handles_overflow(self):
        self.write(
            *(self.row(list_cost_usd=value) for value in
              (None, "0.5", -1, False, float("nan"), float("inf"), 10**400)),
            self.row(outcome="quota", list_cost_usd=1e308),
            self.row(outcome="quota", list_cost_usd=1e308),
        )
        machine = self.usage("--friction", "--json")
        self.assertNotRegex(machine, r"\b(?:NaN|Infinity)\b")
        self.assertEqual([
            (r["issue"], r.get("total_list_cost_usd"), r.get("list_cost_reported_attempts"),
             r.get("reported_list_cost_usd")) for r in json.loads(machine)
        ], [("error", None, 0, None), ("quota", None, 2, None)])
        self.assertRegex(self.usage("--friction"), r"quota[^\n]*\b2/2\s+overflow\s*\n")

    def test_groups_and_sorts_errors_without_exposing_ledger_details(self):
        private = dict(account="private-account", prompt="private-prompt", log="/private/log",
                       cwd="/private/workspace", model="private-model", user_id="private-user",
                       input="private-input")
        self.write(
            self.row(role="review", task_type="code-review", duration_s=7,
                     reason="The reviewer must return exactly one standalone verdict line in the final answer.",
                     list_cost_usd=3, **private),
            self.row(reason="EMPTY OUTPUT: private-reason", duration_s=4, **private),
            self.row(reason="The CLI returned no answer (exit code 1).", duration_s=5, list_cost_usd=1,
                     **private),
            self.row(operator="claude", reason="private-reason", duration_s=3, **private),
            self.row(role="review", task_type="research", reason="private-reason", duration_s=3,
                     **private),
        )
        machine = self.usage("--friction", "--json")
        rows = json.loads(machine)
        self.assertEqual([(r["operator"], r["task_type"], r["issue"], r["attempt_seconds"]) for r in rows], [
            ("codex", "backend-build", "empty_reply", 9),
            ("codex", "code-review", "invalid_verdict", 7),
            ("claude", "backend-build", "error", 3),
            ("codex", "research", "error", 3),
        ])
        human = self.usage("--friction")
        self.assertIn("attempt seconds", human.lower())
        self.assertIn("later ok", human.lower())
        for output in (machine, human):
            for value in ("private-run", "private-reason", "standalone verdict line", *private.values()):
                with self.subTest(value=value):
                    self.assertNotIn(value, output)

    def test_earlier_missing_verdict_message(self):
        self.write(self.row(role="review", reason="the reviewer returned no VERDICT line, so this is not a review"))
        self.assertEqual(self.friction()[0]["issue"], "invalid_verdict")

    def test_filters_failures_and_later_oks(self):
        old = (self.recent - datetime.timedelta(days=2)).isoformat()
        self.write(
            self.row(ts=old, outcome="quota"),
            self.row(outcome="timeout"),
            self.row(ts=old, outcome="ok"),
            self.row(role="health", task_type="health", outcome="ok"),
            self.row(role="health", task_type="health", outcome="auth"),
        )
        self.assertEqual([(r["issue"], r["runs_with_later_ok"]) for r in self.friction("--days", "1")],
                         [("timeout", 0)])
        self.assertEqual([(r["issue"], r["runs_with_later_ok"]) for r in self.friction("--days", "3")],
                         [("quota", 1), ("timeout", 0)])
        self.assertEqual([(r["issue"], r["runs_with_later_ok"]) for r in self.friction("--days", "1", "--health")],
                         [("timeout", 1), ("auth", 0)])

    def test_incomplete_tail_and_unknown_durations_keep_valid_attempts(self):
        missing_duration = self.row()
        del missing_duration["duration_s"]
        self.write(self.row(duration_s=1.5), missing_duration,
                   *(self.row(duration_s=value) for value in (None, "unknown", float("nan"), -1, True)),
                   self.row(duration_s=2, run_id=None))
        with self.ledger.open("ab") as ledger:
            ledger.write(b'{"reason":"\xe2\x82')
        self.assertEqual(self.friction(), [
            dict(operator="codex", task_type="backend-build", issue="error",
                 attempts=8, runs=1, runs_with_later_ok=0, attempt_seconds=3.5,
                 total_list_cost_usd=None, list_cost_reported_attempts=0, reported_list_cost_usd=None),
        ])

    def test_missing_ledger_and_no_failures(self):
        self.assertEqual(self.friction(), [])
        self.write(self.row(outcome="ok", list_cost_usd=1), self.row(outcome="fallback", list_cost_usd=2))
        self.assertEqual(self.friction(), [])
        self.assertIn("no failed attempts", self.usage("--friction").lower())

    def test_plain_usage_keeps_its_model_and_cost_breakdown(self):
        self.write(self.row(outcome="timeout", model="example", tokens_in=7, list_cost_usd=0.2),
                   self.row(outcome="ok", model="example", tokens_out=9, list_cost_usd=0.3))
        self.assertEqual(json.loads(self.usage("--json")), [
            dict(operator="codex", model="example", task_type="backend-build", runs=2, ok=1,
                 tokens_in=7, tokens_out=9, seconds=4, fail={"timeout": 1},
                 total_list_cost_usd=0.5, list_cost_reported_attempts=2),
        ])
        self.assertIn("avg s", self.usage())


if __name__ == "__main__":
    unittest.main()
