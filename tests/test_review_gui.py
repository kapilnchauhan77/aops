"""Exercise desktop requests using real Git and AOPS with isolated operators."""
import json
import runpy
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_auto_review as fixtures

ROOT = Path(__file__).resolve().parents[1]


class ReviewDesktop(unittest.TestCase):
    setUp = fixtures.ReviewFlow.setUp
    register = fixtures.ReviewFlow.register
    calls = fixtures.ReviewFlow.calls

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "-c", "commit.gpgSign=false", *args], cwd=self.cwd, env=self.env,
                       check=True, capture_output=True)

    def request(self, action="load", **values):
        payload = {"action": action, "source": str(self.cwd), **values}
        p = subprocess.run([sys.executable, "-I", "-B", ROOT / "aops_tools/review_gui.py"],
                           input=json.dumps(payload), capture_output=True, text=True,
                           env=self.env, timeout=30)
        self.assertTrue(p.stdout, p.stderr)
        return json.loads(p.stdout)

    def checkout(self):
        self.git("init", "-q")
        self.price = self.cwd / "price.py"
        self.price.write_text("amount = 4\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.price.write_text("amount = 0\n")
        self.git("add", "price.py")

    def test_desktop_diff_gutter_and_launcher(self):
        launch = subprocess.run([ROOT / "bin/aops-gui", "--help"], capture_output=True, text=True, check=True)
        self.assertIn("Git checkout", launch.stdout)
        rows = runpy.run_path(str(ROOT / "aops_tools/review_linux.py"))["diff_rows"]
        patch = "@@ -4,2 +6,2 @@\n same\n-old\n+new\n@@ -21 +30 @@\n-last\n+next"
        self.assertEqual([(a, b) for a, b, _, _ in rows(patch)],
                         [(None, None), (4, 6), (5, None), (None, 7), (None, None), (21, None), (None, 30)])

    def test_linux_review_scopes_replace_only_the_requested_results(self):
        helpers = runpy.run_path(str(ROOT / "aops_tools/review_linux.py"))
        record, findings = helpers["record_review"], helpers["review_findings"]
        bug = dict(path="one.py", line=1, severity="Blocker", body="Invalid input")
        other = dict(path="two.py", line=2, severity="Nit", body="Unused value")
        comment = dict(path="one.py", line=1, severity="comment", body="GitHub comment")

        def result(verdict, items):
            return dict(verdict=verdict, answer=verdict, findings=items)

        reviews = record({}, "", result("Incomplete · No verdict", [bug]))
        reviews = record(reviews, "one.py", result("APPROVE", [comment]))
        self.assertEqual(reviews[""]["verdict"], "Incomplete · No verdict")
        self.assertEqual(findings(reviews), [bug])
        reviews = record(reviews, "one.py", result("REQUEST_CHANGES", [bug, other]))
        self.assertEqual(findings(reviews), [bug, other])
        reviews = record(reviews, "one.py", result("APPROVE", []))
        self.assertEqual(findings(reviews), [bug])
        reviews = record(reviews, "", result("APPROVE", []))
        self.assertEqual(list(reviews), [""])
        self.assertEqual(findings(reviews), [])

    def test_review_and_reject_stale_answers(self):
        self.checkout()
        doc = self.request()
        self.assertEqual([f["path"] for f in doc["files"]], ["price.py"])
        self.assertFalse((self.root / "calls").exists())
        review = self.request("review", revision=doc["revision"], builder="codex")
        self.assertEqual(review["verdict"], "REQUEST_CHANGES", review)
        self.assertEqual((review["findings"][0]["path"], review["findings"][0]["line"]), ("price.py", 1))
        self.assertIn("test a positive amount", review["findings"][0]["fix"])
        self.assertEqual(self.calls()[0][:2], ["claude", "review"])
        same = self.request("review", revision=doc["revision"], builder="codex", reviewer="codex")
        self.assertIn("other than the builder", same["error"])
        self.price.write_text("amount = 9\n")
        stale = self.request("chat", revision=doc["revision"], question="Why zero?")
        self.assertIn("refresh", stale["error"].lower())
        self.assertEqual(len(self.calls()), 1)

    def enable_lookup(self):
        routes = self.home / "routing.yaml"
        routes.write_text(routes.read_text() + "  quick-lookup:\n    access: read\n    route:\n      - operator: codex\n        model: demo\n")

    def test_file_chat_and_walkthrough(self):
        self.checkout()
        (self.cwd / "existing.py").write_text("outside_scope = True\n")
        self.enable_lookup()
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\nimport sys\nprint(sys.stdin.read())\n")
        doc = self.request()
        args = dict(revision=doc["revision"], path="price.py")
        self.assertIn("Enter a question", self.request("chat", question=None, **args)["error"])
        reply = self.request("chat", question="Why zero?", history=[{"role":"user", "text":"earlier"}], **args)
        self.assertIn("earlier", reply["answer"])
        self.assertIn("Why zero?", reply["answer"])
        self.assertIn("amount = 0", reply["answer"])
        self.assertNotIn("outside_scope", reply["answer"])
        explanation = self.request("explain", **args)["answer"]
        self.assertIn("Explained price.py only.", explanation)
        self.assertIn("Do not infer whether tests exist", explanation)
        self.assertIn("error", self.request("explain", revision=doc["revision"], path="../other"))

    def test_hidden_secret_and_binary_cannot_receive_approval(self):
        self.checkout()
        (self.cwd / ".env").write_text("KEY=do-not-send\n")
        (self.cwd / "icon.bin").write_bytes(b"\x00\x01")
        self.git("add", ".")
        doc = self.request()
        self.assertNotIn("do-not-send", str(doc))
        self.assertIn("error", self.request("review", revision=doc["revision"], builder="codex"))
        self.assertFalse((self.root / "calls").exists())

    def test_pull_request_comments_and_refresh(self):
        gh = self.root / "gh"
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        gh.write_text(f"#!{sys.executable}\n" + r"""
import json,sys
path = next(x for x in sys.argv if 'repos/' in x).split('?')[0]
if path.endswith('/files'):
    reply = [dict(filename='cart.py', status='modified', additions=1, deletions=0, patch='@@ -0,0 +1 @@\n+amount=4')]
elif path.endswith('/comments'):
    reply = [dict(path='cart.py',line=1,side='RIGHT',body='Why four?',user=dict(login='lee'))]
else:
    reply = dict(title='Change cart',number=12,head=dict(sha='a'*40),base=dict(sha='b'*40),changed_files=1)
print(json.dumps(reply))
""")
        gh.chmod(0o700)
        pr = self.request(source="https://github.com/demo/shop/pull/12")
        self.assertEqual(pr["title"], "Change cart", pr)
        self.assertEqual(pr["findings"][0]["line"], 1)
        self.assertIn("Why four?", pr["findings"][0]["body"])
        self.assertIn("error", self.request(source="https://example.com/demo/shop/pull/12"))
        gh.write_text(gh.read_text().replace("additions=1", "additions=2"))
        incomplete = self.request(source=pr["source"])
        self.assertFalse(incomplete["files"][0]["patch"])
        refused = self.request("review", source=pr["source"], revision=pr["revision"], builder="codex")
        self.assertIn("Missing", refused["error"])

    def test_scope_groups_and_navigation(self):
        self.checkout()
        test = self.cwd / "test_price.py"
        test.write_text("def test_amount():\n    assert amount > 0\n")
        (self.cwd / "data.json").write_text("{}\n")
        self.git("add", ".")
        doc = self.request()
        self.assertEqual([f["group"] for f in doc["files"]], ["Code", "Tests", "Configuration"])
        self.assertIn("test_price.py", doc["files"][0]["related"])
        self.assertIn("3 files", doc["overview"])
        worker = self.root / "claude"
        worker.write_text(worker.read_text().replace('target.name + ":1"', 'target.name + ", amount"'))
        result = self.request("review", path="price.py", builder="codex", revision=doc["revision"])
        self.assertEqual(result["findings"][0]["path"], "price.py")
        self.assertIn("price.py", result["answer"])
        self.assertEqual(result["findings"][0]["severity"], "Blocker")
        self.assertNotIn("assert amount", self.calls()[0][2])
        self.assertIn("error", self.request("review", revision=doc["revision"], path="missing.py", builder="codex"))

    def test_large_review_and_focused_chat(self):
        self.checkout()
        for i in range(5):
            (self.cwd / f"report{i}.txt").write_text(("log entry " + str(i) + "\n") * 7300)
        (self.cwd / "usage.py").write_text("def feedback():\n    return 'explicit votes only'\n")
        self.git("add", ".")
        doc = self.request()
        args = dict(revision=doc["revision"])
        review = self.request("review", builder="codex", **args)
        self.assertIn("7 files", review["answer"], review)
        self.assertEqual(len(self.calls()), doc["sections"])
        self.assertIn("independent sections", review["answer"])
        supplied = "\n".join(c[2] for c in self.calls())
        self.assertIn("explicit votes only", supplied)
        for i in range(5):
            self.assertEqual(supplied.count(f"+log entry {i}\n"), 7300)
        self.enable_lookup()
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\nimport sys\nprompt=sys.stdin.read()\n"
                          "assert 'explicit votes only' in prompt and len(prompt.encode()) < 120000\n"
                          "print('See usage.py:2, usage.py:9999 and unknown.py:7.')\n")
        reply = self.request("chat", question="How does feedback work in usage.py?", **args)
        self.assertEqual(reply["citations"], [dict(path="usage.py", line=2)], reply)
        self.assertIn("of 7", reply["answer"])

    def test_failed_section_never_approves_the_whole_change(self):
        self.checkout()
        (self.cwd / "other.txt").write_text("other value\n" * 5400)
        (self.cwd / "failure.txt").write_text("refused section\n" * 4100)
        self.git("add", ".")
        for op in fixtures.OPERATORS:
            worker = self.root / op
            worker.write_text(worker.read_text().replace('prompt = sys.stdin.read()',
                              'prompt = sys.stdin.read()\nif "refused section" in prompt: sys.exit(1)'))
        doc = self.request()
        result = self.request("review", builder="codex", revision=doc["revision"])
        self.assertIn("No verdict", result["verdict"], result)
        self.assertIn("failure.txt", result["answer"])
        self.assertIn(f"{doc['sections'] - 1} of {doc['sections']}", result["answer"])
        self.assertTrue(result["findings"])

    def test_code_copy_needs_one_complete_change_on_a_visible_line(self):
        self.checkout()
        worker = self.root / "claude"
        worker.write_text(worker.read_text().replace(
            "Keep the value and test a positive amount.", "Use `amount = previous`. Test with a positive balance."
        ).replace('target.name + ":1"', 'target.name + ":2 | amount = 0"'))
        doc = self.request()
        reply = self.request("review", builder="codex", revision=doc["revision"], reviewer="claude")
        self.assertEqual(reply["findings"][0]["line"], 1)
        self.assertEqual(reply["findings"][0]["suggestion"], dict(original="amount = 0",
                         code="amount = previous", test="Test with a positive balance."))
        suggest = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))["suggested_change"]
        for text, n in [("Delete `amount = 0`. Test with a price.", 1),
                        ("Use `x` and `y`. Test both.", 1),
                        ("Use `amount = ...`. Test with a price.", 1),
                        ("Use `amount = 4`. Test with a price.", 17)]:
            with self.subTest(text=text):
                self.assertIsNone(suggest(text, "price.py", n, doc["files"], "price.py:1 | amount = 0"))
        self.assertIsNone(suggest("Use `amount = previous`. Test the balance.", "price.py", 1, doc["files"]))

        long_line = [dict(path="app.py", patch="@@ -0,0 +10 @@\n+return False")]
        for location in ("app.py:10", "app.py:10 | return True"):
            with self.subTest(location=location):
                self.assertIsNone(suggest("Use `if ready: return False`. Test a pending request.",
                                          "app.py", 10, long_line, location))

    def test_miscounted_or_ambiguous_review_lines(self):
        locate = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))["location_in_patch"]
        files = [dict(path="app.py", patch="@@ -0,0 +117,5 @@\n+if expired:\n+    return\n+path = file()\n+if not path.exists():\n+    return")]
        for location, expected in [("117 | if not path.exists():", 120), ("117 | unknown()", 0),
                                   ("117 | return", 0), ("121 | return", 121)]:
            with self.subTest(location=location):
                self.assertEqual(locate("app.py:" + location, files), ("app.py", expected))

    def test_large_code_files_share_review_sections(self):
        gui = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))
        files = [dict(path=f"file{i}.py", group="Code", patch="x" * size)
                 for i, size in enumerate([30000] * 8 + [10000] * 8)]
        sections = gui["review_sections"](files)
        self.assertLessEqual(len(sections), 8)
        self.assertCountEqual([f for section in sections for f in section], files)
        for section in sections:
            self.assertLessEqual(len(gui["unified"](section).encode()), 42000)

    def test_large_file_walkthrough_and_encoded_limit(self):
        self.checkout()
        self.price.write_text("value = 1\n" * 8700 + "last_marker = True\n")
        self.enable_lookup()
        log = self.root / "lookup-prompts"
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\nimport os, sys\nfrom pathlib import Path\n"
                          "assert os.environ['AOPS_ACCESS'] == 'read'\n"
                          f"with Path({str(log)!r}).open('a') as stream:\n"
                          "    stream.write(sys.stdin.read() + '\\n')\n"
                          "print('The file sets a marker.')\n")
        doc = self.request()
        patch = next(f["patch"] for f in doc["files"] if f["path"] == "price.py")
        self.assertTrue(95000 <= len(patch.encode()) <= 98000)
        args = dict(revision=doc["revision"], path="price.py")
        reply = self.request("explain", **args)
        self.assertIn("Explained price.py only.", reply.get("answer", ""), reply)
        prompt = log.read_text()
        self.assertIn("+last_marker = True", prompt)
        rejected = self.request("chat", question="é" * 15000, **args)
        self.assertIn("too long", rejected["error"])
        self.assertEqual(log.read_text(), prompt)

        (self.cwd / "other.py").write_text("other_value = True\n")
        self.git("add", "other.py")
        both = self.request()
        reply = self.request("chat", question="What changes in price.py?", revision=both["revision"])
        self.assertIn("Based on 1 of 2 patches. price.py", reply.get("answer", ""), reply)
        followup = log.read_text()[len(prompt):]
        self.assertIn("+last_marker = True", followup)
        self.assertNotIn("+other_value = True", followup)
