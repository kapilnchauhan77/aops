"""Differential proof selection, using the actual 100x engine when available."""
import csv
import fcntl
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import unittest

import test_100x as toolkit


DELTA = runpy.run_path(str(toolkit.ROOT / "aops_tools/ledger_delta.py"))
MODULE = DELTA["Module"]
SOURCE = """BASE = 5
def base(x):
    return x + BASE
def retail(x):
    return base(x) + 1
def partner(x):
    return base(x) + 2
"""


class Dependencies(unittest.TestCase):
    def test_isolation_and_transitive_inputs(self):
        def reach(source, *names):
            return MODULE(source.encode()).fingerprint(list(names))

        graph = SOURCE + "def bill(x):\n    return retail(x)\n"
        receipt = reach(graph, "bill")
        self.assertEqual(receipt, reach(graph.replace("+ 2", "+ 9"), "bill"))
        for changed in (graph.replace("+ 1", "- 1"), graph.replace("+ BASE", "- BASE"),
                        graph.replace("BASE = 5", "BASE = 4"), graph.replace("x):", "x=0):", 1),
                        "import time\n" + graph):
            with self.subTest(changed=changed):
                self.assertNotEqual(receipt, reach(changed, "bill"))

    def test_alias_cycle_and_unknown_inputs(self):
        source = SOURCE + "cost = retail\ndef total(x):\n    return cost(x) if x else total(1)\n"
        self.assertNotEqual(MODULE(source.encode()).fingerprint(["total"]),
                            MODULE(source.replace("+ 1", "+ 0").encode()).fingerprint(["total"]))
        for value, wanted in ((SOURCE, "gone"), (SOURCE + "def base(x): return x\n", "base"),
                              (SOURCE + 'def dynamic(): return globals()["base"](1)\n', "dynamic"),
                              ("from prices import *\n" + SOURCE, "retail")):
            with self.subTest(wanted=wanted), self.assertRaises(ValueError):
                MODULE(value.encode()).fingerprint([wanted])

    def test_explicit_dispatch_only_narrows_registered_callbacks(self):
        parser = ("def parser(p):\n    p.set_defaults(fn=partner)\n    return base(1)\n"
                  "if __name__ == '__main__': parser(None)\n")
        def view(source):
            return MODULE((source + parser).encode()).fingerprint({"parser": "parser", "roots": ["retail"]})

        self.assertEqual(view(SOURCE), view(SOURCE.replace("+ 2", "- 2")))
        self.assertNotEqual(view(SOURCE), view(SOURCE.replace("+ BASE", "- BASE")))


class QuickGuidance(unittest.TestCase):
    def test_plugin_commands_start_quick_reviews_with_one_key(self):
        parser = runpy.run_path(str(toolkit.ROOT / "bin/aops"))["build_parser"]()
        skill = (toolkit.ROOT / "skills/distribute/SKILL.md").read_text()
        commands = [parser.parse_args(shlex.split(line)[1:]) for line in skill.splitlines()
                    if line.startswith(("aops run ", "aops review "))]
        build, review = commands
        self.assertEqual((build.cmd, build.task_type), ("run", "backend-build"))
        self.assertEqual((review.cmd, review.builder), ("review", "codex"))
        self.assertTrue(build.quick and review.quick and review.prashanth)
        self.assertTrue(build.task_key)
        self.assertEqual(build.task_key, review.task_key)

    def test_review_instructions_do_not_invalidate_checkpoint_evidence(self):
        source = (toolkit.ROOT / "bin/aops").read_bytes()
        marker = b"A7. In release reports"
        self.assertEqual(source.count(marker), 1)
        original = MODULE(source)
        edited = MODULE(source.replace(marker, b"A7. In all release reports"))
        for command in ("cmd_checkpoint", "cmd_review", "cmd_run"):
            with self.subTest(command=command):
                entry = {"parser": "build_parser", "roots": [command]}
                same = original.fingerprint(entry) == edited.fingerprint(entry)
                self.assertEqual(same, command == "cmd_checkpoint")


@unittest.skipUnless(toolkit.SOURCE, "set AOPS_TEST_100X_CHECKOUT to the pinned checkout")
class DeltaCLI(toolkit.TempCLI):
    def setUp(self):
        super().setUp()
        self.cli = toolkit.ROOT / "bin/aops"
        self.call("tools", "100x", "setup", "--from-checkout", str(Path(toolkit.SOURCE).resolve()))
        subprocess.run(["git", "init", "-q"], cwd=self.project, env=self.env, check=True)
        self.source = self.project / "prices.py"
        self.source.write_text(SOURCE)
        self.log = self.project / "calls"
        self.ledger = self.project / "verify/ledger.tsv"
        self.history = self.project / "verify/history.tsv"
        self.impact = self.project / "verify/impact.json"
        self.rules = self.project / "roots.json"
        self.checker = self.project / "test_price.py"
        self.checker.write_text(
            "import sys, prices\nfrom pathlib import Path\n"
            "name = sys.argv[1]\n"
            "with open('calls','a') as log: print(name, file=log)\n"
            "if Path('drift').exists():\n    with open('prices.py','a') as f: print('# drift',file=f)\n"
            "assert getattr(prices,name)(10) == {'retail':16, 'partner':17}[name]\n")
        roots = {}
        for name, line in (("retail", "5-5"), ("partner", "7-7")):
            self.verify("add", name, "--kind", "postcondition", "--property", name + " price for ten units",
                        "--covers", "prices.py,test_price.py", "--command", "python3 -B test_price.py " + name,
                        "--level", "sampled")
            self.verify("mutate", name, "--file", "prices.py", "--lines", line,
                        "--max", "1", "--seed", "1", "--min", "100")
            roots[name] = {"prices.py": [name]}
        self.verify("run")
        self.rules.write_text(json.dumps(roots))
        self.verify("scope", "--file", str(self.rules))
        self.log.unlink()

    def verify(self, *args, **opts):
        return self.call("tools", "verify", *args, **opts)

    def plan(self):
        return json.loads(self.verify("plan"))

    def rows(self):
        with self.ledger.open() as stream:
            return {r["id"]: r for r in csv.DictReader(stream, delimiter="\t")}

    def test_only_changed_runs_sync_and_shared_dependencies(self):
        old = self.rows()
        evidence = [self.ledger, self.history, self.impact]
        before = [path.read_bytes() for path in evidence]
        self.verify("run")
        self.verify("run", "retail")
        self.verify("sync", "--changed", "--note", "Neither price calculation has changed.")
        self.assertEqual(before, [path.read_bytes() for path in evidence])
        self.assertFalse(self.log.exists())
        self.source.write_text(SOURCE.replace("+ 1", "+ 3 - 2"))
        self.assertEqual(self.plan()["reused"], ["partner"])
        self.assertIn("retail", self.verify("status", code=1))
        self.verify("run", "--changed")
        self.assertEqual(self.log.read_text(), "retail\n")
        self.assertEqual(self.plan()["plan"]["retail"]["action"], "sync")
        self.verify("run")
        self.assertEqual(self.log.read_text(), "retail\n")
        self.call("tools", "100x", "proof", "prices.py", code=1)
        self.verify("sync", "--changed", "--note", "Retail still adds one after the calculation changed.")
        proof = json.loads(self.call("tools", "100x", "proof", "prices.py"))
        self.assertTrue(proof["scope"][0]["ok"])
        self.assertEqual(proof["reused"], ["partner"])
        self.assertIn("reused", self.verify("status"))
        self.assertEqual(old["partner"], self.rows()["partner"])
        self.assertNotIn("partner", self.history.read_bytes()[len(before[1]):].decode())
        self.source.write_text(self.source.read_text().replace("x + BASE", "BASE + x"))
        self.verify("run")
        self.assertEqual(self.log.read_text().splitlines(), ["retail", "retail", "partner"])
        self.verify("sync", "--changed", "--note", "Both price checks passed with the shared expression reversed.")
        self.assertEqual(self.plan()["counts"], {"holds": 2})

    def test_changed_command_missing_evidence_and_broken_rule(self):
        self.source.write_text(SOURCE.replace("+ 1", "- 1"))
        self.verify("run", code=1)
        self.assertEqual(self.rows()["retail"]["status"], "broken")
        self.assertEqual(self.log.read_text(), "retail\n")
        self.verify("sync", "--changed", "--note", "This failed run must never be accepted.", code=1)
        self.verify("scope", "--file", str(self.rules), code=2)
        self.ledger.write_text(self.ledger.read_text().replace("test_price.py partner", "touch unexpected"))
        self.assertEqual(self.plan()["reused"], [])
        self.call("tools", "100x", "proof", "prices.py", code=1)
        self.assertFalse((self.project / "unexpected").exists())
        self.source.unlink()
        self.verify("run", code=1)
        self.assertFalse((self.project / "unexpected").exists())

    def test_changed_during_check_and_scope_tampering(self):
        self.source.write_text(SOURCE.replace("+ 1", "+ 3 - 2"))
        before = self.ledger.read_bytes()
        (self.project / "drift").touch()
        self.verify("run", code=1)
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(self.plan()["plan"]["retail"]["action"], "run")
        (self.project / "drift").unlink()
        fd = os.open(self.project / "verify", os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertIn("Another verification", self.verify("run", code=2))
        finally:
            os.close(fd)
        self.assertEqual(self.log.read_text(), "retail\n")
        self.source.write_text(SOURCE.replace("+ 1", "+ 3 - 2"))
        changed = json.loads(self.impact.read_text())
        changed["rules"]["partner"]["symbols"]["prices.py"] = ["base"]
        self.impact.write_text(json.dumps(changed))
        self.assertEqual(self.plan()["reused"], [])
        self.impact.write_text("{")
        self.assertEqual(self.plan()["counts"], {"stale": 2})
        self.assertIn("outside", self.verify("run", code=2, AOPS_DEPTH="1", AOPS_ROLE="build",
                                            AOPS_ACCESS="read"))
