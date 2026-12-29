import datetime
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/aops"


class SecurityChecks(unittest.TestCase):
    def setUp(self):
        self.checks = runpy.run_path(str(ROOT / "aops_tools/security_checks.py"))

    def test_patch_findings_and_locations(self):
        rows = [
            {"path": "app.py", "status": "modified", "patch": "@@ -3,2 +7,3 @@\n context\n-old\n+client.get(url, verify=False)\n+SESSION_COOKIE_SECURE = False\n"},
            {"path": ".github/workflows/build.yml", "status": "modified", "patch": "@@ -0,0 +1 @@\n+permissions: write-all\n"},
            {"path": "guide.md", "status": "modified", "patch": "@@ -0,0 +1 @@\n+client.get(url, verify=False)\n"},
        ]
        report = self.checks["inspect_patches"](rows)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual([(f["code"], f["line"]) for f in report["findings"]],
                         [("SEC02", 8), ("SEC03", 9), ("SEC04", 1)])
        self.assertEqual((report["checked"], report["total"]), (3, 3))

    def test_hidden_missing_and_credentials(self):
        marker = "synthetic-fixture-value"
        rows = [{"path": "hidden.py", "status": "hidden", "patch": ""},
                {"path": "unknown.py", "status": "modified", "patch": ""},
                {"path": "app.py", "status": "modified",
                 "patch": f'@@ -0,0 +11 @@\n+api_key = "{marker}"\n'}]
        report = self.checks["inspect_patches"](rows)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual([f["code"] for f in report["findings"]], ["SEC01", "SEC01"])
        self.assertNotIn(marker, json.dumps(report))
        self.assertEqual(self.checks["inspect_patches"]([rows[1]])["status"], "incomplete")
        truncated = {"path": "app.py", "status": "modified", "patch": "@@ -0,0 +1,2 @@\n+value = 1\n"}
        self.assertEqual(self.checks["inspect_patches"]([truncated])["status"], "incomplete")
        self.assertEqual(self.checks["inspect_release"]({})["status"], "incomplete")

    def test_release_ignores_docs_and_comments(self):
        report = self.checks["inspect_release"]({
            "app.py": b'# client.get(url, verify=False)\n"""\nclient.get(url, verify=False)\n"""\n'
                      b'v = 1 # client.get(url, verify=False)\nSESSION_COOKIE_SECURE = True\n',
            "guide.md": b"rejectUnauthorized: false\n",
            "app.js": b"const options = {rejectUnauthorized: false};\n",
            "config.yml": b"cookie:\n  secure: false\nother:\n  secure: false\n",
        })
        self.assertEqual([(f["code"], f["path"]) for f in report["findings"]],
                         [("SEC02", "app.js"), ("SEC03", "config.yml")])
        self.assertFalse(self.checks["sensitive"]("app.py", 'password = os.getenv("PASSWORD")'))

    def test_vapt_pin_and_release_gate(self):
        cli = runpy.run_path(str(CLI))
        evidence = cli["_vapt_evidence"]
        validate = cli["_vapt_plan"]
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            root = base / "project"
            root.mkdir()
            report_path = base / "assessment.json"
            files = {"app.py": b"value = 1\n"}
            now = datetime.datetime.now(datetime.timezone.utc)
            report = dict(version=1, checked_at=(now - datetime.timedelta(minutes=1)).isoformat(),
                          expires_at=(now + datetime.timedelta(minutes=1)).isoformat(),
                          files={p: hashlib.sha256(b).hexdigest() for p, b in files.items()},
                          checks=[dict(id="static", status="passed")])
            def pin(data):
                report_path.write_text(json.dumps(data))
                return dict(report=str(report_path), sha256=hashlib.sha256(report_path.read_bytes()).hexdigest(),
                            required=["static"])
            request = pin(report)
            validate(request, root)
            self.assertEqual(evidence(None, files)["status"], "not_requested")
            self.assertEqual(evidence(request, files)["status"], "passed")
            self.assertEqual(evidence(request, {"app.py": b"value = 2\n"})["status"], "blocked")
            for change in (
                {"expires_at": (now - datetime.timedelta(seconds=1)).isoformat()},
                {"checked_at": (now + datetime.timedelta(seconds=30)).isoformat()},
                {"checks": [dict(id="other", status="passed")]},
                {"checks": [dict(id="static", status="skipped")]},
                {"checks": [dict(id="static", status="passed"), dict(id="other", status="failed")]},
                {"checks": [dict(id="static", status="passed")] * 2},
                {"checks": []},
                {"files": {}},
            ):
                result = evidence(pin({**report, **change}), files)
                self.assertEqual(result["status"], "blocked")
                self.assertNotIn(str(report_path), json.dumps(result))
            request = pin(report)
            # The same valid fields written with different bytes do not match the approved digest.
            report_path.write_text(json.dumps(report, indent=2))
            self.assertEqual(evidence(request, files)["status"], "blocked")
            report_path.unlink()
            self.assertEqual(evidence(request, files)["status"], "blocked")
            target = base / "linked.json"
            target.write_text(json.dumps(report))
            report_path.symlink_to(target)
            self.assertEqual(evidence(request, files)["status"], "blocked")
            with self.assertRaises(ValueError):
                validate({**request, "required": ["static", "static"]}, root)
            with self.assertRaises(ValueError):
                validate({**request, "report": str(root / "report.json")}, root)

    def test_shipment_requires_security_and_requested_vapt(self):
        cli = runpy.run_path(str(CLI))
        record = cli["record_shipment"]
        class Scope:
            root = Path(".")
            approved = "same"
        plan = {"files": ["app.py"]}
        for security, vapt, ready in (("passed", "not_requested", True), ("passed", "passed", True),
                                      ("blocked", "not_requested", False), ("incomplete", "passed", False),
                                      ("passed", "blocked", False)):
            result = dict(proven=True, journey=True, unchanged=True, security={"status": security},
                          vapt={"status": vapt})
            out = dict(ok=True, answer="Done", review=dict(status="approved", rounds=[dict(files=["app.py"])]))
            with patch.dict(record.__globals__, check_acceptance=lambda *_: result,
                            review_inventory=lambda *_: "same"):
                record(out, Scope(), plan, "task")
            self.assertEqual(out["shipment"]["ready"], ready)

    def test_evidence_uses_pinned_bytes_and_rechecks_report(self):
        cli = runpy.run_path(str(CLI))
        assess = cli["acceptance_evidence"]
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            root = base / "project"
            (root / "verify").mkdir(parents=True)
            source = root / "app.py"
            source.write_text("value = 1\n")
            model = dict(engine=2, exhaustive=True, model="orders", stoppedBy=[], states=2,
                         transitions=1, assumptions=[], checks=[dict(name="inv", ok=True, level="exhaustive")])
            (root / "verify/model.json").write_text(json.dumps(model))
            rule = dict(id="rule", property="Rule", report="verify/model.json", model="orders",
                        check="inv", script="verify/model.mjs")
            journey = dict(id="journey", property="Journey", script="verify/journey.mjs")
            plan = dict(files=["app.py"], requirements=[rule], journey=journey, task_sha256="task")
            details = {}
            for row in (rule, journey):
                details[row["id"]] = dict(current=True, covers=[row["script"], "verify/model.json"],
                    property=row["property"], level="exhaustive",
                    command_digest=hashlib.sha256(("node " + row["script"]).encode()).hexdigest())
            scope = dict(file="app.py", ok=True, rules=[dict(id="rule"), dict(id="journey")])
            data = dict(manual=[], older=[], waived=[], scope=[scope], details=details)
            engine = SimpleNamespace(proof_available=lambda _: True, inspect_scope=lambda *a, **k: data)
            report_path = base / "assessment.json"
            now = datetime.datetime.now(datetime.timezone.utc)
            report = dict(version=1, checked_at=(now - datetime.timedelta(minutes=1)).isoformat(),
                          expires_at=(now + datetime.timedelta(minutes=1)).isoformat(),
                          files={"app.py": hashlib.sha256(source.read_bytes()).hexdigest()},
                          checks=[dict(id="static", status="passed")])
            report_path.write_text(json.dumps(report))
            plan["vapt"] = dict(report=str(report_path), sha256=hashlib.sha256(report_path.read_bytes()).hexdigest(),
                                required=["static"])
            with patch.dict(assess.__globals__, engineer_tools=lambda: (None, engine, None),
                            _approved_sources=lambda *a: {},
                            _replay_proofs=lambda *a: {"verify/model.mjs": model}):
                result = assess(root, plan)
                self.assertTrue(result["proven"] and result["unchanged"])
                self.assertEqual(result["vapt"]["status"], "passed")
                source.write_text("value = 2\n")
                self.assertEqual(assess(root, plan)["vapt"]["status"], "blocked")
                source.write_text("client.get(url, verify=False)\n")
                result = assess(root, {k: v for k, v in plan.items() if k != "vapt"})
                self.assertEqual(result["security"]["status"], "blocked")
                self.assertFalse(result["proven"])
                source.write_text("value = 1\n")
                unavailable = Mock(side_effect=ValueError("security checks unavailable"))
                with patch.dict(assess.__globals__, _security_checks=unavailable):
                    result = cli["check_acceptance"](root, plan)
                    self.assertFalse(result["proven"])
                    self.assertFalse(result["replayed"])
                    self.assertEqual(result["security"]["status"], "incomplete")

                def replay(*args):
                    report_path.write_text("{}")
                    return {"verify/model.mjs": model}
                with patch.dict(assess.__globals__, _replay_proofs=replay):
                    self.assertEqual(assess(root, plan)["vapt"]["status"], "blocked")

    def test_cli_safe_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "safe.py").write_text("value = 1\n")
            (root / "binary").write_bytes(b"abc\0def")
            (root / "link").symlink_to(root / "safe.py")
            (root / "other.py").write_text("value = 2\n")
            command = [sys.executable, str(CLI), "security-check", "--cwd", folder, "--json"]

            def call(*paths):
                args = [arg for path in paths for arg in ("--path", path)]
                p = subprocess.run([*command, *args], capture_output=True, text=True)
                return p.returncode, json.loads(p.stdout)

            names = ("safe.py", "other.py")
            code, report = call(*names)
            self.assertEqual(code, 0)
            self.assertEqual(report["sha256"], {
                name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in names
            })
            bad = subprocess.run([*command, "--path", "safe.py", "--unexpected", "private-marker"],
                                 capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)
            self.assertNotIn("private-marker", bad.stderr + bad.stdout)
            self.assertIn("security-check --help", bad.stderr)
            private_name = "password=" + "synthetic" + "62868244"
            (root / private_name).write_text("value = 1\n")
            code, report = call(private_name)
            self.assertEqual(code, 4)
            self.assertNotIn(private_name, json.dumps(report))
            self.assertNotIn("sha256", report)
            for path in ("link", "binary", "missing", "../outside", "."):
                with self.subTest(path=path):
                    code, report = call(path)
                    self.assertEqual(code, 4)
                    self.assertEqual(report["status"], "incomplete")


class SecurityRegressions(unittest.TestCase):
    def setUp(self):
        self.checks = runpy.run_path(str(ROOT / "aops_tools/security_checks.py"))

    def test_multiline_bare_assignments(self):
        key = "api" + "_key"
        value = "synthetic" + "123456789"
        for prefix in (" ", "-", "+"):
            with self.subTest(prefix=prefix):
                patch_text = f"@@ -1,3 +1,3 @@\n {key} = example123456789\n{prefix}{key} = {value}\n other = 1"
                self.assertTrue(self.checks["sensitive"]("", patch_text))
        for control in ("example123456789", "${SYNTHETIC_VALUE}", "os.getenv('VALUE')"):
            self.assertFalse(self.checks["sensitive"]("", f" {key} = {control}\n other = 1"))

    def test_patch_uses_context_without_reporting_old_lines(self):
        patch_text = "@@ -10,4 +10,4 @@\n cookie:\n-  secure: true\n+  secure: false\n other:\n   secure: false"
        report = self.checks["inspect_patches"]([dict(path="config.yml", status="modified", patch=patch_text)])
        self.assertEqual([(f["code"], f["line"]) for f in report["findings"]], [("SEC03", 11)])
        self.assertEqual(report["checked"], 1)

    def test_release_hides_gui_credentials(self):
        token = "sk-" + "proj-" + "a" * 20
        filename = "credentials" + ".fixture"
        report = self.checks["inspect_release"]({"notes.txt": token.encode(), filename: b"safe"})
        self.assertEqual([f["code"] for f in report["findings"]], ["SEC01", "SEC01"])
        self.assertEqual(report["findings"][1]["path"], "[hidden]")
        hidden = self.checks["inspect_release"]({token: b"safe"})
        self.assertNotIn(token, json.dumps(hidden))
        self.assertEqual(hidden["status"], "blocked")
        for prefix in ("gh" + "p_", "github" + "_pat_"):
            candidate = "prefix" + prefix + "a-" * 10
            report = self.checks["inspect_release"]({"notes.txt": candidate.encode()})
            self.assertEqual(report["status"], "blocked")

    def test_quoted_tls_keys_and_comments(self):
        key = "reject" + "Unauthorized"
        source = f'// "{key}": false\nconst options = {{"{key}": false}};\n'
        report = self.checks["inspect_release"]({"app.ts": source.encode()})
        self.assertEqual([(f["code"], f["line"]) for f in report["findings"]], [("SEC02", 2)])

    def test_template_help_text_and_active_settings(self):
        source = (
            "const help = `\n"
            "  rejectUnauthorized: false\n"
            "`; const opts = {rejectUnauthorized: false};\n"
            "const message = `example ${({rejectUnauthorized: false}).value}\n"
            "  rejectUnauthorized: false\n"
            "`; const next = {rejectUnauthorized: false};\n"
        )
        report = self.checks["inspect_release"]({"app.ts": source.encode()})
        self.assertEqual([(f["code"], f["line"]) for f in report["findings"]],
                         [("SEC02", 3), ("SEC02", 4), ("SEC02", 6)])
        help_only = b"const help = `\nrejectUnauthorized: false\n`;\n"
        self.assertEqual(self.checks["inspect_release"]({"app.js": help_only})["status"], "passed")

    def test_patch_template_text_keeps_active_and_credential_findings(self):
        token = "gh" + "p_" + "a" * 20
        patch_text = (
            "@@ -0,0 +20,6 @@\n"
            "+const help = `\n"
            "+rejectUnauthorized: false\n"
            "+${({rejectUnauthorized: false}).value}\n"
            f"+{token}\n"
            "+`; const opts = {rejectUnauthorized: false};\n"
            "+const next = {rejectUnauthorized: false};\n"
        )
        report = self.checks["inspect_patches"]([dict(path="app.js", patch=patch_text)])
        self.assertEqual([(f["code"], f["line"]) for f in report["findings"]],
                         [("SEC01", 23), ("SEC02", 22), ("SEC02", 24), ("SEC02", 25)])

    def test_nested_templates_and_ambiguous_regex_backticks(self):
        nested = "const text = `outer ${`inner ${({rejectUnauthorized: false}).value}`} tail`;\n"
        ambiguous = "const pattern = /\u0060/; const opts = {rejectUnauthorized: false}; const msg = `ok`;\n"
        report = self.checks["inspect_release"]({"nested.mjs": nested.encode(), "regex.mjs": ambiguous.encode()})
        self.assertEqual([(f["code"], f["line"]) for f in report["findings"]],
                         [("SEC02", 1), ("SEC02", 1)])

    def test_division_before_multiline_help_template(self):
        source = b"const n = 10 / 2; const help = `\nrejectUnauthorized: false\n`;\n"
        self.assertEqual(self.checks["inspect_release"]({"app.js": source})["status"], "passed")

    def test_regex_in_multiline_template_interpolation(self):
        source = (
            r"const message = `value ${/\}/.test(value) &&" "\n"
            "  https.get(url, {rejectUnauthorized: false})}\n"
            "  rejectUnauthorized: false\n"
            "`;\n"
        )
        patch_text = "@@ -0,0 +20,4 @@\n" + "".join(f"+{line}\n" for line in source.splitlines())
        release = self.checks["inspect_release"]({"app.js": source.encode()})
        patch = self.checks["inspect_patches"]([dict(path="app.js", patch=patch_text)])
        self.assertEqual([(f["code"], f["line"]) for f in release["findings"]], [("SEC02", 2)])
        self.assertEqual([(f["code"], f["line"]) for f in patch["findings"]], [("SEC02", 21)])

    def test_closed_template_stays_masked_when_another_is_incomplete(self):
        source = b"const help = `\nrejectUnauthorized: false\n`;\nconst partial = `\nconst opts = {rejectUnauthorized: false};"
        report = self.checks["inspect_release"]({"app.js": source})
        self.assertEqual([(f["code"], f["line"]) for f in report["findings"]], [("SEC02", 5)])

    def test_regex_quote_cannot_swallow_a_later_template(self):
        source = b'const quote = /"/;\nconst help = `\nrejectUnauthorized: false\n`;\nconst label = "done";'
        self.assertEqual(self.checks["inspect_release"]({"app.ts": source})["status"], "passed")

    def test_unfinished_patch_template_keeps_closed_comments_hidden(self):
        patch_text = (
            "@@ -0,0 +12,5 @@\n"
            "+/* example\n"
            "+rejectUnauthorized: false\n"
            "+*/\n"
            "+const help = `unfinished\n"
            "+const opts = {rejectUnauthorized: false};\n"
        )
        report = self.checks["inspect_patches"]([dict(path="app.js", patch=patch_text)])
        self.assertEqual([(f["code"], f["line"]) for f in report["findings"]], [("SEC02", 16)])


if __name__ == "__main__":
    unittest.main()
