from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin/aops"
SESSION = "249b3491-3121-483a-bff6-f54caaffde94"
OTHER = "c13600b3-418d-4c5b-b4e5-2cda1732282b"
PRIVATE = "synthetic prior conversation contents"
BRIEF = "Send this follow-up once."
CHECKPOINT_ENV = {"AOPS_CHECKPOINT_KEY": "synthetic-checkpoint-key",
                  "AOPS_CHECKPOINT_FILE": "synthetic-note-path",
                  "AOPS_CHECKPOINT_TEST": "synthetic-checkpoint-context"}

MOCK = r'''
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.read()
root = Path(os.environ["FIXTURE_ROOT"])
event = {"argv": args, "cwd": os.getcwd(), "prompt": prompt, "cli": Path(sys.argv[0]).name,
         "config": os.environ.get("CLAUDE_CONFIG_DIR"), "home": os.environ.get("HOME"),
         "checkpoints": {k: v for k, v in os.environ.items() if k.startswith("AOPS_CHECKPOINT_")}}
with (root / "dispatches").open("a") as stream:
    print(json.dumps(event), file=stream, flush=True)
mode = os.environ.get("MOCK_MODE")
time.sleep(float(os.environ.get("MOCK_DELAY", "0")))
if mode in {"hold", "timeout"}:
    fd = os.open(root / "release", os.O_RDONLY)
    os.close(fd)
if mode == "quota":
    sys.exit("429: weekly usage limit reached private-provider-detail")
if mode == "auth":
    sys.exit("Unauthorized private-provider-detail")
if mode == "invalid":
    print("private-provider-detail")
    sys.exit(0)
session = args[args.index("--resume") + 1] if "--resume" in args else "ordinary-session"
if mode == "different":
    session = os.environ["OTHER_SESSION"]
result = {"type": "result", "is_error": False,
          "result": "CANNOT: private-provider-detail" if mode == "cannot" else "finished",
          "session_id": session, "usage": {"input_tokens": 12, "output_tokens": 4},
          "total_cost_usd": float(os.environ.get("MOCK_COST", "0.02"))}
if mode == "missing-id":
    del result["session_id"]
print(json.dumps(result))
'''


class ClaudeSessionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.aops_home = self.root / "aops"
        self.work = self.root / "original.project"
        self.alpha = self.root / "alpha"
        self.beta = self.root / "beta"
        for directory in (self.home, self.aops_home, self.work, self.alpha, self.beta):
            directory.mkdir()
        self.brief = self.root / "brief"
        self.brief.write_text(BRIEF)
        self.dispatches = self.root / "dispatches"
        self.env = {"HOME": str(self.home), "AOPS_HOME": str(self.aops_home),
                    "PATH": f"{self.root}:{os.defpath}", "FIXTURE_ROOT": str(self.root), "OTHER_SESSION": OTHER,
                    "AOPS_NO_DISCOVER": "1",
                    **CHECKPOINT_ENV}
        for name in ("claude", "fixture-backup"):
            exe = self.root / name
            exe.write_text(f"#!{sys.executable}\n" + MOCK.lstrip())
            exe.chmod(0o700)
        self.registry = self.aops_home / "operators.yaml"
        self.routing = self.aops_home / "routing.yaml"
        self.routing.write_text("""task_types:
  demo:
    access: write
    auto_checkpoint: true
    route:
      - operator: backup
        model: default
      - operator: claude
        model: sonnet
  lookup:
    access: read
    route:
      - operator: claude
        model: sonnet
""")
        self.register()

    def register(self, *, enabled=True, alpha_args="[]", beta_enabled=True, prefix='["-p"]',
                 argv='["--model", "{model}", "--output-format", "json"]',
                 alpha_config=None, read_extra="", write='["--permission-mode", "acceptEdits"]'):
        if alpha_config is None:
            alpha_config = f"env:\n          CLAUDE_CONFIG_DIR: {self.alpha}"
        self.registry.write_text(f"""auto_discover: true
operators:
  backup:
    enabled: true
    cli: fixture-backup
    invoke:
      argv: []
      stdin: prompt
      access:
        write: []
    output:
      format: json
      answer: result
    models:
      - id: default
    accounts:
      - name: default
  claude:
    enabled: {str(enabled).lower()}
    cli: claude
    invoke:
      prefix: {prefix}
      argv: {argv}
      stdin: prompt
      access:
        write: {write}
        read: ["--tools", "Read,Glob,Grep", "--strict-mcp-config", "--setting-sources", ""]
{read_extra}    output:
      format: json
      answer: result
      error_field: is_error
      tokens_in: [usage.input_tokens]
      tokens_out: [usage.output_tokens]
    models:
      - id: sonnet
    accounts:
      - name: alpha
        args: {alpha_args}
        {alpha_config}
      - name: beta
        enabled: {str(beta_enabled).lower()}
        env:
          CLAUDE_CONFIG_DIR: {self.beta}
""")

    def transcript(self, config=None, *, cwd=None, rows=None, session=SESSION):
        cwd = self.work if cwd is None else cwd
        project = re.sub(r"[^a-zA-Z0-9]", "-", str(cwd))
        path = (config or self.alpha) / "projects" / project / (session + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        if rows is None:
            rows = [{"type": "user", "sessionId": session, "cwd": str(cwd), "isSidechain": False,
                     "parentUuid": None, "message": {"role": "user", "content": PRIVATE}}]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return path

    def command(self, *extra, session=SESSION, cwd=True, task="demo"):
        cmd = [sys.executable, CLI, "run", "--task-type", task, "--max-wait", "0",
               "--prompt-file", self.brief, "--json", "--quiet"]
        if session is not None:
            cmd += ["--claude-session", session]
        if cwd:
            cmd += ["--cwd", self.work]
        return cmd + list(extra)

    def run_cli(self, *extra, code=0, **kwargs):
        proc = subprocess.run(self.command(*extra, **kwargs), cwd=self.root, env=self.env,
                              capture_output=True, text=True, timeout=12)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc

    def events(self):
        if not self.dispatches.exists():
            return []
        return [json.loads(line) for line in self.dispatches.read_text().splitlines()]

    def usage(self, *flags):
        proc = subprocess.run([sys.executable, CLI, "usage", "--json", *flags], cwd=self.root, env=self.env,
                              capture_output=True, text=True, timeout=12)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_native_argv_and_result_without_checkpoint_or_transcript_logging(self):
        transcript = self.transcript()
        original = transcript.read_bytes()
        registry = self.registry.read_bytes()
        result = json.loads(self.run_cli().stdout)
        self.assertEqual((result["operator"], result["account"], result["answer"]), ("claude", "alpha", "finished"))
        self.assertIsNone(result["total_list_cost_usd"])
        self.assertEqual(result["list_cost_reported_attempts"], 0)
        attempt, = result["attempts"]
        self.assertIsNone(attempt["list_cost_usd"])
        self.assertEqual(attempt["list_cost_scope"], "session")
        self.assertEqual(attempt["tokens_in"], 12)
        self.assertNotIn("checkpoint_key", result)
        self.assertNotIn("resume_available", result)
        event, = self.events()
        self.assertEqual(event["cli"], "claude")
        self.assertEqual(event["cwd"], str(self.work))
        self.assertEqual(event["config"], str(self.alpha))
        self.assertIn("-p", event["argv"])
        self.assertEqual(event["argv"].count("--resume"), 1)
        i = event["argv"].index("--resume")
        self.assertEqual(event["argv"][i:i + 3], ["--resume", SESSION, "--allow-account-switch"])
        self.assertIn("acceptEdits", event["argv"])
        self.assertTrue(event["prompt"].endswith(BRIEF))
        self.assertNotIn("CHECKPOINT", event["prompt"])
        self.assertNotIn(PRIVATE, event["prompt"])
        self.assertEqual(event["checkpoints"], {})
        self.assertFalse((self.aops_home / "checkpoints").exists())
        ledger = (self.aops_home / "ledger.jsonl").read_text()
        row = json.loads(ledger)
        self.assertIsNone(row["list_cost_usd"])
        self.assertEqual(row["list_cost_scope"], "session")
        self.assertNotIn("claude_session", row)
        metadata = ledger + Path(attempt["log"]).read_text()
        self.assertNotIn(SESSION, metadata)
        self.assertNotIn(PRIVATE, metadata)
        self.assertEqual(transcript.read_bytes(), original)
        self.assertEqual(self.registry.read_bytes(), registry)

    def test_conflicting_cli_arguments_fail_before_dispatch(self):
        self.transcript()
        for args, kwargs in (([], {"cwd": False}), ([], {"session": "not-a-uuid"}),
                             (["--cwd", self.root / "absent"], {}), (["--task-key", "old"], {}),
                             (["--resume"], {}), (["--raw"], {}), (["--operator", "backup"], {}),
                             (["--exclude", "claude"], {})):
            with self.subTest(args=args, kwargs=kwargs):
                self.run_cli(*args, code=2, **kwargs)
        self.assertEqual(self.events(), [])

    def test_cwd_requires_original_top_level_metadata(self):
        spoof = {"type": "user", "sessionId": SESSION, "cwd": str(self.root),
                 "message": {"role": "user", "content": {"cwd": str(self.work), "sessionId": SESSION}}}
        for rows in ([spoof], [dict(spoof, cwd=str(self.work), isSidechain=True)],
                     [dict(spoof, cwd=str(self.work), sessionId=OTHER)],
                     [dict(spoof, cwd=str(self.work), forkedFromSessionId=OTHER)], []):
            with self.subTest(rows=rows):
                self.transcript(rows=rows)
                self.run_cli(code=2)
        self.assertEqual(self.events(), [])

    def test_two_different_files_are_ambiguous_but_shared_projects_is_allowed(self):
        self.transcript()
        beta = self.transcript(self.beta)
        self.run_cli(code=2)
        self.assertEqual(self.events(), [])
        self.assertEqual(json.loads(self.run_cli("--account", "beta").stdout)["account"], "beta")
        beta.unlink()
        beta.parent.rmdir()
        beta.parent.parent.rmdir()
        (self.beta / "projects").symlink_to(self.alpha / "projects", target_is_directory=True)
        self.assertEqual(json.loads(self.run_cli("--account", "beta").stdout)["account"], "beta")

    def test_extra_session_file_in_same_profile_and_transcript_symlink_are_rejected(self):
        transcript = self.transcript()
        other = self.transcript(cwd=self.root)
        self.run_cli(code=2)
        other.unlink()
        other = self.root / "linked-transcript"
        transcript.rename(other)
        transcript.symlink_to(other)
        self.run_cli(code=2)
        self.assertEqual(self.events(), [])

    def test_disabled_absent_and_undiscovered_profiles_are_never_selected(self):
        self.transcript(self.beta)
        self.transcript(self.home / ".claude-undiscovered")
        self.register(beta_enabled=False)
        self.run_cli(code=2)
        self.run_cli("--account", "beta", code=2)
        self.run_cli("--account", "not-registered", code=2)
        self.register(enabled=False)
        self.run_cli(code=2)
        self.assertEqual(self.events(), [])

    def test_native_resume_skips_discovery_entry_point(self):
        self.transcript()
        cli, script, *args = self.command()
        guard = """import runpy, sys
def unexpected(*args, **kwargs):
    raise AssertionError('native resume tried to enter discovery')
main = runpy.run_path(sys.argv[1])['main']
main.__globals__['auto_discover'] = unexpected
sys.exit(main(sys.argv[2:]))
"""
        env = {key: value for key, value in self.env.items() if key != "AOPS_NO_DISCOVER"}
        proc = subprocess.run([cli, "-B", "-c", guard, script, *args], cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=12)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.events()), 1)

    def test_effective_env_uses_env_file_then_unset_and_home(self):
        self.transcript(self.beta)
        env_file = self.root / "profile.env"
        env_file.write_text(f"export CLAUDE_CONFIG_DIR='{self.beta}'\nAOPS_CHECKPOINT_KEY=env-file-key\n")
        self.env["CLAUDE_CONFIG_DIR"] = str(self.root / "inherited")
        self.register(alpha_config=f"env_file: {env_file}", beta_enabled=False)
        self.run_cli("--account", "alpha")
        self.assertEqual(self.events()[-1]["config"], str(self.beta))
        self.assertEqual(self.events()[-1]["checkpoints"], {})
        self.transcript(self.home / ".claude")
        self.register(alpha_config="env_unset: [CLAUDE_CONFIG_DIR]", beta_enabled=False)
        self.run_cli("--account", "alpha")
        self.assertIsNone(self.events()[-1]["config"])
        self.assertEqual(self.events()[-1]["home"], str(self.home))
        self.register(alpha_config="env:\n          CLAUDE_CONFIG_DIR: relative", beta_enabled=False)
        self.run_cli(code=2)
        self.assertEqual(len(self.events()), 2)

    def test_existing_unsafe_flags_and_access_restrictions(self):
        self.transcript()
        for args in ('["--resume=other"]', '["-c"]', '["--allow-account-switch"]',
                     '["--fork-session"]', '["--no-session-persistence"]', '["--session-id", "other"]',
                     '["--allow-dangerously-skip-permissions"]', '["--permission-mode=bypassPermissions"]'):
            with self.subTest(args=args):
                self.register(alpha_args=args)
                self.run_cli(code=2)
        self.register(argv='["--model", "{model}", "--continue"]')
        self.run_cli(code=4)
        self.register(prefix='["--verbose"]')
        self.run_cli(code=4)
        self.register(argv='["--output-format", "text"]')
        self.run_cli(code=4)
        self.register(argv='["--output-format", "stream-json"]')
        self.run_cli(code=4)
        self.register(argv='["--verbose", "--output-format", "stream-json"]')
        self.run_cli(code=4)
        self.register(write="null")
        self.run_cli(code=4)
        self.register(read_extra='      read_guard: unsupported\n')
        result = json.loads(self.run_cli(task="lookup", code=4).stdout)
        self.assertIn("read guard", result["attempts"][0]["reason"])
        self.assertEqual(self.events(), [])
        self.register()
        self.run_cli(task="lookup")
        event, = self.events()
        self.assertIn("Read,Glob,Grep", event["argv"])
        self.assertNotIn("acceptEdits", event["argv"])
        self.assertIn("Read only.", event["prompt"])

    def test_verbose_json_stops_before_sending_a_follow_up(self):
        self.transcript()
        self.register(prefix='["-p", "--verbose"]')
        result = json.loads(self.run_cli(code=4).stdout)
        self.assertIn("no --verbose", result["attempts"][0]["reason"])
        self.assertEqual(self.events(), [])

    def test_verbose_stream_output_uses_matching_jsonl_profile(self):
        self.transcript()
        self.register(argv='["--verbose", "--output-format", "stream-json"]')
        self.registry.write_text(self.registry.read_text().replace("format: json", "format: jsonl"))
        self.assertEqual(json.loads(self.run_cli().stdout)["answer"], "finished")
        self.assertEqual(len(self.events()), 1)

    def test_uses_available_profile_without_overriding_pinned_cooldown(self):
        self.transcript()
        (self.beta / "projects").symlink_to(self.alpha / "projects", target_is_directory=True)
        (self.aops_home / "state.json").write_text(json.dumps({"cooldowns": {
            "claude/alpha": {"reason": "quota", "until": time.time() + 3600}}}))
        self.run_cli("--account", "alpha", code=4)
        self.assertEqual(self.events(), [])
        self.assertEqual(json.loads(self.run_cli().stdout)["account"], "beta")

    def test_post_dispatch_failures_never_resend_or_report_the_wrong_session(self):
        self.transcript()
        # Two eligible profiles and two Claude models must still produce only one send.
        self.routing.write_text(self.routing.read_text().replace(
            "  lookup:", "      - operator: claude\n        model: opus\n  lookup:", 1))
        self.registry.write_text(self.registry.read_text().replace(
            "      - id: sonnet", "      - id: sonnet\n      - id: opus"))
        original_registry = self.registry.read_bytes()
        (self.beta / "projects").symlink_to(self.alpha / "projects", target_is_directory=True)
        os.mkfifo(self.root / "release")
        for mode, outcome in (("quota", "quota"), ("auth", "auth"), ("timeout", "timeout"),
                              ("cannot", "cannot"), ("invalid", "error"), ("different", "error"),
                              ("missing-id", "error")):
            with self.subTest(mode=mode):
                (self.aops_home / "state.json").unlink(missing_ok=True)
                count = len(self.events())
                self.env["MOCK_MODE"] = mode
                timeout_args = ("--timeout", "3") if mode == "timeout" else ()
                result = json.loads(self.run_cli(*timeout_args, code=4).stdout)
                self.assertEqual(result["outcome"], outcome)
                attempt, = result["attempts"]
                self.assertIsNone(attempt["list_cost_usd"])
                self.assertEqual(attempt["list_cost_scope"], "session")
                self.assertIsNone(result["total_list_cost_usd"])
                self.assertEqual(result["list_cost_reported_attempts"], 0)
                self.assertIn("inspect the conversation before retrying", attempt["reason"].lower())
                self.assertEqual(len(self.events()), count + 1)
                self.assertEqual(self.registry.read_bytes(), original_registry)
                self.assertNotIn("private-provider-detail", json.dumps(result))
                self.assertNotIn("private-provider-detail", Path(attempt["log"]).read_text())
                if outcome in {"quota", "auth"}:
                    state = json.loads((self.aops_home / "state.json").read_text())
                    self.assertEqual(state["cooldowns"]["claude/alpha"]["reason"], outcome)

    def test_competing_resume_fails_while_claim_held(self):
        self.transcript()
        release = self.root / "release"
        os.mkfifo(release)
        with subprocess.Popen(self.command(), cwd=self.root, env={**self.env, "MOCK_MODE": "hold"},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as first:
            try:
                deadline = time.monotonic() + 5
                while not self.events() and first.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(len(self.events()), 1)
                second = self.run_cli(code=5, session=SESSION.upper())
                self.assertNotIn(SESSION, second.stderr)
                self.assertEqual(len(self.events()), 1)
                fd = os.open(release, os.O_WRONLY | os.O_NONBLOCK)
                os.close(fd)
                out, err = first.communicate(timeout=5)
                self.assertEqual(first.returncode, 0, err)
                self.assertTrue(json.loads(out)["ok"])
            finally:
                if first.poll() is None:
                    first.terminate()
                    first.communicate(timeout=5)

    def test_ordinary_claude_run_does_not_gain_native_flags(self):
        result = json.loads(self.run_cli("--operator", "claude", "--raw", session=None).stdout)
        attempt, = result["attempts"]
        self.assertEqual(attempt["list_cost_usd"], 0.02)
        self.assertNotIn("list_cost_scope", attempt)
        self.assertEqual(result["total_list_cost_usd"], 0.02)
        self.assertEqual(result["list_cost_reported_attempts"], 1)
        event, = self.events()
        self.assertNotIn("--resume", event["argv"])
        self.assertNotIn("--allow-account-switch", event["argv"])
        self.assertEqual(event["prompt"], BRIEF)

    def test_cumulative_receipts_never_reach_attempt_prices_or_usage(self):
        self.transcript()
        self.env["MOCK_DELAY"] = "0.12"
        attempts = []
        for receipt, mode, outcome in (("125.00", "ok", "ok"), ("125.20", "ok", "ok"),
                                       ("125.40", "cannot", "cannot")):
            with self.subTest(receipt=receipt, outcome=outcome):
                self.env.update(MOCK_COST=receipt, MOCK_MODE=mode)
                result = json.loads(self.run_cli(code=0 if outcome == "ok" else 4).stdout)
                self.assertEqual(result["outcome"], outcome)
                self.assertIsNone(result["total_list_cost_usd"])
                self.assertEqual(result["list_cost_reported_attempts"], 0)
                attempt, = result["attempts"]
                self.assertIsNone(attempt["list_cost_usd"])
                self.assertEqual(attempt["list_cost_scope"], "session")
                self.assertEqual((attempt["tokens_in"], attempt["tokens_out"]), (12, 4))
                self.assertGreater(attempt["duration_s"], 0)
                self.assertGreater(result["elapsed_s"], 0)
                attempts.append(attempt)

        self.assertEqual(len(self.events()), 3)
        ledger = (self.aops_home / "ledger.jsonl").read_text()
        self.assertNotIn(SESSION, ledger)
        self.assertNotIn(PRIVATE, ledger)
        rows = [json.loads(line) for line in ledger.splitlines()]
        self.assertEqual(len(rows), len(attempts))
        for row, attempt in zip(rows, attempts):
            for field in ("list_cost_scope", "list_cost_usd", "tokens_in", "tokens_out", "outcome", "duration_s"):
                self.assertEqual(row[field], attempt[field])
            self.assertNotIn("claude_session", row)

        total_seconds = sum(a["duration_s"] for a in attempts)
        failed_seconds = attempts[-1]["duration_s"]
        summary, = self.usage()
        # The CLI adds tenths incrementally. Python's sum can round the same inputs differently.
        self.assertAlmostEqual(summary.pop("seconds"), total_seconds, delta=1e-9)
        self.assertEqual(summary,
                         dict(operator="claude", model="sonnet", task_type="demo", runs=3, ok=2,
                              fail={"cannot": 1}, tokens_in=36, tokens_out=12,
                              total_list_cost_usd=None, list_cost_reported_attempts=0))
        self.assertEqual(self.usage("--by-model"), [
            dict(operator="claude", model="sonnet", attempts=3, seconds=math.fsum(a["duration_s"] for a in attempts),
                 failed_attempts=1, failed_seconds=failed_seconds, failed_priced_attempts=0,
                 failed_total_list_cost_usd=None, failed_reported_list_cost_usd=None,
                 total_list_cost_usd=None, reported_list_cost_usd=None, list_cost_reported_attempts=0),
        ])
        self.assertEqual(self.usage("--friction"), [
            dict(operator="claude", task_type="demo", issue="cannot", attempts=1, runs=1, runs_with_later_ok=0,
                 attempt_seconds=failed_seconds, total_list_cost_usd=None,
                 reported_list_cost_usd=None, list_cost_reported_attempts=0),
        ])

    def test_usage_excludes_tagged_history_without_rewriting_or_guessing(self):
        ts = datetime.now(timezone.utc).isoformat()
        base = dict(ts=ts, operator="claude", model="sonnet", task_type="demo", outcome="error",
                    role="build", duration_s=2, tokens_in=3, tokens_out=1)
        rows = [
            dict(base, run_id="old-1", claude_session=SESSION, list_cost_usd=125.00),
            dict(base, run_id="old-2", claude_session=SESSION, list_cost_usd=125.20),
            dict(base, run_id="old-3", list_cost_scope="session", list_cost_usd=125.20),
            dict(base, run_id="missing"),
            dict(base, run_id="zero", claude_session="", list_cost_usd=0),
            dict(base, run_id="priced", outcome="ok", list_cost_usd=0.25),
            dict(base, run_id="untagged", model="opus", list_cost_usd=125.20),
        ]
        ledger = self.aops_home / "ledger.jsonl"
        original = "".join(json.dumps(row) + "\n" for row in rows).encode()
        ledger.write_bytes(original)

        usage = {row["model"]: row for row in self.usage()}
        self.assertEqual(usage["sonnet"],
                         dict(operator="claude", model="sonnet", task_type="demo", runs=6, ok=1,
                              fail={"error": 5}, tokens_in=18, tokens_out=6, seconds=12,
                              total_list_cost_usd=None, list_cost_reported_attempts=2))
        self.assertEqual(usage["opus"]["total_list_cost_usd"], 125.20)
        self.assertEqual(usage["opus"]["list_cost_reported_attempts"], 1)

        models = {row["model"]: row for row in self.usage("--by-model")}
        self.assertEqual(models["sonnet"],
                         dict(operator="claude", model="sonnet", attempts=6, seconds=12,
                              failed_attempts=5, failed_seconds=10, failed_priced_attempts=1,
                              failed_total_list_cost_usd=None, failed_reported_list_cost_usd=0,
                              total_list_cost_usd=None, reported_list_cost_usd=0.25, list_cost_reported_attempts=2))
        self.assertEqual(models["opus"]["failed_total_list_cost_usd"], 125.20)
        self.assertEqual(models["opus"]["total_list_cost_usd"], 125.20)
        self.assertEqual(self.usage("--friction"), [
            dict(operator="claude", task_type="demo", issue="error", attempts=6, runs=6, runs_with_later_ok=0,
                 attempt_seconds=12, total_list_cost_usd=None,
                 reported_list_cost_usd=125.20, list_cost_reported_attempts=2),
        ])
        self.assertEqual(ledger.read_bytes(), original)
        self.assertEqual(self.events(), [])

    def test_explicit_non_claude_resume_keeps_attempt_price(self):
        args = ("--operator", "backup", "--no-fallback", "--task-key", "explicit-resume")
        self.env.update(MOCK_MODE="cannot", MOCK_COST="0")
        failed = json.loads(self.run_cli(*args, session=None, code=4).stdout)
        self.assertTrue(failed["resume_available"])
        self.assertEqual(failed["total_list_cost_usd"], 0)
        self.assertEqual(failed["list_cost_reported_attempts"], 1)

        self.env.update(MOCK_MODE="ok", MOCK_COST="0.25")
        resumed = json.loads(self.run_cli(*args, "--resume", session=None).stdout)
        attempt, = resumed["attempts"]
        self.assertEqual(attempt["list_cost_usd"], 0.25)
        self.assertNotIn("list_cost_scope", attempt)
        self.assertEqual(resumed["total_list_cost_usd"], 0.25)
        self.assertEqual(resumed["list_cost_reported_attempts"], 1)
        self.assertEqual([event["cli"] for event in self.events()], ["fixture-backup", "fixture-backup"])


if __name__ == "__main__":
    unittest.main()
