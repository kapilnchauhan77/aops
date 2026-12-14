"""Offline stdlib tests for the optional AOPS toolkit CLI."""

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
KIT_PATH = ROOT / "aops_tools" / "kit.py"
spec = importlib.util.spec_from_file_location("kit", KIT_PATH)
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)


class ToolkitCLITests(unittest.TestCase):
    def test_list_dispatch_excludes_parent_owned_commands(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = kit.main(["list"])
        self.assertEqual(result, 0)
        self.assertIn("design", output.getvalue())
        self.assertNotIn("100x", output.getvalue())
        self.assertNotIn("verify", output.getvalue())

    def test_no_command_lists_tools(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = kit.main([])
        self.assertEqual(result, 0)
        self.assertIn("Use aops tools COMMAND --help", output.getvalue())

    def test_setup_dispatch_refuses_routed_worker(self):
        from unittest.mock import patch

        with patch.dict(os.environ, {"AOPS_DEPTH": "1", "AOPS_ROLE": "build", "AOPS_ACCESS": "write"}):
            with self.assertRaisesRegex(ValueError, "parent-only"):
                kit.main(["setup", "npm"])

    def test_invalid_routed_access_is_refused(self):
        previous = {key: os.environ.get(key) for key in ("AOPS_DEPTH", "AOPS_ROLE", "AOPS_ACCESS")}
        os.environ["AOPS_DEPTH"] = "1"
        os.environ.pop("AOPS_ROLE", None)
        os.environ.pop("AOPS_ACCESS", None)
        try:
            with self.assertRaisesRegex(ValueError, "Missing routed task role"):
                kit.main(["list"])
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_doctor_is_offline_and_reports_optional_tools(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(output):
            old_home = kit.HOME
            kit.HOME = Path(temp) / "toolkit"
            try:
                result = kit.doctor()
            finally:
                kit.HOME = old_home
        self.assertIn(result, (0, 1))
        self.assertIn("Context7 requires a live connection", output.getvalue())
        self.assertIn("design", output.getvalue())

    def test_missing_local_file_has_clear_error(self):
        with self.assertRaisesRegex(ValueError, "Expected a local file"):
            kit.file(ROOT / "does-not-exist.html", kit.HTML)

    def test_command_dispatch_uses_bundle_script(self):
        calls = []

        class Result:
            returncode = 0

        def fake_run(argv, **kwargs):
            calls.append([str(x) for x in argv])
            return Result()

        old_run = kit.run
        kit.run = fake_run
        try:
            with tempfile.TemporaryDirectory() as temp:
                log = Path(temp) / "sample.log"
                log.write_text("line one\n")
                result = kit.main(["logs", str(log)])
        finally:
            kit.run = old_run
        self.assertEqual(result, 0)
        self.assertEqual(calls[0][3], str(ROOT / "aops_tools" / "logs.py"))
        self.assertEqual(calls[0][1:3], ["-I", "-B"])

    def test_removed_commands_fail_argparse(self):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(KIT_PATH), "100x"], cwd=ROOT, capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("invalid choice", proc.stderr)

    def test_remote_docs_requires_an_explicit_command_and_query(self):
        with self.assertRaises(SystemExit) as caught:
            kit.main(["docs", "python"])
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
