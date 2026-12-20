import fcntl
import os
from pathlib import Path
import runpy
import tempfile
import time
import unittest
from unittest.mock import patch


CLI = Path(__file__).resolve().parents[1] / "bin" / "aops"
DAY = 24 * 3600


class SweepStalePromptsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.logs = Path(temp.name) / "logs"
        self.run_dir = self.logs / "2026-12-20" / "run-1"
        self.run_dir.mkdir(parents=True)
        self.ns = runpy.run_path(str(CLI))
        self.sweep = self.ns["sweep_stale_prompts"]
        self.sweep.__globals__["LOG_DIR"] = str(self.logs)
        self.marker = self.logs / ".prompt-sweep"

    def make(self, name, age, directory=None):
        path = (directory or self.run_dir) / name
        path.write_text("secret prompt")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def test_expired_files_go_and_fresh_files_and_logs_stay(self):
        old_prompt = self.make("a.prompt", 3 * DAY)
        old_answer = self.make("a.answer", 3 * DAY)
        fresh = self.make("b.prompt", DAY)
        log = self.make("result.json", 3 * DAY)
        self.sweep()
        self.assertFalse(old_prompt.exists() or old_answer.exists())
        self.assertTrue(fresh.exists() and log.exists())
        self.assertEqual(os.stat(self.marker).st_mode & 0o777, 0o600)
        self.assertEqual(self.marker.read_bytes(), b"")

    def test_repeat_within_interval_skips_walk_then_expiry_is_cleaned_after_it(self):
        self.sweep()
        late = self.make("late.prompt", 3 * DAY)
        self.sweep()
        self.assertTrue(late.exists())
        old = time.time() - 2 * 3600
        os.utime(self.marker, (old, old))
        self.sweep()
        self.assertFalse(late.exists())

    def test_sweep_running_elsewhere_is_not_waited_for(self):
        stale = self.make("a.prompt", 3 * DAY)
        fd = os.open(self.marker, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        started = time.monotonic()
        self.sweep()
        self.assertLess(time.monotonic() - started, 1)
        self.assertTrue(stale.exists())

    def test_unreadable_directory_does_not_suppress_the_next_sweep(self):
        locked = self.logs / "2026-12-19"
        locked.mkdir()
        stale = self.make("a.prompt", 3 * DAY)
        self.marker.touch(mode=0o600)
        old = time.time() - 2 * 3600
        os.utime(self.marker, (old, old))
        scan = os.scandir
        def inaccessible(path):
            if Path(path) == locked:
                raise PermissionError
            return scan(path)
        with patch("os.scandir", inaccessible):
            self.sweep()
        self.assertEqual(os.stat(self.marker).st_mtime, old)
        self.assertFalse(stale.exists())
        late = self.make("late.prompt", 3 * DAY)
        self.sweep()
        self.assertFalse(late.exists())

    def test_without_a_marker_every_run_still_sweeps(self):
        self.marker.mkdir()  # cannot be opened as a file
        first = self.make("a.prompt", 3 * DAY)
        self.sweep()
        self.assertFalse(first.exists())
        second = self.make("b.prompt", 3 * DAY)
        self.sweep()
        self.assertFalse(second.exists())

    def test_symlinks_are_not_followed(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        victim = self.make("victim.prompt", 3 * DAY, outside)
        (self.logs / "link").symlink_to(outside, target_is_directory=True)
        self.sweep()
        self.assertTrue(victim.exists())

    def test_marker_symlink_is_refused_and_target_untouched(self):
        target = self.logs / "target.txt"
        target.write_text("keep")
        os.utime(target, (1, 1))
        self.marker.symlink_to(target)
        stale = self.make("a.prompt", 3 * DAY)
        self.sweep()
        self.assertEqual(os.stat(target).st_mtime, 1)
        self.assertFalse(stale.exists())

    def test_next_scan_tracks_the_first_expiry(self):
        due = self.make("due.answer", 2 * DAY - 60)
        self.sweep()
        self.assertTrue(due.exists())
        with patch("time.time", return_value=time.time() + 61):
            self.sweep()
        self.assertFalse(due.exists())

    def test_unusable_marker_cannot_change_another_file(self):
        other = self.logs / "untouched"
        other.touch(mode=0o600)
        os.utime(other, (1, 1))
        os.link(other, self.marker)
        expired = self.make("old.prompt", 3 * DAY)
        self.sweep()
        self.assertEqual(other.stat().st_mtime, 1)
        self.assertFalse(expired.exists())

    def test_missing_log_directory_is_a_no_op(self):
        self.sweep.__globals__["LOG_DIR"] = str(self.logs / "absent")
        self.sweep()
        self.assertFalse((self.logs / "absent").exists())


if __name__ == "__main__":
    unittest.main()
