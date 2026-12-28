import hashlib
import json
import os
import runpy
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from test_learn import Project


class Browser(Project):
    def test_browser_requires_a_bound_check_even_in_manual_mode(self):
        ident = self.repeat("browser", "frontend-build")
        self.call("accept", ident, code=2)
        self.call("accept", ident, "--manual", code=2)
        self.assertEqual(self.call("list")["rules"][0]["state"], "proposed")
        (self.cwd / "card.py").write_text("value = 1\n")
        (self.cwd / "test_card.py").write_text("from card import value\nassert value == 1\n")
        self.assertEqual(self.call("accept", ident, "--manual", "--path", "card.py",
                                   "--test", "test_card.py")["state"], "manual")
        self.assertEqual(self.call("run", ident)["status"], "passed")

    def test_only_manual_builtin_pages_get_the_long_deadline(self):
        learn = runpy.run_path(str(Path(__file__).resolve().parents[1] / "aops_tools/learn.py"))
        calls = []
        for guard, seconds in (({"page": "cart.html"}, 90), ({"test": "test.py"}, 20),
                               ({"plan": "plan.json"}, 20)):
            rule = {"id": "rule", "state": "manual", "path": "cart.html", "guard": guard}
            project = SimpleNamespace(read=lambda: {"enabled": True, "rules": {"rule": rule}},
                                      run_guards=lambda *args: calls.append(args))
            before = time.monotonic()
            learn["Learning"].command(project, SimpleNamespace(command="run", id="rule"))
            after = time.monotonic()
            self.assertGreaterEqual(calls[-1][2] - before, seconds)
            self.assertLessEqual(calls[-1][2] - after, seconds)

    def test_screenshot_accepts_a_pinned_local_plan(self):
        ident = self.repeat("screenshot", "frontend-build")
        (self.cwd / "card.py").write_text("value = 1\n")
        plan = self.root / "check.json"
        plan.write_text(json.dumps({"version": 1, "checks": [{"id": "card", "kind": "test",
                         "covers": ["card.py"], "argv": [sys.executable, "-c", "from card import value; assert value == 1"],
                         "claim": "Local fixture check."}]}))
        self.call("accept", ident, "--path", "card.py", "--check-plan", str(plan),
                  "--check-sha256", hashlib.sha256(plan.read_bytes()).hexdigest())
        self.assertEqual(self.call("run", ident)["status"], "passed")

    def test_only_unprivileged_loopback_ports_are_valid(self):
        target = runpy.run_path(str(Path(__file__).resolve().parents[1] / "aops_tools/learn_browser.py"))["target"]
        accepted = "http://localhost:1024/cart"
        self.assertEqual(target(self.cwd, accepted), accepted)
        with self.assertRaises(ValueError):
            target(self.cwd, "http://localhost:1023/cart")

    def test_refuse_external_urls_and_private_navigation_before_opening_browser(self):
        ident = self.repeat("screenshot", "frontend-build")
        (self.cwd / "card.tsx").write_text("export const card = 'checkout';\n")
        for url in ("https://example.org", "http://user@localhost:3000/cart", "http://localhost:3000/?token=x",
                    "http://127.0.0.1:80", "../private.html"):
            with self.subTest(url=url):
                self.assertIn("loopback", self.call("accept", ident, "--path", "card.tsx", "--page", url, code=2))
        self.assertEqual(self.call("list")["rules"][0]["state"], "proposed")

    @unittest.skipUnless(os.environ.get("AOPS_TEST_LEARN_TOOLKIT"), "requires local Playwright and axe")
    def test_local_playwright_captures_both_widths_and_replaces_results(self):
        self.env["HOME"] = os.environ["HOME"]
        self.env["AOPS_HOME"] = str(self.home)
        ident = self.repeat("screenshot", "frontend-build")
        (self.home / "toolkit").symlink_to(Path(os.environ["AOPS_TEST_LEARN_TOOLKIT"]))
        page = self.cwd / "cart.html"
        page.write_text('<!doctype html><html lang="en"><meta name="viewport" content="width=device-width">'
                        '<title>Checkout</title><main><h1>Checkout</h1><button>Pay now</button></main></html>')
        approved = self.call("accept", ident, "--path", page.name, "--page", page.name)
        folder = Path(approved["screenshots"])
        self.assertEqual(self.call("run", ident)["status"], "passed")
        for name in ("390.png", "1280.png"):
            self.assertEqual((folder / name).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        previous = (folder / "390.png").read_bytes()
        page.write_text(page.read_text().replace("Pay now", "New label"))
        self.call("run", ident)
        self.assertNotEqual((folder / "390.png").read_bytes(), previous)
        self.assertFalse(list(self.cwd.rglob("*.png")))
