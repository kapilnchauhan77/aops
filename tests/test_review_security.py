"""Local desktop security handling with isolated patches and Git fixtures."""
from pathlib import Path
import runpy
import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))
GUI = BACKEND["file_row"].__globals__


class DesktopSecurity(unittest.TestCase):
    def test_context_is_checked_before_discarding_a_truncated_patch(self):
        value = "fixture" + "47115842"
        diff = f"@@ -4,2 +4,2 @@\n password = '{value}'\n-old\n+new"
        row = BACKEND["file_row"]("app.py", diff, "modified", 2, 1)
        self.assertEqual(row["status"], "hidden")
        self.assertNotIn(value, str(row))

    def test_missing_checker_never_sends_unchecked_patches(self):
        with patch.dict(GUI, {"security_api": lambda: None}):
            row = BACKEND["file_row"]("app.py", "@@ -0,0 +1 @@\n+value = 1", "added", 1, 0)
            report = BACKEND["security_report"]([row])
        self.assertFalse(row["patch"])
        self.assertEqual(report["status"], "incomplete")

    def test_git_load_hides_removed_content_before_chat(self):
        with tempfile.TemporaryDirectory() as folder:
            value = "synthetic" + "9700328"
            self.make_change(folder, "app.py", f'password = "{value}"\n', "value = 1\n")
            result = BACKEND["handle"]({"action": "load", "source": folder})
            with patch.dict(GUI, {"operator": unittest.mock.Mock()}):
                with self.assertRaisesRegex(ValueError, "Missing, binary or sensitive"):
                    BACKEND["handle"]({"action": "chat", "source": folder,
                                       "revision": result["revision"], "question": "Explain"})
                GUI["operator"].assert_not_called()
            self.assertEqual(result["files"][0]["status"], "hidden")
            self.assertFalse(result["files"][0]["patch"])
            self.assertEqual(result["security"]["status"], "blocked")
            self.assertNotIn(value, str(result))

    def test_sensitive_chat_is_refused_before_operator(self):
        secret = "sk-" + "proj-" + "X" * 22
        with patch.dict(GUI, {"operator": unittest.mock.Mock()}):
            for question, previous in ((secret, "Earlier message"), ("Explain", secret)):
                with self.assertRaisesRegex(ValueError, "Sensitive text cannot be sent"):
                    BACKEND["ask"]({"action": "chat", "question": question, "history": [
                        {"role": "user", "text": previous}]}, [], Path("/"))
            GUI["operator"].assert_not_called()

    def test_github_comments_do_not_restore_hidden_content(self):
        marker = "sk-" + "proj-" + "Y" * 25
        def github_run(argv):
            endpoint = argv[-1].split("?")[0]
            if endpoint.endswith("/files"):
                response = [dict(filename="app.py", status="modified", additions=1, deletions=1,
                                 patch=f"@@ -1 +1 @@\n-{marker}\n+value = 1")]
            elif endpoint.endswith("/comments"):
                response = [dict(path="app.py", line=1, side="RIGHT", body="old value")]
            else:
                response = dict(title=marker, changed_files=1,
                                head=dict(sha="head"), base=dict(sha="base"))
            return subprocess.CompletedProcess(argv, 0, json.dumps(response))

        with patch.dict(GUI, {"run": github_run}):
            result = BACKEND["github"]("fixture/repo", "1", True)
        self.assertEqual(result["files"][0]["status"], "hidden")
        self.assertEqual(result["findings"][0]["line"], 0)
        self.assertNotIn(marker, str(result))
        self.assertNotIn("old value", str(result))

    def test_masked_files_keep_distinct_links_and_comments(self):
        names = ["sk-" + "proj-" + c * 24 + ".py" for c in ("V", "W")]

        def github_run(argv):
            endpoint = argv[-1].split("?")[0]
            if endpoint.endswith("/files"):
                data = [dict(filename=name, status="added", additions=1, deletions=0,
                             patch="@@ -0,0 +1 @@\n+first = 1") for name in names]
            elif endpoint.endswith("/comments"):
                data = [dict(path=names[1], line=1, side="RIGHT", body="private context")]
            else:
                data = dict(title="Change", changed_files=2, head=dict(sha="head"), base=dict(sha="base"))
            return subprocess.CompletedProcess(argv, 0, json.dumps(data))

        with patch.dict(GUI, {"run": github_run}):
            doc = BACKEND["handle"]({"action": "load", "source": "https://github.com/fixture/repo/pull/1"})
        paths = [row["path"] for row in doc["files"]]
        self.assertEqual(len(set(paths)), 2)
        self.assertEqual([f["path"] for f in doc["security"]["findings"]], paths)
        self.assertEqual(doc["findings"][0]["path"], paths[1])
        self.assertNotIn("private context", str(doc))
        for name in names:
            self.assertNotIn(name, str(doc))

    def test_a_pass_cannot_hide_missing_coverage(self):
        api = {"inspect_patches": lambda files: {"status": "passed", "checked": 1,
                                                 "total": 1, "findings": []}}
        with patch.dict(GUI, {"security_api": lambda: api}):
            report = BACKEND["security_report"]([dict(path="other.bin", status="modified", patch="")])
        self.assertEqual(report["status"], "incomplete")

    def test_hidden_file_remains_blocked_when_other_patches_are_incomplete(self):
        report = BACKEND["security_report"]([dict(path=".env", status="hidden", patch=""),
                                             dict(path="other.bin", status="modified", patch="")])
        self.assertEqual((report["status"], report["checked"], report["total"]), ("blocked", 0, 2))
        self.assertEqual([(f["path"], f["code"]) for f in report["findings"]], [(".env", "SEC01")])

    @staticmethod
    def make_change(folder, filename, before, after):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
                            "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args],
                           cwd=folder, check=True, capture_output=True)
        git("init", "-q")
        file = Path(folder) / filename
        file.write_text(before)
        git("add", filename)
        git("commit", "-qm", "base")
        file.write_text(after)

    def test_git_patch_numbers_and_report_survive_load(self):
        with tempfile.TemporaryDirectory() as folder:
            self.make_change(folder, "client.py", "first = 1\nclient.get(url)\n",
                             "first = 1\nclient.get(url, verify=False)\n")
            (Path(folder) / ".env").write_text("fixture-private\n")
            subprocess.run(["git", "add", "-f", ".env"], cwd=folder, check=True, capture_output=True)
            result = BACKEND["handle"]({"action": "load", "source": folder})
            report = result["security"]
            self.assertEqual(report["status"], "blocked")
            self.assertIn(("SEC02", "client.py", 2),
                          [(f["code"], f["path"], f["line"]) for f in report["findings"]])
            self.assertIn(("SEC01", ".env", 0),
                          [(f["code"], f["path"], f["line"]) for f in report["findings"]])
            self.assertNotIn("fixture-private", str(result))

    def test_linux_security_links_target_the_added_line(self):
        helpers = runpy.run_path(str(ROOT / "aops_tools/review_linux.py"))
        row = BACKEND["file_row"]("app.py", "@@ -4 +7 @@\n-old\n+client.get(url, verify=False)", "modified", 1, 1)
        report = BACKEND["security_report"]([row])
        link, = helpers["combined_findings"](report, {})
        self.assertEqual((link["path"], link["line"], link["severity"], link["code"]),
                         ("app.py", 7, "Blocker", "SEC02"))
        self.assertIn("TLS", link["body"])
        self.assertEqual(helpers["security_summary"](report), "Local checks · Blocked · 1/1 file")


if __name__ == "__main__":
    unittest.main()
