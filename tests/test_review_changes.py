import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin" / "aops"
GIT = shutil.which("git")


class ReviewChangesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cwd = self.root / "export"
        self.cwd.mkdir()
        self.theme = self.cwd / "theme.css"
        self.theme.write_text("body { color: black; }\n")
        self.diff = self.root / "input.diff"
        self.diff.write_text("+fixture review input\n")
        self.reference = self.root / "trusted.json"
        self.out = self.root / "review.txt"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        if GIT:
            (self.bin / "git").symlink_to(GIT)
        home = self.root / "home"
        home.mkdir()
        self.registry = self.root / "registry"
        self.registry.mkdir()
        self.env = {"HOME": str(home), "PATH": str(self.bin), "AOPS_HOME": str(self.registry),
                    "AOPS_NO_DISCOVER": "1", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        (self.registry / "routing.yaml").write_text("""\
task_types:
  code-review:
    access: read
    route:
      - operator: first
        model: fixture
      - operator: second
        model: fixture
""")
        for name in ("first", "second"):
            fake = self.bin / name
            fake.write_text(f"#!{sys.executable}\n" + """\
from pathlib import Path
import sys
import time

path = Path(__file__)
sys.stdin.read()
path.with_suffix('.call').touch()
deadline = time.monotonic() + 10
while path.with_suffix('.pause').exists():
    if time.monotonic() >= deadline:
        sys.exit('Mock reviewer timed out')
    time.sleep(0.01)
sys.stdout.write(path.with_suffix('.reply').read_text())
status = path.with_suffix('.status')
sys.exit(int(status.read_text()) if status.exists() else 0)
""")
            fake.chmod(0o700)
        (self.bin / "second.reply").write_text("VERDICT: APPROVE\n")
        self.configure()
        self.reply()

    def configure(self, structured=False):
        schema = "      review_schema: claude\n" if structured else ""
        (self.registry / "operators.yaml").write_text(f"""\
auto_discover: false
defaults:
  global_concurrency: 1
  slot_wait_seconds: 4
operators:
  first:
    enabled: true
    cli: first
    invoke:
      argv: ["--output-format", "json"]
      stdin: prompt
      access:
        read: []
    output:
      format: json
      tokens_in: usage.input_tokens
      tokens_out: usage.output_tokens
{schema}    models:
      - id: fixture
    accounts:
      - name: fixture
  second:
    enabled: true
    cli: second
    invoke:
      argv: []
      stdin: prompt
      access:
        read: []
    models:
      - id: fixture
    accounts:
      - name: fixture
""")

    def reply(self, text="VERDICT: APPROVE\n", **fields):
        (self.bin / "first.reply").write_text(json.dumps({
            "result": text, "is_error": False, "usage": {"input_tokens": 17, "output_tokens": 9},
            "total_cost_usd": 0.0125, **fields,
        }))

    def file_pin(self):
        return ("--expect-file", f"theme.css={hashlib.sha256(self.theme.read_bytes()).hexdigest()}")

    def manifest_pin(self, indent=None):
        digest = hashlib.sha256(self.theme.read_bytes()).hexdigest()
        self.reference.write_text(json.dumps({"theme.css": digest}, indent=indent))
        return ("--expect-manifest", str(self.reference))

    def edit_theme(self):
        self.theme.write_text("body { color: red; }\n")

    def git(self, *args):
        return subprocess.check_output([GIT, "-C", self.cwd, *args], env=self.env,
                                       stderr=subprocess.PIPE, text=True, timeout=5).strip()

    def commit(self, message):
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                 "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def review(self, *pins, change=None, ready=None, cwd=None, as_json=True, code=4):
        pause = self.bin / "first.pause"
        if change and ready is None:
            pause.touch()
            ready = (self.bin / "first.call").exists
        argv = [sys.executable, CLI, "review", "--builder", "human", "--allow-unknown-builder",
                "--diff-file", str(self.diff), "--cwd", str(cwd or self.cwd), "--out", str(self.out),
                "--max-wait", "10", "--timeout", "12", *pins]
        if as_json:
            argv.append("--json")
        stderr_file = self.root / "stderr"
        with (stderr_file.open("w") as errors,
              subprocess.Popen(argv, cwd=self.root, env=self.env, stdout=subprocess.PIPE,
                               stderr=errors, text=True) as proc):
            try:
                if change:
                    deadline = time.monotonic() + 10
                    while not ready() and proc.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(ready(), f"CLI did not reach the expected pause:\n{stderr_file.read_text()}")
                    change()
                    pause.unlink(missing_ok=True)
                stdout, _ = proc.communicate(timeout=15)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
        stderr = stderr_file.read_text()
        self.assertEqual(proc.returncode, code, f"{stdout}\n{stderr}")
        return (json.loads(stdout) if as_json else stdout), stderr

    def assert_stale(self, result, stderr, *, outcome="error", original_out=None, waited=False):
        self.assertEqual((result["ok"], result["verdict"], result["answer"]), (False, None, ""))
        self.assertEqual(result["outcome"], "inputs_changed")
        self.assertRegex(result["reason"], r"inputs changed or could not be verified.*revision and retry")
        self.assertNotIn("-> ok", stderr)
        self.assertEqual(stderr.count("waiting for capacity"), int(waited))
        self.assertFalse((self.bin / "second.call").exists())
        if original_out is None:
            self.assertFalse(self.out.exists())
        else:
            self.assertEqual(self.out.read_text(), original_out)
        attempt, = result["attempts"]
        rows = [json.loads(line) for line in (self.registry / "ledger.jsonl").read_text().splitlines()]
        self.assertEqual([row["outcome"] for row in rows], [outcome])
        self.assertNotIn("attempt 2:", stderr)
        row, = rows
        self.assertEqual(attempt["outcome"], outcome)
        self.assertEqual(result["total_list_cost_usd"], 0.0125)
        self.assertEqual((attempt["tokens_in"], attempt["tokens_out"], attempt["list_cost_usd"]), (17, 9, 0.0125))
        self.assertGreaterEqual(attempt["duration_s"], 0)
        for key, value in attempt.items():
            if key != "effort":
                self.assertEqual(row[key], value)

    def test_changed_file_discards_verdict_and_preserves_existing_output(self):
        self.out.write_text("existing review\n")
        result, stderr = self.review(*self.file_pin(), change=self.edit_theme)
        self.assert_stale(result, stderr, original_out="existing review\n")
        self.assertNotIn(self.theme.read_text().strip(), json.dumps(result) + stderr)

    def test_stale_malformed_reply_does_not_dispatch_fallback(self):
        self.reply("The mock omitted its verdict.")
        result, stderr = self.review(*self.file_pin(), change=self.theme.unlink)
        self.assert_stale(result, stderr)

    def test_changed_manifest_discards_structured_request_changes(self):
        self.configure(structured=True)
        self.reply("", structured_output={"verdict": "REQUEST_CHANGES", "findings": []})
        result, stderr = self.review(*self.manifest_pin(), change=self.edit_theme)
        self.assert_stale(result, stderr)

    def test_replacing_export_and_reference_cannot_approve(self):
        def replace_both():
            self.edit_theme()
            (self.cwd / "theme.css").replace(self.cwd / "private-fixture.css")
            new_reference = self.root / "replacement.json"
            new_reference.write_text(json.dumps({"private-fixture.css": hashlib.sha256(
                (self.cwd / "private-fixture.css").read_bytes()).hexdigest()}))
            new_reference.replace(self.reference)

        result, stderr = self.review(*self.manifest_pin(), change=replace_both)
        self.assert_stale(result, stderr)
        self.assertNotIn("private-fixture.css", json.dumps(result) + stderr)

    @unittest.skipUnless(GIT, "Git required for repository fixture")
    def test_changed_head_discards_verdict(self):
        self.git("init", "--quiet")
        head = self.commit("first commit")
        result, stderr = self.review("--expect-head", head, change=lambda: self.commit("second commit"))
        self.assert_stale(result, stderr)

    @unittest.skipUnless(GIT, "Git required for repository fixture")
    def test_stable_head_and_file_allow_changes_to_unpinned_files(self):
        self.git("init", "--quiet")
        head = self.commit("first commit")
        result, _ = self.review("--expect-head", head, *self.file_pin(), code=0,
                                change=lambda: (self.cwd / "unlisted.css").touch())
        self.assertEqual((result["ok"], result["verdict"], result["review_input"]["head"]), (True, "APPROVE", head))
        self.assertEqual(json.loads(self.out.read_text()), result)

    def test_stable_manifest_accepts_equivalent_reference_format(self):
        result, _ = self.review(*self.manifest_pin(), change=lambda: self.manifest_pin(indent=2), code=0)
        self.assertEqual((result["ok"], result["verdict"]), (True, "APPROVE"))
        self.assertEqual(result["review_input"]["manifest"]["file_count"], 1)

    def test_retargeted_cwd_discards_text_verdict_even_with_matching_file(self):
        alias = self.root / "alias"
        alias.symlink_to(self.cwd, target_is_directory=True)
        other = self.root / "other"
        other.mkdir()
        shutil.copyfile(self.theme, other / self.theme.name)

        def retarget():
            alias.unlink()
            alias.symlink_to(other, target_is_directory=True)

        self.out.write_text("existing review\n")
        stdout, stderr = self.review(*self.file_pin(), cwd=alias, change=retarget, as_json=False)
        self.assertEqual(stdout.strip(), "")
        self.assertEqual(stderr.splitlines()[-1],
                         "aops: Review inputs changed or could not be verified. Check the intended revision and retry.")
        self.assertEqual(stderr.count("Check the intended revision and retry"), 1)
        self.assertNotIn("no operator finished the task", stderr)
        self.assertEqual(self.out.read_text(), "existing review\n")
        self.assertFalse((self.bin / "second.call").exists())

    def test_changes_while_waiting_for_a_dispatch_slot_block_the_first_call(self):
        slots = self.registry / "run" / "slots"
        slots.mkdir(parents=True)
        with (slots / "global.0").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)

            def edit_and_release():
                self.edit_theme()
                fcntl.flock(lock, fcntl.LOCK_UN)

            result, _ = self.review(*self.file_pin(), ready=(slots / "op-first.0").exists,
                                    change=edit_and_release)
        self.assertEqual((result["ok"], result["verdict"], result["attempts"]), (False, None, []))
        self.assertEqual(result["outcome"], "inputs_changed")
        self.assertFalse((self.bin / "first.call").exists())
        self.assertFalse((self.bin / "second.call").exists())
        self.assertFalse((self.registry / "ledger.jsonl").exists())
        self.assertFalse(self.out.exists())

    def test_stale_quota_attempt_keeps_cooldown_without_fallback(self):
        self.reply("weekly quota limit reached")
        (self.bin / "first.status").write_text("1")
        result, stderr = self.review(*self.file_pin(), change=self.edit_theme)
        self.assert_stale(result, stderr, outcome="quota")
        state = json.loads((self.registry / "state.json").read_text())
        cooldown = state["cooldowns"]["first/fixture"]
        self.assertEqual(cooldown["reason"], "quota")
        self.assertGreater(cooldown["until"], time.time() + 5 * 3600)

    def test_changed_file_blocks_quota_fallback_waiting_for_global_slot(self):
        self.reply("weekly quota limit reached")
        (self.bin / "first.status").write_text("1")
        slots = self.registry / "run" / "slots"
        slots.mkdir(parents=True)
        with ((slots / "key-second-acct_fixture.0").open("a") as first,
              (slots / "key-second-acct_fixture.1").open("a") as second,
              (slots / "global.0").open("a") as global_slot):
            for lock in (first, second):
                fcntl.flock(lock, fcntl.LOCK_EX)

            def waiting_for_global_slot():
                if not (slots / "op-second.0").exists():
                    if "waiting for capacity" in (self.root / "stderr").read_text():
                        fcntl.flock(global_slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        for lock in (first, second):
                            fcntl.flock(lock, fcntl.LOCK_UN)
                return (slots / "op-second.0").exists()

            def edit_and_release():
                self.edit_theme()
                fcntl.flock(global_slot, fcntl.LOCK_UN)

            result, stderr = self.review(*self.file_pin(), change=edit_and_release, ready=waiting_for_global_slot)
        self.assert_stale(result, stderr, outcome="quota", waited=True)
        state = json.loads((self.registry / "state.json").read_text())
        self.assertEqual(state["cooldowns"]["first/fixture"]["reason"], "quota")

    def test_stable_file_records_quota_fallback_before_worker_result(self):
        self.reply("weekly quota limit reached")
        (self.bin / "first.status").write_text("1")
        result, stderr = self.review(*self.file_pin(), code=0)
        self.assertEqual((result["verdict"], result["reviewer"]), ("APPROVE", "second"))
        self.assertIn("attempt 2: second/fixture", stderr)
        rows = [json.loads(line) for line in (self.registry / "ledger.jsonl").read_text().splitlines()]
        self.assertEqual([(row["operator"], row["outcome"]) for row in rows],
                         [("first", "quota"), ("second", "fallback"), ("second", "ok")])

    def test_changes_during_capacity_wait_preserve_the_first_receipt(self):
        self.reply("The mock omitted its verdict.")
        slots = self.registry / "run" / "slots"
        slots.mkdir(parents=True)
        with ((slots / "key-second-acct_fixture.0").open("a") as first,
              (slots / "key-second-acct_fixture.1").open("a") as second):
            for lock in (first, second):
                fcntl.flock(lock, fcntl.LOCK_EX)

            def edit_and_release():
                self.edit_theme()
                for lock in (first, second):
                    fcntl.flock(lock, fcntl.LOCK_UN)

            result, stderr = self.review(*self.file_pin(), change=edit_and_release,
                                         ready=lambda: "waiting for capacity" in (self.root / "stderr").read_text())
        self.assert_stale(result, stderr, waited=True)
