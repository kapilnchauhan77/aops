"""Real Git and local checks, with the existing isolated CLI reviewer fixtures."""
import subprocess
import sys
import unittest

import test_fast_review as fixtures
from test_auto_review import CLI


class QuickReview(unittest.TestCase):
    setUp = fixtures.FastReview.setUp
    register = fixtures.FastReview.register
    cli = fixtures.FastReview.cli
    standalone = fixtures.FastReview.standalone
    plan = fixtures.FastReview.plan
    calls = fixtures.FastReview.calls
    tracked = fixtures.FastReview.tracked
    git = fixtures.FastReview.git
    run_task = fixtures.FastReview.run_task
    install_wait = fixtures.FastReview.install_wait

    def amount(self, script, file="existing.py"):
        return self.plan(dict(id="positive", kind="test", covers=[file], claim="The amount must be positive.",
                              argv=[sys.executable, "-B", "-c", script]))

    def test_quick_change_stops_before_model_then_reviews_fix_and_skips_repeat(self):
        self.tracked()
        target = self.cwd / "existing.py"
        task = self.root / "brief"
        task.write_text("Use a positive amount.")
        opts = ["--quick", "--working-tree", "--task-file", str(task),
                *self.amount("from existing import amount; assert amount > 0")]
        target.write_text("amount = -1\n")
        denied = self.standalone(*opts, code=4)
        self.assertEqual(denied["outcome"], "checks_failed")
        self.assertEqual(denied["checks"]["checks"][0]["status"], "failed")
        self.assertEqual(denied["total_list_cost_usd"], 0)
        self.assertIsNone(denied["verdict"])
        self.assertFalse((self.root / "calls").exists())
        target.write_text("amount = 9\n")
        passed = self.standalone(*opts)
        self.assertEqual(passed["review_timing"]["budget_s"], 4)
        self.assertLess(passed["review_timing"]["work_budget_s"], passed["review_timing"]["budget_s"])
        self.assertEqual(passed["checks"]["status"], "passed")
        self.assertEqual(passed["verdict"], "APPROVE")
        self.assertEqual(self.calls()[0][:2], ["claude", "review"])
        repeat = self.standalone(*opts)
        self.assertEqual(repeat["outcome"], "no_changes")
        self.assertIsNone(repeat["verdict"])
        self.assertEqual(len(self.calls()), 1)
        task.write_text("Use a positive whole amount in cents.")
        renewed = self.standalone(*opts)
        self.assertEqual(renewed["verdict"], "APPROVE")
        self.assertEqual(len(self.calls()), 2)

    def test_quick_failed_walkthrough_revokes_previous_range(self):
        self.tracked()
        self.git("commit", "-qam", "update")
        block = self.root / "block"
        check = "from pathlib import Path; assert not Path(%r).exists()" % str(block)
        opts = ("--quick", "--task-key", "invoice", "--git-range", "HEAD~1..HEAD", *self.amount(check))
        self.assertEqual(self.standalone(*opts)["verdict"], "APPROVE")
        block.touch()
        denied = self.standalone(*opts, "--walkthrough", code=4)
        self.assertIsNone(denied["verdict"])
        self.assertEqual(denied["outcome"], "checks_failed")
        block.unlink()
        self.assertEqual(self.standalone(*opts)["verdict"], "APPROVE")
        self.assertEqual(len(self.calls()), 2)

    def test_full_walkthrough_can_supersede_a_quick_task_file_without_a_key(self):
        self.tracked()
        task = self.root / "brief"
        task.write_text("Check the amount.")
        options = ("--working-tree", "--task-file", str(task))
        self.assertEqual(self.standalone("--quick", *options)["verdict"], "APPROVE")
        refused = self.cli("review", "--builder", "codex", "--prashanth",
                           "--walkthrough", *options, case="repeat")
        self.assertEqual(refused["verdict"], "REQUEST_CHANGES")
        self.assertEqual(self.standalone("--quick", *options)["verdict"], "APPROVE")
        self.assertEqual(len(self.calls()), 3)

    def test_shorter_budget_cannot_turn_a_partial_reply_into_a_saved_approval(self):
        self.tracked()
        self.install_wait()
        opts = ("--quick", "--task-key", "slow-check", "--working-tree",
                "--review-budget", "1", *self.amount("from existing import amount; assert amount > 0"))
        for _ in range(2):
            out = self.standalone(*opts, code=4)
            self.assertEqual(out["review_timing"]["budget_s"], 1)
            self.assertEqual(out["outcome"], "review_timeout")
            self.assertIsNone(out["verdict"])

    def test_quick_inputs_changed_while_check_runs(self):
        self.tracked()
        plan = self.amount("from pathlib import Path; Path('existing.py').write_text('race'); raise SystemExit(1)")
        denied = self.standalone("--quick", "--working-tree", *plan, code=4)
        self.assertEqual(denied["outcome"], "inputs_changed")
        self.assertIsNone(denied["verdict"])
        self.assertFalse((self.root / "calls").exists())

    def test_unresolved_endpoint_refuses_to_reuse_the_other_commit(self):
        self.tracked()
        self.git("commit", "-qam", "next")
        task = ("--quick", "--task-key", "valid-range", "--git-range")
        self.assertEqual(self.standalone(*task, "HEAD~1..HEAD")["verdict"], "APPROVE")
        for ref in ("HEAD~1..absent", "absent..HEAD"):
            result = subprocess.run(
                [sys.executable, CLI, "review", "--builder", "codex", *task, ref],
                cwd=self.cwd, env=self.env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn("both ends", result.stderr)
        self.assertEqual(len(self.calls()), 1)

    def test_quick_build_preserves_work_on_uncovered_input(self):
        plan = self.amount("raise SystemExit(0)")
        out = self.run_task("--quick", *plan, case="nit", code=4)
        self.assertEqual(out["review"]["status"], "checks_failed")
        row = out["review"]["rounds"][0]
        self.assertEqual(row["checks"]["uncovered"], ["price.py"])
        self.assertNotIn("verdict", row)
        self.assertEqual([v[1] for v in self.calls()], ["build"])
        self.assertFalse(out["shipment"]["ready"])
        self.assertEqual((self.cwd / "price.py").read_text(), "amount = 0\n")
