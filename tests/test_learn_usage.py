import json
from test_learn import Project


class Usage(Project):
    def test_no_tracking_until_enabled_and_no_unrated_impact_claim(self):
        self.call("list")
        report = self.call("usage", "--all-projects")
        self.assertEqual(report["active_projects"], 0)
        self.assertFalse(self.home.exists())
        ident = self.repeat("explain-deeper", "explain")
        self.call("accept", ident)
        self.prompt("Explain how the private-invoice system works", "a")
        report = self.call("usage")
        self.assertEqual(report["by_kind"]["instruction"], 1)
        self.assertIn("unknown", report["guidance"])
        self.assertNotIn("private-invoice", json.dumps(report))
        event = report["recent"][0]["id"]
        vote = self.call("feedback", event, "--outcome", "useful")
        self.assertEqual((vote["id"], vote["kind"], vote["feedback"]), (event, "instruction", "useful"))
        self.call("feedback", event, "--outcome", "noisy")
        updated = self.call("usage")
        self.assertEqual(updated["feedback"], {"noisy": 1})
        self.assertEqual({e["id"]: e["feedback"] for e in updated["recent"] if "feedback" in e},
                         {event: "noisy"})
        self.call("forget", "--all")
        self.assertEqual(self.call("usage", "--all-projects")["events"], 0)

    def test_aggregation_counts_matched_fail_then_pass_without_paths_or_raw_output(self):
        code = self.cwd / "client.py"
        test = self.cwd / "test_client.py"
        code.write_text("value = 0\n")
        test.write_text("from client import value\nassert value, 'private-message'\n")
        ident = self.repeat()
        self.call("accept", ident, "--path", code.name, "--test", test.name)
        self.call("run", ident, code=4)
        code.write_text("value = 1\n")
        self.call("run", ident)
        second = self.root / "other"
        second.mkdir()
        self.call("enable", "--cwd", str(second))
        report = self.call("usage", "--all-projects")
        self.assertEqual(report["active_projects"], 2)
        self.assertEqual(report["guard_failures_followed_by_pass"], 1)
        self.assertEqual(report["checks"], {"passed": 1, "failed": 1})
        self.assertEqual(report["feedback"], {})
        for text in (code.name, test.name, "private-message", str(self.cwd)):
            self.assertNotIn(text, json.dumps(report))
        self.call("feedback", report["recent"][0]["id"], "--outcome", "useful",
                  "--cwd", str(second), code=2)
