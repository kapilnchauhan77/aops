import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_review_changes as fixtures


@unittest.skipUnless(fixtures.GIT, "Git required for repository fixture")
class GuardWorktreeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ReviewChangesTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.git = self.fixture.git
        self.review = self.fixture.review
        self.git("init", "--quiet")
        self.tracked = self.fixture.cwd / "nested" / "tracked.txt"
        self.tracked.parent.mkdir()
        self.tracked.write_bytes(b"base\n")
        (self.fixture.cwd / ".gitignore").write_text("*.ignored\n")
        self.git("add", "--", "nested/tracked.txt", ".gitignore")
        self.head = self.fixture.commit("base")
        self.guard = ("--working-tree", "--guard-worktree")

    def test_changed_untracked_file_discards_verdict_and_retry_succeeds(self):
        self.fixture.out.write_text("existing review\n")
        theme = self.fixture.theme
        theme.write_bytes(b"body { color: blue; }\n")

        result, stderr = self.review(*self.guard, "--expect-head", self.head,
                                     change=lambda: theme.write_bytes(b"body { color: pink; }\n"))
        self.fixture.assert_stale(result, stderr, original_out="existing review\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        initial = result["review_input"]["worktree_sha256"]
        combined = json.dumps(result) + stderr
        self.assertNotIn("theme.css", combined)
        self.assertNotIn("body { color:", combined)

        result, _ = self.review(*self.guard, "--expect-head", self.head, code=0)
        self.assertEqual(result["verdict"], "APPROVE")
        self.assertNotEqual(result["review_input"]["worktree_sha256"], initial)
        self.assertEqual(json.loads(self.fixture.out.read_text()), result)

    def test_stable_linked_worktree_with_file_pin_and_ignored_edits(self):
        main = self.fixture.cwd
        linked = self.fixture.root / "linked"
        self.git("worktree", "add", "--quiet", "--detach", str(linked), self.head)
        self.fixture.cwd = linked
        tracked = linked / "nested" / "tracked.txt"
        tracked.write_bytes(b"staged\n")
        self.git("add", "--", "nested/tracked.txt")
        (linked / "new\tstyle\n.css").write_bytes(b"private fixture\x00\xff")
        (linked / "local.ignored").write_bytes(b"before")
        pin = f"nested/tracked.txt={hashlib.sha256(tracked.read_bytes()).hexdigest()}"
        index = Path(self.git("rev-parse", "--git-path", "index"))
        objects = main / ".git" / "objects"

        def git_state():
            return index.read_bytes(), {p.relative_to(objects): p.read_bytes()
                                        for p in objects.rglob("*") if p.is_file()}

        before = git_state()

        def edit_ignored():
            (linked / "local.ignored").write_bytes(b"after")
            (linked / "empty").mkdir()

        result, _ = self.review(*self.guard, "--expect-head", self.head, "--expect-file", pin,
                                change=edit_ignored, code=0)
        self.assertEqual(result["verdict"], "APPROVE")
        receipt = result["review_input"]
        self.assertEqual(set(receipt), {"cwd", "head", "artifact_sha256", "verified_files", "worktree_sha256"})
        self.assertEqual(receipt["head"], self.head)
        self.assertEqual(receipt["verified_files"], {"nested/tracked.txt": pin.split("=")[1]})
        self.assertRegex(receipt["worktree_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(before, git_state())

    def test_checkout_changes_discard_reply_without_fallback(self):
        # HEAD diff can stay the same across index-only and mode-only changes.
        self.fixture.reply("The mock omitted its verdict.")
        self.git("config", "core.filemode", "false")
        self.tracked.write_bytes(b"edit\n")
        changes = (
            ("index only", lambda: self.git("add", "--", "nested/tracked.txt")),
            ("tracked bytes", lambda: self.tracked.write_bytes(b"next\n")),
            ("executable bits", lambda: self.tracked.chmod(0o755)),
            ("tracked deletion", self.tracked.unlink),
            ("untracked addition", lambda: (self.tracked.parent / "new.css").touch()),
            ("untracked rename", lambda: self.fixture.theme.rename(self.fixture.cwd / "renamed.css")),
            ("untracked deletion", lambda: (self.fixture.cwd / "renamed.css").unlink()),
            ("HEAD", lambda: self.fixture.commit("next")),
            ("unsupported entry", lambda: os.mkfifo(self.fixture.cwd / "private-fifo")),
        )
        for case, edit in changes:
            with self.subTest(case=case):
                (self.fixture.bin / "first.call").unlink(missing_ok=True)
                result, stderr = self.review(*self.guard, change=edit)
                self.assertEqual(result["outcome"], "inputs_changed")
                self.assertEqual((result["verdict"], result["answer"]), (None, ""))
                self.assertEqual(len(result["attempts"]), 1)
                self.assertNotIn("private-fifo", json.dumps(result) + stderr)
                self.assertFalse(self.fixture.out.exists())
                self.assertFalse((self.fixture.bin / "second.call").exists())

    def test_waiting_for_dispatch_rechecks_the_snapshot(self):
        slots = self.fixture.registry / "run" / "slots"
        slots.mkdir(parents=True)
        with (slots / "global.0").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)

            def edit_and_release():
                self.fixture.edit_theme()
                fcntl.flock(lock, fcntl.LOCK_UN)

            result, _ = self.review(*self.guard, ready=(slots / "op-first.0").exists, change=edit_and_release)
        self.assertEqual(result["outcome"], "inputs_changed")
        self.assertEqual(result["attempts"], [])
        self.assert_no_dispatch()

    def test_untracked_edit_during_capacity_wait_keeps_the_first_receipt(self):
        self.fixture.out.write_text("existing review\n")
        self.fixture.reply("The mock omitted its verdict.")
        slots = self.fixture.registry / "run" / "slots"
        slots.mkdir(parents=True)
        with ((slots / "key-second-acct_fixture.0").open("a") as first,
              (slots / "key-second-acct_fixture.1").open("a") as second):
            for lock in (first, second):
                fcntl.flock(lock, fcntl.LOCK_EX)

            def edit_and_release():
                self.fixture.edit_theme()
                for lock in (first, second):
                    fcntl.flock(lock, fcntl.LOCK_UN)

            stderr_file = self.fixture.root / "stderr"
            result, stderr = self.review(
                *self.guard, change=edit_and_release,
                ready=lambda: "waiting for capacity" in stderr_file.read_text(),
            )
        self.fixture.assert_stale(result, stderr, original_out="existing review\n", waited=True)

    def test_edit_during_artifact_assembly_blocks_dispatch(self):
        git = self.fixture.bin / "git"
        git.unlink()
        git.write_text(f"""#!{sys.executable}
import os
from pathlib import Path
import sys

args = sys.argv[1:]
if "diff" in args and "HEAD" in args:
    Path({str(self.fixture.theme)!r}).write_bytes(b'changed during diff')
os.execv({fixtures.GIT!r}, [{fixtures.GIT!r}, *args])
""")
        git.chmod(0o700)
        result, _ = self.review(*self.guard)
        self.assertEqual((result["outcome"], result["attempts"], result["verdict"]),
                         ("inputs_changed", [], None))
        self.assert_no_dispatch()

    def test_file_replaced_by_fifo_during_scan_reports_guard_error(self):
        git = self.fixture.bin / "git"
        git.unlink()
        git.write_text(f"""#!{sys.executable}
import os
import subprocess
import sys

args = [{fixtures.GIT!r}, *sys.argv[1:]]
if "check-ignore" not in args:
    os.execv(args[0], args)

result = subprocess.run(args, timeout=5)
theme = {str(self.fixture.theme)!r}
os.unlink(theme)
os.mkfifo(theme)
sys.exit(result.returncode)
""")
        git.chmod(0o700)
        stderr = self.assert_refused(*self.guard, message="--guard-worktree expected a regular file")
        self.assertNotIn(self.fixture.theme.name, stderr)
        self.assertNotIn("manifest", stderr)

    def test_stable_request_changes_in_text_mode(self):
        self.fixture.reply("VERDICT: REQUEST_CHANGES\n")
        text, _ = self.review(*self.guard, as_json=False, code=0)
        self.assertIn("VERDICT: REQUEST_CHANGES", text)
        self.assertNotIn("worktree_sha256", text)
        self.assertEqual(self.fixture.out.read_text().strip(), text.strip())

    def test_plain_working_tree_allows_edits_with_head_pin(self):
        result, _ = self.review("--working-tree", "--expect-head", self.head,
                                change=self.fixture.edit_theme, code=0)
        self.assertEqual(result["verdict"], "APPROVE")
        self.assertNotIn("worktree_sha256", result["review_input"])

    def test_guarded_diff_skips_external_diff_and_text_conversion(self):
        mock = self.fixture.bin / "diff-helper"
        marker = self.fixture.bin / "diff-called"
        mock.write_text(f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n")
        mock.chmod(0o700)
        self.fixture.env["GIT_EXTERNAL_DIFF"] = str(mock)
        (self.fixture.cwd / ".gitattributes").write_text("*.txt diff=fixture\n")
        self.git("config", "diff.fixture.textconv", str(mock))
        self.tracked.write_bytes(b"changed\n")
        result, _ = self.review(*self.guard, code=0)
        self.assertEqual(result["verdict"], "APPROVE")
        self.assertFalse(marker.exists())

        del self.fixture.env["GIT_EXTERNAL_DIFF"]
        result, _ = self.review(*self.guard, code=0)
        self.assertEqual(result["verdict"], "APPROVE")
        self.assertFalse(marker.exists())

    def assert_no_dispatch(self):
        self.assertFalse((self.fixture.bin / "first.call").exists())
        self.assertFalse((self.fixture.bin / "second.call").exists())
        self.assertFalse(self.fixture.out.exists())

    def assert_refused(self, *flags, message, **options):
        stdout, stderr = self.review(*flags, code=2, as_json=False, **options)
        self.assertEqual(stdout, "")
        self.assertIn(message, stderr)
        self.assert_no_dispatch()
        return stderr

    def test_requires_working_tree_at_checkout_root_with_commit(self):
        self.assert_refused("--guard-worktree", message="requires --working-tree")
        self.assert_refused(*self.guard, cwd=self.tracked.parent, message="Git checkout root")
        self.assert_refused(*self.guard, "--expect-manifest", str(self.fixture.reference),
                            message="cannot be used with --working-tree")
        self.fixture.cwd = self.fixture.root / "unborn"
        self.fixture.cwd.mkdir()
        self.git("init", "--quiet")
        self.assert_refused(*self.guard, message="with a commit")

    def test_rejects_redirected_git_environment(self):
        for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY"):
            with self.subTest(variable=variable):
                self.fixture.env[variable] = "private-location"
                try:
                    stderr = self.assert_refused(*self.guard, message="overrides")
                    self.assertNotIn("private-location", stderr)
                finally:
                    del self.fixture.env[variable]

    def test_rejects_symlink_parent_and_special_files(self):
        original = self.tracked.parent
        external = self.fixture.root / "external"
        original.rename(external)
        original.symlink_to(external, target_is_directory=True)
        stderr = self.assert_refused(*self.guard, message="symlinks")
        self.assertNotIn(str(external), stderr)
        self.assertNotIn(original.name, stderr)
        original.unlink()
        external.rename(original)

        for name in ("private-fifo", ".gitignore"):
            with self.subTest(name=name):
                fifo = self.fixture.cwd / name
                fifo.unlink(missing_ok=True)
                os.mkfifo(fifo)
                stderr = self.assert_refused(*self.guard, message="special")
                self.assertNotIn(name, stderr)
                fifo.unlink()

    def test_rejects_nested_repository(self):
        self.fixture.cwd = self.tracked.parent
        self.git("init", "--quiet")
        self.fixture.cwd = self.tracked.parent.parent
        self.assert_refused(*self.guard, message="nested Git repositories")

    def test_rejects_submodules_and_unmerged_index_entries(self):
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.head},private-module")
        stderr = self.assert_refused(*self.guard, message="submodules")
        self.assertNotIn("private-module", stderr)
        self.git("update-index", "--force-remove", "private-module")
        blob = self.git("rev-parse", "HEAD:nested/tracked.txt")
        subprocess.run(
            [fixtures.GIT, "-C", self.fixture.cwd, "update-index", "--index-info"],
            input=f"0 {'0' * len(blob)}\tnested/tracked.txt\n100644 {blob} 1\tnested/tracked.txt\n",
            text=True, env=self.fixture.env, check=True, timeout=5,
        )
        self.assert_refused(*self.guard, message="unmerged entries")
