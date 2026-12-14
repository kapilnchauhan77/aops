"""Provider fixtures, with one optional integration test against installed dependencies."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_auto_review as providers

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "aops_tools"
CLI = ROOT / "bin/aops"
TOOL_HOME = os.environ.get("AOPS_TEST_TOOLKIT_HOME")
PAGE = """<!doctype html><html lang="en"><head><title>Samples</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><main><h1>Samples</h1><a href="mailto:hi@example.org">Write to us</a></main></body></html>"""


class Router(unittest.TestCase):
    def setUp(self):
        self.fx = providers.ReviewFlow()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.guide = self.fx.home / "toolkit/data/webapp-testing/SKILL.md"
        self.guide.parent.mkdir(parents=True)
        self.guide.write_text("## Best Practices\nUse role-based locators.\n## Reference Files\n")

    def test_automatic_tools_and_opt_out(self):
        for operator in providers.OPERATORS:
            fx = self.fx
            out = fx.run_task("--no-review", task="ui-check", operator=operator, case="none")
            self.assertEqual([(r["tool"], r["status"]) for r in out["tools"]], [("webtest", "ok")])
            self.assertIn("Use role-based locators.", fx.calls()[-1][2])
        for flags, env in [(("--raw",), {}), ((), {"AOPS_NO_TOOLS": "1"}), ((), {"prompt": "no tools"})]:
            out = self.fx.run_task("--no-review", *flags, task="ui-check", case="none", **env)
            self.assertFalse(out.get("tools"))
            self.assertNotIn("Use role-based locators.", self.fx.calls()[-1][2])

    def test_scope_and_private_data(self):
        kit = runpy.run_path(str(BUNDLE / "autorun.py"))
        cli = runpy.run_path(str(CLI))
        with patch.dict(os.environ, {"AOPS_AUTO_DOCS": "0"}):
            self.assertIsNone(kit["public_docs"]("React useEffect reference", "quick-lookup"))
            self.assertIsNone(kit["public_docs"]("Context7 React reference, offline", "quick-lookup"))
            docs = kit["public_docs"]("Context7 Playwright locator docs for client 12345", "research")
            self.assertEqual(docs[0], "docs")
            self.assertNotIn("12345", str(docs))
        self.assertFalse(list(kit["ui_urls"]("Do not visit https://example.org/", "ui-check")))
        self.assertFalse(list(kit["ui_urls"]("Check https://example.org/a?sid=99", "ui-check")))
        fx = self.fx
        (fx.root / "outside.log").write_text("private")
        (fx.cwd / "alias.log").symlink_to(fx.root / "outside.log")
        (fx.cwd / "ok.log").write_text("sample")

        def plan(role):
            helper = kit["AutoTools"](
                BUNDLE / "kit.py",
                "research",
                role,
                "read",
                "Read ../outside.log alias.log ok.log and find contact details.",
                fx.cwd,
                lambda _: None,
                cli["scrub_text"],
                cli["progress_path"],
            )
            return [args for args, _ in helper._plans("before", {}, set())]

        self.assertEqual(plan("build"), [("logs", str(fx.cwd / "ok.log"))])
        self.assertEqual([cmd[0] for cmd in plan("review")], ["review"])

    def test_result_directory_uses_the_executable(self):
        fx = self.fx
        # An installed log tool supplies a private file. Simulate the CLI without a provider.
        registry = fx.home / "operators.yaml"
        (fx.cwd / "sample.log").write_text("sample data")
        helper = fx.home / "toolkit/venv/bin/python"
        helper.parent.mkdir(parents=True)
        helper.write_text(f"#!{sys.executable}\nprint('log sample')\n")
        helper.chmod(0o700)
        registry.write_text(registry.read_text().replace(f"cli: {fx.root}/codex", f"cli: {fx.root}/claude"))
        fx.run_task(task="research", prompt="Read sample.log", case="none")
        self.assertIn("--add-dir", fx.calls()[-1][3])
        registry.write_text(registry.read_text().replace(f"cli: {fx.root}/claude", f"cli: {fx.root}/codex"))
        fx.run_task(task="research", operator="claude", prompt="Read sample.log", case="none")
        self.assertNotIn("--add-dir", fx.calls()[-1][3])

    def test_routed_writes_denied(self):
        env = dict(self.fx.env, AOPS_ROLE="build", AOPS_ACCESS="read", AOPS_DEPTH="1")
        for args in (("setup", "npm"), ("video", "render", "."), ("ui", "index.html", "--shots", "images")):
            p = subprocess.run(
                [sys.executable, CLI, "tools", *args],
                cwd=self.fx.cwd,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(p.returncode, 2, p.stderr)
            self.assertIn("write access", p.stderr)
        self.assertFalse((self.fx.cwd / "images").exists())

    @unittest.skipUnless(TOOL_HOME, "Set AOPS_TEST_TOOLKIT_HOME to a prepared local integration directory")
    def test_real_installed_tools(self):
        fx = self.fx
        fx.env["AOPS_HOME"] = str(fx.home)
        # The fixture replaces HOME. Keep an existing user-cache binary on the search path.
        cache = Path.home() / ".impeccable/bin/0.1.46"
        if (cache / "impeccable").is_file():
            fx.env["PATH"] = str(cache) + os.pathsep + fx.env["PATH"]
        kit = Path(TOOL_HOME).resolve() / "toolkit"
        self.guide.rename(fx.root / "stub-guide")
        (fx.home / "toolkit").rename(fx.root / "stub")
        (fx.home / "toolkit").symlink_to(kit, target_is_directory=True)
        (fx.cwd / "index.html").write_text(PAGE)
        (fx.cwd / "sample.log").write_text("Error 500 stopped\n")

        def run(*args, code=0):
            result = subprocess.run(
                [sys.executable, CLI, "tools", *args],
                env=fx.env,
                cwd=fx.cwd,
                capture_output=True,
                text=True,
                timeout=90,
            )
            self.assertEqual(result.returncode, code, (result.stderr or result.stdout)[:500])
            return result.stdout if code == 0 else result.stderr

        self.assertIn("Samples", run("read", "index.html"))
        self.assertEqual(json.loads(run("leads", "index.html"))["pages"][0]["emails"], ["hi@example.org"])
        self.assertIn("Error 500", run("logs", "sample.log"))
        self.assertIn("Regression checks", run("review", "general"))
        self.assertIn("Best Practices", run("webtest"))
        self.assertIn("public", run("docs", "invalid library", "hello", code=1))
        clip = fx.cwd / "clip"
        clip.mkdir()
        (clip / "index.html").write_text(
            '<!doctype html><html lang="en"><head><title>Sample</title></head><body>'
            '<div data-composition-id="intro" data-no-timeline data-width="1280" '
            'data-height="720" data-start="0" data-duration="2">Sample</div></body></html>'
        )
        self.assertTrue(json.loads(run("video", "lint", "clip"))["ok"])
        out = fx.run_task("--no-review", task="ui-check", prompt="Check index.html offline", case="none")
        receipts = {r["tool"]: r for r in out["tools"]}
        self.assertEqual(set(receipts), {"webtest", "design", "ui"})
        for receipt in receipts.values():
            self.assertEqual(receipt["status"], "ok", receipt)
        self.assertIn("Playwright", fx.calls()[-1][2])
