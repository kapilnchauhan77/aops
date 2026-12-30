"""Offline desktop contract tests using synthetic files and operator responses."""
import datetime
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("review_gui", ROOT / "aops_tools/review_gui.py")
gui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gui)


class FindingFeed(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        self.file = self.root / "app.py"
        self.file.write_text("value = 1\n")
        self.plan_path = self.base / "plan.json"
        self.report_path = self.base / "report.json"
        digest = "a" * 64
        self.plan = dict(
            task_sha256=digest, files=["app.py"],
            journey=dict(id="journey", property="A user completes the task.",
                         script="verify/journey.mjs", sha256=digest),
            requirements=[dict(id="rule", property="Values remain valid.", script="verify/rule.mjs",
                               sha256=digest, check="inv:value", report="verify/rule.json", model="values")],
        )
        self.doc = dict(source=str(self.root), revision="revision", files=[
            dict(path="app.py", group="Code", status="modified", patch="@@ -1 +1 @@\n-value = 0\n+value = 1")
        ], findings=[])

    def load(self, **kwargs):
        with patch.object(gui, "snapshot", return_value=self.doc):
            return gui.handle(dict(action="load", source=self.doc["source"], **kwargs))

    def write_plan(self):
        self.plan_path.write_text(json.dumps(self.plan))

    def pin_report(self, **changes):
        now = datetime.datetime.now(datetime.timezone.utc)
        report = dict(version=1, checked_at=(now - datetime.timedelta(hours=1)).isoformat(),
                      expires_at=(now + datetime.timedelta(hours=1)).isoformat(),
                      files={"app.py": hashlib.sha256(self.file.read_bytes()).hexdigest()},
                      checks=[dict(id="static", status="passed")])
        report.update(changes)
        raw = json.dumps(report).encode()
        self.report_path.write_bytes(raw)
        self.plan["vapt"] = dict(report=str(self.report_path), sha256=hashlib.sha256(raw).hexdigest(),
                                 required=["static"])
        self.write_plan()

    def status(self):
        return self.load(acceptance_file=str(self.plan_path))["vapt"]["status"]

    def test_no_plan_and_remote_do_not_open_a_plan(self):
        with patch.object(gui, "bundled_checker", side_effect=AssertionError("unexpected checker")):
            self.assertEqual(self.load()["vapt"]["status"], "unknown")
            self.doc["source"] = "https://github.com/demo/repo/pull/1"
            self.assertEqual(self.load(acceptance_file=str(self.plan_path))["vapt"]["status"], "unknown")

    def test_explicit_plan_opt_out_and_report_lifecycle(self):
        self.write_plan()
        self.assertEqual(self.status(), "not_requested")
        self.pin_report()
        self.assertEqual(self.status(), "passed")
        self.file.write_text("value = 2\n")
        self.assertEqual(self.status(), "blocked")
        self.pin_report(expires_at="2000-01-01T00:00:00Z", checked_at="1999-01-01T00:00:00Z")
        self.assertEqual(self.status(), "expired")
        self.report_path.unlink()
        self.assertEqual(self.status(), "missing")
        self.pin_report()
        self.report_path.write_text("{}")
        self.assertEqual(self.status(), "blocked")

    def test_invalid_inputs_keep_changes_and_hide_private_data(self):
        for raw in ("{}", "null", '{"files":[],"files":[]}', json.dumps({**self.plan, "vapt": None}),
                    json.dumps({**self.plan, "files": ["../private"]}),
                    json.dumps({**self.plan, "files": [".env"]}),
                    json.dumps({**self.plan, "files": ["nested/.git/config"]})):
            with self.subTest(raw=raw):
                self.plan_path.write_text(raw)
                result = self.load(acceptance_file=str(self.plan_path))
                self.assertEqual(result["vapt"]["status"], "blocked")
                self.assertEqual(result["files"], self.doc["files"])
                self.assertNotIn(str(self.plan_path), json.dumps(result["vapt"]))
        self.write_plan()
        link = self.base / "linked-plan"
        link.symlink_to(self.plan_path)
        self.assertEqual(self.load(acceptance_file=str(link))["vapt"]["status"], "blocked")
        inside = self.root / "plan.json"
        inside.write_bytes(self.plan_path.read_bytes())
        self.assertEqual(self.load(acceptance_file=str(inside))["vapt"]["status"], "blocked")
        self.file.unlink()
        self.file.symlink_to(self.plan_path)
        self.assertEqual(self.status(), "blocked")

    def test_report_must_be_pinned_and_valid(self):
        for changes in (dict(files={}), dict(checks=[]),
                        dict(checks=[dict(id="static", status="failed")]),
                        dict(checks=[dict(id="static", status="passed")] * 2),
                        dict(checked_at="2999-01-01T00:00:00Z")):
            with self.subTest(changes=changes):
                self.pin_report(**changes)
                self.assertEqual(self.status(), "blocked")
        self.pin_report()
        target = self.base / "target"
        self.report_path.rename(target)
        self.report_path.symlink_to(target)
        self.assertEqual(self.status(), "blocked")

    def test_review_labels_and_local_security_feed(self):
        findings = [
            dict(severity="Should fix", location="app.py:1", problem="[security] Unsafe setting",
                 impact="Connection can be intercepted", fix="Enable verification"),
            dict(severity="Blocker", location="app.py:1", problem="[Functional] Lost work",
                 impact="Changes disappear", fix="Save changes"),
            dict(severity="Nit", location="app.py:1", problem="Legacy finding",
                 impact="Confusing output", fix="Clarify output"),
        ]
        def operator(args, cwd, prompt=""):
            if args == ["routes"]:
                return {"code-review": {"access": "read"}}
            self.assertIn("[Security]", args[args.index("--focus") + 1])
            return {"report": dict(verdict="REQUEST_CHANGES", findings=findings)}

        with patch.object(gui, "snapshot", return_value=self.doc), patch.object(gui, "operator", operator):
            result = gui.handle(dict(action="review", source=str(self.root), revision="revision", builder="codex"))
        self.assertEqual([f["kind"] for f in result["findings"]], ["Functional", "Security", "Functional"])
        self.assertEqual(result["findings"][1]["body"], "Unsafe setting\n\nConnection can be intercepted")
        self.assertEqual(result["findings"][0]["line"], 1)
        report = gui.security_report([dict(path="app.py", status="modified",
                                           patch="@@ -1 +1 @@\n-value = 0\n+requests.get(url, verify=False)")])
        self.assertEqual(report["status"], "blocked")
        self.assertEqual([(f["code"], f["severity"], f["kind"]) for f in report["findings"]],
                         [("SEC02", "Blocker", "Security")])
