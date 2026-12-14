import datetime
import json
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "bin" / "aops"
SESSION = "249b3491-3121-483a-bff6-f54caaffde94"
LIMIT = 2**63 - 1
FAKE = r"""
import os, sys, time
from pathlib import Path

sys.stdin.read()
args = sys.argv[1:]
if "--output-last-message" in args:
    Path(args[args.index("--output-last-message") + 1]).write_text("finished")
sys.stdout.buffer.write(os.environ["FIXTURE_STDOUT"].encode().replace(b"<bad byte>", b"\xFF"))
sys.stdout.flush()
time.sleep(int(os.environ["FIXTURE_DELAY"]))
sys.exit(int(os.environ["FIXTURE_EXIT"]))
"""


def codex_receipt(total=100, read=90, **fields):
    return dict(type="turn.completed", usage=dict(input_tokens=total, cached_input_tokens=read,
                                                   output_tokens=7, **fields))


def claude_receipt(**fields):
    return dict(type="result", subtype="success", is_error=False, result="finished", total_cost_usd=0.25,
                usage=dict(input_tokens=10, cache_read_input_tokens=65, cache_creation_input_tokens=25,
                           output_tokens=7), session_id=SESSION) | fields


class CacheReadsTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.home = self.root / "home"
        self.aops_home = self.root / "aops"
        self.home.mkdir()
        self.aops_home.mkdir()
        self.ledger = self.aops_home / "ledger.jsonl"
        self.registry = self.aops_home / "operators.yaml"
        self.env = dict(HOME=str(self.home), AOPS_HOME=str(self.aops_home), PATH=str(self.root),
                        AOPS_NO_DISCOVER="1", AOPS_NO_TOOLS="1")
        for name in ("codex", "claude"):
            cli = self.root / name
            cli.write_text(f"#!{sys.executable}\n" + FAKE, encoding="utf-8")
            cli.chmod(0o700)
        (self.aops_home / "routing.yaml").write_text("""\
task_types:
  fixture:
    access: write
    route:
      - operator: codex
        model: sample
""", encoding="utf-8")

    def register(self, operator="codex", *, fmt=None, per_event=False, paths=None, prefix=None):
        claude = operator == "claude"
        fmt = fmt or ("json" if claude else "jsonl")
        if claude:
            argv = ["--output-format", "json"] if fmt == "json" else ["--verbose", "--output-format", "stream-json"]
        else:
            argv = ["--json", "--output-last-message", "{out_file}", "-"]
        if prefix is None:
            prefix = ["-p"] if claude else ["exec"]
        self.registry.write_text(f"""\
auto_discover: false
operators:
  {operator}:
    enabled: true
    cli: {"claude" if claude else "codex"}
    invoke:
      prefix: {json.dumps(prefix)}
      argv: {json.dumps(argv)}
      stdin: prompt
      access:
        write: []
    output:
      format: {fmt}
      answer_file: {str(not claude).lower()}
      error_field: is_error
      tokens_in: {json.dumps(paths or ["usage.input_tokens"])}
      tokens_out: ["usage.output_tokens"]
      tokens_per_event: {str(per_event).lower()}
    models:
      - id: sample
    accounts:
      - name: fixture
""", encoding="utf-8")

    def command(self, *args, env=None):
        return subprocess.run([sys.executable, CLI, *args], cwd=self.root, env=self.env if env is None else env,
                              capture_output=True, text=True, timeout=15)

    def rows(self):
        return [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines()]

    def attempt(self, stdout, *, operator="codex", outcome="ok", exit_code=0, delay=0, session=False):
        env = dict(self.env, FIXTURE_STDOUT=stdout, FIXTURE_DELAY=str(delay), FIXTURE_EXIT=str(exit_code))
        args = ["--claude-session", SESSION] if session else ["--raw"]
        result = self.command("run", "--task-type", "fixture", "--operator", operator, "--cwd", self.root,
                              "--prompt", "Synthetic request", "--timeout", "1" if delay else "5",
                              "--json", "--quiet", "--no-fallback", "--max-wait", "0", *args, env=env)
        self.assertEqual(result.returncode, 0 if outcome == "ok" else 4, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        answer = json.loads(result.stdout)
        attempt, = answer["attempts"]
        self.assertEqual(attempt["outcome"], outcome)
        self.assertNotIn("input_cache", attempt)
        self.assertNotIn("input_cache", answer)
        row = self.rows()[-1]
        self.assertEqual(row["outcome"], outcome)
        return row, answer

    def usage(self, *flags):
        result = self.command("usage", *flags)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def append(self, *fields):
        with self.ledger.open("a", encoding="utf-8") as ledger:
            for field in fields:
                row = dict(ts=datetime.datetime.now(datetime.timezone.utc).isoformat(), operator="codex",
                           model="sample", task_type="fixture", outcome="ok", duration_s=1) | field
                print(json.dumps(row), file=ledger)

    def test_native_receipts_roundtrip_and_default_totals(self):
        self.register()
        row, answer = self.attempt('{"type":"thread.started"}\r\n\n' + json.dumps(codex_receipt()))
        self.assertEqual(row["input_cache"], dict(input_tokens=100, read_tokens=90))
        self.assertEqual(answer["answer"], "finished")
        self.assertEqual(answer["attempts"][0]["tokens_in"], 100)
        self.register(per_event=True)
        row, _ = self.attempt(json.dumps(codex_receipt(300, 225, cache_write_input_tokens=75)))
        self.assertEqual(row["input_cache"], dict(input_tokens=300, read_tokens=225))

        self.register("claude")
        receipt = claude_receipt()
        row, answer = self.attempt(json.dumps(receipt, indent=2), operator="claude")
        self.assertEqual(row["input_cache"], dict(input_tokens=100, read_tokens=65))
        self.assertEqual((answer["attempts"][0]["tokens_in"], answer["total_list_cost_usd"]), (10, 0.25))
        self.register("claude", fmt="jsonl", paths=[f"usage.{field}" for field in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")])
        event = {"type": "assistant", "message": {"usage": {"input_tokens": 8}}}
        row, _ = self.attempt(json.dumps(event) + "\n" + json.dumps(receipt) + "\n", operator="claude")
        self.assertEqual((row["tokens_in"], row["input_cache"]), (100, dict(input_tokens=100, read_tokens=65)))
        self.append(dict(outcome="timeout"), dict(tokens_in=50))

        # The report can run with the original logs gone.
        for row in self.rows():
            if row.get("log"):
                Path(row["log"]).unlink()
        original = self.ledger.read_bytes()
        self.assertEqual(json.loads(self.usage("--cache-reads", "--days", "2", "--json")), [
            dict(operator="claude", model="sample", task_type="fixture", attempts=2, reported_attempts=2,
                 reported_input_tokens=200, reported_cache_read_tokens=130, cache_read_percent=65.0),
            dict(operator="codex", model="sample", task_type="fixture", attempts=4, reported_attempts=2,
                 reported_input_tokens=400, reported_cache_read_tokens=315, cache_read_percent=78.75),
        ])
        plain = self.usage("--cache-reads")
        self.assertIn("2/4 attempts reported (2 unknown)  Cache reads 315  Input tokens 400  Cache read share 78.75%", plain)
        self.assertIn("Prices can differ.", plain)
        self.assertEqual(json.loads(self.usage("--json")), [
            dict(operator="claude", model="sample", task_type="fixture", runs=2, ok=2, tokens_in=110,
                 tokens_out=14, seconds=sum(r["duration_s"] for r in self.rows() if r["operator"] == "claude"),
                 fail={}, total_list_cost_usd=0.5, list_cost_reported_attempts=2),
            dict(operator="codex", model="sample", task_type="fixture", runs=4, ok=3, tokens_in=450,
                 tokens_out=14, seconds=sum(r["duration_s"] for r in self.rows() if r["operator"] == "codex"),
                 fail={"timeout": 1}, total_list_cost_usd=None, list_cost_reported_attempts=0),
        ])
        self.assertEqual(self.ledger.read_bytes(), original)

    def test_native_receipt_validation(self):
        parse = runpy.run_path(str(CLI))["native_input_cache"]
        valid = json.dumps(codex_receipt())
        invalid = (True, "90", 90.0, -1, LIMIT + 1, None, [], {}, float("nan"), float("inf"))
        streams = [json.dumps(dict(type="turn.completed", usage=codex_receipt()["usage"] | {key: value}))
                   for key in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens") for value in invalid]
        streams += [json.dumps(codex_receipt(read=101)), json.dumps(codex_receipt(cache_write_input_tokens=11)),
                    '{"type":"turn.completed","usage":{"input_tokens":100}}', '{"type":"turn.completed","usage":[]}',
                    valid.replace('"input_tokens": 100', '"input_tokens": 10, "input_tokens": 100'),
                    valid + "\n" + valid, valid + '\n{"type":"turn.failed"}', valid + "\n{", 'notice\n' + valid,
                    '{"type":"item.completed","usage":{"input_tokens":1}}\n' + valid, '{"type":"item.completed"}',
                    "[]\n" + valid, '{"type":"turn.failed"}\n' + valid,
                    json.dumps(codex_receipt() | {"error": {"message": "interrupted"}}),
                    json.dumps(codex_receipt() | {"is_error": True})]
        for stdout in streams:
            with self.subTest(stdout=stdout):
                self.assertIsNone(parse("codex", "jsonl", stdout))
        receipt = json.dumps(claude_receipt())
        for stdout in (receipt + "\n" + receipt, receipt + '\n{"type":"assistant"}', receipt + "\n{"):
            self.assertIsNone(parse("claude", "jsonl", stdout))
        self.assertIsNone(parse("codex", "json", valid))
        self.assertIsNone(parse("alias", "jsonl", valid))

    def test_refused_codex_receipts_preserve_answers_and_previous_usage(self):
        self.register(per_event=True)
        valid = json.dumps(codex_receipt())
        for stdout, tokens_in in [(valid + "\n{", 100), (valid + "\n" + valid, 200),
                                  ('{"type":"<bad byte>"}\n' + valid, 100),
                                  (json.dumps(codex_receipt(total=float("nan"))), None)]:
            with self.subTest(stdout=stdout):
                row, answer = self.attempt(stdout)
                self.assertNotIn("input_cache", row)
                self.assertEqual((answer["answer"], row["tokens_in"], row["tokens_out"]),
                                 ("finished", tokens_in, 14 if tokens_in == 200 else 7))
        for settings in (dict(prefix=["exec", "resume", "--last"]), dict(operator="alias")):
            operator = settings.get("operator", "codex")
            self.register(**settings)
            row, _ = self.attempt(valid, operator=operator)
            self.assertNotIn("input_cache", row)

    def test_claude_failure_and_session_paths_do_not_create_attempt_counts(self):
        receipt = claude_receipt()
        self.register("claude")
        missing = dict(receipt["usage"])
        del missing["cache_creation_input_tokens"]
        overflowing = dict(receipt["usage"], input_tokens=LIMIT)
        for item, outcome in [(claude_receipt(usage=missing), "ok"), (claude_receipt(usage=overflowing), "ok"),
                              (claude_receipt(subtype="error_during_execution"), "ok"),
                              (claude_receipt(is_error=True), "error")]:
            with self.subTest(item=item):
                row, _ = self.attempt(json.dumps(item), operator="claude", outcome=outcome)
                self.assertNotIn("input_cache", row)
                self.assertEqual(row["list_cost_usd"], 0.25)
        transcript = self.home / ".claude" / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(self.root)) / (SESSION + ".jsonl")
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps(dict(type="user", cwd=str(self.root), sessionId=SESSION)) + "\n", encoding="utf-8")
        row, _ = self.attempt(json.dumps(receipt), operator="claude", session=True)
        self.assertEqual((row["list_cost_scope"], row["list_cost_usd"]), ("session", None))
        self.assertNotIn("input_cache", row)
        for option in ("--continue", "--resume=" + SESSION, "-r" + SESSION, "-pr" + SESSION):
            with self.subTest(option=option):
                self.register("claude", prefix=["-p", option])
                row, _ = self.attempt(json.dumps(receipt), operator="claude")
                self.assertNotIn("input_cache", row)

        self.register()
        for extras in (dict(outcome="error", exit_code=7), dict(outcome="timeout", delay=30)):
            with self.subTest(extras=extras):
                row, _ = self.attempt(json.dumps(codex_receipt()), **extras)
                self.assertEqual(row["tokens_in"], 100)
                self.assertNotIn("input_cache", row)

    def test_report_revalidates_rows_and_distinguishes_zero_and_unknown(self):
        cache = dict(input_tokens=9, read_tokens=8)
        for fields in (dict(claude_session=SESSION), dict(list_cost_scope="session"), dict(outcome="timeout"),
                       dict(operator="alias"), dict(role="health"), dict(outcome="fallback"),
                       dict(ts="2020-01-01T00:00:00+00:00")):
            self.append(dict(input_cache=cache) | fields)
        for counts in (dict(input_tokens=1, read_tokens=True), dict(input_tokens=1, read_tokens=2),
                       dict(input_tokens=0, read_tokens=0, extra=0), dict(input_tokens=LIMIT + 1, read_tokens=0),
                       dict(input_tokens="9", read_tokens=1), dict(input_tokens=9, read_tokens=float("nan")),
                       dict(input_tokens=9), []):
            self.append(dict(input_cache=counts))
        self.register()
        row, _ = self.attempt(json.dumps(codex_receipt(0, 0)))
        self.assertEqual(row["input_cache"], dict(input_tokens=0, read_tokens=0))
        row, _ = self.attempt(json.dumps(codex_receipt(LIMIT, LIMIT - 1)))
        self.assertEqual(row["input_cache"], dict(input_tokens=LIMIT, read_tokens=LIMIT - 1))
        self.append(dict(task_type="zero", input_cache=dict(input_tokens=0, read_tokens=0)),
                    dict(task_type="zero-read", input_cache=dict(input_tokens=5, read_tokens=0)))
        original = self.ledger.read_bytes()
        self.assertEqual(json.loads(self.usage("--cache-reads", "--json", "--days", "2")), [
            dict(operator="alias", model="sample", task_type="fixture", attempts=1, reported_attempts=0,
                 reported_input_tokens=None, reported_cache_read_tokens=None, cache_read_percent=None),
            dict(operator="codex", model="sample", task_type="fixture", attempts=13, reported_attempts=2,
                 reported_input_tokens=LIMIT, reported_cache_read_tokens=LIMIT - 1, cache_read_percent=100.0),
            dict(operator="codex", model="sample", task_type="zero", attempts=1, reported_attempts=1,
                 reported_input_tokens=0, reported_cache_read_tokens=0, cache_read_percent=None),
            dict(operator="codex", model="sample", task_type="zero-read", attempts=1, reported_attempts=1,
                 reported_input_tokens=5, reported_cache_read_tokens=0, cache_read_percent=0.0),
        ])
        plain = self.usage("--cache-reads")
        self.assertIn("0/1 attempts reported (1 unknown)  Cache reads unknown  Input tokens unknown  Cache read share unknown", plain)
        self.assertIn("Cache reads 0  Input tokens 0  Cache read share unknown", plain)
        self.assertEqual(self.ledger.read_bytes(), original)

    def test_conflicts_both_orders_and_empty_reports(self):
        for mode in (("--report",), ("--friction",), ("--retry-budget", "0"), ("--by-model",),
                     ("--token-coverage",), ("--health",)):
            for flags in (("--cache-reads", *mode), (*mode, "--cache-reads")):
                with self.subTest(flags=flags):
                    result = self.command("usage", *flags)
                    self.assertEqual((result.returncode, result.stdout), (2, ""))
                    error = result.stderr.splitlines()[-1]
                    for phrase in ("not allowed", "--cache-reads", mode[0]):
                        self.assertIn(phrase, error)
        self.assertEqual(self.usage("--cache-reads", "--json"), "[]\n")
        self.assertEqual(self.usage("--cache-reads"), "no ledger rows in the last 7 days\n")
        self.assertEqual(self.usage("--token-coverage", "--health", "--json"), "[]\n")
        self.assertFalse(self.ledger.exists())


if __name__ == "__main__":
    unittest.main()
