"""Standalone CLI checks. No provider calls, paid accounts or downloads."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = os.environ.get("AOPS_TEST_100X_CHECKOUT")


class TempCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.project = self.base / "project"
        self.project.mkdir()
        self.home = self.base / "home"
        self.home.mkdir()
        self.cli = self.base / "aops"
        shutil.copyfile(ROOT / "bin/aops", self.cli)
        self.env = dict(HOME=str(self.base), AOPS_HOME=str(self.home),
                        AOPS_NO_DISCOVER="1", PATH=os.environ["PATH"])

    def call(self, *args, code=0, data="", **extra):
        proc = subprocess.run([sys.executable, self.cli, *args], input=data,
                              cwd=self.project, env={**self.env, **extra},
                              capture_output=True, text=True, timeout=45)
        self.assertEqual(code, proc.returncode, proc.stderr or proc.stdout)
        return proc.stdout or proc.stderr

    def register(self):
        worker = self.base / "worker"
        worker.write_text(f"#!{sys.executable}\n" + """
import os, sys
from pathlib import Path
data = sys.stdin.read()
assert ('[100x Engineer |' in data) == ('EXPECT_PROOF' in os.environ)
with Path('calls').open('a') as fh:
    fh.write('once\\n')
if 'EDIT' in os.environ:
    Path('math.mjs').write_text(os.environ['EDIT'])
if 'CREATE' in os.environ:
    new = Path(os.environ['CREATE'])
    new.parent.mkdir(exist_ok=True, parents=True)
    new.write_text('export const total=17')
if 'STOP_EARLY' in os.environ:
    print('CANNOT: fixture stopped after writing the code')
    sys.exit(0)
if 'NEW_WAIVER' in os.environ:
    import subprocess
    subprocess.run(['100x', 'verify', 'waive', 'math.mjs', '--why', 'Fixture asks to skip this source file.'],
                   check=True, stdout=subprocess.DEVNULL)
print('worker finished')
""")
        worker.chmod(0o700)
        (self.home / "operators.yaml").write_text(f"""version: 1
operators:
  codex:
    enabled: true
    cli: {worker}
    invoke:
      prefix: []
      argv: []
      stdin: prompt
      access:
        read: []
        write: []
    output:
      format: text
    models:
      - id: fixture
        tier: high
    accounts:
      - name: test
        enabled: true
""")
        (self.home / "routing.yaml").write_text(
            "version: 1\ntask_types:\n" + "".join(
                f"  {kind}:\n    access: write\n    route:\n      - operator: codex\n        model: fixture\n"
                for kind in ("backend-build", "writing")))

    def route(self, task="backend-build", prompt="Edit math.mjs", flags=(), **options):
        return json.loads(self.call("run", "--task-type", task, "--prompt", prompt, "--max-wait", "0",
                                    "--json", "--cwd", self.project, *flags, **options))


class OptionalTests(TempCLI):
    def test_without_setup_legacy_run_needs_no_node_or_network(self):
        self.register()
        result = self.route()
        self.assertTrue(result["ok"])
        self.assertNotIn("tools", result)
        self.assertFalse((self.home / "tools").exists())
        self.assertIn("setup", self.call("tools", "verify", "status", code=2))

    def test_no_install_from_worker(self):
        self.assertIn("outside", self.call("tools", "100x", "setup", AOPS_DEPTH="1", code=2))
        self.assertFalse((self.home / "tools").exists())

    def test_nonsoftware_and_raw_runs_ignore_even_a_broken_suite(self):
        self.register()
        folder = self.home / "tools/100x"
        folder.mkdir(parents=True)
        (folder / "install.json").write_text("{}")
        for kwargs in (dict(task="writing", prompt="100x write a paragraph"), dict(flags=("--raw",)),
                       dict(AOPS_NO_TOOLS="1"), dict(prompt="No tools, please")):
            with self.subTest(kwargs=kwargs):
                self.assertNotIn("tools", self.route(**kwargs))

    def test_hooks_return_success_when_setup_is_missing_or_damaged(self):
        for installed in (False, True):
            if installed:
                folder = self.home / "tools/100x"
                folder.mkdir(parents=True)
                (folder / "install.json").write_text("{}")
            for name in ("UserPromptSubmit", "PostToolUse", "Stop"):
                payload = json.dumps(dict(hook_event_name=name, session_id="test", cwd=str(self.project)))
                self.assertEqual(json.loads(self.call("tools", "100x", "hook", data=payload)), {})

    def test_missing_engine_preserves_worker_result(self):
        self.register()
        folder = self.home / "tools/100x"
        folder.mkdir(parents=True)
        (folder / "install.json").write_text("{}")
        result = self.route(code=4, EXPECT_PROOF="1", EDIT="export const a=0")
        self.assertEqual(result["outcome"], "verification_required")
        self.assertEqual(result["operator_answer"].strip(), "worker finished")
        self.assertEqual((self.project / "calls").read_text(), "once\n")


@unittest.skipUnless(SOURCE, "set AOPS_TEST_100X_CHECKOUT to a local checkout of the pinned revision")
class RealEngineTests(TempCLI):
    def setUp(self):
        super().setUp()
        self.call("tools", "100x", "setup", "--from-checkout", str(Path(SOURCE).resolve()))
        self.file = self.project / "math.mjs"
        self.known_good = "export function twice(n) { return n * 2 }\n"
        self.file.write_text(self.known_good)

    def test_install_and_route(self):
        self.assertIn("already installed", self.call("tools", "100x", "setup"))
        self.assertEqual(len(self.call("tools", "100x", "modes").splitlines()), 13)
        self.assertIn("verification", self.call("tools", "100x", "verification").lower())
        self.register()
        result = self.route(code=4, EXPECT_PROOF="1", EDIT=self.known_good + "// changed")
        self.assertEqual(result["tools"][-1]["result"]["unverified"], ["math.mjs"])
        self.assertEqual(result["outcome"], "verification_required")
        self.assertEqual(len(result["attempts"]), 1)
        opt = self.route(prompt="Edit math.mjs, no verification", EXPECT_PROOF="1")
        self.assertEqual([row["status"] for row in opt["tools"]], ["skipped"])

    def test_checkpoint_resume_checks_earlier_edits_after_process_exit(self):
        self.register()
        flags = ("--task-key", "resumable")
        first = self.route(code=4, EXPECT_PROOF="1", flags=flags, prompt="Finish this feature",
                           CREATE="src/verify/price.js", STOP_EARLY="1")
        self.assertTrue(first["resume_available"])
        self.assertEqual(first["attempts"][0]["outcome"], "cannot")
        record = self.call("checkpoint", "show", "resumable", "--cwd", self.project)
        self.assertNotIn("proof_baseline", record)
        resumed = self.route(code=4, EXPECT_PROOF="1", flags=(*flags, "--resume"), prompt="Finish this feature")
        self.assertEqual(resumed["outcome"], "verification_required")
        self.assertEqual([r["result"]["unverified"] for r in resumed["tools"]],
                         [["src/verify/price.js"], ["src/verify/price.js"]])
        self.assertFalse(resumed["resume_available"])
        self.assertEqual((self.project / "calls").read_text(), "once\nonce\n")

    def test_waiver_requires_review_on_changed_code(self):
        self.register()
        result = self.route(code=4, EXPECT_PROOF="1", NEW_WAIVER="1", EDIT="export const amount=9")
        self.assertEqual(result["outcome"], "verification_required")
        self.assertTrue(result["tools"][-1]["result"]["waived"])
        self.assertIn("Waivers", result["reason"])

    def test_antigravity_example_executes_the_hooks_in_a_shell(self):
        config = json.loads((ROOT / "examples/antigravity-100x.json").read_text())["aops-100x"]
        self.cli.chmod(0o700)
        env = dict(self.env, PATH=str(self.base) + os.pathsep + self.env["PATH"])
        group, = config["PostToolUse"]
        self.assertIn("edit_file", group["matcher"].split("|"))
        def event(command, name, **extra):
            payload = dict(cwd=str(self.project), conversationId="fixture", hookEventName=name, **extra)
            proc = subprocess.run(["/bin/sh", "-c", command["command"]], cwd=self.project, env=env,
                                  input=json.dumps(payload), capture_output=True, timeout=command["timeout"],
                                  text=True, check=True)
            return json.loads(proc.stdout)

        data = dict(name="edit_file", args={"Path": "math.mjs"})
        self.assertEqual(event(group["hooks"][0], "PostToolUse", toolCall=data), {})
        self.assertEqual(event(config["Stop"][0], "Stop", fullyIdle=True)["decision"], "continue")
        self.assertEqual(event(config["Stop"][0], "Stop", fullyIdle=True, continuationActive=True)["decision"],
                         "allow")

    def test_verify_only_followup_detects_missing_evidence_and_quoted_opt_out(self):
        self.register()
        for prompt in ("Add proof for math.mjs", "Ensure there is no verification bypass in math.mjs",
                       'Log said "no verification" in math.mjs'):
            with self.subTest(prompt=prompt):
                result = self.route(code=4, EXPECT_PROOF="1", prompt=prompt)
                self.assertEqual(result["outcome"], "verification_required")
                self.assertEqual(result["tools"][-1]["result"]["unverified"], ["math.mjs"])

    def test_nested_build_output_and_source_have_different_scope(self):
        self.register()
        (self.project / ".git").mkdir()
        self.project = self.project / "packages/web"
        self.project.mkdir(parents=True)
        (self.project / "package.json").write_text("{}")
        for generated in ("dist/index.js", "coverage/lcov-report/sorter.js"):
            result = self.route(EXPECT_PROOF="1", CREATE=generated, prompt="Build this package")
            self.assertEqual(result["tools"][-1]["result"]["files_checked"], 0)
        source = self.route(code=4, EXPECT_PROOF="1", CREATE="src/build/pipeline.ts", prompt="Build this package")
        self.assertEqual(source["tools"][-1]["result"]["unverified"], ["packages/web/src/build/pipeline.ts"])

    def test_checkpoint_without_original_snapshot_reports_incomplete_scope(self):
        self.register()
        flags = ("--task-key", "pre-setup")
        first = self.route(code=4, AOPS_NO_TOOLS="1", flags=flags, prompt="Fix the logic",
                           CREATE="src/price.js", STOP_EARLY="1")
        self.assertTrue(first["resume_available"])
        resumed = self.route(code=4, EXPECT_PROOF="1", flags=(*flags, "--resume"), prompt="Fix the logic")
        self.assertEqual(resumed["outcome"], "verification_required")
        self.assertTrue(resumed["tools"][-1]["result"]["prior_scope_unknown"])

    def test_real_mutation_pass_then_stale_and_tampered_proof(self):
        subprocess.run(["git", "init", "-q"], cwd=self.project, env=self.env, check=True)
        check = self.project / "verify"
        check.mkdir()
        (check / "twice.mjs").write_text("import {twice} from '../math.mjs';\n"
                                         "if (twice(3) !== 6) {console.error('FAIL twice');process.exit(1)}\n")
        edits = check / "edits.json"
        edits.write_text(json.dumps([dict(file="math.mjs", find="n * 2", replace="n * 3", why="Triple the input")]))
        self.call("tools", "verify", "add", "twice", "--kind", "postcondition",
                  "--property", "Three maps to six.", "--covers", "math.mjs",
                  "--command", "node verify/twice.mjs", "--level", "sampled")
        self.call("tools", "verify", "mutate", "twice", "--edits", "verify/edits.json", "--min", "100")
        self.call("tools", "verify", "run")
        self.assertEqual(json.loads(self.call("tools", "100x", "proof", "math.mjs"))["counts"], {"holds": 1})
        self.register()
        self.file.write_text("bad")
        fixed = self.route(EXPECT_PROOF="1", EDIT=self.known_good)
        self.assertEqual([r["result"]["counts"] for r in fixed["tools"]], [{"stale": 1}, {"holds": 1}])
        changed = self.route(code=4, EXPECT_PROOF="1", EDIT=self.known_good.replace("2", "4"))
        self.assertEqual(changed["outcome"], "verification_required")
        self.assertEqual((self.project / "calls").read_text(), "once\nonce\n")
        self.file.write_text(self.known_good)
        ledger = check / "ledger.tsv"
        ledger.write_text(ledger.read_text().replace("node verify/twice.mjs", "touch danger"))
        rejected = json.loads(self.call("tools", "100x", "proof", "math.mjs", code=1))
        self.assertEqual(rejected["counts"], {"unproven": 1})
        self.assertFalse((self.project / "danger").exists())

    def test_direct_edits_prompt_once_without_recording_user_text(self):
        def hook(**payload):
            return json.loads(self.call("tools", "100x", "hook", data=json.dumps(
                {"cwd":str(self.project), **payload})))

        for app in ("claude", "codex", "antigravity"):
            with self.subTest(app=app):
                if app == "antigravity":
                    edit = dict(conversationId=app, hookEventName="PostToolUse",
                                toolCall=dict(name="edit_file", args=dict(Path=str(self.file))))
                    stop = dict(conversationId=app, hookEventName="Stop", fullyIdle=True)
                    expected = "continue"
                else:
                    tool = dict(tool_name="Edit", tool_input=dict(file_path=str(self.file))) if app == "claude" else (
                        dict(tool_name="apply_patch", tool_input=dict(command="*** Update File: math.mjs\n")))
                    edit = dict(session_id=app, hook_event_name="PostToolUse", **tool)
                    stop = dict(session_id=app, hook_event_name="Stop")
                    expected = "block"
                self.assertNotEqual(hook(**stop).get("decision"), expected)
                hook(**edit, prompt="private-text")
                state = list((self.home / "tools/100x/pending").glob("*/paths.json"))
                self.assertEqual([json.loads(p.read_text()) for p in state], [{str(self.project): ["math.mjs"]}])
                nested = self.project / "nested"
                nested.mkdir(exist_ok=True)
                (nested / ".git").mkdir(exist_ok=True)
                self.assertEqual(hook(**stop, cwd=str(nested)).get("decision"), expected)
                self.assertNotEqual(hook(**stop).get("decision"), expected)
