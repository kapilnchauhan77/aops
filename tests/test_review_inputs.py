from contextlib import nullcontext, redirect_stderr, redirect_stdout
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("aops", str(ROOT / "bin" / "aops"))
aops = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(aops)

ZERO_HASH = "0" * 64


class ReviewInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cwd = self.root / "export"
        self.cwd.mkdir()
        self.artifact = self.cwd / "diff.txt"
        self.artifact.write_text("diff fixture", encoding="utf-8")
        self.payload = b"fixture\x00\xff\r\n"
        (self.cwd / "payload").write_bytes(self.payload)
        self.digest = hashlib.sha256(self.payload).hexdigest()

    def review(self, *options, cwd=None):
        registry = SimpleNamespace(operators={"builder": {}}, defaults={"max_depth": 1},
                                   task=lambda key: (key, {"access": "read"}))
        self.reviewer = Mock(return_value={"ok": True, "operator": "fixture", "model": "fixture",
                                           "answer": "VERDICT: APPROVE", "attempts": []})
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(aops, "Registry", return_value=registry),
              patch.object(aops, "task_claim", return_value=nullcontext()),
              patch.object(aops, "run_task", self.reviewer),
              patch.object(aops.signal, "signal"), redirect_stdout(stdout), redirect_stderr(stderr)):
            code = aops.main(["review", "--builder", "builder", "--cwd", str(cwd or self.cwd),
                              "--diff-file", str(self.artifact), "--json", *options])
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_rejected(self, error, *options, cwd=None):
        code, stdout, stderr = self.review(*options, cwd=cwd)
        self.assertEqual((code, stdout), (2, ""))
        self.assertRegex(stderr, error)
        self.reviewer.assert_not_called()

    def init_git(self):
        def git(*args, data=None):
            env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
            env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            return subprocess.check_output(["git", "-C", str(self.root), *args], input=data,
                                           env=env, stderr=subprocess.PIPE).decode().strip()

        git("init", "--quiet")
        tree = git("hash-object", "-t", "tree", "-w", "--stdin", data=b"")
        ident = "Fixture <fixture@example.test> 1700000000 +0000"
        commit = f"tree {tree}\nauthor {ident}\ncommitter {ident}\n\nFixture\n".encode()
        head = git("hash-object", "-t", "commit", "-w", "--stdin", data=commit)
        git("update-ref", "HEAD", head)
        return head

    def test_json_hashes_final_artifact_and_only_requested_files(self):
        self.artifact.write_text("é" * 10, encoding="utf-8")
        (self.cwd / "second").write_bytes(b"")
        alias = self.root / "alias"
        alias.symlink_to(self.cwd, target_is_directory=True)
        with patch.object(aops, "MAX_ARTIFACT_BYTES", 7):
            code, stdout, stderr = self.review("--expect-file", f"./payload={self.digest.upper()}",
                                              "--expect-file", f"second={hashlib.sha256(b'').hexdigest()}",
                                              cwd=alias)
        self.assertEqual((code, stderr), (0, ""))
        result = json.loads(stdout)
        self.assertEqual(result["verdict"], "APPROVE")
        artifact = ("Diff:\n\n\n[truncated by aops: the artifact is larger than 7 bytes. "
                    "Read the rest from the working directory.]")
        metadata = result["review_input"]
        self.assertEqual(metadata, {"cwd": str(self.cwd.resolve()), "head": None,
                                    "artifact_sha256": hashlib.sha256(artifact.encode()).hexdigest(),
                                    "verified_files": {"payload": self.digest,
                                                       "second": hashlib.sha256(b"").hexdigest()}})
        prompt = self.reviewer.call_args.args[3]
        self.assertIn(f"[artifact]\n{artifact}\n[end of artifact]\n\nStart your final answer", prompt)
        self.assertIn("VERDICT: REQUEST_CHANGES", prompt.split("[end of artifact]")[-1])
        for value in (metadata["cwd"], metadata["artifact_sha256"], self.digest, "verified_files"):
            self.assertNotIn(value, prompt)

    def test_rejects_missing_and_mismatched_files(self):
        self.assert_rejected(r"missing.*(not found|missing)|(?:not found|missing).*absent",
                             "--expect-file", f"absent={ZERO_HASH}")
        self.assert_rejected(r"[Mm]ismatch.*payload|payload.*[Mm]ismatch",
                             "--expect-file", f"payload={ZERO_HASH}")

    def test_rejects_malformed_conflicting_and_unsafe_file_guards(self):
        outside = self.root / "outside"
        outside.write_bytes(self.payload)
        (self.cwd / "escape").symlink_to(outside)
        for value in ("payload", "payload=abc", f"={self.digest}", f"../outside={self.digest}",
                      f"{outside}={self.digest}", f"escape={self.digest}", f".={self.digest}"):
            with self.subTest(value=value):
                self.assert_rejected(r"--expect-file", "--expect-file", value)
        self.assert_rejected(r"[Cc]onflict.*payload", "--expect-file", f"payload={self.digest}",
                             "--expect-file", f"./payload={ZERO_HASH}")

    @unittest.skipUnless(shutil.which("git"), "Git required for repository fixture")
    def test_head_guards_check_full_head(self):
        head = self.init_git()
        code, stdout, stderr = self.review("--expect-head", head.upper(), cwd=self.root)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["review_input"]["head"], head)
        self.assert_rejected(r"[Mm]ismatch.*HEAD|HEAD.*[Mm]ismatch", "--expect-head", "0" * len(head), cwd=self.root)
        self.assert_rejected(r"checkout root", "--expect-head", head)
        self.assert_rejected(r"--expect-head.*full", "--expect-head", head[:8])

    @unittest.skipUnless(shutil.which("git"), "Git required for repository fixture")
    def test_export_ignores_parent_head_without_git_opt_in(self):
        head = self.init_git()
        code, stdout, stderr = self.review()
        self.assertEqual((code, stderr), (0, ""))
        self.assertIsNone(json.loads(stdout)["review_input"]["head"])
        code, stdout, stderr = self.review("--working-tree")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["review_input"]["head"], head)

    def test_redirected_git_cannot_identify_this_checkout(self):
        (self.cwd / ".git").mkdir()
        for name in ("GIT_DIR", "GIT_WORK_TREE"):
            with patch.dict(os.environ, {name: str(self.root)}), patch.object(aops, "_git") as git:
                code, stdout, _ = self.review()
                self.assertEqual(code, 0)
                self.assertIsNone(json.loads(stdout)["review_input"]["head"])
                self.assert_rejected("overrides", "--expect-head", "0" * 40)
                git.assert_not_called()

    def test_missing_git_allows_unguarded_review(self):
        (self.cwd / ".git").mkdir()
        with patch.object(aops.subprocess, "run", side_effect=FileNotFoundError("git")):
            code, stdout, stderr = self.review()
            self.assertEqual((code, stderr), (0, ""))
            self.assertIsNone(json.loads(stdout)["review_input"]["head"])
            self.assert_rejected(r"HEAD.*unavailable", "--expect-head", "0" * 40)
