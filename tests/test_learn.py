"""End-to-end checks against the installed interface, using isolated projects."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "bin/aops"


class Project(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cwd, self.home = self.root / "project", self.root / "home"
        self.cwd.mkdir()
        self.env = dict(HOME=str(self.root), AOPS_HOME=str(self.home),
                        PATH=os.environ["PATH"], AOPS_LEARN_SESSION="one")

    def call(self, *args, data=None, code=0, **env):
        # Let a manual check enforce its own 20 s deadline and return a failure receipt.
        timeout = 25 if args[0] == "run" else 12
        proc = subprocess.run([sys.executable, "-B", CLI, "learn", *args], cwd=self.cwd,
                              input=json.dumps(data), capture_output=True, text=True,
                              env={**self.env, **env}, timeout=timeout)
        self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout)
        if code:
            self.assertNotIn("Traceback", proc.stderr)
            return proc.stderr
        return json.loads(proc.stdout)

    def hook(self, kind, session="one", **data):
        return self.call("hook", data={"cwd": str(self.cwd), "session_id": session,
                                       "hook_event_name": kind, **data})

    def prompt(self, text, turn, session="one"):
        return self.hook("UserPromptSubmit", session=session, prompt=text, turn_id=turn)

    def repeat(self, action="test", after="backend-build"):
        self.call("enable")
        for event in ["a", "b"]:
            result = self.call("observe", "--action", action, "--after", after, "--event-id", event)
        return result["proposal"]["id"]


class Learning(Project):
    def test_opt_in_repetition_and_no_cross_session_or_prompt_storage(self):
        secret = "my-private-content-xyz"
        first = "Explain how a cache works " + secret
        later = "Please go deeper and show a worked example."
        self.assertEqual(self.prompt(first, "a"), {})
        self.assertFalse(self.home.exists())
        self.call("enable")
        self.prompt(first, "a")
        self.assertEqual(self.prompt(later, "b", "other"), {})
        self.assertEqual(self.prompt(later, "b"), {})
        self.assertEqual(self.prompt(later, "b"), {})
        self.prompt(first, "c")
        proposal = self.prompt(later, "d")["hookSpecificOutput"]["additionalContext"]
        ident = self.call("list")["rules"][0]["id"]
        self.assertIn("accept " + ident, proposal)
        self.assertNotIn("worked example", str(self.prompt(first, "e")).lower())
        self.assertEqual(self.prompt(later, "f"), {})
        self.call("accept", ident)
        self.assertIn("worked example", str(self.prompt(first, "g")).lower())
        self.call("pause", ident)
        self.assertEqual(self.prompt(first, "h"), {})
        self.call("resume", ident)
        self.assertIn("worked example", str(self.prompt(first, "i")).lower())
        self.call("disable")
        self.assertEqual(self.prompt(first, "j"), {})
        for file in self.home.rglob("*"):
            if file.is_file():
                self.assertNotIn(secret.encode(), file.read_bytes())
                self.assertEqual(file.stat().st_mode & 0o077, 0)

    def test_rejections_manual_mode_and_project_boundaries(self):
        ident = self.repeat("screenshot", "frontend-build")
        second = self.root / "other"
        second.mkdir()
        self.call("accept", ident, "--cwd", str(second), code=2)
        self.call("accept", ident, code=2, AOPS_DEPTH="1")
        self.call("reject", ident)
        self.assertNotIn("proposal", self.call("observe", "--action", "screenshot",
                                             "--after", "frontend-build", "--event-id", "c"))
        self.call("forget", ident)
        self.assertEqual(self.call("list")["rules"], [])
        tip = self.repeat("explain-deeper", "explain")
        self.call("accept", tip, "--manual")
        self.assertEqual(self.prompt("Explain how a cache works", "e"), {})
        self.assertIn("worked example", self.call("run", tip)["instruction"].lower())
        self.call("forget", "--all")
        self.assertFalse(self.call("list")["enabled"])

    def test_duplicate_hook_events_do_not_generate_evidence(self):
        self.call("enable")
        self.prompt("Build a new frontend component", "a")
        for _ in range(3):
            self.hook("PostToolUse", turn_id="a", tool_name="Bash",
                      tool_input={"command": "pytest tests/test_cart.py"},
                      tool_response={"exit_code": 0})
        self.assertEqual(self.call("list")["rules"], [])
        self.assertEqual(self.hook("Stop", turn_id="a", stop_hook_active=True), {})

    def test_two_matching_successful_tests_suggest_the_exact_reference_once(self):
        self.call("enable")
        (self.cwd / "api.py").write_text("VALUE = 42\n")
        test = self.cwd / "test_api.py"
        test.write_text("from api import VALUE\ndef test_api(): assert VALUE == 42\n")
        def exercise(turn, code):
            self.prompt("Fix the backend API", turn)
            self.hook("PostToolUse", turn_id=turn, tool_name="apply_patch",
                      tool_input={"command": "*** Update File: api.py\n"}, tool_response={"exit_code": 0})
            return self.hook("PostToolUse", turn_id=turn, tool_name="Bash",
                             tool_input={"command": "pytest test_api.py"}, tool_response={"exit_code": code})
        self.assertEqual(exercise("failure", 1), {})
        self.assertEqual(exercise("first", 0), {})
        proposal = exercise("second", 0)
        self.assertIn("test_api.py", str(proposal))
        self.assertIn("when api.py changes", str(proposal))
        self.assertEqual(exercise("third", 0), {})
        ident = self.call("list")["rules"][0]["id"]
        test.write_text("raise SystemExit(1)")
        self.call("accept", ident, code=2)
        self.assertEqual(self.call("list")["rules"][0]["state"], "proposed")

    def test_private_followup_requires_reviewed_bytes_and_cannot_be_published(self):
        import hashlib
        self.call("enable")
        file = self.root / "guide.md"
        file.write_text("Explain the units of each term in the equation.")
        for event in ("first", "second"):
            answer = self.call("observe", "--after", "explain", "--action", "instruction",
                               "--name", "units", "--event-id", event)
        ident = answer["proposal"]["id"]
        self.call("accept", ident, "--instruction-file", str(file), "--instruction-sha256", "wrong", code=2)
        self.call("accept", ident, "--instruction-file", str(file), "--instruction-sha256",
                  hashlib.sha256(file.read_bytes()).hexdigest())
        self.assertIn("units of each term", str(self.prompt("Explain the equation", "x")))
        self.call("share", ident, "--repo", "example/skills", code=2)
        file.write_text("Replacement outside the approval.")
        self.call("run", ident, code=2)
        skipped = self.prompt("Explain the equation", "y")
        self.assertIn("Skipped", str(skipped))
        self.assertNotIn("Replacement", str(skipped))
        report = self.call("usage")
        self.assertEqual(report["instructions"], {"skipped": 1, "offered": 1})
        self.assertNotIn("Replacement", str(report))
