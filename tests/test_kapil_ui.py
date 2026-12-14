"""Exercise the public prompt and memory paths with local operator fixtures."""

import json
import runpy
import stat
import unittest

import test_auto_review as fixtures
from test_100x import TempCLI, ROOT


class Preferences(TempCLI):
    def test_scope_forget_and_secrets(self):
        def ui(*args, **kw):
            return self.call("kapil-ui", *args, **kw)

        child = self.project / "site"
        child.mkdir()
        ui("set", "type.face", "Clear sans")
        ui("set", "type.face", "Brand face", "--project", str(self.project))
        self.assertEqual(json.loads(ui("show", "--project", str(child))), {"type.face": "Brand face"})
        self.assertEqual(json.loads(ui("show", "--project", str(self.base))), {"type.face": "Clear sans"})
        memory = self.home / "kapil-ui.json"
        self.assertEqual(stat.S_IMODE(memory.stat().st_mode), 0o600)
        before = memory.read_bytes()
        for value in ("user@example.org", "https://example.org", "my\nrule", "/home/user/private", "x" * 241):
            ui("set", "bad", value, code=2)
        ui("set", "new", "Unsafe", AOPS_DEPTH="1", code=3)
        self.assertEqual(memory.read_bytes(), before)
        ui("forget", "type.face", "--project", str(self.project))
        self.assertEqual(json.loads(ui("show", "--project", str(child))), {"type.face": "Clear sans"})

    def test_published_skill_matches_embedded_guidance(self):
        skill = (ROOT / "skills/kapil-ui/SKILL.md").read_text().split("\n---\n", 1)[1].strip()
        self.assertEqual(runpy.run_path(str(self.cli))["UI_SKILL"], skill)
        for detail in ("Bricolage Grotesque", "Albert Sans", "first tap", "real work", "shareable URLs"):
            self.assertIn(detail, skill)


class Routes(unittest.TestCase):
    def test_each_provider_and_exclusions(self):
        fx = fixtures.ReviewFlow()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        (fx.home / "kapil-ui.json").write_text(
            json.dumps(
                {
                    str(fx.cwd): {"brand": "Project-specific green"},
                    str(fx.root / "other-client"): {"brand": "Other client's blue"},
                }
            )
        )
        for provider in fixtures.OPERATORS:
            for task in ("frontend-build", "ui-check"):
                fx.run_task("--no-review", operator=provider, task=task, case="none")
                prompt = fx.calls()[-1][2]
                self.assertIn("Project-specific green", prompt)
                self.assertIn("first tap", prompt)
                self.assertNotIn("Other client's blue", prompt)
        for task, flags in (
            ("backend-build", ["--no-review"]),
            ("writing", []),
            ("frontend-build", ["--raw"]),
        ):
            fx.run_task(*flags, task=task, case="none")
            self.assertNotIn("Project-specific green", fx.calls()[-1][2])
        fx.run_task(task="frontend-build", case="approve")
        reviewer = fx.calls()[-1]
        self.assertEqual(reviewer[1], "review")
        self.assertNotIn("Project-specific green", reviewer[2])
