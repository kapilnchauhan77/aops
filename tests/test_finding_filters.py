"""Offline checks for the desktop findings projection."""

import copy
import runpy
import unittest
from pathlib import Path

CLIENT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "aops_tools/review_linux.py"))


class FindingFilters(unittest.TestCase):
    def test_mixed_sources_are_sorted_and_typed_without_changing_reviews(self):
        report = {"status": "blocked", "checked": 2, "total": 3, "findings": [
            {"code": "SEC03", "path": "cookie.py", "line": 3, "message": "Set flags."},
            {"code": "SEC02", "path": "tls.py", "line": 8, "message": "Verify TLS."}]}
        reviews = {"one.py": {"verdict": "REQUEST_CHANGES", "answer": "One file.", "findings": [
            {"path": "one.py", "line": 1, "severity": "low", "body": "[Functional] Handle empty input."},
            {"path": "one.py", "line": 2, "severity": "HIGH", "body": "[Security] Check access."},
            {"path": "one.py", "line": 3, "severity": "should_fix", "body": "Handle retries."}]}}
        original = copy.deepcopy((report, reviews))
        rows = CLIENT["combined_findings"](report, reviews)
        self.assertEqual([(r["severity"], r["kind"], r["source"]) for r in rows], [
            ("Blocker", "Security", "Local check"), ("Blocker", "Security", "AI review"),
            ("Should fix", "Security", "Local check"), ("Should fix", "Functional", "AI review"),
            ("Nit", "Functional", "AI review")])
        self.assertEqual([r["body"] for r in rows if r["kind"] == "Functional"],
                         ["Handle retries.", "Handle empty input."])
        self.assertEqual((report, reviews), original)
        self.assertEqual(CLIENT["security_summary"](report), "Local checks · Blocked · 2/3 files")
        self.assertEqual(CLIENT["review_summary"](reviews, 3),
                         "Partial review · 1/3 files · AI requested changes")

    def test_legacy_codes_and_explicit_types_keep_links_and_suggestions(self):
        report = {"findings": [{"code": "SEC01", "path": "hidden", "line": 0, "message": "Inspect file."},
                               {"code": "SEC04", "path": "workflow", "line": 2, "message": "Limit access."}]}
        suggestion = {"original": "a", "code": "b", "test": "Exercise the boundary."}
        reviews = {"": {"verdict": "APPROVE", "answer": "All files.", "findings": [
            {"path": "app.py", "line": 4, "severity": "major", "kind": "Security",
             "body": "[Security] Check permissions.", "suggestion": suggestion}]}}
        rows = CLIENT["combined_findings"](report, reviews)
        self.assertEqual([(r["path"], r["line"], r["severity"]) for r in rows],
                         [("hidden", 0, "Blocker"), ("workflow", 2, "Should fix"),
                          ("app.py", 4, "Should fix")])
        self.assertEqual(rows[-1]["suggestion"], suggestion)
        self.assertEqual(rows[-1]["body"], "Check permissions.")
        self.assertEqual(CLIENT["review_summary"](reviews, 3), "All changes · AI requested no changes")
        self.assertNotIn("approved", CLIENT["review_summary"](reviews, 3).lower())

    def test_empty_and_failed_reports_do_not_imply_a_pass(self):
        self.assertEqual(CLIENT["combined_findings"](None, {}), [])
        self.assertEqual(CLIENT["review_summary"]({}, 2), "No AI review")
        self.assertIn("could not complete", CLIENT["security_summary"](None))
        self.assertEqual(CLIENT["vapt_summary"](None), "VAPT unknown")
        for status in ("missing", "expired", "blocked"):
            report = {"status": status, "message": "VAPT " + status}
            self.assertEqual(CLIENT["vapt_summary"](report), "Release blocked. VAPT " + status)
        self.assertEqual(CLIENT["security_summary"]({"status": "passed", "checked": 1, "total": 1}),
                         "Local checks · Passed · 1/1 file")
        self.assertEqual(CLIENT["vapt_summary"]({"status": "invalid", "message": "VAPT passed"}), "VAPT unknown")

    def test_legacy_ai_is_functional_and_remote_sources_cannot_choose_plans(self):
        reviews = {"": {"verdict": "Incomplete · No verdict", "answer": "Missing section.", "findings": [
            {"path": "app.py", "line": 1, "severity": "should_fix", "body": "Handle failure."}]}}
        row, = CLIENT["combined_findings"](None, reviews)
        self.assertEqual((row["kind"], row["severity"]), ("Functional", "Should fix"))
        self.assertIn("No verdict", CLIENT["review_summary"](reviews, 2))
        self.assertTrue(CLIENT["local_source"]("/fixture"))
        self.assertFalse(CLIENT["local_source"]("https://github.com/fixture/repo/pull/1"))


if __name__ == "__main__":
    unittest.main()
