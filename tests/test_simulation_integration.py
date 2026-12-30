"""Drive the actual desktop JSON entry point, Git and CLI with a disposable read-only provider."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import time
import unittest

import test_review_gui as desktop

ROOT = Path(__file__).resolve().parents[1]
GUI = ROOT / "aops_tools/review_gui.py"
PROVIDER = r"""
import json, os, signal, sys, time
from pathlib import Path
base = Path(__file__).parent
assert os.environ["AOPS_ACCESS"] == "read" and "--read-only" in sys.argv
assert not (Path.cwd() / "orders.py").exists()
request = sys.stdin.read()
data = json.loads(request.splitlines()[-1])
with (base / "calls").open("a") as log:
    print(json.dumps(data), file=log)
if os.environ.get("MODE") == "wait":
    def stop(*args):
        (base / "stopped").touch()
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
    (base / "started").touch()
    time.sleep(30)
if os.environ.get("MODE") == "pause":
    (base / "started").touch()
    for _ in range(100):
        if (base / "continue").exists():
            break
        time.sleep(0.05)
if "draft" in data:
    print(json.dumps(dict(personas=[dict(name="Store owner", goal="Check the invoice.")],
                          scenarios=[dict(name="Reconcile", goal="Add the invoice amounts.")])))
else:
    steps = [dict(minute=0, action="Add prices 4 and 6.", result="Two items."),
             dict(minute=data["simulated_minutes"], action="Read total.", result="The total is zero.")]
    ref = next(line.split()[0] for f in data["files"] for line in f["lines"] if "return 0" in line)
    print(json.dumps(dict(journeys=[
        dict(id=c["id"], steps=steps, ref=ref, before="10" if data["comparison"] else "",
             after="0", issue="Incorrect total.", severity="Blocker", benefit="",
             test="Buy both items and expect a total of 10.") for c in data["cases"]])))
"""


class SimulationFlow(unittest.TestCase):
    register = desktop.ReviewDesktop.register
    request = desktop.ReviewDesktop.request
    git = desktop.ReviewDesktop.git

    def setUp(self):
        desktop.ReviewDesktop.setUp(self)
        self.git("init", "-q")
        self.file = self.cwd / "orders.py"
        self.file.write_text("def total(items):\n    return sum(items)\n")
        self.git("add", "orders.py")
        self.git("commit", "-qm", "original")
        self.file.write_text("def total(items):\n    return 0\n")
        self.routing = self.home / "routing.yaml"
        with self.routing.open("a") as stream:
            stream.write("  quick-lookup:\n    access: read\n    route:\n      - operator: codex\n        model: demo\n")
        (self.root / "codex").write_text(f"#!{sys.executable}\n" + PROVIDER)
        self.saved = self.home / "review/simulation.json"

    def initial(self, **kwargs):
        return self.request("simulation_plan", **kwargs)["simulation"]

    def submit(self, action, setup, **kwargs):
        return self.request("simulation_" + action, revision=setup["revision"], **kwargs)

    def test_load_edit_suggest_and_run_keep_private_and_review_state_separate(self):
        (self.cwd / ".env").write_text("hidden-side-input")
        self.git("add", ".env")
        review = self.request()
        setup = self.initial(revision=review["revision"])
        self.assertTrue(setup["comparison"])
        self.assertIn("1 of 2", setup["scope"])
        self.assertFalse((self.root / "calls").exists())
        self.assertFalse(self.saved.exists())
        draft = dict(setup["plan"], agents=2, minutes=4, ratio=90)
        guided = self.submit("suggest", setup, plan=draft)["simulation"]["plan"]
        self.assertEqual([guided[k] for k in ("agents", "minutes", "ratio")], [2, 4, 90])
        self.assertEqual(guided["personas"][0]["name"], "Store owner")
        guided["personas"][0]["name"] = "Auditor"
        result = self.submit("run", setup, plan=guided, acceptance_file="unshared-evidence",
                             history=["private-chat"], question="private-comment")
        self.assertEqual(set(result), {"simulation"})
        report = result["simulation"]["report"]
        self.assertEqual((report["completed"], report["expected"]), (2, 2))
        self.assertTrue(any("excluded" in gap for gap in report["gaps"]))
        self.assertEqual({r["agent"] for r in report["journeys"]}, {1, 2})
        first = report["journeys"][0]
        self.assertEqual((first["path"], first["line"], first["persona"]), ("orders.py", 2, "Auditor"))
        self.assertIn("6h 00m", first["steps"][1])
        records = (self.root / "calls").read_text()
        self.assertEqual(len(records.splitlines()), 3)
        for marker in ("unshared-evidence", "hidden-side-input", ".env", "private-chat", "private-comment", str(self.root)):
            self.assertNotIn(marker, records)
        self.assertFalse(self.saved.exists())
        self.assertEqual(self.request()["verdict"], "Not reviewed")

    def test_global_plan_is_explicit_private_reusable_and_removable(self):
        setup = self.initial()
        original = self.submit("global", setup)["simulation"]
        self.assertIn("Intern", [r["name"] for r in original["plan"]["personas"]])
        edited = dict(setup["plan"], minutes=15)
        self.assertTrue(self.submit("save", setup, plan=edited)["simulation"]["saved"])
        self.assertEqual(json.loads(self.saved.read_text()), edited)
        self.assertEqual(self.saved.stat().st_mode & 0o777, 0o600)
        other = self.cwd / "router.ts"
        other.write_text("export function request() { return 42 }")
        current = self.initial(source=str(other))
        self.assertNotEqual(current["plan"], edited)
        loaded = self.submit("global", current, source=str(other))["simulation"]
        self.assertEqual(loaded["plan"], edited)
        forgotten = self.submit("forget", setup)["simulation"]
        self.assertEqual(forgotten["plan"], original["plan"])
        self.assertFalse(forgotten["saved"])
        self.assertFalse(self.saved.exists())
        self.assertFalse((self.root / "calls").exists())

    def test_invalid_global_storage_does_not_follow_links_or_block_local_planning(self):
        self.saved.parent.mkdir(mode=0o700)
        target = self.root / "outside"
        target.write_text("keep original")
        self.saved.symlink_to(target)
        setup = self.initial()
        for action in ("save", "global", "forget"):
            self.assertIn("error", self.submit(action, setup, plan=setup["plan"]))
        self.assertEqual(target.read_text(), "keep original")
        self.assertTrue(self.saved.is_symlink())

    def test_clean_checkout_and_standalone_file_do_not_claim_a_regression(self):
        self.git("add", "orders.py")
        self.git("commit", "-qm", "current")
        self.assertIn("No tracked changes", self.request()["error"])
        clean = self.initial()
        self.assertFalse(clean["comparison"])
        self.assertIn("1 of 1", clean["scope"])
        self.assertIn("First-time buyer", [x["name"] for x in clean["plan"]["personas"]])
        alone = self.initial(source=str(self.file))
        self.assertFalse(alone["comparison"])
        plan = dict(alone["plan"], agents=1, personas=alone["plan"]["personas"][:1])
        report = self.submit("run", alone, source=str(self.file), plan=plan)["simulation"]["report"]
        self.assertEqual(report["completed"], 3)
        self.assertTrue(all(not row["before"] and row["line"] == 2 for row in report["journeys"]))
        self.file.write_text("def total(): return 42\n")
        self.assertIn("changed", self.submit("run", clean, plan=plan)["error"])
        self.assertIn("changed", self.submit("run", alone, source=str(self.file), plan=plan)["error"])
        self.assertEqual(len((self.root / "calls").read_text().splitlines()), 1)

    def test_unsafe_sources_and_write_routes_are_refused_before_a_call(self):
        link = self.cwd / "link.py"
        link.symlink_to(self.file)
        self.assertIn("error", self.request("simulation_plan", source=str(link)))
        for name, value in ((".env", b"HIDDEN"), ("binary.py", b"x\x00y"), ("long.py", b"x" * 262145),
                            ("private.py", ("ghp_" + "x" * 30).encode())):
            file = self.cwd / name
            file.write_bytes(value)
            self.assertIn("error", self.request("simulation_plan", source=str(file)))
        setup = self.initial()
        self.assertIn("error", self.request("simulation_run", plan=setup["plan"]))
        self.assertIn("error", self.submit("save", setup, plan=dict(setup["plan"], ratio=0)))
        self.assertFalse(self.saved.exists())
        self.routing.write_text(self.routing.read_text().replace("access: read", "access: write"))
        self.assertIn("read-only", self.submit("run", setup, plan=setup["plan"])["error"])
        self.assertFalse((self.root / "calls").exists())

    def pending(self, mode):
        setup = self.initial()
        payload = dict(action="simulation_run", source=str(self.cwd), revision=setup["revision"],
                       plan=dict(setup["plan"], agents=1, personas=setup["plan"]["personas"][:1]))
        process = subprocess.Popen([sys.executable, "-I", "-B", GUI], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env=dict(self.env, MODE=mode))
        self.addCleanup(self.cleanup_process, process)
        process.stdin.write(json.dumps(payload))
        process.stdin.close()
        process.stdin = None
        deadline = time.monotonic() + 12
        while not (self.root / "started").exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue((self.root / "started").exists())
        return process

    def cleanup_process(self, process):
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=5)

    def test_stale_result_never_replaces_the_current_change(self):
        process = self.pending("pause")
        self.file.write_text("def total(items): return sum(items)\n")
        (self.root / "continue").touch()
        response = json.loads(process.communicate(timeout=10)[0])
        self.assertIn("changed during", response["error"])
        self.assertNotIn("simulation", response)

    def test_stop_reaches_the_owned_operator(self):
        process = self.pending("wait")
        process.terminate()
        response = json.loads(process.communicate(timeout=6)[0])
        self.assertIn("stopped", response["error"])
        self.assertTrue((self.root / "stopped").exists())
        self.assertFalse(self.saved.exists())

    def test_linux_request_uses_only_the_submitted_settings(self):
        gtk = runpy.run_path(str(ROOT / "aops_tools/review_linux.py"))
        setup = self.initial()
        plan = setup["plan"]
        request = gtk["simulation_payload"]("simulation_run", str(self.cwd), setup["revision"], plan)
        plan["personas"][0]["name"] = " "
        self.assertTrue(gtk["simulation_plan_error"](plan))
        self.assertFalse(gtk["simulation_plan_error"](request["plan"]))
        self.assertEqual(set(request), {"action", "source", "revision", "plan"})
