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
import sys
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
        self.sibling = self.cwd / "payload"
        self.sibling.write_bytes(self.payload)
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.reference = self.root / "trusted.json"

    def review(self, *options, cwd=None):
        registry = SimpleNamespace(operators={"builder": {}}, defaults={"max_depth": 1},
                                   task=lambda key: (key, {"access": "read"}))
        self.reviewer = Mock(return_value={"ok": True, "operator": "fixture", "model": "fixture",
                                           "answer": "VERDICT: APPROVE", "attempts": []})
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch.object(aops, "Registry", return_value=registry) as self.registry,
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
        return stderr

    def cli(self, *args):
        env = dict(os.environ, AOPS_HOME=str(self.root / "no-registry"))
        return subprocess.run([sys.executable, str(ROOT / "bin" / "aops"), *args],
                              env=env, capture_output=True, timeout=5)

    def write_reference(self):
        files = {"payload": self.digest, "diff.txt": hashlib.sha256(self.artifact.read_bytes()).hexdigest()}
        self.reference.write_text(json.dumps(files, indent=2), encoding="utf-8")
        return files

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

    def test_manifest_cli_is_canonical_without_operator_setup(self):
        nested = self.cwd / ".hidden"
        nested.mkdir()
        binary = self.payload * 10000
        (nested / "é").write_bytes(binary)
        (self.cwd / "empty").mkdir()
        alias = self.root / "alias"
        alias.symlink_to(self.cwd, target_is_directory=True)
        files = self.write_reference()
        files[".hidden/é"] = hashlib.sha256(binary).hexdigest()
        expected = (json.dumps(files, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        result = self.cli("manifest", "--cwd", str(alias))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))
        self.assertFalse((self.root / "no-registry").exists())
        result = self.cli("manifest")
        self.assertEqual((result.returncode, result.stdout), (2, b""))
        self.assertIn(b"--cwd", result.stderr)

    def test_manifest_detects_changed_sibling_before_review_dispatch(self):
        files = self.write_reference()
        guard = ("--expect-file", f"diff.txt={files['diff.txt']}")
        manifest = ("--expect-manifest", str(self.reference))
        code, stdout, stderr = self.review(*guard, *manifest)
        self.assertEqual((code, stderr), (0, ""))
        canonical = (json.dumps(files, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        metadata = json.loads(stdout)["review_input"]
        self.assertEqual(metadata["manifest"], {"sha256": hashlib.sha256(canonical).hexdigest(), "file_count": 2})
        self.assertNotIn("payload", self.reviewer.call_args.args[3])
        self.assertNotIn(self.digest, self.reviewer.call_args.args[3])

        self.sibling.write_bytes(b"stale sibling")
        code, stdout, stderr = self.review(*guard)
        self.assertEqual((code, stderr), (0, ""))
        self.reviewer.assert_called_once()
        self.assertNotIn("manifest", json.loads(stdout)["review_input"])
        error = self.assert_rejected(r"manifest mismatch.*1 changed", *guard, *manifest)
        self.registry.assert_not_called()
        for private in ("payload", self.digest, "stale sibling"):
            self.assertNotIn(private, error)

    def test_manifest_detects_added_removed_and_renamed_files(self):
        self.write_reference()
        manifest = ("--expect-manifest", str(self.reference))
        added = self.cwd / "private-name"
        added.touch()
        self.assert_rejected(r"0 missing, 1 added, 0 changed", *manifest)
        added.unlink()
        self.sibling.rename(added)
        self.assert_rejected(r"1 missing, 1 added, 0 changed", *manifest)
        added.unlink()
        self.assert_rejected(r"1 missing, 0 added, 0 changed", *manifest)

    def test_manifest_rejects_unsupported_export_entries(self):
        nested = self.cwd / "nested"
        nested.mkdir()
        for path, create, remove, error in (
            (self.cwd / ".git", Path.mkdir, Path.rmdir, b"Use an export"),
            (nested / ".git", Path.touch, Path.unlink, b"Use an export"),
            (self.cwd / ".GIT", Path.mkdir, Path.rmdir, b"Use an export"),
            (self.cwd / "link", lambda p: p.symlink_to(self.sibling), Path.unlink, b"symlink or special file"),
            (self.cwd / "link-dir", lambda p: p.symlink_to(nested), Path.unlink, b"symlink or special file"),
            (self.cwd / "pipe", os.mkfifo, Path.unlink, b"symlink or special file"),
        ):
            with self.subTest(path=path.name):
                create(path)
                result = self.cli("manifest", "--cwd", str(self.cwd))
                self.assertEqual((result.returncode, result.stdout), (2, b""))
                self.assertIn(error, result.stderr)
                remove(path)

        metadata = self.cwd / ".Git"
        metadata.mkdir()
        result = self.cli("manifest", "--cwd", str(metadata))
        self.assertEqual((result.returncode, result.stdout), (2, b""))
        self.assertIn(b"Use an export", result.stderr)

    def test_manifest_rejects_unreadable_files(self):
        self.write_reference()
        real_open = os.open

        def fail_one_file(path, *args, **kwargs):
            if path == self.sibling.name:
                raise PermissionError()
            return real_open(path, *args, **kwargs)

        with patch.object(aops.os, "open", side_effect=fail_one_file):
            self.assert_rejected("could not read the export", "--expect-manifest", str(self.reference))

    def test_manifest_rejects_invalid_reference_json(self):
        manifest = ("--expect-manifest", str(self.reference))
        for name in ("", "/file", "../file", "sub/../file", "./file", "sub//file", "sub/", "a\0b"):
            with self.subTest(name=name):
                self.reference.write_text(json.dumps({name: self.digest}), encoding="utf-8")
                self.assert_rejected("canonical relative POSIX paths", *manifest)
        for invalid, error in (
            (f'{{"payload":"{self.digest}","pay\\u006coad":"{self.digest}"}}', "unique paths"),
            ("[]", "JSON object"),
            (json.dumps({"payload": 123}), "lowercase SHA256"),
            (json.dumps({"payload": self.digest.upper()}), "lowercase SHA256"),
            (json.dumps({"payload": "abc"}), "lowercase SHA256"),
        ):
            self.reference.write_text(invalid, encoding="utf-8")
            self.assert_rejected(error, *manifest)

    def test_manifest_requires_external_regular_reference_and_explicit_cwd(self):
        self.assert_rejected("could not read --expect-manifest", "--expect-manifest", str(self.reference))
        self.write_reference()
        link = self.root / "linked.json"
        link.symlink_to(self.reference)
        pipe = self.root / "pipe"
        os.mkfifo(pipe)
        for path in (link, pipe, self.root):
            self.assert_rejected("regular local file", "--expect-manifest", str(path))
        inside = self.cwd / self.reference.name
        self.reference.rename(inside)
        alias = self.root / "alias"
        alias.symlink_to(self.cwd, target_is_directory=True)
        self.assert_rejected("outside the export", "--expect-manifest", str(alias / inside.name))
        result = self.cli("review", "--builder", "builder", "--expect-manifest", str(inside))
        self.assertEqual((result.returncode, result.stdout), (2, b""))
        self.assertIn(b"requires explicit --cwd", result.stderr)
        for options in (("--working-tree",), ("--git-range", "HEAD"), ("--expect-head", "0" * 40)):
            self.assert_rejected("cannot be used with", "--expect-manifest", str(inside), *options)
            self.registry.assert_not_called()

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
