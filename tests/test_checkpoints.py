import datetime
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/aops"
BRIEF = "Check the pending change in fixture-817."
FAKE = r"""#!/usr/bin/env python3
import os, signal, sys, time
from pathlib import Path

prompt = sys.stdin.read()
note = os.environ.get("AOPS_CHECKPOINT_FILE")
base = Path(__file__).parent
index = len(list(base.glob("prompt-*")))
(base / ("prompt-%d" % index)).write_text(prompt)
if "raw" in sys.argv or not note:
    print("no note" if not note else "unexpected note")
elif index == 0:
    Path(note).write_text("Finished parser. Next run tests. token=test-only-secret password=abc")
    Path("result.py").write_text("ok = True")
    Path(".env").write_text("private")
    if os.environ.get("STOP") == "interrupt":
        os.kill(os.getppid(), signal.SIGTERM)
        time.sleep(10)
    if os.environ.get("STOP") == "timeout":
        time.sleep(10)
    if os.environ.get("STOP") == "auth":
        print("Failed to authenticate: OAuth session expired and could not be refreshed")
    else:
        sys.exit("429: usage limit reached")
else:
    print("finished")
"""


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        subprocess.run(["git", "init", "-q", self.work], check=True)
        self.env = dict(HOME=str(self.root), PATH=str(self.root) + ":" + os.environ["PATH"],
                        AOPS_HOME=str(self.root), AOPS_NO_DISCOVER="1")
        fake = self.root / "fixture-worker"
        fake.write_text(FAKE)
        fake.chmod(0o700)
        (self.root / "operators.yaml").write_text("""operators:
  mock:
    enabled: true
    cli: fixture-worker
    invoke:
      argv: []
      stdin: prompt
      access:
        write: []
        read: []
    models:
      - id: local
    accounts:
      - name: alpha
        args: [alpha]
      - name: beta
        args: [beta]
""")
        (self.root / "routing.yaml").write_text("""task_types:
  demo:
    access: write
    route:
      - operator: mock
        model: local
  lookup:
    access: read
    route:
      - operator: mock
        model: local
""")

    def cli(self, *args, text="", code=0):
        p = subprocess.run([sys.executable, CLI, *args], cwd=self.work, env=self.env,
                           input=text, capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, code, p.stderr)
        return p.stdout

    def route(self, *args, task="demo", brief=BRIEF, code=0):
        return self.cli("run", "--task-type", task, "--max-wait", "0", "--json",
                        "--prompt", brief, *args, code=code)

    def assert_handoff(self):
        prompt = (self.root / "prompt-1").read_text()
        self.assertIn("Finished parser. Next run tests.", prompt)
        self.assertNotIn("test-only-secret", prompt)
        self.assertNotIn("password=abc", prompt)
        self.assertNotIn(".env", prompt)
        self.assertTrue(prompt.endswith(BRIEF))
        return prompt

    def test_quota_switch_keeps_note_and_git_paths(self):
        for i in range(201):
            (self.work / f"existing-{i}").touch()
        out = json.loads(self.route("--task-key", "parser"))
        self.assertEqual([(a["account"], a["outcome"]) for a in out["attempts"]],
                         [("alpha", "quota"), ("beta", "ok")])
        self.assertFalse(out["resume_available"])
        prompt = self.assert_handoff()
        self.assertIn("result.py", prompt)
        facts = json.loads(prompt.split("[checkpoint]", 1)[1].splitlines()[1])
        for stamp in (facts["note_updated_at"], facts["history"][0]["recorded_at"]):
            self.assertEqual(datetime.datetime.fromisoformat(stamp).utcoffset(), datetime.timedelta(0))
        path, = (self.root / "checkpoints").glob("*/parser.json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertFalse(list(path.parent.glob(".note-*")))
        for value in (BRIEF, "test-only-secret", "alpha", "beta"):
            self.assertNotIn(value, path.read_text())
        self.route("--task-key", "parser", "--resume", code=2)
        self.cli("checkpoint", "save", "parser", text="overwrite", code=2)

    def test_unkeyed_auth_switch(self):
        self.env["STOP"] = "auth"
        out = json.loads(self.route())
        self.assertEqual([a["outcome"] for a in out["attempts"]], ["auth", "ok"])
        self.assertIn("auth", self.assert_handoff())
        self.assertFalse((self.root / "checkpoints").exists())
        self.assertFalse(list(self.root.rglob(".note-*")))

    def test_interrupt_resume_and_mismatches(self):
        self.env["STOP"] = "interrupt"
        key = ("--task-key", "parser")
        self.route(*key, code=130)
        self.assertIn("interrupted", self.cli("checkpoint", "list"))
        self.route(*key, code=2)
        self.route(*key, "--resume", brief="Different brief", code=2)
        self.route(*key, "--resume", task="lookup", code=2)
        self.route(*key, "--resume", "--cwd", str(self.root), code=2)
        self.assertTrue(json.loads(self.route(*key, "--resume"))["ok"])
        self.assertIn("interrupted", self.assert_handoff())

    def test_timeout_can_resume(self):
        self.env["STOP"] = "timeout"
        key = ("--task-key", "parser")
        out = json.loads(self.route(*key, "--timeout", "1", "--no-fallback", code=4))
        self.assertTrue(out["resume_available"])
        self.assertEqual(out["outcome"], "timeout")
        self.route(*key, "--resume")
        self.assertIn("timeout", self.assert_handoff())

    def test_read_and_raw_have_no_note_file(self):
        self.env["AOPS_CHECKPOINT_FILE"] = "/must-not-propagate"
        self.assertEqual(json.loads(self.route("--raw"))["answer"], "no note")
        self.assertEqual((self.root / "prompt-0").read_text(), BRIEF)
        self.assertEqual(json.loads(self.route(task="lookup"))["answer"], "no note")
        self.route("--raw", "--resume", "--task-key", "parser", code=2)
        self.route("--resume", code=2)

    def test_claude_hooks_share_only_project_progress(self):
        hooks = json.loads((ROOT / "examples/claude-checkpoints.json").read_text())["hooks"]

        def hook(event, **kwargs):
            cmd = shlex.split(hooks[event][0]["hooks"][0]["command"])
            self.assertEqual(cmd[0], "aops")
            return self.cli(*cmd[1:], text=json.dumps(dict(hook_event_name=event, cwd=str(self.work),
                                                          transcript_path="private.jsonl", **kwargs)))

        self.assertFalse(hook("SessionStart"))
        self.env["AOPS_CHECKPOINT_KEY"] = "release-notes"
        self.assertIn("checkpoint save release-notes", hook("SessionStart"))
        self.cli("checkpoint", "save", "release-notes", text="Check the links")
        saved = json.loads(self.cli("checkpoint", "show", "release-notes"))
        for path in ("guide.md", ".env", "../outside.md", "credentials.txt"):
            hook("PostToolUse", tool_name="Edit", tool_input={"file_path": path, "content": "private"})
        ctx = json.loads(hook("SessionStart"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Check the links", ctx)
        self.assertIn("guide.md", ctx)
        self.assertIn(saved["note_updated_at"], ctx)
        for secret in ("outside.md", "credentials.txt", "private", ".env"):
            self.assertNotIn(secret, ctx)
        self.env["AOPS_DEPTH"] = "1"
        self.assertFalse(hook("SessionStart"))
        del self.env["AOPS_DEPTH"]
        self.env["AOPS_CHECKPOINT_KEY"] = "separate-thread"
        self.assertNotIn("Check the links", hook("SessionStart"))
        self.env["AOPS_CHECKPOINT_KEY"] = "release-notes"
        self.cli("checkpoint", "clear", "release-notes")
        self.assertNotIn("Check the links", hook("SessionStart"))

    def test_codex_patch_handoff_to_claude(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]
        self.env.update(CLAUDE_PLUGIN_ROOT=str(ROOT), AOPS_CHECKPOINT_KEY="parser")
        (self.work / "out").symlink_to(self.root)
        patch = """*** Begin Patch
*** Add File: new file.py
+private content
+*** Update File: fake.py
*** Update File: old.py
*** Move to: src/moved.py
@@
-some text
+more text
*** Delete File: gone.py
*** Add File: .env
+hidden
*** Update File: out/outside.py
*** Update File: ../other.py
*** Update File: credentials.txt
*** End Patch"""
        def invoke(kind, **fields):
            command = hooks[kind][0]["hooks"][0]["command"]
            payload = dict(cwd=str(self.work), hook_event_name=kind, **fields)
            return subprocess.run(["sh", "-c", command], cwd=self.work, env=self.env,
                                  input=json.dumps(payload), capture_output=True, text=True,
                                  timeout=10, check=True).stdout

        self.cli("checkpoint", "save", "parser", text="Test the parser next.")
        invoke("PostToolUse", tool_name="apply_patch", tool_input={"command": patch})
        invoke("PostToolUse", tool_name="Edit", tool_input={"file_path": "notes.md"})
        saved = self.cli("checkpoint", "show", "parser")
        self.assertEqual(json.loads(saved)["files"],
                         ["new file.py", "old.py", "src/moved.py", "gone.py", "notes.md"])
        ctx = json.loads(invoke("SessionStart"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("src/moved.py", ctx)
        self.assertIn("Test the parser next.", ctx)
        for excluded in ("private content", "fake.py", ".env", "outside.py", "credentials.txt"):
            self.assertNotIn(excluded, saved + ctx)
        self.env["AOPS_CHECKPOINT_KEY"] = "separate"
        self.assertNotIn("src/moved.py", invoke("SessionStart"))

    def test_codex_ignores_unrelated_input(self):
        for tool, command in (("apply_patch", 42), ("apply_patch", "*** Update File: incomplete"),
                              ("Bash", "*** Begin Patch\n*** Add File: nope\n*** End Patch")):
            event = dict(cwd=str(self.work), hook_event_name="PostToolUse",
                         tool_name=tool, tool_input={"command": command})
            self.assertFalse(self.cli("checkpoint", "hook", "demo", text=json.dumps(event)))
        self.assertFalse(self.cli("checkpoint", "list"))

    def test_unreadable_record_does_not_block_claude(self):
        self.cli("checkpoint", "save", "test", text="progress")
        path, = (self.root / "checkpoints").glob("*/test.json")
        path.write_text("{")
        event = dict(cwd=str(self.work), hook_event_name="PostToolUse",
                     tool_name="Edit", tool_input={"file_path": "report.md"})
        self.assertFalse(self.cli("checkpoint", "hook", "test", text=json.dumps(event)))
        self.assertEqual(path.read_text(), "{")
        self.cli("checkpoint", "show", "test", code=2)

    def test_invalid_notes_and_hooks(self):
        for note in ("", "x" * 4097, "\0"):
            self.cli("checkpoint", "save", "bad", text=note, code=2)
        self.cli("checkpoint", "save", "../bad", text="note", code=2)
        self.assertFalse(self.cli("checkpoint", "hook", "test", text="{"))
        self.assertFalse(self.cli("checkpoint", "list"))
