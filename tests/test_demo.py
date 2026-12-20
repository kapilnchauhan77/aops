from pathlib import Path
import fcntl
import shutil
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin" / "aops"
NOTE_WRITE = 'Path(os.environ["AOPS_CHECKPOINT_FILE"]).write_text(note, encoding="utf-8")'


class DemoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="aops demo tests ")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        install = root / "standalone install"
        install.mkdir()
        self.cli = install / "aops"
        shutil.copyfile(CLI, self.cli)
        self.cwd = root / "caller workspace"
        self.user_home = root / "caller home"
        self.registry = root / "caller registry"
        self.temp = root / "demo temp"
        traps = root / "caller executables"
        for folder in (self.cwd, self.user_home, self.registry, self.temp, traps):
            folder.mkdir()

        self.trap_marker = root / "unexpected executable"
        for name in ("aops", "python", "python3", "git", "codex", "claude", "antigravity"):
            executable = traps / name
            executable.write_text(
                "#!/bin/sh\nprintf 'trap\\n' >> \"${0%/*}/../unexpected executable\"\nexit 99\n", encoding="utf-8"
            )
            executable.chmod(0o700)

        self.caller_files = {
            self.cwd / "operators.yaml": "invalid workspace registry\n",
            self.cwd / ".git": "gitdir: missing\n",
            self.cwd / "note": "caller's existing note\n",
            self.registry / "operators.yaml": "invalid caller registry\n",
            self.registry / "routing.yaml": "invalid caller routes\n",
            self.registry / "state.json": '{"existing":true}\n',
            self.registry / "ledger.jsonl": '{"outcome":"existing"}\n',
            self.user_home / ".aops-env": "fake per-user settings\n",
        }
        for path, content in self.caller_files.items():
            path.write_text(content, encoding="utf-8")
        self.env = {
            "HOME": str(self.user_home),
            "AOPS_HOME": str(self.registry),
            "TMPDIR": str(self.temp),
            "PATH": str(traps),
            "AOPS_NO_DISCOVER": "0",
            "AOPS_NO_TOOLS": "0",
            "AOPS_CHECKPOINT_FILE": str(self.cwd / "note"),
            "GIT_DIR": str(self.cwd / ".git"),
        }

    def demo(self, *args, **env):
        return subprocess.run(
            [sys.executable, "-I", "-S", str(self.cli), "demo", *args],
            cwd=self.cwd, env={**self.env, **env}, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15,
        )

    def assert_isolated(self):
        self.assertFalse(self.trap_marker.exists())
        self.assertEqual(list(self.temp.iterdir()), [])
        for folder in (self.cwd, self.user_home, self.registry):
            self.assertEqual(set(folder.rglob("*")), {p for p in self.caller_files if p.parent == folder})
        for path, content in self.caller_files.items():
            self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_standalone_demo_transfers_progress_and_finishes(self):
        result = self.demo()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.splitlines(), [
            "aops demo uses two simulated local accounts.",
            "Task: Add 8, 13, and 5.",
            "Alpha saved 8 + 13 = 21, then hit its quota.",
            "Beta verified the subtotal and finished with 21 + 5 = 26.",
        ])
        self.assert_isolated()

    def test_rejects_unknown_arguments(self):
        for arg in ("--unknown", "--he", "extra"):
            with self.subTest(arg=arg):
                result = self.demo(arg)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("unrecognized arguments", result.stderr)
        self.assert_isolated()

    def test_refuses_routed_workers(self):
        for marker in ({"AOPS_DEPTH": "1"}, {"AOPS_DEPTH": "0"}, {"AOPS_ROLE": "review"}):
            with self.subTest(marker=marker):
                result = self.demo(**marker)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("routed worker", result.stderr)
        self.assert_isolated()

    def patch_cli(self, original, replacement):
        source = self.cli.read_text(encoding="utf-8")
        self.assertEqual(source.count(original), 1)
        self.cli.write_text(source.replace(original, replacement), encoding="utf-8")

    def test_missing_progress_fails_without_a_success_transcript(self):
        self.patch_cli(NOTE_WRITE, "pass")
        result = self.demo()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("demo could not verify the quota handoff", result.stderr)
        self.assert_isolated()

    def test_plausible_result_with_wrong_handoff_marker_is_rejected(self):
        self.patch_cli(
            'print(json.dumps({"subtotal": subtotal, "handoff": handoff, "total": subtotal + last}))',
            'print(json.dumps({"subtotal": 21, "handoff": "wrong", "total": 26}))',
        )
        result = self.demo()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("demo could not verify the quota handoff", result.stderr)
        self.assert_isolated()

    def test_crashed_router_suppresses_private_stderr(self):
        private_line = f"fake private token and path: {self.cwd}\n"
        self.patch_cli(
            "def cmd_run(args):\n",
            f"def cmd_run(args):\n    sys.stderr.write({private_line!r})\n    raise RuntimeError('router crash')\n",
        )
        result = self.demo()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "aops: demo router exited without a valid receipt\n")
        self.assert_isolated()

    def test_incomplete_receipt_is_a_router_error(self):
        self.patch_cli(
            "def cmd_run(args):\n",
            "def cmd_run(args):\n    print(json.dumps({'attempts': []}))\n    return 0\n",
        )
        result = self.demo()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "aops: demo router exited without a valid receipt\n")
        self.assert_isolated()

    def test_router_launch_failure_suppresses_executable_path(self):
        missing = self.cli.parent / "missing router executable"
        self.patch_cli('command = [python, "-I", "-S",', f'command = [{str(missing)!r}, "-I", "-S",')
        result = self.demo()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "aops: demo could not launch the router\n")
        self.assert_isolated()

    def test_stalled_worker_fails_and_cleans_up(self):
        self.patch_cli(NOTE_WRITE, "__import__('time').sleep(30)")
        result = self.demo()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("demo worker timed out", result.stderr)
        self.assert_isolated()

    def test_stalled_router_stops_active_worker_and_cleans_up(self):
        activity = self.cli.parent / "alpha activity"
        self.patch_cli(
            NOTE_WRITE,
            f"with open({str(activity)!r}, 'w') as activity:\n"
            "        __import__('fcntl').flock(activity, __import__('fcntl').LOCK_EX)\n"
            "        activity.write('started')\n"
            "        activity.flush()\n"
            "        __import__('time').sleep(30)",
        )
        # Pause after the router registers Alpha and before it starts the worker timeout.
        before_wait = "timed_out = False\n        try:\n"
        self.patch_cli(before_wait, before_wait + "            time.sleep(30)\n")
        result = self.demo()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "aops: demo router timed out\n")
        self.assert_isolated()
        with activity.open("r+") as worker_lock:
            self.assertEqual(worker_lock.read(), "started")
            fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
