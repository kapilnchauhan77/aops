"""Project setup never sources the repository or runs detected script bodies."""
import json
import subprocess
import sys

from test_learn import CLI, Project
import test_fast_review as flow


class SetupProject(Project):
    def setup_cli(self, *args, command="setup", code=0, **env):
        result = subprocess.run([sys.executable, "-B", CLI, command, "--json", *args],
                                cwd=self.cwd, env={**self.env, **env}, capture_output=True,
                                text=True, timeout=16)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def test_init_reports_tools_and_never_runs_repository_setup_scripts(self):
        (self.cwd / ".git").mkdir()
        (self.cwd / "main.py").write_text("def main(): pass\n")
        (self.cwd / "package.json").write_text(json.dumps({
            "scripts": {"lint": "touch ran-lint", "postinstall": "touch ran-install"},
            "devDependencies": {"eslint": "9.0.0"}}))
        (self.cwd / "package-lock.json").write_text("{}")
        (self.cwd / ".env").write_text("TOKEN=private-value\n")
        (self.cwd / "app.ts").write_text("export const one = 1")
        before = set(self.cwd.iterdir())
        report = self.setup_cli(command="init", PATH=str(self.root))
        self.assertIn("TypeScript", report["project"]["languages"])
        self.assertIn("Python", report["project"]["languages"])
        self.assertIn("eslint", report["project"]["missing"])
        self.assertIn("lint", report["project"]["scripts"])
        self.assertNotIn("touch ran", json.dumps(report))
        self.assertNotIn("private-value", json.dumps(report))
        self.assertEqual(set(self.cwd.iterdir()), before)
        self.assertFalse((self.home / "learn").exists())

    def test_pin_bound_to_configuration_and_execution_environment(self):
        source = self.cwd / "main.py"
        source.write_text("n = 3\n")
        config = self.cwd / "ruff.toml"
        config.write_text("line-length = 100\n")
        tool = self.cwd / ".venv/bin/ruff"
        tool.parent.mkdir(parents=True)
        log = self.root / "evidence.json"
        tool.write_text(f"""#!{sys.executable}
import os, json, sys
with open({str(log)!r}, 'w') as out:
    json.dump([sys.argv, sorted(os.environ), os.environ['HOME']], out)
sys.exit(1 if 'bad_lint' in open(sys.argv[-1]).read() else 0)
""")
        tool.chmod(0o700)
        preview = self.setup_cli()
        self.assertFalse(log.exists())
        self.assertIn("ruff", preview["ready"])
        config.write_text("line-length = 90\n")
        self.setup_cli("--apply", preview["digest"], code=2)
        self.assertFalse(log.exists())
        self.setup_cli("--apply", self.setup_cli()["digest"])
        self.assertFalse(self.call("list")["enabled"])
        outcome = self.setup_cli("--check", "--path", source.name, PERSONAL_SECRET="not-for-tools")
        self.assertEqual(outcome["status"], "passed")
        argv, env, home = json.loads(log.read_text())
        self.assertIn("--no-fix", argv)
        self.assertNotIn("PERSONAL_SECRET", env)
        self.assertNotIn("AOPS_HOME", env)
        self.assertNotEqual(home, str(self.root))
        source.write_text("bad_lint = 1\n")
        self.assertEqual(self.setup_cli("--check", "--path", source.name, code=4)["status"], "failed")
        log.unlink()
        tool.write_text(tool.read_text() + "\n# unexpected replacement\n")
        self.assertEqual(self.setup_cli("--check", "--path", source.name, code=4)["status"], "blocked")
        self.assertFalse(log.exists())

    def test_baseline_rejects_syntax_and_conflict_markers_without_running_code(self):
        source = self.cwd / "a.py"
        source.write_text("open('side-effect','w').close()\n")
        first = self.setup_cli("--basic")
        self.setup_cli("--apply", first["digest"], "--basic")
        self.setup_cli("--check", "--path", "a.py")
        self.assertFalse((self.cwd / "side-effect").exists())
        source.write_text("if True\n  pass\n")
        self.assertIn("syntax", str(self.setup_cli("--check", "--path", "a.py", code=4)))
        (self.cwd / "b.ts").write_text("<<<<<<< HEAD\nlet x\n=======\nlet y\n>>>>>>> other\n")
        self.assertIn("conflict", str(self.setup_cli("--check", "--path", "b.ts", code=4)))
        runner = self.cwd / "manage"
        runner.write_text("#!/usr/bin/env python3\nprint(\n")
        self.assertIn("syntax", str(self.setup_cli("--check", "--path", "manage", code=4)))
        self.setup_cli("--remove")
        self.setup_cli("--check", "--path", "a.py", code=2)


class AutomaticSetup(Project):
    setup_cli = SetupProject.setup_cli
    register = flow.FastReview.register
    cli = flow.FastReview.cli
    calls = flow.FastReview.calls
    standalone = flow.FastReview.standalone
    git = flow.FastReview.git

    def setUp(self):
        flow.FastReview.setUp(self)

    def test_repo_setup_blocks_delivery_without_tracking_followups(self):
        self.git("init", "-q")
        source = self.cwd / "price.py"
        source.write_text("price = 100\n")
        self.git("add", ".")
        self.git("commit", "-qm", "start")
        self.setup_cli("--basic", "--apply", self.setup_cli("--basic")["digest"])
        source.write_text("price =\n")
        failure = self.standalone("--working-tree", code=4)
        self.assertEqual(failure["outcome"], "checks_failed")
        self.assertFalse((self.root / "calls").exists())
        source.write_text("price = 150\n")
        success = self.standalone("--working-tree")
        self.assertEqual(success["verdict"], "APPROVE")
        self.assertFalse(self.call("list")["reviews"])
        self.assertFalse(self.call("list")["enabled"])
