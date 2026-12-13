import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/aops"
BRIEF = "  Check café fixture 817.\n\n"
NOTE = "Synthetic progress note 817"
WORKER = """import os, sys, time
from pathlib import Path

sys.stdin.read()
with (Path(__file__).parent / 'worker-calls').open('a') as calls:
    calls.write('called\\n')
if os.environ['WORKER_OUTCOME'] == 'ok':
    print('finished')
else:
    Path(os.environ['AOPS_CHECKPOINT_FILE']).write_text('Synthetic progress note 817')
    if os.environ['WORKER_OUTCOME'] == 'timeout':
        Path('fixture-change.txt').write_text('synthetic workspace change')
        time.sleep(20)
    sys.exit(1)
"""


class CheckpointFindTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.work = self.root / "workspace"
        self.home.mkdir(mode=0o700)
        self.work.mkdir()
        self.checkpoints = self.home / "checkpoints"
        self.prompt = self.root / "brief.txt"
        self.prompt.write_text(BRIEF, encoding="utf-8")
        self.worker_calls = self.root / "worker-calls"
        worker = self.root / "fixture-worker"
        worker.write_text(WORKER)
        git = self.root / "git"
        git.write_text("#!/bin/sh\nexit 1\n")
        git.chmod(0o700)
        self.env = dict(HOME=str(self.root), AOPS_HOME=str(self.home), AOPS_NO_DISCOVER="1",
                        PATH=str(self.root) + os.pathsep + os.environ["PATH"], PYTHONUTF8="1",
                        WORKER_OUTCOME="error")
        (self.home / "operators.yaml").write_text(f"""operators:
  mock:
    enabled: true
    cli: {json.dumps(sys.executable)}
    invoke:
      argv: [{json.dumps(str(worker))}]
      stdin: prompt
      access:
        write: []
    models:
      - id: local
    accounts:
      - name: fixture-account
        args: []
""")
        self.routing = self.home / "routing.yaml"
        self.routing.write_text("""task_types:
  backend-build:
    auto_checkpoint: true
    route:
      - operator: mock
        model: local
  other-task:
    access: write
    route:
      - operator: mock
        model: local
""")

    def cli(self, *args, code=0, stdin="", script=None, cwd=None):
        command = [sys.executable, CLI, *args]
        if script is not None:
            command[1:1] = ["-c", script]
        proc = subprocess.run(command, cwd=cwd or self.work, env=self.env, input=stdin,
                              capture_output=True, encoding="utf-8", timeout=25)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return proc

    def find(self, *args, task=" BackEnd_BUILD ", prompt=None, as_json=True, **kwargs):
        flags = ["--json"] if as_json else []
        return self.cli("checkpoint", "find", "--task-type", task, "--prompt-file",
                        self.prompt if prompt is None else prompt, *flags, *args, **kwargs)

    def run_worker(self, *args, code=4):
        timeout = "3" if self.env["WORKER_OUTCOME"] == "timeout" else "10"
        proc = self.cli("run", "--task-type", "backend-build", "--prompt-file", self.prompt,
                        "--timeout", timeout, "--max-wait", "0", "--no-fallback", "--json", *args, code=code)
        return json.loads(proc.stdout)

    def record(self, key):
        path, = self.checkpoints.glob(f"*/{key}.json")
        return path

    def snapshot(self):
        return {p.relative_to(self.root): (p.lstat().st_mode, p.lstat().st_mtime_ns,
                                            p.read_bytes() if stat.S_ISREG(p.lstat().st_mode) else None)
                for p in self.root.rglob("*")}

    def test_lists_every_exact_match_from_an_auto_timeout_and_a_manual_run(self):
        manual_key = "manual-817"
        manual = self.run_worker("--task-key", manual_key)
        self.assertEqual(manual["outcome"], "error")
        self.env["WORKER_OUTCOME"] = "timeout"
        auto = self.run_worker()
        self.assertEqual((auto["outcome"], auto["answer"]), ("timeout", ""))
        auto_key = auto["checkpoint_key"]
        self.assertTrue(auto_key.startswith("auto-"))
        saved = self.record(auto_key)
        self.assertEqual(json.loads(saved.read_text())["note"], NOTE)
        self.assertEqual((self.work / "fixture-change.txt").read_text(), "synthetic workspace change")

        # Model a worker still running whose pending note has not been saved to JSON.
        path = self.record(manual_key)
        record = json.loads(path.read_text())
        del record["note"]
        record.update(status="running", pending="f" * 32, files=["private-file-817"])
        path.write_text(json.dumps(record))
        pending = path.parent / (".note-" + record["pending"])
        os.mkfifo(pending, 0o600)

        alias = self.root / "workspace-alias"
        alias.symlink_to(self.work, target_is_directory=True)
        # The snapshot skips the pending FIFO so only a lookup bug could open it.
        before = self.snapshot()
        match = self.find("--cwd", alias, prompt="-", stdin=BRIEF)
        self.assertEqual(json.loads(match.stdout), {"matches": [
            {"key": auto_key, "status": "timeout", "updated": json.loads(saved.read_text())["updated"],
             "has_note": True},
            {"key": manual_key, "status": "running", "updated": record["updated"], "has_note": False},
        ]})
        human = self.find(as_json=False)
        for value in (auto_key, manual_key, "timeout", "running", "saved note: yes", "saved note: no",
                      "checkpoint show", "check the workspace files before resuming"):
            self.assertIn(value, human.stdout)
        for value in (BRIEF.strip(), NOTE, "private-file-817", "fixture-account", record["signature"],
                      record["pending"], str(self.root)):
            self.assertNotIn(value, human.stdout + human.stderr + match.stdout + match.stderr)
        self.assertEqual(self.worker_calls.read_text().splitlines(), ["called", "called"])
        self.assertEqual(self.snapshot(), before)

    def test_near_matches_and_finished_or_interactive_records_are_excluded(self):
        self.run_worker("--task-key", "stopped")
        other = self.root / "other-workspace"
        other.mkdir()
        for args, options in [(("--cwd", other), {}), ((), {"task": "other-task"}),
                              ((), {"prompt": "-", "stdin": BRIEF.rstrip()}),
                              ((), {"prompt": "-", "stdin": BRIEF.replace("817", "818")})]:
            with self.subTest(args=args, options=options):
                self.assertEqual(json.loads(self.find(*args, code=1, **options).stdout), {"matches": []})

        route = self.routing.read_text()
        self.routing.write_text(route.replace("    auto_checkpoint", "    access: read\n    auto_checkpoint"))
        self.assertEqual(json.loads(self.find(code=1).stdout), {"matches": []})
        self.routing.write_text(route)

        self.env["WORKER_OUTCOME"] = "ok"
        self.run_worker("--task-key", "completed", code=0)
        self.cli("checkpoint", "save", "interactive", stdin=NOTE)
        self.cli("checkpoint", "clear", "stopped")
        self.assertEqual(json.loads(self.find(code=1).stdout), {"matches": []})
        self.assertIn("No unfinished checkpoints match", self.find(code=1, as_json=False).stdout)

    def test_find_then_show_from_another_directory(self):
        key = "saved-817"
        self.run_worker("--task-key", key)
        launch = self.root / "launch"
        launch.mkdir()
        before = self.snapshot()

        found = self.find("--cwd", self.work, cwd=launch, as_json=False)
        self.assertIn(key, found.stdout)
        self.assertIn("aops checkpoint show KEY --cwd DIR", found.stdout)
        self.assertIn("Use the original workspace for DIR", found.stdout)
        self.assertNotIn(str(self.root), found.stdout + found.stderr)
        self.assertEqual(self.snapshot(), before)

        shown = json.loads(self.cli("checkpoint", "show", key, "--cwd", self.work, cwd=launch).stdout)
        self.assertEqual((shown["key"], shown["status"], shown["note"]), (key, "error", NOTE))

    def test_routed_worker_cannot_find_matching_checkpoint(self):
        key = "saved-817"
        self.run_worker("--task-key", key)
        self.assertEqual([match["key"] for match in json.loads(self.find().stdout)["matches"]], [key])
        before = self.snapshot()

        self.env["AOPS_DEPTH"] = "1"
        denied = self.find(code=2)
        self.assertIn("manage checkpoints from the caller, not from a routed worker", denied.stderr)
        self.assertEqual(denied.stdout, "")
        self.assertEqual(self.worker_calls.read_text().splitlines(), ["called"])
        self.assertEqual(self.snapshot(), before)

    def test_empty_workspace_and_invalid_inputs_leave_no_checkpoint_root(self):
        before = self.snapshot()
        self.assertEqual(json.loads(self.find(code=1).stdout), {"matches": []})
        invalid = [(("--cwd", self.root / "missing-workspace"), {}, "workspace"),
                   ((), {"task": "unknown-task"}, "task type"),
                   ((), {"prompt": self.root / "unreadable-prompt-817"}, "prompt"),
                   ((), {"prompt": "-", "stdin": " \n"}, "empty"),
                   (("unrecognized-private-argument",), {}, "invalid arguments")]
        for args, options, expected in invalid:
            with self.subTest(expected=expected):
                proc = self.find(*args, code=2, **options)
                self.assertEqual(proc.stdout, "")
                self.assertIn(expected, proc.stderr)
                for private in (str(self.root), "unrecognized-private-argument", "unknown-task"):
                    self.assertNotIn(private, proc.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_unsafe_entries_abort_without_partial_output(self):
        self.run_worker("--task-key", "good")
        good = self.record("good")
        unsafe = good.with_name("z-invalid.json")
        record = json.loads(good.read_text())

        def write(data, mode=0o600):
            unsafe.write_text(data)
            unsafe.chmod(mode)

        for kind, create in [
            ("symlink", lambda: unsafe.symlink_to(good)),
            ("hardlink", lambda: os.link(good, unsafe)),
            ("fifo", lambda: os.mkfifo(unsafe, 0o600)),
            ("public", lambda: write(json.dumps(dict(record, key=unsafe.stem)), 0o644)),
            ("invalid JSON", lambda: write("{synthetic-raw-data-817")),
            ("unsafe timestamp", lambda: write(json.dumps(dict(record, key=unsafe.stem,
                                                                updated="\x1b[2Jsynthetic-raw-data-817")))),
            ("unsafe status", lambda: write(json.dumps(dict(record, key=unsafe.stem,
                                                             status="synthetic-raw-data-817")))),
        ]:
            with self.subTest(kind=kind):
                create()
                try:
                    proc = self.find(code=2)
                    self.assertEqual(proc.stdout, "")
                    self.assertIn("checkpoint", proc.stderr)
                    self.assertNotIn("synthetic-raw-data-817", proc.stderr)
                    self.assertNotIn(str(self.root), proc.stderr)
                finally:
                    unsafe.unlink()

    def test_rejects_public_and_linked_checkpoint_directories(self):
        self.run_worker("--task-key", "existing")
        workspace_dir = self.record("existing").parent
        for directory in (self.checkpoints, workspace_dir):
            with self.subTest(directory=directory):
                directory.chmod(0o755)
                self.assertIn("private", self.find(code=2).stderr)
                directory.chmod(0o700)
                copy = directory.with_name(directory.name + "-original")
                directory.rename(copy)
                directory.symlink_to(copy, target_is_directory=True)
                try:
                    self.assertIn("checkpoint", self.find(code=2).stderr)
                finally:
                    directory.unlink()
                    copy.rename(directory)

    def find_during_scan_race(self, race, *, code):
        script = f"race = {race!r}\n" + """
import os, runpy, sys

cli, *args = sys.argv[1:]
main = runpy.run_path(cli)['main']
real_open = os.open
def open_with_race(path, flags, *args, **kwargs):
    if path != 'z-race.json':
        return real_open(path, flags, *args, **kwargs)
    folder = kwargs['dir_fd']
    if race == 'clear before open':
        os.unlink(path, dir_fd=folder)
    fd = real_open(path, flags, *args, **kwargs)
    if race == 'clear after open':
        os.unlink(path, dir_fd=folder)
    elif race == 'replace after open':
        os.replace('.replacement', path, src_dir_fd=folder, dst_dir_fd=folder)
    return fd
os.open = open_with_race
sys.exit(main(args))
"""
        return self.find(code=code, script=script)

    def test_record_removed_during_scan_can_be_skipped(self):
        for race in ("clear before open", "clear after open"):
            with self.subTest(race=race):
                self.run_worker("--task-key", "z-race")
                path = self.record("z-race")
                proc = self.find_during_scan_race(race, code=1)
                self.assertEqual(json.loads(proc.stdout), {"matches": []})
                self.assertEqual(proc.stderr, "")
                self.assertFalse(path.exists())

    def test_record_replaced_after_open_requires_retry_without_partial_output(self):
        self.run_worker("--task-key", "a-earlier")
        self.run_worker("--task-key", "z-race")
        path = self.record("z-race")
        replacement = path.with_name(".replacement")
        record = json.loads(path.read_text())
        record["note"] = "Replacement progress note 817"
        replacement.write_text(json.dumps(record))
        replacement.chmod(0o600)

        proc = self.find_during_scan_race("replace after open", code=2)
        self.assertEqual(proc.stdout, "")
        self.assertIn("Retry the lookup", proc.stderr)
        self.assertNotIn(str(self.root), proc.stderr)
        self.assertEqual(json.loads(path.read_text()), record)

        retried = json.loads(self.find().stdout)
        self.assertEqual({match["key"] for match in retried["matches"]}, {"a-earlier", "z-race"})
