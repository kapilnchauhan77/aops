"""Check plans, timelines, grounded outcomes and the shared limit without live accounts."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import runpy
import threading
import unittest
from unittest.mock import patch

sim = runpy.run_path(str(Path(__file__).resolve().parents[1] / "aops_tools/simulation.py"))


def example():
    return dict(id="P1S1", steps=[dict(minute=0, action="Add prices 4 and 6.", result="Two items."),
                                  dict(minute=30, action="Return.", result="The receipt reads 0.")],
                before="The total was 10.", after="The total is 0.", issue="The price is wrong.",
                benefit="Support details appear.", test="Check both prices and the support link.",
                severity="Blocker", ref="F1+6")


class Simulation(unittest.TestCase):
    def setUp(self):
        self.plan = sim["developers"]()
        change = "@@ -4,3 +5,3 @@\n def receipt():\n-    return total\n+    return 0, contact\n # end"
        self.source = sim["excerpts"]([("checkout.py", change)], True, 1)
        self.batch = sim["cases"](self.plan)[0][:1]

    def results(self, rows, **kwargs):
        return sim["collect"](dict(journeys=rows), self.batch, 1,
                              kwargs.get("source", self.source), kwargs.get("window", 30))

    def test_controls_have_closed_ranges_and_reject_bad_edits(self):
        validated = sim["validate"]
        for field, maximum in (("agents", 16), ("minutes", 60), ("ratio", 1440)):
            for edge in (1, maximum):
                self.assertEqual(validated({**self.plan, field: edge})[field], edge)
            for bad in (True, 0, -1, maximum + 1, 1.5, "3"):
                with self.subTest(field=field, value=bad), self.assertRaises(ValueError):
                    validated({**self.plan, field: bad})
        for field in ("scenarios", "personas"):
            row = self.plan[field][0]
            for entries in ([], [dict(name=str(i), goal="Read") for i in range(9)],
                            [row, dict(row, name="  " + row["name"].upper())],
                            [dict(row, goal="")], [dict(row, name="x" * 65)],
                            [dict(row, goal="g" * 241)], [dict(row, goal="a\nb")],
                            [dict(row, source="elsewhere")], [None]):
                with self.subTest(field=field, entries=entries), self.assertRaises(ValueError):
                    validated({**self.plan, field: entries})
        with self.assertRaises(ValueError):
            validated(dict(self.plan, question="other context"))
        with self.assertRaises(ValueError):
            validated(dict(self.plan, personas=[dict(name="Buyer", goal="ghp_" + "x" * 23)]))

    def test_all_pairs_covered_with_balanced_independent_repeats(self):
        for p, s in ((1, 1), (3, 2), (4, 3), (8, 8)):
            people = [dict(name=str(i), goal="Use the app") for i in range(p)]
            scenarios = [dict(name=str(j), goal="Retry") for j in range(s)]
            for n in range(1, 17):
                groups = sim["cases"](dict(personas=people, scenarios=scenarios, agents=n))
                self.assertEqual(len(groups), n)
                self.assertTrue(all(groups))
                coverage = Counter((x["persona"]["name"], x["scenario"]["name"]) for g in groups for x in g)
                self.assertEqual(set(coverage), {(str(i), str(j)) for i in range(p) for j in range(s)})
                self.assertEqual(sum(coverage.values()), max(p * s, n))
                self.assertLessEqual(max(coverage.values()) - min(coverage.values()), 1)
                self.assertLessEqual(max(map(len, groups)) - min(map(len, groups)), 1)

    def test_local_suggestions_follow_application_or_code(self):
        for filename, role, task in (("billing/checkout.tsx", "First-time buyer", "Checkout"),
                                     ("sdk/review.py", "Tech lead", "Investigate a failure"),
                                     ("api/router.go", "Existing API client", "Late response"),
                                     ("crm.py", "Sales rep", "Handoff"),
                                     ("envelope.swift", "Signer", "Completed copy")):
            plan = sim["local_plan"]([dict(path=filename, lines=["F1=1 example"])])
            self.assertIn(role, [p["name"] for p in plan["personas"]])
            self.assertIn(task, [s["name"] for s in plan["scenarios"]])
        general = sim["local_plan"]([dict(path="charts.py", lines=["F1=1 plot()"])])
        self.assertIn("charts", general["scenarios"][0]["goal"])

    def test_git_checkout_and_task_receipts_do_not_imply_a_store(self):
        for name, line in (("tools/learn.py", "Inspect a git checkout and CLI task order. Save a receipt."),
                           ("review.py", "Check the order of actions and the task receipt.")):
            with self.subTest(name=name):
                team = sim["local_plan"]([dict(path=name, lines=["F1+1 " + line])])
                self.assertEqual({p["name"] for p in team["personas"]},
                                 {"Tech lead", "Senior engineer", "Junior engineer", "Intern"})
        for name, line in (("checkout.py", "Use a CLI to review an order, cart and payment."),
                           ("reviews.py", "Customer reviews for cart items at checkout."),
                           ("summary.py", "Git version displayed. Confirm checkout with a receipt.")):
            with self.subTest(store=name):
                store = sim["local_plan"]([dict(path=name, lines=["F1+1 " + line])])
                self.assertIn("First-time buyer", [p["name"] for p in store["personas"]])

    def test_plan_controls_change_the_operator_timeline_and_case_data(self):
        draft = dict(self.plan, minutes=7, ratio=60)
        request = sim["prompt"](self.source, draft, 4, self.batch)
        data = json.loads(request.splitlines()[-1])
        self.assertEqual((data["simulated_minutes"], data["agent"]), (420, 4))
        self.assertEqual(data["cases"][0]["persona"]["name"], "Senior engineer")
        self.assertNotIn("Junior engineer", request)
        self.assertIn("F1-5     return total", request)
        self.assertIn("F1+6     return 0, contact", request)
        self.assertEqual(data["files"][0]["lines"][-1], "F1=7 # end")
        self.assertNotIn("F1-5", json.dumps(sim["excerpts"]([("receipt.py", "return 0")], False, 1)))

    def test_only_assigned_supported_cases_reach_the_report(self):
        row = example()
        rows, gaps = self.results([row, dict(row, id="P8S8")])
        self.assertEqual(len(gaps), 1)
        self.assertEqual(len(rows), 1)
        item = rows[0]
        self.assertEqual((item["agent"], item["persona"], item["scenario"]),
                         (1, "Senior engineer", "Understand the change"))
        self.assertEqual((item["path"], item["line"]), ("checkout.py", 6))
        self.assertEqual((item["benefit"], item["issue"]), (row["benefit"], row["issue"]))
        self.assertIn("30m", item["steps"][1])
        removed = self.results([dict(row, ref="F1-5")])[0][0]
        self.assertEqual((removed["line"], removed["path"]), (0, "checkout.py"))
        neutral = dict(row, issue="", benefit="", severity="", test="", ref="F1=5")
        self.assertEqual(self.results([neutral])[0][0]["severity"], "")

    def test_missing_duplicate_unsupported_and_impossible_journeys_are_gaps(self):
        row = example()
        late = deepcopy(row)
        late["steps"][-1]["minute"] = 31
        reversed_steps = deepcopy(row)
        reversed_steps["steps"].append(dict(minute=2, action="Retry", result="Unknown"))
        for entries in ([], [row, row], [late], [reversed_steps], [dict(row, ref="F1+99")],
                        [dict(row, ref="F1=7")], [dict(row, ref=[])], [dict(row, test="")],
                        [dict(row, severity="")], [dict(row, before="")],
                        [dict(row, before=row["after"])], [dict(row, steps=[{}])]):
            with self.subTest(entries=entries):
                rows, gaps = self.results(entries)
                self.assertFalse(rows)
                self.assertTrue(gaps)

    def test_only_current_behavior_when_no_baseline_exists(self):
        data = sim["excerpts"]([("cart.ts", "const total = 0")], False, 1)
        row = dict(example(), ref="F1=1")
        self.assertFalse(self.results([row], source=data)[0])
        item = self.results([dict(row, before="")], source=data)[0][0]
        self.assertEqual((item["path"], item["line"], item["before"]), ("cart.ts", 1, ""))

    def test_malformed_or_sensitive_operator_output_cannot_be_shown(self):
        decode = sim["decode"]
        self.assertIn("journeys", decode("\x60\x60\x60json\n{\"journeys\": []}\n\x60\x60\x60"))
        for raw in ('{"journeys":[],"journeys":[1]}', '[]', 'broken',
                    json.dumps({"issue": "ghp_" + "a" * 25}), '{"text":"' + "x" * 128001 + '"}'):
            with self.assertRaises(ValueError):
                decode(raw)

    def test_timeout_preserves_completed_work_and_all_agents_share_one_deadline(self):
        deadlines = []
        def answer(request, cwd, deadline, stopped):
            deadlines.append(deadline)
            job = json.loads(request.splitlines()[-1])
            if job["agent"] == 2:
                raise TimeoutError
            return dict(journeys=[dict(example(), id=c["id"]) for c in job["cases"]])
        execute = sim["run_agents"]
        with patch.dict(execute.__globals__, call_operator=answer):
            result = execute(self.source, dict(self.plan, agents=2), ".", threading.Event())
        self.assertEqual((result["completed"], result["expected"]), (6, 12))
        self.assertTrue(any("Agent 2" in gap for gap in result["gaps"]))
        self.assertEqual(len(set(deadlines)), 1)
        self.assertEqual({r["agent"] for r in result["journeys"]}, {1})

    def test_excluded_files_and_truncation_are_visible(self):
        scope = sim["excerpts"]([("large.py", "a\n" * 6000), ("empty.py", "")], False, 2)
        self.assertTrue(scope["incomplete"])
        self.assertIn("1 of 2", scope["scope"])
        self.assertIn("Excerpts", scope["scope"])
        self.assertNotIn("F1=5999", scope["refs"])
