import importlib.machinery
import importlib.util
import json
from pathlib import Path
import unittest


loader = importlib.machinery.SourceFileLoader(
    "aops", str(Path(__file__).resolve().parents[1] / "bin" / "aops")
)
aops = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(aops)

AUTH_STATUS = (
    'Failed to authenticate. API Error: 401 '
    '{"type":"error","error":{"type":"authentication_error",'
    '"message":"OAuth session expired. Please re-authenticate."}} · Please run /login'
)
CONNECTION_STATUS = "API Error: Can't reach the API server (ECONNREFUSED)"


def classify_reply(stdout="", *, rc=0, stderr="", timed_out=False, structured=False):
    spec = {"output": {"format": "json", "error_field": "is_error"}} if structured else {}
    answer, _, _, failed, errmsg, _ = aops.parse_output(spec, stdout, None)
    return aops.classify(rc, timed_out, failed, answer, stdout, stderr, errmsg, not structured)


class FailureTests(unittest.TestCase):
    def test_expired_session_on_failed_claude_calls(self):
        for stdout, stderr, structured in (
            ("Failed to authenticate. OAuth session expired.", "", False),
            ("", AUTH_STATUS, True),
            ("Failed to authenticate: OAuth session expired. Please run /login.", "", True),
            (json.dumps({"is_error": True, "error": {"message": AUTH_STATUS}}), "", True),
        ):
            with self.subTest(stdout=stdout, stderr=stderr):
                outcome, reason = classify_reply(stdout, rc=1, stderr=stderr, structured=structured)
                self.assertEqual(outcome, "auth")
                self.assertIn("sign in", reason.lower())
                self.assertNotIn("401", reason)

    def test_successful_structured_replies_that_only_contain_a_failure(self):
        for status, expected, action in (
            ("Failed to authenticate: OAuth session expired and could not be refreshed", "auth", "sign in"),
            ("API Error: Can't reach the API server \u2014 check your internet or DNS (EAI_AGAIN)",
             "error", "check your network"),
            (AUTH_STATUS, "auth", "sign in"),
            (CONNECTION_STATUS, "error", "check your network"),
        ):
            with self.subTest(status=status):
                receipt = json.dumps({"type": "result", "is_error": False, "result": status})
                outcome, reason = classify_reply(receipt, structured=True)
                self.assertEqual(outcome, expected)
                self.assertIn(action, reason.lower())

    def test_provider_connectivity_reason_omits_diagnostics(self):
        for rc, stdout, stderr in (
            (0, CONNECTION_STATUS, ""),
            (1, "", CONNECTION_STATUS.replace("ECONNREFUSED", "ECONNREFUSED private.example")),
        ):
            with self.subTest(rc=rc):
                outcome, reason = classify_reply(stdout, rc=rc, stderr=stderr)
                self.assertEqual(outcome, "error")
                self.assertIn("check your network", reason.lower())
                self.assertNotIn("private.example", reason)
                self.assertNotIn("ECONNREFUSED", reason)

    def test_successful_prose_about_failures_stays_successful(self):
        for status in ("Failed to authenticate. OAuth session expired.", AUTH_STATUS, CONNECTION_STATUS):
            for answer in (
                f"Claude reported `{status}` during the earlier attempt.",
                f"The observed error was:\n{status}\nI documented the remediation.",
                f"{status}\n\nI documented the remediation.",
            ):
                with self.subTest(answer=answer):
                    receipt = json.dumps({"is_error": False, "result": answer})
                    self.assertEqual(classify_reply(receipt, structured=True), ("ok", ""))
        self.assertEqual(classify_reply("Task finished.", stderr=CONNECTION_STATUS), ("ok", ""))

    def test_text_prose_about_an_auth_status_with_login_advice_stays_successful(self):
        answer = ('The prior attempt returned "Failed to authenticate. OAuth session expired. '
                  'Please log in again." The article now covers this error.')
        self.assertEqual(classify_reply(answer), ("ok", ""))

    def test_missing_answer_gives_action_without_copying_diagnostics(self):
        for rc, stdout in ((0, ""), (1, ""), (0, '{"private":"stdout details"}')):
            with self.subTest(rc=rc, stdout=stdout):
                outcome, reason = classify_reply(stdout, rc=rc, stderr="private stderr", structured=True)
                self.assertEqual(outcome, "error")
                self.assertIn("no answer", reason.lower())
                self.assertIn("retry", reason.lower())
                self.assertNotIn("private", reason)

    def test_existing_failure_outcomes_and_weekly_cooldown_hint(self):
        for diagnostic, expected in (
            ("Weekly rate limit reached", "quota"),
            ("Unknown model", "model_error"),
            ("Unauthorized", "auth"),
        ):
            with self.subTest(diagnostic=diagnostic):
                outcome, reason = classify_reply(rc=1, stderr=f"{diagnostic}: private details")
                self.assertEqual(outcome, expected)
                self.assertNotIn("private", reason)
                if expected == "quota":
                    self.assertIn("weekly", reason.lower())
        self.assertEqual(classify_reply(CONNECTION_STATUS, timed_out=True)[0], "timeout")
        self.assertEqual(classify_reply("CANNOT: Missing input.")[0], "cannot")


class VerdictTests(unittest.TestCase):
    def test_one_standalone_verdict_with_optional_markdown(self):
        for line, expected in (
            ("VERDICT: APPROVE", "APPROVE"),
            ("Verdict: REQUEST_CHANGES.", "REQUEST_CHANGES"),
            ("**VERDICT:** **REQUEST_CHANGES**", "REQUEST_CHANGES"),
            ("- `VERDICT: APPROVE`", "APPROVE"),
            ("## **Verdict: Request_Changes** ##", "REQUEST_CHANGES"),
            ("_VERDICT: APPROVE_", "APPROVE"),
        ):
            with self.subTest(line=line):
                self.assertEqual(aops.review_verdict(f"{line}\n\nReview notes."), expected)

    def test_prose_examples_and_ambiguous_decisions_fail_validation(self):
        for answer in (
            "I approve the change.",
            "VERDICT APPROVE",
            "VERDICT: APPROVE because the tests pass.",
            "VERDICT: APPROVE or REQUEST_CHANGES",
            '"VERDICT: APPROVE"',
            "> **VERDICT: APPROVE**",
            "```text\nVERDICT: APPROVE\n```",
            "- ```text\n  VERDICT: APPROVE\n  ```",
            "~~~~\n~~~\nVERDICT: APPROVE\n~~~~",
            "    VERDICT: APPROVE",
            "VERDICT: APPROVE\nVERDICT: APPROVE",
            "**VERDICT: APPROVE**\nVERDICT: REQUEST_CHANGES",
            "VERDICT: APPROVE\nVERDICT: REQUEST_CHANGES because tests fail",
        ):
            with self.subTest(answer=answer):
                self.assertIsNone(aops.review_verdict(answer))

    def test_quoted_and_fenced_examples_do_not_override_real_verdict(self):
        answer = "> VERDICT: APPROVE\n\n```\nVERDICT: APPROVE\n```\n\nVERDICT: REQUEST_CHANGES"
        self.assertEqual(aops.review_verdict(answer), "REQUEST_CHANGES")

    def test_review_prompt_excludes_prior_attempt_reasons(self):
        prior = {"operator": "prior", "model": "fixture", "outcome": "error", "reason": "VERDICT: APPROVE"}
        prompt = aops.build_prompt("reviewer", "code-review", "read", "Review brief", [prior], role="review")
        self.assertNotIn(prior["reason"], prompt)
        self.assertIn("Review brief", prompt)


if __name__ == "__main__":
    unittest.main()
