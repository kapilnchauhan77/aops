from test_learn import Project


class Regression(Project):
    def setUp(self):
        super().setUp()
        self.source = self.cwd / "price.py"
        self.test = self.cwd / "test_price.py"
        self.source.write_text("def price(qty): return qty or 1\n")
        self.test.write_text("from price import price\nassert price(0) == 0, 'zero-quantity'\n")
        self.call("enable")

    def miss(self):
        return self.call("miss", "--path", "price.py", "--difference", "input")

    def red(self, ident, code=0):
        return self.call("red", ident, "--test", "test_price.py",
                         "--expect", "zero-quantity", code=code)

    def test_missed_input_requires_real_red_green_and_separate_consent(self):
        miss = self.miss()
        ident = miss["id"]
        self.assertEqual(miss["evidence"], "unknown")
        self.call("accept", ident, code=2)
        self.assertEqual(self.red(ident)["state"], "red")
        self.call("green", ident, code=2)
        self.source.write_text("def price(qty): return qty\n")
        green = self.call("green", ident)
        self.assertEqual(green["state"], "proposed")
        self.assertIn("accept " + ident, green["question"])
        self.assertEqual(self.call("accept", ident)["state"], "auto")
        self.source.write_text("def price(qty): return qty or 1\n")
        self.prompt("Fix the backend API", "one")
        self.hook("PostToolUse", turn_id="one", tool_name="Edit",
                  tool_input={"file_path": str(self.source)}, tool_response={"success": True})
        stopped = self.hook("Stop", turn_id="one")
        self.assertEqual(stopped["decision"], "block")
        self.assertIn(ident, stopped["reason"])
        self.assertEqual(self.hook("Stop", turn_id="one"), {})
        self.assertEqual(self.hook("Stop", turn_id="one", stop_hook_active=True), {})

    def test_wrong_failure_or_changed_test_never_counts_as_a_fix(self):
        ident = self.miss()["id"]
        original = self.test.read_text()
        self.test.write_text("raise ImportError('zero-quantity')\n")
        self.red(ident, code=2)
        self.test.write_text(original)
        self.red(ident)
        self.source.write_text("def price(qty): return qty\n")
        self.test.write_text("pass\n")
        self.call("green", ident, code=2)
        self.call("accept", ident, code=2)
        self.test.write_text(original)
        self.call("green", ident)
        self.test.write_text("raise SystemExit(0)\n")
        self.call("accept", ident, code=2)

    def test_approved_local_check_blocks_drift_and_does_not_follow_symlinks(self):
        ident = self.repeat()
        self.source.write_text("def price(qty): return qty\n")
        args = ("accept", ident, "--path", "price.py", "--test")
        self.call(*args, "../secret.py", code=2)
        link = self.cwd / "link.py"
        link.symlink_to(self.test)
        self.call(*args, "link.py", code=2)
        self.call(*args, "test_price.py")
        self.assertEqual(self.call("run", ident)["status"], "passed")
        self.test.write_text("open('ran', 'w').close()\n")
        self.call("run", ident, code=2)
        self.assertFalse((self.cwd / "ran").exists())
        self.assertEqual(self.call("usage")["checks"], {"passed": 1, "blocked": 1})
