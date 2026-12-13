import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BUDGET_MINUTES = (0, 5, 10, 20, 30, 40, 60)


def sample_rows():
    recent = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
    rows = []

    def add_runs(operator, task_type, outcome, histories, *, role="build", reason=None):
        for number, (recovers, failures) in enumerate(histories, 1):
            run = dict(ts=recent.isoformat(), run_id=f"{task_type}-{number}",
                       operator=operator, task_type=task_type, role=role)
            for attempt, (seconds, cost) in enumerate(failures, 1):
                row = dict(run, attempt=attempt, outcome=outcome, duration_s=seconds)
                if cost is not None:
                    row["list_cost_usd"] = cost
                if reason is not None:
                    row["reason"] = reason
                rows.append(row)
            if recovers:
                rows.append(dict(run, attempt=len(failures) + 1, outcome="ok", duration_s=30))

    # Each history pairs a later OK flag with the failed attempts (seconds, list cost).
    add_runs("claude", "video-recording", "timeout", [
        (True, [(2400, 0.80), (600, 0.48)]),
        (True, [(1200, None)]),
        (True, [(40, None)]),
        (False, [(20, None)]),
        (False, [(15, None)]),
    ])
    add_runs("codex", "frontend-build", "timeout", [
        (True, [(1800, None)]),
        (False, [(200, None)]),
        (False, [(150, None)]),
        (False, [(130, None)]),
    ])
    add_runs("claude", "code-review", "error", [
        (True, [(600, 0.75), (60, 0.75)]),
        (False, [(140, 0.75), (60, 0.75)]),
        (True, [(120, 0.75)]),
        (False, [(100, 0.75)]),
        (False, [(80, 0.75)]),
        (False, [(60, 0.75)]),
        (False, [(40, 0.55)]),
    ], role="review", reason="Invalid verdict")
    add_runs("codex", "research", "auth", [
        (True, [(320, None)]),
        (True, [(100, None)]),
        (True, [(60, None)]),
    ])
    add_runs("claude", "backend-build", "error", [
        (False, [(160, 0.86)]),
        (False, [(150, 0.86)]),
    ], reason="Empty output")
    add_runs("codex", "writing", "quota", [(True, [(68, 0)])])
    return rows


class ReportSampleTests(unittest.TestCase):
    def usage(self, home, *flags):
        result = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "aops"), "usage", "--days", "2", *flags, "--json"],
            env={"AOPS_HOME": str(home), "HOME": str(home)},
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_embedded_sample_matches_cli(self):
        html = (ROOT / "docs" / "friction.html").read_text(encoding="utf-8")

        def embedded(script_id):
            return json.loads(html.split(f'<script type="application/json" id="{script_id}">', 1)[1]
                              .split("</script>", 1)[0])

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / "ledger.jsonl").write_text(
                "".join(json.dumps(row) + "\n" for row in sample_rows()), encoding="utf-8",
            )
            self.assertEqual(embedded("initial"), self.usage(home, "--friction"))
            replays = [self.usage(home, "--retry-budget", f"{limit}m") for limit in BUDGET_MINUTES]

        self.assertEqual(embedded("replays"), replays)
        expected = {
            0: (720, 11, 10),
            5: (660, 5, 5),
            10: (660, 4, 4),
            20: (600, 3, 3),
            30: (600, 2, 2),
            40: (600, 1, 1),
            60: (0, 0, 0),
        }
        metrics = ("later_failed_seconds", "affected_runs", "later_ok_runs")
        for limit, replay in zip(BUDGET_MINUTES, replays):
            with self.subTest(limit=limit):
                self.assertEqual(replay["excluded_runs"], 0)
                self.assertEqual(tuple(sum(group[key] for group in replay["groups"]) for key in metrics),
                                 expected[limit])
                if limit == 40:
                    video, = (group for group in replay["groups"] if group["task_type"] == "video-recording")
                    self.assertEqual((video["later_failed_attempts"], video["later_failed_seconds"],
                                      video["affected_runs"], video["later_ok_runs"]), (1, 600, 1, 1))
