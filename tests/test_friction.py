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
                 attempts=3, runs=2, runs_with_later_ok=1, attempt_seconds=7.5),
            dict(operator="codex", task_type="backend-build", issue="timeout",
                 attempts=1, runs=1, runs_with_later_ok=0, attempt_seconds=1),
        ])

    def test_groups_and_sorts_errors_without_exposing_ledger_details(self):
        private = dict(account="private-account", prompt="private-prompt", log="/private/log",
                       cwd="/private/workspace", model="private-model")
        self.write(
            self.row(role="review", task_type="code-review", duration_s=7,
                     reason="The reviewer must return exactly one standalone verdict line in the final answer.",
                     **private),
            self.row(reason="EMPTY OUTPUT: private-reason", duration_s=4, **private),
            self.row(reason="The CLI returned no answer (exit code 1).", duration_s=5, **private),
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
                 attempts=8, runs=1, runs_with_later_ok=0, attempt_seconds=3.5),
        ])

    def test_missing_ledger_and_no_failures(self):
        self.assertEqual(self.friction(), [])
        self.write(self.row(outcome="ok"), self.row(outcome="fallback"))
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
