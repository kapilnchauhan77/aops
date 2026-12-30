"""A real 100x model and real CLI, with simulated operators and no provider calls."""

import datetime
import hashlib
import itertools
import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest

from test_100x import ROOT, SOURCE
import test_auto_review as fixtures

CLI = ROOT / "bin/aops"
TASK = "Only paid orders can ship."
RULE = {
    "id": "paid",
    "property": TASK,
    "report": "verify/order.json",
    "model": "order workflow, total 3",
    "check": "inv:shipped-means-paid",
}
JOURNEY = {"id": "buy", "property": "A buyer can pay and receive the order."}


class ReleasePredicate(unittest.TestCase):
    def test_all_readiness_states(self):
        ready = runpy.run_path(str(CLI))["shipment_ready"]
        names = ("built", "approved", "scoped", "proven", "journey", "unchanged")
        approved = []
        for flags in itertools.product((False, True), repeat=len(names)):
            if ready(**dict(zip(names, flags))):
                approved.append(flags)
        self.assertEqual(approved, [(True, True, True, True, True, True)])

    def test_incomplete_reports(self):
        check = runpy.run_path(str(CLI))["_model_result"]
        ok = {"name": RULE["check"], "ok": True, "level": "exhaustive"}
        report = dict(
            model=RULE["model"],
            engine=2,
            assumptions=[],
            exhaustive=True,
            stoppedBy=[],
            states=3,
            transitions=2,
            checks=[ok],
        )
        self.assertTrue(check(report, RULE))
        for bad in (
            dict(model="other"),
            dict(exhaustive=False),
            dict(stoppedBy=["depth"]),
            dict(states=0),
            dict(transitions=True),
            dict(checks=[ok, ok]),
            dict(checks=[{**ok, "ok": False}]),
            dict(checks=[{**ok, "level": "sampled"}]),
            dict(checks=[{**ok, "name": "irrelevant"}]),
        ):
            self.assertFalse(check({**report, **bad}, RULE), bad)


@unittest.skipUnless(SOURCE, "Set AOPS_TEST_100X_CHECKOUT to a local pinned checkout")
class ReleaseFlow(unittest.TestCase):
    def call(self, *args, code=0, **kw):
        p = subprocess.run(
            [sys.executable, CLI, *args],
            cwd=self.project,
            env={**self.fixture.env, **kw},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(p.returncode, code, (p.stdout + p.stderr)[-1200:])
        return p.stdout

    def setUp(self):
        fx = self.fixture = fixtures.ReviewFlow()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.project = fx.cwd
        self.spec = fx.root / "acceptance.json"
        self.brief = fx.root / "task.txt"
        self.brief.write_text(TASK)
        self.plan = dict(
            task_sha256=hashlib.sha256(TASK.encode()).hexdigest(),
            files=["orders.mjs"],
            requirements=[RULE],
            journey=JOURNEY,
        )
        self.spec.write_text(json.dumps(self.plan))
        subprocess.run(["git", "init", "-q"], cwd=self.project, env=fx.env, check=True)
        self.call("tools", "100x", "setup", "--from-checkout", str(Path(SOURCE).resolve()))
        template = (fx.home / "tools/vendor/100x/skills/100x/assets/property-checker.mjs").read_text()
        start, end = template.index("function pay("), template.index("// ---- The model.")
        self.source = self.project / "orders.mjs"
        self.good = template[start:end] + "\nexport {pay, ship, deliver, cancel, refund};\n"
        self.source.write_text(self.good)
        check = self.project / "verify"
        check.mkdir(exist_ok=True)
        (check / "model.mjs").write_text(
            template[:start]
            + "import {pay, ship, deliver, cancel, refund} from '../orders.mjs';\n"
            + template[end:]
        )
        report = subprocess.check_output(["node", "verify/model.mjs", "--json"], cwd=self.project, env=fx.env)
        (check / "order.json").write_bytes(report)
        (check / "buy.mjs").write_text("""
import {pay, ship, deliver} from '../orders.mjs';
import assert from 'node:assert/strict';
const order = {total:3, status:'open', paid:0, refunded:0};
assert.throws(() => ship(order));
const pending = pay(order, 1);
assert.throws(() => ship(pending));
assert.equal(deliver(ship(pay(pending, 2))).status, 'delivered');
""")
        edit = dict(
            file="orders.mjs",
            find="if (state.status !== 'paid')",
            replace="if (false)",
            why="Let unpaid orders ship",
        )
        (check / "edits.json").write_text(json.dumps([edit]))
        for rule, level, test, extra in (
            (RULE, "exhaustive", "model", ",verify/order.json"),
            (JOURNEY, "sampled", "buy", ""),
        ):
            path = "verify/" + test + ".mjs"
            self.call(
                "tools",
                "verify",
                "add",
                rule["id"],
                "--kind",
                "invariant" if test == "model" else "postcondition",
                "--property",
                rule["property"],
                "--covers",
                "orders.mjs," + path + extra,
                "--command",
                "node " + path,
                "--level",
                level,
            )
            self.call("tools", "verify", "mutate", rule["id"], "--edits", "verify/edits.json", "--min", "100")
        self.call("tools", "verify", "run")
        for rule, name in [(RULE, "model"), (JOURNEY, "buy")]:
            script = f"verify/{name}.mjs"
            settings = dict(
                script=script, sha256=hashlib.sha256((self.project / script).read_bytes()).hexdigest()
            )
            if name == "model":
                self.plan["requirements"] = [{**rule, **settings}]
            else:
                self.plan["journey"] = {**rule, **settings}
        self.spec.write_text(json.dumps(self.plan))

    def check(self, code=0, **env):
        s = self.call(
            "ship-check",
            "--prompt-file",
            str(self.brief),
            "--acceptance-file",
            str(self.spec),
            "--json",
            code=code,
            **env,
        )
        return json.loads(s) if code in (0, 4) else s

    def test_current_model_wrong_task_and_drift(self):
        result = self.check()
        self.assertTrue(result["evidence_ready"])
        self.assertTrue(result["replayed"])
        script = self.project / "verify/buy.mjs"
        saved = script.read_bytes()
        script.write_text("process.exit(0);")
        self.check(2)
        script.write_bytes(saved)
        # A fabricated report is still caught after the builder refreshes its ledger.
        report = self.project / RULE["report"]
        original = report.read_bytes()
        report.write_text(json.dumps({**json.loads(original), "states": 123456}))

        def refresh():
            self.call("tools", "verify", "run", "paid")
            self.call("tools", "verify", "sync", "paid", "--note", "Rechecked the updated model output")

        refresh()
        self.assertFalse(self.check(4)["replayed"])
        report.write_bytes(original)
        refresh()
        self.brief.write_text("Refund failed orders.")
        self.check(2)
        self.brief.write_text(TASK)
        self.check(2, AOPS_NO_TOOLS="1")
        self.check(2, AOPS_DEPTH="1")
        for change in ({"property": "A different requirement."}, {"check": "inv:not-checked"}):
            self.spec.write_text(
                json.dumps({**self.plan, "requirements": [{**self.plan["requirements"][0], **change}]})
            )
            self.assertFalse(self.check(4)["evidence_ready"])
        self.spec.write_text(json.dumps(self.plan))
        red = self.project / "verify/red/buy.txt"
        content = red.read_bytes()
        red.write_text("A manual note cannot replace the failing example.")
        self.assertFalse(self.check(4)["journey"])
        red.write_bytes(content)
        report = self.project / RULE["report"]
        report.write_bytes(report.read_bytes() + b" ")
        self.assertFalse(self.check(4)["proven"])
        report.write_bytes(report.read_bytes()[:-1])
        self.source.write_text(self.good + "\n")
        self.assertFalse(self.check(4)["evidence_ready"])

    def configured_builder(self):
        fx = self.fixture
        (fx.root / "fixed").write_text(self.good)
        worker = fx.root / "codex"
        worker.write_text(
            worker.read_text().replace(
                'target.write_text("amount = 0\\n")',
                'Path("orders.mjs").write_text((root / "fixed").read_text())',
            )
        )
        return worker

    def test_security_and_requested_assessment(self):
        fx = self.fixture
        self.configured_builder()
        report = fx.root / "external-assessment.json"
        now = datetime.datetime.now(datetime.timezone.utc)

        def pin(expiry):
            report.write_text(json.dumps({
                "version": 1,
                "checked_at": (now - datetime.timedelta(hours=1)).isoformat(),
                "expires_at": expiry.isoformat(),
                "files": {"orders.mjs": hashlib.sha256(self.good.encode()).hexdigest()},
                "checks": [{"id": "access-control", "status": "passed"}],
            }))
            request = dict(report=str(report), sha256=hashlib.sha256(report.read_bytes()).hexdigest(),
                           required=["access-control"])
            self.spec.write_text(json.dumps({**self.plan, "vapt": request}))

        def routed(code):
            fx.reset()
            self.source.write_text("broken")
            result = fx.run_task("--acceptance-file", str(self.spec), prompt=TASK, case="nit", code=code)
            self.assertEqual(result["review"]["status"], "approved")
            self.assertEqual([call[1] for call in fx.calls()], ["build", "review"])
            # A failure must not copy operator prompts or report details into verification logs.
            calls = str(fx.calls())
            self.assertFalse(report.name in calls or report.name in str(result),
                             "AOPS disclosed the private report name.")
            self.assertFalse("access-control" in calls, "AOPS disclosed the assessment checklist.")
            return result["shipment"]

        pin(now + datetime.timedelta(hours=1))
        clean = routed(0)
        self.assertTrue(clean["ready"])
        self.assertEqual(clean["vapt"]["status"], "passed")
        pin(now - datetime.timedelta(minutes=1))
        expired = routed(4)
        self.assertFalse(expired["ready"])
        self.assertEqual(expired["vapt"]["status"], "blocked")
        self.assertFalse(expired["replayed"])

        # The order journey still passes with this inert option in the deliverable.
        self.spec.write_text(json.dumps(self.plan))
        source = self.good + "\nconst options = {rejectUnauthorized: false};\n"
        self.source.write_text(source)
        (fx.root / "fixed").write_text(source)
        for key in (RULE["id"], JOURNEY["id"]):
            self.call("tools", "verify", "run", key)
            self.call("tools", "verify", "sync", key, "--note", "Order state and payment journey still hold.")
        proof = self.check(4)
        self.assertFalse(proof["evidence_ready"])
        self.assertEqual(proof["vapt"]["status"], "not_requested")
        self.assertEqual(proof["security"]["findings"][0]["code"], "SEC02")
        self.assertFalse(routed(4)["ready"])

    def test_routed_release_and_no_replay(self):
        fx = self.fixture
        worker = self.configured_builder()
        self.source.write_text("broken")
        args = ("--acceptance-file", str(self.spec))
        result = fx.run_task(*args, prompt=TASK, case="nit")
        self.assertTrue(result["shipment"]["ready"], result)
        self.assertIn("assert.throws", fx.calls()[-1][2])
        self.assertIn("inv:shipped-means-paid", fx.calls()[-1][2])
        self.assertEqual([c[1] for c in fx.calls()], ["build", "review"])
        fx.reset()
        self.source.write_text("broken")
        self.spec.write_text(
            json.dumps(
                {**self.plan, "requirements": [{**self.plan["requirements"][0], "check": "inv:other"}]}
            )
        )
        result = fx.run_task(*args, prompt=TASK, case="nit", code=4)
        self.assertEqual(result["outcome"], "verification_required")
        self.assertFalse(result["shipment"]["ready"])
        self.assertEqual([c[1] for c in fx.calls()], ["build", "review"])
        fx.reset()
        normal = fx.run_task(case="none", prompt="Inspect this code.")
        self.assertFalse(normal["shipment"]["ready"])
        fx.reset()
        self.source.write_text("broken")
        self.spec.write_text(json.dumps(self.plan))
        worker.write_text(
            worker.read_text().replace(
                'print("private builder reasoning")',
                """Path("verify/buy.mjs").write_text("process.exit(0);")
        print("private builder reasoning")""",
            )
        )
        result = fx.run_task(*args, prompt=TASK, case="nit", code=4)
        self.assertFalse(result["shipment"]["ready"])
        self.assertFalse(result["shipment"]["replayed"])
        self.assertIn("Approved model or journey script changed", result["reason"])
        self.assertEqual([c[1] for c in fx.calls()], ["build"])
