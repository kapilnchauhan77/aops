from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


CLI = Path(__file__).resolve().parents[1] / "bin" / "aops"
NOTE = "Parser finished. Run the tests next."
BACKDATED = 946684800


class CheckpointFreshnessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        with patch.dict(os.environ, {"AOPS_HOME": str(root / "aops")}):
            self.checkpoint_class = runpy.run_path(str(CLI))["Checkpoint"]
        self.checkpoint = self.checkpoint_class(self.workspace, "freshness")
        self.checkpoint.start("backend-build", "write", "Fix the parser.", resume=False)

    def context(self):
        checkpoint = self.checkpoint_class(self.workspace, "freshness")
        self.assertTrue(checkpoint.load())
        return json.loads(checkpoint.context().split("\n", 1)[1])

    def timestamp(self, data, field):
        self.assertIn(field, data)
        value = datetime.fromisoformat(data[field].replace("Z", "+00:00"))
        self.assertEqual(value.utcoffset(), timedelta(0))
        return value

    def record_backdated_note(self):
        pending = self.checkpoint.begin(writable=True, track=False)
        pending.write_text(NOTE, encoding="utf-8")
        os.utime(pending, (BACKDATED, BACKDATED))
        mtime = pending.stat().st_mtime
        self.checkpoint.record("alpha", "error")
        return datetime.fromtimestamp(mtime, timezone.utc)

    def test_note_timestamp_comes_from_pending_file_mtime(self):
        expected = self.record_backdated_note()
        context = self.context()

        self.assertEqual(context["note"], NOTE)
        self.assertEqual(self.timestamp(context, "note_updated_at"), expected)

    def test_failed_attempt_with_empty_note_preserves_previous_note_and_timestamp(self):
        expected = self.record_backdated_note()
        pending = self.checkpoint.begin(writable=True, track=False)
        os.utime(pending, (BACKDATED + 60, BACKDATED + 60))
        self.checkpoint.record("beta", "error")
        context = self.context()

        self.assertEqual(context["note"], NOTE)
        self.assertEqual(self.timestamp(context, "note_updated_at"), expected)

    def test_history_has_a_utc_timestamp_for_each_attempt(self):
        attempts = [("alpha", "error"), ("beta", "ok")]
        windows = []
        for operator, outcome in attempts:
            self.checkpoint.begin(writable=False, track=False)
            before = datetime.now(timezone.utc).replace(microsecond=0)
            self.checkpoint.record(operator, outcome)
            windows.append((before, datetime.now(timezone.utc)))

        history = self.context()["history"]
        self.assertEqual([(entry["operator"], entry["outcome"]) for entry in history], attempts)
        for entry, (before, after) in zip(history, windows):
            with self.subTest(operator=entry["operator"]):
                recorded = self.timestamp(entry, "recorded_at")
                self.assertLessEqual(before, recorded)
                self.assertLessEqual(recorded, after)

    def test_legacy_checkpoint_keeps_note_and_history_without_inventing_timestamps(self):
        legacy_attempt = {"operator": "alpha", "outcome": "error"}
        self.checkpoint.file.write_text(json.dumps({
            "version": 1,
            "key": "freshness",
            "updated": "2000-01-01T00:05:00+00:00",
            "status": "error",
            "note": NOTE,
            "history": [legacy_attempt],
        }), encoding="utf-8")
        self.assertTrue(self.checkpoint.load())
        context = self.context()
        self.assertEqual(context["note"], NOTE)
        self.assertEqual(context["history"], [legacy_attempt])
        self.assertNotIn("note_updated_at", context)

        self.checkpoint.begin(writable=True, track=False)
        self.checkpoint.record("beta", "error")
        context = self.context()
        self.assertEqual(context["note"], NOTE)
        self.assertEqual(context["history"][0], legacy_attempt)
        self.assertNotIn("note_updated_at", context)
