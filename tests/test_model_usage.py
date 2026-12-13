import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "bin" / "aops"


class ModelUsageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name) / "home"
        home.mkdir()
        self.aops_home = Path(directory.name) / "aops"
        self.aops_home.mkdir()
        self.env = {**os.environ, "HOME": str(home), "AOPS_HOME": str(self.aops_home)}
        self.recent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)

    def row(self, model, **fields):
        return dict(dict(ts=self.recent.isoformat(), operator="codex", model=model,
                         task_type="backend-build", role="build", outcome="timeout", duration_s=2,
                         run_id="private-run", account="private-account", reason="private-reason",
                         log="/private/log", prompt="private-prompt"), **fields)

    def write(self, *rows):
        (self.aops_home / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def usage(self, *flags, error=False):
        result = subprocess.run([sys.executable, str(SOURCE), "usage", *flags], env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2 if error else 0, result.stderr)
        if error:
            self.assertEqual(result.stdout, "")
            return result.stderr
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_counts_attempts_and_distinguishes_receipt_coverage(self):
        self.write(
            self.row("full", list_cost_usd=0),
            self.row("full", outcome="quota", duration_s=3, list_cost_usd=0.25,
                     task_type="code-review", role="review"),
            self.row("full", outcome="ok", duration_s=4, list_cost_usd=0.5),
            self.row("partial", list_cost_usd=0),
            self.row("partial", duration_s=1),
            self.row("partial", outcome="ok", duration_s=9, list_cost_usd=0.125),
            self.row("unpriced"),
            self.row("only-ok", outcome="ok", list_cost_usd=0),
        )
        machine = self.usage("--by-model", "--json")
        self.assertEqual(json.loads(machine), [
            dict(operator="codex", model="full", failed_seconds=5, failed_attempts=2,
                 failed_priced_attempts=2, failed_reported_list_cost_usd=0.25,
                 failed_total_list_cost_usd=0.25, seconds=9, attempts=3,
                 list_cost_reported_attempts=3, reported_list_cost_usd=0.75, total_list_cost_usd=0.75),
            dict(operator="codex", model="partial", failed_seconds=3, failed_attempts=2,
                 failed_priced_attempts=1, failed_reported_list_cost_usd=0,
                 failed_total_list_cost_usd=None, seconds=12, attempts=3,
                 list_cost_reported_attempts=2, reported_list_cost_usd=0.125, total_list_cost_usd=None),
            dict(operator="codex", model="unpriced", failed_seconds=2, failed_attempts=1,
                 failed_priced_attempts=0, failed_reported_list_cost_usd=None,
                 failed_total_list_cost_usd=None, seconds=2, attempts=1,
                 list_cost_reported_attempts=0, reported_list_cost_usd=None, total_list_cost_usd=None),
            dict(operator="codex", model="only-ok", failed_seconds=0, failed_attempts=0,
                 failed_priced_attempts=0, failed_reported_list_cost_usd=None,
                 failed_total_list_cost_usd=0, seconds=2, attempts=1,
                 list_cost_reported_attempts=1, reported_list_cost_usd=0, total_list_cost_usd=0),
        ])

        human = self.usage("--by-model")
        self.assertTrue(human.startswith("Failed worker"))
        self.assertRegex(human, r"\b2/3\s+\$0 1/2\s+\$0\.125 2/3[^\n]*partial")
        self.assertRegex(human, r"unknown 0/1\s+unknown 0/1[^\n]*unpriced")
        self.assertIn("Worker time can overlap", human)
        self.assertIn("List prices may differ from actual charges", human)
        for output in (human, machine):
            for value in ("private-run", "private-account", "private-reason", "/private/log", "private-prompt"):
                self.assertNotIn(value, output)

    def test_filters_period_and_sorts_exact_pairs_by_failed_seconds(self):
        unlabeled = self.row(None)
        del unlabeled["model"]
        self.write(
            self.row("z", duration_s=20, outcome="ok"),
            self.row("z"), self.row("a"), self.row("a", operator="alpha"),
            self.row("unknown"), unlabeled,
            self.row("fallback", outcome="fallback", duration_s=99),
            self.row("health", role="health", duration_s=99),
            self.row("older", ts=(self.recent - datetime.timedelta(days=2)).isoformat(), duration_s=5),
            self.row("stale", ts=(self.recent - datetime.timedelta(days=8)).isoformat(), duration_s=10),
        )
        recent = [("alpha", "a", 2), ("codex", None, 2), ("codex", "a", 2),
                  ("codex", "unknown", 2), ("codex", "z", 2)]
        for flags, expected in [((), [("codex", "older", 5), *recent]), (("--days", "1"), recent)]:
            rows = json.loads(self.usage("--by-model", "--json", *flags))
            self.assertEqual([(r["operator"], r["model"], r["failed_seconds"]) for r in rows], expected)

    def test_invalid_numbers_and_unrepresentable_sums(self):
        invalid = (None, True, -1, "1", float("nan"), float("inf"))
        self.write(
            *(self.row("invalid", list_cost_usd=value, duration_s=value) for value in invalid),
            self.row("invalid", list_cost_usd=10**400),
            self.row("a", list_cost_usd=1e308, duration_s=1e308),
            self.row("a", list_cost_usd=1e308, duration_s=1e308),
            self.row("z", list_cost_usd=1e308, duration_s=1e308),
            self.row("z", list_cost_usd=1e308, duration_s=1.7e308),
        )
        machine = self.usage("--by-model", "--json")
        self.assertNotRegex(machine, r"\b(?:NaN|Infinity)\b")
        rows = json.loads(machine)
        self.assertEqual([r["model"] for r in rows], ["z", "a", "invalid"])
        for row in rows[:2]:
            self.assertIsNone(row["failed_seconds"])
            self.assertIsNone(row["seconds"])
            self.assertEqual(row["failed_priced_attempts"], 2)
            self.assertIsNone(row["failed_reported_list_cost_usd"])
            self.assertIsNone(row["failed_total_list_cost_usd"])
        self.assertEqual(rows[2]["failed_seconds"], 2)
        self.assertEqual(rows[2]["failed_attempts"], 7)
        self.assertEqual(rows[2]["list_cost_reported_attempts"], 0)
        self.assertIsNone(rows[2]["reported_list_cost_usd"])

    def test_rejects_incompatible_flags_in_both_orders(self):
        for conflict in (("--friction",), ("--health",), ("--retry-budget", "0")):
            for flags in (("--by-model", *conflict), (*conflict, "--by-model")):
                with self.subTest(flags=flags):
                    error = self.usage(*flags, error=True).splitlines()[-1]
                    self.assertIn("not allowed", error)
                    self.assertIn("--by-model", error)
                    self.assertIn(conflict[0], error)

    def test_empty_report(self):
        self.assertEqual(json.loads(self.usage("--by-model", "--json")), [])
        self.assertIn("No model attempts in the last 7 days", self.usage("--by-model"))


if __name__ == "__main__":
    unittest.main()
