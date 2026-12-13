import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "bin" / "aops"


class RetryImpactTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.recent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)

    def row(self, run_id, attempt, **fields):
        row = dict(ts=self.recent.isoformat(), run_id=run_id, attempt=attempt,
                   task_type="backend-build", role="build", operator="codex",
                   outcome="error", duration_s=1)
        row.update(fields)
        return row

    def write(self, *rows):
        (self.home / "ledger.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def usage(self, *flags, error=False):
        result = subprocess.run([sys.executable, str(SOURCE), "usage", *flags],
                                env={**os.environ, "AOPS_HOME": str(self.home)},
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2 if error else 0, result.stderr)
        if error:
            self.assertEqual(result.stdout, "")
            self.assertIn("error:", result.stderr)
        return result.stdout

    def impact(self, budget, *flags):
        return json.loads(self.usage("--retry-budget", budget, "--json", *flags))

    def test_zero_stops_after_first_failure_even_for_account_rotations(self):
        self.write(
            self.row("private-run", 1, outcome="quota", duration_s=0),
            self.row("private-run", 2, outcome="auth", duration_s=1.2,
                     account="private-account", reason="private-exception", log="/private/log"),
            self.row("private-run", 3, outcome="ok", duration_s=300, prompt="private-prompt"),
            self.row("first-success", 1, outcome="ok", duration_s=300),
            self.row("only-failure", 1),
        )
        for flags in (("--json",), ()):
            output = self.usage("--retry-budget", "0m", *flags)
            for private in ("private-run", "private-account", "private-exception",
                            "/private/log", "private-prompt"):
                self.assertNotIn(private, output)
            if flags:
                self.assertEqual(json.loads(output), dict(retry_budget_seconds=0, excluded_runs=0,
                    groups=[dict(task_type="backend-build", role="build", runs=3, affected_runs=1,
                                 later_failed_attempts=1, later_failed_seconds=1.2, later_ok_runs=1)]))
            else:
                self.assertTrue(output.startswith("Later failed attempts took 1.2 seconds."))
                self.assertIn("affect 1 run, including 1 with a later success", output.splitlines()[0])
                self.assertIn("replay", output.lower())
                self.assertIn("capacity waits", output)
                self.assertIn("work you need to repeat", output)
        self.assertEqual([entry.name for entry in self.home.iterdir()], ["ledger.jsonl"])

    def test_exact_threshold_with_interleaved_runs_and_reversed_timestamps(self):
        earlier = (self.recent - datetime.timedelta(minutes=1)).isoformat()
        self.write(
            self.row("crosses", 1, duration_s=2399.7),
            self.row("recovers", 1, duration_s=2399.9),
            self.row("crosses", 2, duration_s=0.1, ts=earlier),
            self.row("recovers", 2, outcome="ok"),
            self.row("crosses", 3, duration_s=0.2),
            self.row("crosses", 4, outcome="fallback", operator="claude"),
            self.row("crosses", 4, outcome="timeout", duration_s=7.1, operator="claude"),
            self.row("crosses", 5, outcome="ok", duration_s=700, operator="claude"),
            self.row("ends-at-threshold", 1, duration_s=2400, role="review"),
            self.row("lost-recovery", 1, duration_s=2400, role="review"),
            self.row("lost-recovery", 2, outcome="ok", role="review"),
            self.row("health", 2, role="health"),
            self.row("lookup", 1, task_type="quick-lookup"),
        )
        self.assertEqual(self.impact("40m"), dict(retry_budget_seconds=2400, excluded_runs=0, groups=[
            dict(task_type="backend-build", role="build", runs=2, affected_runs=1,
                 later_failed_attempts=1, later_failed_seconds=7.1, later_ok_runs=1),
            dict(task_type="backend-build", role="review", runs=2, affected_runs=1,
                 later_failed_attempts=0, later_failed_seconds=0, later_ok_runs=1),
            dict(task_type="quick-lookup", role="build", runs=1, affected_runs=0,
                 later_failed_attempts=0, later_failed_seconds=0, later_ok_runs=0),
        ]))

    def test_excludes_partial_or_ambiguous_runs(self):
        old = (self.recent - datetime.timedelta(days=3)).isoformat()
        missing_attempt = self.row("missing-attempt", 1)
        del missing_attempt["attempt"]
        missing_duration = self.row("missing-duration", 1)
        del missing_duration["duration_s"]
        invalid_durations = (-1, float("inf"), float("nan"), True, "1")
        self.write(
            self.row("partial", 1, ts=old), self.row("partial", 2, outcome="ok"),
            self.row("duplicate", 1), self.row("duplicate", 1, outcome="ok"),
            self.row("gap", 1), self.row("gap", 3),
            self.row("role-change", 1), self.row("role-change", 2, role="review"),
            self.row("task-change", 1), self.row("task-change", 2, task_type="research"),
            self.row("after-success", 1, outcome="ok"), self.row("after-success", 2),
            self.row("bad-outcome", 1), self.row("bad-outcome", 2, outcome="unknown"),
            self.row("bool-attempt", True), self.row(None, 1), missing_attempt, missing_duration,
            *(self.row(f"bad-duration-{i}", 1, duration_s=value)
              for i, value in enumerate(invalid_durations)),
            self.row("valid", 1, outcome="ok"),
        )
        self.assertEqual(self.impact("0m", "--days", "2"), dict(
            retry_budget_seconds=0, excluded_runs=11 + len(invalid_durations),
            groups=[dict(task_type="backend-build", role="build", runs=1, affected_runs=0,
                         later_failed_attempts=0, later_failed_seconds=0, later_ok_runs=0)]))

    def test_empty_and_long_running_reports(self):
        self.assertIn("No valid attempt histories", self.usage("--retry-budget", "40m"))
        self.write(self.row("video", 1, duration_s=2400), self.row("video", 2, duration_s=3851.2))
        output = self.usage("--retry-budget", "40m")
        self.assertTrue(output.startswith("Later failed attempts took 1h 4m 11.2s."))
        self.assertEqual(self.impact("40m")["groups"][0]["later_failed_seconds"], 3851.2)

    def test_replay_is_a_snapshot_during_a_recovery(self):
        first = self.row("active", 1, duration_s=2)
        later = self.row("active", 2, duration_s=3)
        self.write(first, later)
        self.assertIn("An active run can still recover", self.usage("--retry-budget", "2"))
        group, = self.impact("2")["groups"]
        self.assertEqual((group["later_failed_seconds"], group["later_ok_runs"]), (3, 0))
        self.write(first, later, self.row("active", 3, outcome="ok"))
        group, = self.impact("2")["groups"]
        self.assertEqual((group["later_failed_seconds"], group["later_ok_runs"]), (3, 1))

    def test_rejects_conflicts_in_either_order_and_invalid_duration(self):
        for flag in ("--health", "--friction"):
            for flags in ((flag, "--retry-budget", "0m"), ("--retry-budget", "0m", flag)):
                with self.subTest(flags=flags):
                    self.usage(*flags, error=True)
        self.usage("--retry-budget", "invalid", error=True)
        self.write(self.row("health", 1, role="health", task_type="health"))
        rows = json.loads(self.usage("--health", "--friction", "--json"))
        self.assertEqual([row["task_type"] for row in rows], ["health"])
