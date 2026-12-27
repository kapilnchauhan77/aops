"""Use the real CLI, real Git and local scripts. Only the operators are fixtures."""
import hashlib
import json
import sys

import test_fast_review as flow
from test_learn import Project


class Integrated(Project):
    register = flow.FastReview.register
    cli = flow.FastReview.cli
    calls = flow.FastReview.calls
    run_task = flow.FastReview.run_task
    standalone = flow.FastReview.standalone
    git = flow.FastReview.git

    def setUp(self):
        flow.FastReview.setUp(self)
        self.env["AOPS_LEARN_SESSION"] = "one"
        self.source = self.cwd / "price.py"
        self.test = self.cwd / "test_balance.py"
        self.source.write_text("amount = 10\n")
        self.test.write_text("from price import amount\nassert amount > 0, 'zero-balance'\n")
        self.call("enable")

    def test_approval_miss_proof_and_recurrence_block_before_model(self):
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        args = ("--working-tree", "--task-key", "price")
        self.source.write_text("amount = 0\n")
        approval = self.standalone(*args)
        self.assertEqual(approval["verdict"], "APPROVE")
        self.assertEqual(self.standalone(*args)["outcome"], "no_changes")
        feedback = self.prompt("The review missed a bug in checkout.", "bug")
        self.assertIn("Review miss", str(feedback))
        incident = self.call("list")["rules"][0]
        self.assertEqual(incident["review"], approval["learning_review"])
        ident = incident["id"]
        miss = self.call("miss", "--id", ident, "--path", "price.py", "--difference", "input")
        self.assertEqual(miss["evidence"], "no-matching-check")
        blocked = self.standalone(*args, code=4)
        self.assertEqual(blocked["checks"]["checks"][0]["reason"], "open_review_miss")
        self.call("red", ident, "--test", self.test.name, "--expect", "zero-balance")
        self.source.write_text("amount = 3\n")
        self.call("green", ident)
        self.call("accept", ident)
        fixed = self.standalone(*args)
        self.assertEqual(fixed["checks"]["checks"][0]["id"], ident)
        self.assertEqual(fixed["verdict"], "APPROVE")
        self.assertIn("Check boundary values", self.calls()[-1][2])
        self.source.write_text("amount = 0\n")
        recurrence = self.standalone(*args, code=4)
        self.assertEqual(recurrence["outcome"], "checks_failed")
        self.assertEqual(recurrence["attempts"], [])
        self.assertEqual(len(self.calls()), 2)

    def test_implicit_report_matches_only_the_next_turn_of_the_approved_session(self):
        approved = self.run_task(case="nit")
        receipt = approved["review"]["rounds"][-1]["learning_review"]
        report = "I clicked Save and it crashed."
        self.assertEqual(self.prompt(report, "unrelated", "someone-else"), {})
        self.assertIn("Review miss", str(self.prompt(report, "now")))
        self.assertEqual(self.call("list")["rules"][0]["review"], receipt)
        self.run_task(case="nit")
        self.prompt("Explain how caching works", "another-topic")
        self.assertEqual(self.prompt(report, "later"), {})
        self.assertEqual(len(self.call("list")["rules"]), 1)

    def test_automatic_build_cannot_ship_with_failing_learned_test(self):
        ident = self.repeat()
        self.call("accept", ident, "--test", self.test.name, "--path", self.source.name)
        result = self.run_task(case="nit", code=4)
        self.assertEqual(result["review"]["status"], "checks_failed")
        self.assertFalse(result["shipment"]["ready"])
        self.assertEqual([c[1] for c in self.calls()], ["build"])
        self.call("pause", ident)
        approved = self.run_task(case="nit")
        receipt = approved["review"]["rounds"][-1]["learning_review"]
        self.assertEqual(self.call("miss", "--review", receipt, "--path", "existing.py")["evidence"],
                         "outside-review")
        self.source.write_text("amount = 99\n")
        self.assertEqual(self.call("miss", "--review", receipt, "--path", self.source.name)["evidence"],
                         "changed-since-review")

    def test_edit_during_a_failed_check_explains_why_the_review_was_invalidated(self):
        ident = self.repeat()
        self.test.write_text("from pathlib import Path\nPath('price.py').write_text('amount = 3\\n')\n"
                             "raise AssertionError('changed-during-check')\n")
        self.call("accept", ident, "--test", self.test.name, "--path", self.source.name)
        result = self.run_task(case="nit", code=4)
        review = result["review"]
        self.assertEqual(review["status"], "inputs_changed")
        self.assertEqual(review["invalidated_by"], "source_files")
        self.assertEqual(review["rounds"][0]["checks"]["status"], "failed")
        self.assertFalse(result["shipment"]["ready"])
        self.assertEqual([c[1] for c in self.calls()], ["build"])

    def test_explicit_plan_failure_is_preserved_and_changed_plan_never_runs(self):
        ident = self.repeat("check")
        marker = self.root / "ran"
        plan = self.root / "private.json"
        check = {"kind": "test", "id": "local", "covers": [self.source.name],
                 "argv": [sys.executable, "-c", "open(" + repr(str(marker)) + ", 'w').close()"],
                 "claim": "Record a local execution."}
        plan.write_text(json.dumps({"version": 1, "checks": [check]}))
        self.call("accept", ident, "--path", self.source.name, "--check-plan", str(plan),
                  "--check-sha256", hashlib.sha256(plan.read_bytes()).hexdigest())
        other = self.root / "explicit.json"
        check["covers"] = ["other.py"]
        other.write_text(json.dumps({"version": 1, "checks": [check]}))
        out = self.run_task("--check-plan", str(other), "--check-sha256",
                            hashlib.sha256(other.read_bytes()).hexdigest(), code=4)
        self.assertIn("price.py", out["review"]["rounds"][0]["checks"]["uncovered"])
        self.assertFalse(marker.exists())
        self.call("run", ident)
        marker.unlink()
        plan.write_bytes(other.read_bytes())
        self.call("run", ident, code=2)
        self.assertFalse(marker.exists())

    def test_instructions_are_selective_and_do_not_create_an_extra_call(self):
        ident = self.repeat("explain-deeper", "explain")
        self.call("accept", ident)
        self.run_task(task="research", prompt="Explain how caching works", case="none")
        self.run_task(task="research", prompt="List recent changes", case="none")
        self.run_task("--raw", task="research", prompt="Explain how caching works", case="none")
        prompts = [c[2] for c in self.calls()]
        self.assertEqual(len(prompts), 3)
        self.assertIn("worked example", prompts[0])
        self.assertNotIn("worked example", prompts[1])
        self.assertEqual(prompts[2], "Explain how caching works")
