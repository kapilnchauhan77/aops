import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "bin" / "aops"


class TokenCoverageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name) / "home"
        self.aops_home = Path(directory.name) / "aops"
        self.home.mkdir()
        self.aops_home.mkdir()
        self.ledger = self.aops_home / "ledger.jsonl"
        self.env = {
            "HOME": str(self.home),
            "AOPS_HOME": str(self.aops_home),
            "AOPS_NO_DISCOVER": "1",
        }
        self.recent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)

    def row(self, **fields):
        return {
            "ts": self.recent.isoformat(), "operator": "codex", "model": "sample",
            "task_type": "backend-build", "role": "build", "outcome": "ok", "duration_s": 2,
            **fields,
        }

    def append(self, *rows):
        with self.ledger.open("a", encoding="utf-8") as ledger:
            for row in rows:
                ledger.write(json.dumps(row) + "\n")

    def usage(self, *flags, error=False):
        result = subprocess.run([sys.executable, str(SOURCE), "usage", *flags], env=self.env,
                                capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 2 if error else 0, result.stderr.strip() or "unexpected usage exit code")
        if error:
            self.assertEqual(result.stdout, "")
            return result.stderr.splitlines()[-1]
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_plain_table_reports_partial_counts_and_preserves_complete_zero(self):
        self.append(
            self.row(outcome="timeout", model="mixed", run_id="retry", attempt=1),
            self.row(model="mixed", run_id="retry", attempt=2, tokens_in=17, tokens_out=0),
            self.row(model="mixed", tokens_in=0),
            self.row(model="one-sided", tokens_out=8),
            self.row(model="zero", tokens_in=0, tokens_out=0),
        )
        table = self.usage().splitlines()
        self.assertRegex(table[1], r"\bmixed\s+backend-build\s+3\s+2\s+17 \(2/3\)\s+0 \(1/3\)\s+2\s+timeout=1$")
        self.assertRegex(table[2], r"\bone-sided\s+backend-build\s+1\s+1\s+unknown\s+8\s+2\s*$")
        self.assertRegex(table[3], r"\bzero\s+backend-build\s+1\s+1\s+0\s+0\s+2\s*$")
        self.assertEqual(len(table), 5)
        self.assertIn("per attempt", table[-1])
        self.assertIn("billable", table[-1].lower())

        explicit = self.usage("--token-coverage").splitlines()
        self.assertRegex(explicit[2], r"unknown \(0/1\)\s+8 \(1/1\)")
        self.assertRegex(explicit[3], r"\b0 \(1/1\)\s+0 \(1/1\)")
        self.assertEqual(explicit[-1], table[-1])

    def test_json_adds_only_requested_fields_and_keeps_normal_prices(self):
        self.append(
            self.row(outcome="timeout", tokens_out=0, list_cost_usd=0.25),
            self.row(tokens_in=17, tokens_out=3, duration_s=4, list_cost_usd=0.5),
            self.row(task_type="research", tokens_in=0),
            self.row(task_type="research", tokens_in=0),
        )
        expected = [
            dict(operator="codex", model="sample", task_type="backend-build", runs=2, ok=1,
                 tokens_in=17, tokens_out=3, seconds=6, fail={"timeout": 1},
                 total_list_cost_usd=0.75, list_cost_reported_attempts=2),
            dict(operator="codex", model="sample", task_type="research", runs=2, ok=2,
                 tokens_in=0, tokens_out=0, seconds=4, fail={},
                 total_list_cost_usd=None, list_cost_reported_attempts=0),
        ]
        self.assertEqual(json.loads(self.usage("--json")), expected)
        self.assertEqual(json.loads(self.usage("--json", "--token-coverage")), [
            dict(expected[0], tokens_in_reported_attempts=1, tokens_out_reported_attempts=2,
                 total_tokens_in=None, total_tokens_out=3),
            dict(expected[1], tokens_in_reported_attempts=2, tokens_out_reported_attempts=0,
                 total_tokens_in=0, total_tokens_out=None),
        ])

    def test_malformed_token_values_do_not_count_or_hide_the_other_side(self):
        invalid = (None, True, False, -1, "17", 0.0, 2.5, float("nan"), float("inf"),
                   -float("inf"), [], {})
        self.append(
            *(self.row(tokens_in=value, tokens_out=1) for value in invalid),
            *(self.row(tokens_in=1, tokens_out=value) for value in invalid),
            self.row(),
        )
        count = len(invalid)
        default, = json.loads(self.usage("--json"))
        self.assertEqual((default["tokens_in"], default["tokens_out"]), (count, count))
        explicit, = json.loads(self.usage("--token-coverage", "--json"))
        self.assertEqual(explicit, dict(default, runs=2 * count + 1,
                                        tokens_in_reported_attempts=count, tokens_out_reported_attempts=count,
                                        total_tokens_in=None, total_tokens_out=None))

    def test_filters_and_session_price_scope_keep_token_attempts_independent(self):
        self.append(
            self.row(tokens_in=3, tokens_out=4, list_cost_usd=0.25),
            self.row(tokens_in=0, tokens_out=0, list_cost_scope="session", list_cost_usd=200),
            self.row(tokens_in=2, claude_session="fixture", list_cost_usd=300),
            self.row(role="health", tokens_in=5, tokens_out=6, list_cost_usd=0),
            self.row(outcome="fallback", tokens_in=900, tokens_out=900),
            self.row(ts=(self.recent - datetime.timedelta(days=3)).isoformat(), tokens_in=7, tokens_out=8),
            self.row(ts="invalid", tokens_in=900, tokens_out=900),
        )
        for flags, expected in [
            ((), (4, 12, 12, 4, 3, 12, None, 1)),
            (("--days", "1"), (3, 5, 4, 3, 2, 5, None, 1)),
            (("--health", "--days", "1"), (4, 10, 10, 4, 3, 10, None, 2)),
        ]:
            with self.subTest(flags=flags):
                row, = json.loads(self.usage(*flags, "--token-coverage", "--json"))
                fields = ("runs", "tokens_in", "tokens_out", "tokens_in_reported_attempts",
                          "tokens_out_reported_attempts", "total_tokens_in", "total_tokens_out",
                          "list_cost_reported_attempts")
                self.assertEqual(tuple(row[field] for field in fields), expected)
                self.assertIsNone(row["total_list_cost_usd"])

    def test_read_only_report_includes_appended_run_without_filling_prior_gaps(self):
        self.append(self.row(outcome="timeout"), self.row(tokens_in=17))
        original = self.ledger.read_bytes()
        self.assertRegex(self.usage(), r"17 \(1/2\)\s+unknown")
        self.assertEqual(self.ledger.read_bytes(), original)
        self.append(self.row(run_id="later", tokens_in=6, tokens_out=3),
                    self.row(operator="claude", tokens_in=0, tokens_out=0))
        updated = self.ledger.read_bytes()
        self.assertRegex(self.usage(), r"23 \(2/3\)\s+3 \(1/3\)")
        other, same = json.loads(self.usage("--token-coverage", "--json"))
        self.assertEqual((other["operator"], other["total_tokens_in"], other["total_tokens_out"]),
                         ("claude", 0, 0))
        self.assertEqual((same["operator"], same["total_tokens_in"], same["total_tokens_out"]),
                         ("codex", None, None))
        self.assertEqual(self.ledger.read_bytes(), updated)
        self.assertEqual(list(self.aops_home.iterdir()), [self.ledger])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_complete_table_layout_and_large_values(self):
        self.append(self.row(tokens_in=17, tokens_out=0))
        self.assertEqual(self.usage(),
                         "operator     model                        task type        runs   ok  tokens in       out   avg s  failures\n"
                         "codex        sample                       backend-build       1    1         17         0       2  \n")
        large = 10**30
        self.append(self.row(model="large", tokens_in=large, tokens_out=large + 1), self.row(model="large"))
        header, wide, short, _ = self.usage().splitlines()
        self.assertRegex(wide, rf"{large} \(1/2\)\s+{large + 1} \(1/2\)\s+2\s*$")
        self.assertEqual(header.index("failures"), len(wide))
        self.assertEqual(len(wide), len(short))
        first, _ = json.loads(self.usage("--token-coverage", "--json"))
        self.assertEqual((first["tokens_in"], first["tokens_out"]), (large, large + 1))

    def test_conflicts_in_both_orders_and_no_history_with_or_without_flag(self):
        for mode in (("--friction",), ("--retry-budget", "0"), ("--report",), ("--by-model",)):
            for flags in (("--token-coverage", *mode), (*mode, "--token-coverage")):
                with self.subTest(flags=flags):
                    error = self.usage(*flags, error=True)
                    self.assertIn("not allowed", error)
                    self.assertIn("--token-coverage", error)
                    self.assertIn(mode[0], error)
        for flags in ((), ("--token-coverage",)):
            with self.subTest(flags=flags):
                self.assertEqual(self.usage(*flags), "no ledger rows in the last 7 days\n")
                self.assertEqual(self.usage(*flags, "--json"), "[]\n")
        self.assertFalse(self.ledger.exists())


if __name__ == "__main__":
    unittest.main()
