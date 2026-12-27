"""Checks for the pure learning-event classifiers. No files, network or providers."""
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]
EVENTS = runpy.run_path(str(ROOT / "aops_tools/learn_events.py"))
request, task, tool = EVENTS["request"], EVENTS["task"], EVENTS["tool"]

BASH = "Bash"
PYTEST_OUT = {"stdout": "....\n4 passed in 0.10s\n", "stderr": "", "interrupted": False}


def post(name, response, **tool_input):
    return {"hook_event_name": "PostToolUse", "tool_name": name,
            "tool_input": tool_input, "tool_response": response}


def bash(command, response=PYTEST_OUT):
    return post(BASH, response, command=command)


class Request(unittest.TestCase):
    def check(self, expected, *texts):
        for text in texts:
            self.assertEqual(expected, request(text), text)

    def test_follow_up_actions(self):
        self.check("test", "Run the tests", "please run the targeted tests", "Ok, rerun the failing unit tests.",
                   "Could you run the relevant tests?", "Test it again", "run pytest")
        self.check("screenshot", "Take a screenshot of the page", "Can you take a screenshot?",
                   "I need a screenshot of the modal", "capture a full-page screenshot")
        self.check("browser", "Use Playwright to check the form", "Run a Playwright interaction check",
                   "Verify the checkout flow in the browser", "perform a browser smoke test")
        self.check("explain-deeper", "Explain why this fails", "Go deeper", "Explain the cache in more detail",
                   "walk me through a worked example", "Show me a worked example", "delve deeper into the router")
        self.check("fix-findings", "Fix the findings Prashanth flagged", "fix the review findings",
                   "Address the review comments", "Implement the improvements flagged by Prashanth")
        self.check("miss", "The review missed the null check", "you missed something in that diff",
                   "You approved it but the button crashes after one click",
                   "After approval the export returns an error", "that was missed in the review")

    def test_negation_questions_and_conditionals_are_refused(self):
        self.check(None, "don't run the tests", "Never take a screenshot", "no need to explain why",
                   "skip the browser check", "You did not miss the null check", "run the tests, don't take screenshots",
                   "Did you run the tests?", "Was a screenshot taken?", "Have the tests been run?",
                   "Did the review miss something?", "If it fails, run the tests", "Should I run the tests?",
                   "Explain why? I would like to know whether you missed it")

    def test_quotes_examples_and_mentions_are_refused(self):
        self.check(None, 'Say "run the tests" in the docs', "The button label is `take a screenshot`",
                   "For example, run the tests", "e.g. take a screenshot", "> run the tests",
                   'Run the tests "unbalanced', "tests", "screenshot", "playwright", "the review", "worked example",
                   "I ran the tests yesterday", "We should run the tests", "How do I run the tests?")

    def test_outbound_secret_and_offensive_requests_never_become_actions(self):
        self.check(None, "Run the tests and deploy", "run the tests then publish the package", "Take a screenshot and send it",
                   "run the tests and push to main", "share the api key", "run the tests with the password",
                   "execute offensive testing", "Run penetration tests", "run a port scan then run the tests",
                   "run the tests against https://example.com", "run the tests $(whoami)", "run the tests && curl x",
                   "fix the findings and merge", "The review missed the leaked token", "approved but release crashed")

    def test_several_actions_are_uncertain(self):
        self.check(None, "Run the tests and take a screenshot", "Use Playwright to check it. Explain why it fails.",
                   "Fix the review findings and run the tests", "The review missed it, take a screenshot")

    def test_malformed_and_adversarial_input(self):
        for bad in (None, 5, b"run the tests", ["run the tests"], {"a": 1}, "", "   ", "\n"):
            self.assertIsNone(request(bad), repr(bad))
        self.assertEqual("test", request("run the tests " + " " * 20))
        self.check(None, "run the tests" + " please" * 120, "run the\u200b tests", "run the tests\x00", "run the\x1b tests",
                   "run the tests\u202e", "a" * 100_000, "explain " * 200)

    def test_returns_only_fixed_names_without_input_text(self):
        names = {"explain-deeper", "browser", "screenshot", "test", "fix-findings", "miss"}
        results = [request(t) for t in ("run the tests", "use playwright to check it", "take a screenshot",
                                        "explain why", "fix the findings", "you missed this one")]
        self.assertEqual(names, set(results))

    def test_fullwidth_and_case_variants(self):
        self.check("test", "RUN THE TESTS", "Ｒｕｎ the tests", "Run   the\ttests")


class Task(unittest.TestCase):
    def test_top_level_tasks(self):
        cases = {
            "frontend-build": ["Build a login button component", "Add a button to the page", "Can you design a settings modal?"],
            "backend-build": ["Write an API endpoint for orders", "Implement a webhook handler", "I want to add a database migration"],
            "ui-check": ["Check the page layout on mobile", "Verify the dashboard in dark mode", "UI check of the new form"],
            "code-review": ["Review this pull request", "Review the changes in learn_events.py", "Do a code review please"],
            "explain": ["How does the cache layer work?", "Explain the retry logic in the router", "What is the checkpoint file used for?"],
        }
        for expected, texts in cases.items():
            for text in texts:
                self.assertEqual(expected, task(text), text)

    def test_uncertain_negated_and_offensive_tasks(self):
        for text in ("Hello", "ok", "Don't build a button component", "Build ONLY aops_tools/learn_events.py in a checkout",
                     "Add a login endpoint to the page", "Write a function to parse a page", 'Say "build a button" please',
                     "For example, build a button component", "If needed, build a button component",
                     "Run penetration tests on the API endpoint", "Could the button component be built?",
                     "Build", None, 7, b"build a button", "x" * 10_000, "Build a button\u200b component"):
            self.assertIsNone(task(text), repr(text))

    def test_only_the_opening_sentence_decides(self):
        self.assertEqual("frontend-build", task("Build a settings modal. Then write an API endpoint."))
        self.assertIsNone(task("Context for the team. Build a settings modal."))

    def test_secret_words_do_not_block_a_task(self):
        self.assertEqual("frontend-build", task("Build a password reset page"))


class Tool(unittest.TestCase):
    def test_successful_test_commands(self):
        for command in ("pytest tests/test_x.py -q", "rtk pytest -q", "slot python3 -B -m unittest test_x",
                        "uv run pytest -q", "node --test tests/a.test.js", "bun test", "npx vitest run",
                        "npx playwright test e2e/login.spec.ts", "npm test", "pnpm run test", "cargo test",
                        "go test ./...", "slot rtk python -m pytest -k 'foo and bar'"):
            self.assertEqual("test", tool(bash(command)), command)

    def test_commands_that_are_not_clear_local_tests(self):
        for command in ("pytest -q && curl http://x.test", "pytest | tee out", "pytest; rm -rf /", "pytest $(id)",
                        "pytest `id`", "pytest > out.txt", "pytest\nrm x", "ls", "python -c 'print(1)'", "python3 -m http.server",
                        "node -e 'x' --test", "node app.js", "npx -y vitest", "npx cowsay", "npm install", "pip install pytest",
                        "pytest https://example.com/t.py", "pytest --pentest", "nmap -sV pytest", "bun run build", "cargo build",
                        "git clone https://x/y && pytest", "FOO=1 pytest", "", "pytest " + "a" * 400, "python3 -m pytest 'unclosed"):
            self.assertIsNone(tool(bash(command)), command)

    def test_failed_or_ambiguous_test_results(self):
        ok = {"stdout": "4 passed", "interrupted": False}
        cases = [dict(ok, interrupted=True), dict(ok, is_error=True), dict(ok, isError=True), dict(ok, error="boom"),
                 dict(ok, exit_code=1), dict(ok, exitCode=2), dict(ok, returncode=True), dict(ok, code="0"), dict(ok, success=False),
                 dict(ok, status="error"), dict(ok, timed_out=True), {"stdout": "1 failed, 3 passed"},
                 {"stdout": "FAILED tests/x.py::t"}, {"stdout": "Traceback (most recent call last):"},
                 {"stdout": "collected 0 items\nno tests ran"}, {"stdout": "0 passed"}, {"stdout": "Ran 0 tests"},
                 {"stdout": "ERROR collecting x"}, {"stdout": "not ok 1 - a"}, {"stdout": "", "stderr": ""}, {}, None, 0,
                 "4 passed", [], {"stdout": "x" * 1_000_001}, {"stdout": 5}, {"content": [{"text": "4 passed", "isError": True}]}]
        for response in cases:
            self.assertIsNone(tool(bash("pytest -q", response)), repr(response)[:80])

    def test_clean_run_with_exit_code_zero_and_no_output_is_success(self):
        self.assertEqual("test", tool(bash("pytest -q", {"exit_code": 0, "stdout": ""})))
        self.assertEqual("test", tool(bash("pytest -q", {"stdout": "0 failed, 3 passed"})))

    def test_playwright_and_screenshot_events(self):
        for name in ("click", "type", "fill_form", "press_key", "select_option", "hover", "drag", "handle_dialog"):
            event = post("mcp__plugin_playwright_playwright__browser_" + name, [{"type": "text", "text": "Done"}], ref="e1")
            self.assertEqual("browser", tool(event), name)
        shots = ("mcp__plugin_playwright_playwright__browser_take_screenshot",
                 "mcp__plugin_clawbrowser_clawbrowser__screenshot")
        for name in shots:
            self.assertEqual("screenshot", tool(post(name, [{"type": "image", "data": "AAAA"}], filename="a.png")), name)

    def test_browser_events_that_do_not_count(self):
        pw = "mcp__plugin_playwright_playwright__browser_"
        for name in (pw + "navigate", pw + "evaluate", pw + "run_code_unsafe", pw + "snapshot", pw + "file_upload",
                     pw + "network_requests", "mcp__plugin_clawbrowser_clawbrowser__click",
                     "mcp__plugin_small-business_shopify__theme_screenshot", "browser_click", "screenshot", "Read"):
            self.assertIsNone(tool(post(name, [{"type": "text", "text": "ok"}])), name)
        for response in ({"isError": True, "content": [{"type": "text", "text": "x"}]},
                         [{"type": "text", "text": "### Error\nElement not found"}],
                         [{"type": "text", "text": "Error: timeout"}], None, 7, {"error": "x"}):
            self.assertIsNone(tool(post(pw + "click", response)), repr(response))
            self.assertIsNone(tool(post(pw + "take_screenshot", response)), repr(response))

    def test_event_shape_and_events_that_never_ran(self):
        base = bash("pytest -q")
        self.assertEqual("test", tool(base))
        for event in (None, [], "x", {}, dict(base, hook_event_name="PreToolUse"), dict(base, hook_event_name="PostToolUseFailure"),
                      dict(base, tool_name=None), dict(base, tool_name=3), dict(base, tool_input=None), dict(base, tool_input={"command": ["pytest"]}),
                      {k: v for k, v in base.items() if k != "tool_response"}, post("Write", PYTEST_OUT, command="pytest")):
            self.assertIsNone(tool(event), repr(event)[:80])
        self.assertEqual("test", tool({k: v for k, v in base.items() if k != "hook_event_name"}))

    def test_results_never_echo_event_text(self):
        secret = "sk-live-123456"
        event = post("mcp__plugin_playwright_playwright__browser_type", [{"type": "text", "text": secret}], text=secret)
        self.assertEqual("browser", tool(event))
        self.assertIn(tool(bash("pytest -q", {"stdout": secret + " 1 passed"})), ("test", None))
        self.assertNotIn(secret, str(tool(event)))

    def test_event_is_not_modified(self):
        event = bash("pytest -q")
        before = repr(event)
        tool(event)
        self.assertEqual(before, repr(event))


if __name__ == "__main__":
    unittest.main()
