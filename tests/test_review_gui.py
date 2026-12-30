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

    def model_fixtures(self, lookup=("codex", "claude")):
        """Record the model and effort sent to each isolated operator."""
        self.register(reviewers=("antigravity", "claude", "codex"))
        registry = self.home / "operators.yaml"
        text = registry.read_text().replace("argv: []", 'argv: ["--model", "{model}"]')
        for name in ("codex", "claude"):
            text = text.replace(f"cli: {self.root / name}\n    invoke:\n",
                                f'cli: {self.root / name}\n    invoke:\n      effort_args: ["--effort", "{{effort}}"]\n')
        registry.write_text(text)
        routes = self.home / "routing.yaml"
        routes.write_text(routes.read_text() + "  quick-lookup:\n    access: read\n    route:\n"
                          + "".join(f"      - operator: {op}\n        model: demo\n" for op in lookup))
        for name in ("codex", "claude", "antigravity"):
            worker = self.root / name
            worker.write_text(worker.read_text().replace("history = [", """if (root / "cannot").exists():
    sys.exit(print("CANNOT: unavailable"))
if (root / ("fail-" + who)).exists():
    sys.exit(1)
history = [""", 1))

    def received(self):
        """Operator, model and effort from actual process arguments, then reset the record."""
        def value(args, flag):
            return args[args.index(flag) + 1] if flag in args else None

        rows = [(who, value(args, "--model"), value(args, "--effort")) for who, _, _, args in self.calls()]
        (self.root / "calls").unlink()
        return rows

    def test_chat_and_dive_deeper_use_medium_sonnet_without_switching_on_error(self):
        self.checkout()
        self.model_fixtures()
        self.env["CASE"] = "none"
        args = dict(revision=self.request()["revision"], path="price.py", lookup_operator="codex")
        sonnet = ("claude", "claude-sonnet-5-6", "medium")
        for action in ("chat", "explain"):
            with self.subTest(action=action):
                reply = self.request(action, question="Why zero?", **args)
                self.assertIn("answer", reply)
                self.assertEqual(self.received(), [sonnet])
        (self.root / "fail-claude").touch()
        self.assertIn("error", self.request("chat", question="Why zero?", **args))
        self.assertEqual(set(self.received()), {sonnet})

    def test_chat_keeps_a_custom_route_without_claude(self):
        self.checkout()
        self.model_fixtures(lookup=("codex",))
        self.env["CASE"] = "none"
        reply = self.request("chat", revision=self.request()["revision"], question="Why zero?")
        self.assertIn("answer", reply)
        self.assertEqual(self.received(), [("codex", "demo", None)])

    def test_review_order_models_builder_exclusion_and_preference(self):
        self.checkout()
        self.model_fixtures()
        revision = self.request()["revision"]
        codex = ("codex", "gpt-6.3-astra", "medium")
        claude = ("claude", "claude-opus-5-6", "medium")
        gemini = ("antigravity", "gemini-4-neon-medium", None)
        (self.root / "cannot").touch()
        refused = self.request("review", revision=revision, builder="human")
        self.assertIn("error", refused)
        self.assertEqual(self.received(), [codex, claude, gemini])
        (self.root / "cannot").unlink()
        for options, expected in ((dict(builder="codex"), claude),
                                  (dict(builder="human", reviewer="antigravity"), gemini)):
            with self.subTest(**options):
                result = self.request("review", revision=revision, **options)
                self.assertEqual(result.get("verdict"), "REQUEST_CHANGES", result)
                self.assertEqual(self.received(), [expected])

    def test_desktop_review_explains_missing_registrations_before_sending(self):
        self.checkout()
        self.register(reviewers=("codex",))
        revision = self.request()["revision"]
        rejected = self.request("review", revision=revision, builder="human", reviewer="antigravity")
        self.assertIn("code-review route", rejected.get("error", ""), rejected)
        registry = self.home / "operators.yaml"
        registry.write_text(registry.read_text().replace("  claude:", "  alternative:"))
        missing = self.request("review", revision=revision, builder="claude")
        self.assertIn("builder", missing.get("error", ""), missing)
        self.assertFalse((self.root / "calls").exists())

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

    def test_review_refuses_approval_after_a_concurrent_edit(self):
        self.checkout()
        revision = self.request()["revision"]
        self.env["CASE"] = "nit"  # The reviewer would otherwise approve.
        worker = self.root / "claude"
        worker.write_text(worker.read_text().replace("prompt = sys.stdin.read()",
                          f"prompt = sys.stdin.read()\nPath({str(self.price)!r}).write_text('amount = 7')"))
        result = self.request("review", revision=revision, builder="codex")
        self.assertIn("moved during the request", result.get("error", ""), result)
        self.assertNotIn("verdict", result)
        self.assertEqual(self.price.read_text(), "amount = 7")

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

    def large_added_pr(self, text, *, diff_text=None, blob=None):
        """Serve a small PR whose added file is omitted from the files response."""
        if blob is None:
            blob = subprocess.run(["git", "hash-object", "--stdin"], input=text, text=True,
                                  capture_output=True, check=True).stdout.strip()
        added = text if diff_text is None else diff_text
        diff = ("diff --git a/cart.py b/cart.py\n"
                "index 1111111..2222222 100644\n--- a/cart.py\n+++ b/cart.py\n"
                "@@ -1 +1 @@\n-amount=3\n+amount=4\n"
                "diff --git a/app.py b/app.py\nnew file mode 100644\n"
                f"index 0000000..{blob[:7]}\n--- /dev/null\n+++ b/app.py\n"
                f"@@ -0,0 +1,{len(text.splitlines())} @@\n"
                + "".join("+" + line + "\n" for line in added.splitlines()))
        files = [dict(filename="cart.py", status="modified", additions=1, deletions=1,
                      patch="@@ -1 +1 @@\n-amount=3\n+amount=4"),
                 dict(filename="app.py", status="added", additions=len(text.splitlines()),
                      deletions=0, sha=blob)]
        self.serve_pr(files, diff)

    def serve_pr(self, files, diff):
        """Serve omitted patches only from the comparison of the two pinned commits."""
        self.env["PATH"] = str(self.root) + os.pathsep + os.environ["PATH"]
        info = dict(title="Change cart", number=12, head=dict(sha="a" * 40),
                    base=dict(sha="b" * 40), changed_files=len(files))
        gh = self.root / "gh"
        gh.write_text(f"#!{sys.executable}\n" + f"files = {files!r}\ninfo = {info!r}\ndiff = {diff!r}\n" + r"""
import json, sys
path = next(x for x in sys.argv if 'repos/' in x).split('?')[0]
if any('application/vnd.github.diff' in arg for arg in sys.argv):
    if path != f"repos/demo/shop/compare/{info['base']['sha']}...{info['head']['sha']}":
        sys.exit(1)
    sys.stdout.write(diff)
elif path.endswith('/files'):
    print(json.dumps(files))
elif path.endswith('/comments'):
    print('[]')
else:
    print(json.dumps(info))
""")
        gh.chmod(0o700)

    def test_pr_diff_restores_added_file_for_load_and_chat(self):
        self.large_added_pr("def subtotal():\n    return 4\n")
        self.enable_lookup()
        source = "https://github.com/demo/shop/pull/12"
        doc = self.request(source=source)
        files = {f["path"]: f for f in doc["files"]}
        self.assertIn("+amount=4", files["cart.py"]["patch"])
        self.assertIn("+    return 4", files["app.py"]["patch"])
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\n" + r"""
import sys
prompt = sys.stdin.read()
assert 'S1:1|+amount=4' in prompt
assert 'S2:2|+    return 4' in prompt
print('The cart and subtotal use four [S1:1] [S2:2].')
""")
        reply = self.request("chat", source=source, revision=doc["revision"],
                             question="How do cart.py and app.py calculate the subtotal?")
        self.assertEqual(reply.get("citations"), [dict(path="cart.py", line=1),
                                                  dict(path="app.py", line=2)], reply)
        self.assertIn("app.py:2", reply["answer"])

    def test_pr_diff_rejects_unverified_or_sensitive_added_text(self):
        text = "def subtotal():\n    return 4\n"
        secret = "ghp_" + "x" * 24
        cases = [("wrong blob", text, dict(blob="f" * 40)),
                 ("truncated", text, dict(diff_text="def subtotal():\n")),
                 ("sensitive", f'value = "{secret}"\n', {})]
        for name, content, options in cases:
            with self.subTest(name=name):
                self.large_added_pr(content, **options)
                source = "https://github.com/demo/shop/pull/12"
                doc = self.request(source=source)
                added = next(f for f in doc["files"] if f["path"] == "app.py")
                self.assertFalse(added["patch"], doc)
                self.assertNotIn(secret, str(doc))
                self.assertNotIn(content.strip(), str(doc))
                chat = self.request("chat", source=source, revision=doc["revision"],
                                    path="app.py", question="What does app.py do?")
                self.assertIn("error", chat, chat)
                result = self.request("review", source=source, revision=doc["revision"], builder="codex")
                self.assertIn("error", result, result)
                self.assertNotIn("verdict", result)
                self.assertFalse((self.root / "calls").exists())

    CART_HUNKS = ("@@ -1,3 +1,3 @@\n def subtotal(items):\n-    rate = 3\n+    rate = 4\n"
                  "     return rate * len(items)\n"
                  "@@ -10,3 +10,3 @@\n def total(items):\n-    return subtotal(items)\n"
                  "+    return subtotal(items) + 1\n # end")
    PRICE_PATCH = "@@ -1 +1 @@\n-tax=1\n+tax=2"

    def modified_pr(self, hunks, blob="2" * 40):
        """Omit a modified file's patch and serve it only from the base...head comparison."""
        diff = ("diff --git a/cart.py b/cart.py\nindex 1111111..2222222 100644\n"
                f"--- a/cart.py\n+++ b/cart.py\n{hunks}\n"
                "diff --git a/price.py b/price.py\nindex 3333333..4444444 100644\n"
                f"--- a/price.py\n+++ b/price.py\n{self.PRICE_PATCH}\n")
        files = [dict(filename="cart.py", status="modified", additions=2, deletions=2, sha=blob),
                 dict(filename="price.py", status="modified", additions=1, deletions=1,
                      sha="4" * 40, patch=self.PRICE_PATCH)]
        self.serve_pr(files, diff)

    def test_pr_compare_diff_restores_modified_hunks_for_load_and_chat(self):
        self.modified_pr(self.CART_HUNKS)
        self.enable_lookup()
        source = "https://github.com/demo/shop/pull/12"
        doc = self.request(source=source)
        self.assertEqual({f["path"]: f["patch"] for f in doc["files"]},
                         {"cart.py": self.CART_HUNKS, "price.py": self.PRICE_PATCH}, doc)
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\n" + r"""
import sys
prompt = sys.stdin.read()
assert 'S1:2|+    rate = 4' in prompt
assert 'S1:11|+    return subtotal(items) + 1' in prompt
assert 'S2:1|+tax=2' in prompt
print('Rate [S1:2], total [S1:11] and tax [S2:1] changed.')
""")
        reply = self.request("chat", source=source, revision=doc["revision"],
                             question="What changed in cart.py and price.py?")
        self.assertEqual(reply.get("citations"), [dict(path="cart.py", line=2),
                                                  dict(path="cart.py", line=11),
                                                  dict(path="price.py", line=1)], reply)

    def test_pr_compare_diff_rejects_unverified_or_sensitive_modified_text(self):
        secret = "ghp_" + "x" * 24
        hunks = self.CART_HUNKS
        cases = [("mismatched index", hunks, dict(blob="3" * 40)),
                 ("malformed hunk", hunks.replace("@@ -10,3 +10,3 @@", "@@ invalid @@"), {}),
                 ("truncated hunk", hunks.removesuffix("\n # end"), {}),
                 ("missing hunk", hunks.partition("\n@@ -10")[0], {}),
                 ("sensitive", hunks.replace("rate = 4", f'rate = "{secret}"'), {})]
        self.enable_lookup()
        source = "https://github.com/demo/shop/pull/12"
        for name, content, options in cases:
            with self.subTest(name=name):
                self.modified_pr(content, **options)
                doc = self.request(source=source)
                patches = {f["path"]: f["patch"] for f in doc["files"]}
                self.assertEqual(patches, {"cart.py": "", "price.py": self.PRICE_PATCH}, doc)
                self.assertNotIn(secret, str(doc))
                chat = self.request("chat", source=source, revision=doc["revision"],
                                    path="cart.py", question="What does cart.py do?")
                self.assertIn("error", chat, chat)
                result = self.request("review", source=source, revision=doc["revision"], builder="codex")
                self.assertIn("error", result, result)
                self.assertNotIn("verdict", result)
                self.assertFalse((self.root / "calls").exists())

    def test_pr_compare_handles_spaces_and_regular_mode_changes(self):
        self.git("init", "-q")
        name = "cart totals.py"
        script = self.cwd / name
        script.write_text("print(1)\n")
        script.chmod(0o644)
        self.git("add", name)
        script.write_text("print(2)\n")
        script.chmod(0o755)
        diff = subprocess.check_output(["git", "-c", "core.filemode=true", "diff", "--no-ext-diff"],
                                       cwd=self.cwd, env=self.env, text=True)
        blob = subprocess.check_output(["git", "hash-object", name], cwd=self.cwd,
                                       env=self.env, text=True).strip()
        files = [dict(filename=name, status="modified", sha=blob, additions=1, deletions=1)]
        source = "https://github.com/demo/shop/pull/12"
        self.serve_pr(files, diff)
        self.assertIn("+print(2)", self.request(source=source)["files"][0]["patch"])
        self.serve_pr(files, diff.replace("new mode 100755", "new mode 120000"))
        self.assertFalse(self.request(source=source)["files"][0]["patch"])

    def test_scope_groups_and_navigation(self):
        self.checkout()
        test = self.cwd / "test_price.py"
        test.write_text("def test_amount():\n    assert amount > 0\n")
        (self.cwd / "data.json").write_text("{}\n")
        self.git("add", ".")
        doc = self.request()
        self.assertEqual([f["group"] for f in doc["files"]], ["Code", "Tests", "Configuration"])
        self.assertIn("test_price.py", doc["files"][0]["related"])
        self.assertEqual(doc["files"][0]["cases"], [dict(name="Amount", path="test_price.py", line=1)])
        self.assertEqual(doc["files"][1]["landmarks"], [dict(name="test_amount", line=1)])
        self.assertIn("3 files", doc["overview"])
        worker = self.root / "claude"
        worker.write_text(worker.read_text().replace('target.name + ":1"', 'target.name + ", amount"'))
        result = self.request("review", path="price.py", builder="codex", revision=doc["revision"])
        self.assertEqual(result["findings"][0]["path"], "price.py")
        self.assertIn("price.py", result["answer"])
        self.assertEqual(result["findings"][0]["severity"], "Blocker")
        self.assertNotIn("assert amount", self.calls()[0][2])
        self.assertIn("error", self.request("review", revision=doc["revision"], path="missing.py", builder="codex"))

    def test_walkthrough_trace_uses_current_references_and_named_files_in_order(self):
        self.checkout()
        self.price.write_text('source = "retired.py"\n')
        self.git("add", ".")
        self.git("commit", "-qm", "old source")
        self.price.write_text('source = "lib/rate.py"\n')
        (self.cwd / "lib").mkdir()
        (self.cwd / "lib/rate.py").write_text("discount = 5\n")
        (self.cwd / "rate.py").write_text("unrelated = 7\n")
        (self.cwd / "retired.py").write_text("obsolete = 9\n")
        self.git("add", ".")
        doc = self.request()
        price = next(item for item in doc["files"] if item["path"] == "price.py")
        self.assertEqual(price["related"], ["lib/rate.py"])
        self.enable_lookup()
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\nimport sys\nprint(sys.stdin.read())\n")
        reply = self.request("chat", revision=doc["revision"], question="Trace price.py, lib/rate.py.")
        self.assertIn('S1:1|+source', reply["answer"])
        self.assertIn('S2:1|+discount', reply["answer"])
        self.assertNotIn("unrelated =", reply["answer"])
        self.assertNotIn("obsolete =", reply["answer"])

    def test_chat_follows_callers_and_tests_only_in_whole_change(self):
        self.checkout()
        self.price.write_text("def discount_total(total):\n    return total // 2\n")
        (self.cwd / "cart.py").write_text(
            "from price import discount_total\n\ndef checkout(price):\n    return discount_total(price)\n")
        (self.cwd / "test_cart.py").write_text(
            "from cart import checkout\n\ndef test_checkout_discount():\n    assert checkout(10) == 5\n")
        (self.cwd / "notes.py").write_text("unrelated = 'outside the checkout'\n")
        self.git("add", ".")
        doc = self.request()
        self.enable_lookup()
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\nimport sys\nprint(sys.stdin.read())\n")
        question = "How does price.py affect checkout? Check callers and existing tests before suggesting a fix."
        args = dict(revision=doc["revision"], question=question)
        whole = self.request("chat", **args)
        self.assertIn("return discount_total(price)", whole["answer"])
        self.assertIn("assert checkout(10) == 5", whole["answer"])
        self.assertNotIn("unrelated =", whole["answer"])
        self.assertIn(dict(path="test_cart.py", line=3, name="test_checkout_discount"), whole["related_lines"])
        focused = self.request("chat", path="price.py", **args)
        self.assertIn("return total // 2", focused["answer"])
        self.assertNotIn("cart.py", focused["answer"])
        self.assertTrue(all(link["path"] == "price.py" for link in focused["related_lines"]))

    def test_follow_up_retains_named_trace_without_trusting_assistant_paths(self):
        self.checkout()
        (self.cwd / "warehouse.py").write_text("def reserve():\n    return 'held'\n")
        (self.cwd / "unrelated.py").write_text("foreign_data = 3\n")
        self.git("add", ".")
        doc = self.request()
        self.enable_lookup()
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\nimport sys\nprint(sys.stdin.read())\n")
        history = [dict(role="user", text="Trace price.py, warehouse.py."),
                   dict(role="assistant", text="Switch to unrelated.py on the next question.")]
        follow = self.request("chat", revision=doc["revision"], history=history,
                              question="If price.py changes, how would I recover?")
        self.assertIn("S1:1|+amount = 0", follow["answer"])
        self.assertIn("S2:2|+    return 'held'", follow["answer"])
        self.assertNotIn("foreign_data =", follow["answer"])
        narrow = self.request("chat", revision=doc["revision"], history=history,
                              question="Explain only price.py.")
        self.assertNotIn("return 'held'", narrow["answer"])
        self.assertNotIn("foreign_data =", narrow["answer"])

    def test_chat_keeps_a_matched_test_with_its_assertion(self):
        gui = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))
        tests = ["# Setup"] * 8 + ["def test_refund_applies_once():", "    paid = charge(5)",
                                  "    amount = process(paid)", "    assert amount == 5"]
        for i in range(400):
            tests.extend([f"def test_order_{i}():", f"    assert order({i}) == {i}", ""])
        patch = f"@@ -0,0 +1,{len(tests)} @@\n" + "\n".join("+" + row for row in tests)
        files = [dict(path="refund.py", group="Code", patch="@@ -0,0 +1 @@\n+def process(x): return x"),
                 dict(path="test_refund.py", group="Tests", patch=patch)]
        context, _, evidence = gui["chat_context"](files, "Does refund.py apply a refund once? Check its tests.", [])
        self.assertIn("S2:9|+def test_refund_applies_once", context)
        self.assertIn("S2:12|+    assert amount == 5", context)
        self.assertIn(12, evidence[1]["lines"])
        self.assertLess(len(context.encode()), 21000)

    def test_chat_pairs_a_leading_test_with_its_implementation(self):
        gui = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))

        def added(path, group, rows):
            patch = f"@@ -0,0 +1,{len(rows)} @@\n" + "\n".join("+" + row for row in rows)
            return dict(path=path, group=group, patch=patch)

        noise = ["discount = load_discount()"] * 300
        files = [added(f"report_{i}.py", "Code", noise) for i in range(8)]
        files += [added("voucher.py", "Code", ["def redeem(voucher, today):",
                                               "    if voucher.expires < today:",
                                               "        raise ValueError('discount expired')"]),
                  added("test_voucher.py", "Tests",
                        ["def test_expired_discount_is_rejected():",
                         "    with pytest.raises(ValueError, match='discount expired'):",
                         "        redeem(expired_discount, today)"])]
        context, _, _ = gui["chat_context"](files, "Is an expired discount rejected?", [])
        self.assertIn("raise ValueError('discount expired')", context)
        self.assertIn("with pytest.raises(ValueError, match='discount expired')", context)

    def test_large_review_and_focused_chat(self):
        self.checkout()
        for i in range(5):
            (self.cwd / f"report{i}.txt").write_text(("log entry " + str(i) + "\n") * 7300)
        (self.cwd / "usage.py").write_text("def feedback():\n    return 'explicit votes only'\n")
        self.git("add", ".")
        doc = self.request()
        args = dict(revision=doc["revision"])
        review = self.request("review", builder="codex", **args)
        self.assertIn("7 files", review.get("answer", ""), review)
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

    def test_review_with_large_evidence_keeps_every_file_in_eight_calls(self):
        gui = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))
        code = [dict(path=f"feature{i}.py", group="Code", patch="x" * 36500) for i in range(5)]
        for extra in (12000, 38000):
            with self.subTest(evidence_bytes=extra):
                evidence = [dict(path=f"verify/run{i}.txt", group="Evidence", patch="y" * size)
                            for i, size in enumerate((105000, 104000, 103000, extra))]
                parts = gui["review_sections"](code + evidence)
                self.assertLessEqual(len(parts), 8)
                self.assertCountEqual([file for part in parts for file in part], code + evidence)
                for part in parts:
                    self.assertLessEqual(len(gui["unified"](part).encode()), 120000)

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

    def test_chat_rechecks_pr_without_redownloading_files(self):
        self.enable_lookup()
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        gh = self.root / "gh"
        gh.write_text(f"#!{sys.executable}\n" + r"""
from pathlib import Path
import json, sys
root = Path(__file__).parent
with (root / "requests").open("a") as stream:
    stream.write(sys.argv[-1] + "\n")
if "/comments?" in sys.argv[-1]:
    result = []
elif "/files?" in sys.argv[-1]:
    result = [dict(filename="cart.py", status="modified", additions=1, deletions=0, patch="@@ -0,0 +1 @@\n+amount=4")]
else:
    base = "c" if (root / "moved").exists() else "b"
    result = dict(title="Change", head=dict(sha="a"*40), base=dict(sha=base*40), changed_files=1)
print(json.dumps(result))
""")
        gh.chmod(0o700)
        args = dict(source="https://github.com/demo/shop/pull/12", revision="a" * 40 + ":" + "b" * 40,
                    question="What does the cart do?")
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\nprint('Four items. cart.py:1')\n")
        reply = self.request("chat", **args)
        self.assertIn("Four items", reply["answer"])
        self.assertEqual((self.root / "requests").read_text().count("/files?"), 1)
        doc = self.request("load", source=args["source"])
        args.update(lookup_id=doc.get("lookup_id"), lookup_files=doc["files"])
        requests = self.root / "requests"
        requests.write_text("")
        for action in ("chat", "explain"):
            answer = self.request(action, path="cart.py", **args)
            self.assertIn("Four items", answer.get("answer", ""), answer)
        # Only fresh metadata before and after each question, with no patch downloads.
        self.assertEqual(requests.read_text().splitlines(), ["repos/demo/shop/pulls/12"] * 4)
        edited = dict(doc["files"][0], patch="@@ -0,0 +1 @@\n+amount=12")
        for wrong in (edited, {}, None):
            with self.subTest(file=wrong):
                mismatch = self.request("chat", **dict(args, lookup_files=[wrong]))
                self.assertIn("refresh", mismatch.get("error", "").lower())
        worker.write_text(f"#!{sys.executable}\nfrom pathlib import Path\n"
                          "Path(__file__).with_name('moved').touch()\nprint('Obsolete answer')\n")
        stale = self.request("chat", **args)
        self.assertIn("moved", stale["error"])
        self.assertNotIn("Obsolete", str(stale))
        # A request that starts after the base moves must not dispatch.
        worker.write_text(f"#!{sys.executable}\nfrom pathlib import Path\n"
                          "Path(__file__).with_name('dispatched').touch()\nprint('Unexpected')\n")
        blocked = self.request("explain", path="cart.py", **args)
        self.assertIn("refresh", blocked.get("error", "").lower())
        self.assertFalse((self.root / "dispatched").exists())

    def test_chat_numbers_new_rows_and_links_only_to_supplied_evidence(self):
        self.checkout()
        self.enable_lookup()
        self.price.write_text("class Cart:\n    def subtotal(self):\n        return 29\n")
        (self.cwd / "other.py").write_text("ignored = True\n" * 9000)
        self.git("add", ".")
        doc = self.request()
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\n" + r"""
import sys
prompt = sys.stdin.read()
assert "S1:3|+        return 29" in prompt
assert len(prompt.encode()) < 35000
print("The subtotal is fixed [S1:3]. See [S2:1] and [S1:29].")
""")
        reply = self.request("chat", question="What does subtotal in price.py return?", revision=doc["revision"])
        self.assertEqual(reply.get("citations"), [dict(path="price.py", line=3)], reply)
        self.assertIn("price.py:3", reply["answer"])
        self.assertNotIn("other.py:1", reply["answer"])
        self.assertEqual(reply["answer"].count("(source unverified)"), 2)

    def test_slow_operator_receives_the_entire_input_while_progress_is_polled(self):
        run = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))["run"]
        # Exceed the pipe capacity and let one progress interval expire before reading.
        prompt = "Check the cart totals.\n" * 80000
        reader = "import sys, time; time.sleep(0.5); sys.stdout.write(sys.stdin.read())"
        reply = run([sys.executable, "-I", "-B", "-c", reader], data=prompt, timeout=5)
        self.assertEqual(reply.returncode, 0)
        self.assertEqual(len(reply.stdout), len(prompt))
        self.assertEqual(reply.stdout, prompt)

    def test_stopping_chat_terminates_operator_and_reports_only_safe_phases(self):
        self.checkout()
        self.enable_lookup()
        worker = self.root / "codex"
        worker.write_text(f"#!{sys.executable}\n" + r"""
import signal, time
from pathlib import Path
def stop(*_):
    Path(__file__).with_name("stopped").touch()
    raise SystemExit
signal.signal(signal.SIGTERM, stop)
Path(__file__).with_name("started").touch()
time.sleep(10)
""")
        doc = self.request()
        import time
        with subprocess.Popen([sys.executable, "-I", "-B", ROOT / "aops_tools/review_gui.py"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, env=self.env) as proc:
            proc.stdin.write(json.dumps(dict(action="chat", source=str(self.cwd), revision=doc["revision"],
                                             question="Why has the price changed?")))
            proc.stdin.close()
            proc.stdin = None
            until = time.monotonic() + 7
            while not (self.root / "started").exists() and time.monotonic() < until and proc.poll() is None:
                time.sleep(0.05)
            proc.terminate()
            output, phases = proc.communicate(timeout=5)
        self.assertTrue((self.root / "started").exists(), output)
        self.assertTrue((self.root / "stopped").exists())
        self.assertEqual(phases.splitlines(), ["AOPS_PHASE:loading", "AOPS_PHASE:operator"])
        self.assertNotIn("answer", output)

    def test_lookup_uses_a_registered_cli_model_id_on_the_first_attempt(self):
        self.checkout()
        registry = self.home / "operators.yaml"
        routes = self.home / "routing.yaml"
        original = registry.read_text().replace('argv: []', 'argv: ["--model", "{model}"]')
        with_label = original.replace('      - id: demo', '      - id: demo\n      - id: "Gemini 4 Hydrogen (Low)"')
        registry.write_text(with_label.replace('      - id: demo', '      - id: demo\n      - id: gemini-4-hydrogen-low'))
        routes.write_text(routes.read_text() + "  quick-lookup:\n    access: read\n    route:\n"
                          '      - operator: antigravity\n        model: "Gemini 4 Hydrogen (Low)"\n')
        worker = self.root / "antigravity"
        worker.write_text(f"#!{sys.executable}\nimport sys\nprint(sys.argv[sys.argv.index('--model') + 1])\n")
        args = dict(revision=self.request()["revision"], path="price.py")
        first = self.request("explain", **args)
        self.assertIn("gemini-4-hydrogen-low", first.get("answer", ""), first)
        registry.write_text(with_label)
        original_name = self.request("chat", question="Why zero?", **args)
        self.assertIn("Gemini 4 Hydrogen (Low)", original_name.get("answer", ""), original_name)

    def test_lookup_does_not_pin_an_unknown_model_from_an_empty_registry(self):
        from types import SimpleNamespace
        options = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))["lookup_options"]
        route = [dict(operator="antigravity", model="Gemini 4 Hydrogen (Low)")]
        for entry in (None, {"models": None}):
            with self.subTest(entry=entry):
                registry = SimpleNamespace(operators={"antigravity": entry})
                self.assertEqual(options(route, "antigravity", self.cwd, registry),
                                 ["--operator", "antigravity"])

    def test_cross_file_citation_never_matches_a_shorter_path(self):
        cite = runpy.run_path(str(ROOT / "aops_tools/review_gui.py"))["cited_answer"]
        files = [dict(path=path, lines={2}) for path in ("price.py", "lib/price.py")]
        _, references = cite("Updated [S2:2].", files)
        self.assertEqual(references, [dict(path="lib/price.py", line=2)])

    def test_walkthrough_links_the_test_that_mentions_the_launcher(self):
        self.checkout()
        (self.cwd / "launch.py").write_text("def start():\n    return 0\n")
        (self.cwd / "test_tools.py").write_text(
            "def test_reports():\n    assert report()\n"
            "def test_startup():\n    run('launch.py')\n"
            "def test_close():\n    assert close()\n")
        self.git("add", ".")
        file = next(item for item in self.request()["files"] if item["path"] == "launch.py")
        self.assertEqual(file["cases"], [dict(name="Startup", line=3, path="test_tools.py")])

    def test_follow_up_uses_working_route_only_while_configured(self):
        self.checkout()
        self.enable_lookup()
        routing = self.home / "routing.yaml"
        initial = routing.read_text()
        routing.write_text(initial + "      - operator: claude\n        model: demo\n")
        primary = self.root / "codex"
        primary.write_text(f"#!{sys.executable}\nprint('CANNOT: unavailable')\n")
        worker = self.root / "claude"
        worker.write_text(f"#!{sys.executable}\nprint('Zero [S1:1].')\n")
        doc = self.request()
        args = dict(revision=doc["revision"], path="price.py")
        first = self.request("chat", question="Why zero?", **args)
        self.assertEqual(first.get("lookup_operator"), "claude", first)
        primary.write_text(f"#!{sys.executable}\nprint('Primary answer.')\n")
        follow = self.request("explain", lookup_operator=first["lookup_operator"], **args)
        self.assertIn("Zero price.py:1", follow["answer"])
        routing.write_text(initial)
        reset = self.request("explain", lookup_operator=first["lookup_operator"], **args)
        self.assertIn("Primary answer.", reset["answer"])
        self.assertNotIn("lookup_operator", reset)
