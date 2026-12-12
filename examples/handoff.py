"""Run the offline CLI fixtures and print just the fields used in the browser demo."""
import argparse
import datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_checkpoints import BRIEF, CheckpointTests


def capture(scenario):
    fixture = CheckpointTests()
    try:
        fixture.setUp()
        key = () if scenario == "auth" else ("--task-key", "parser")
        fixture.env["STOP"] = scenario
        runs = []
        if scenario == "timeout":
            runs.append(json.loads(fixture.route(*key, "--timeout", "1", "--no-fallback", code=4)))
            fixture.assertTrue(runs[0]["resume_available"])
            key += ("--resume",)
        runs.append(json.loads(fixture.route(*key)))
        attempts = [{"account": attempt["account"], "outcome": attempt["outcome"]}
                    for run in runs for attempt in run["attempts"]]
        fixture.assertEqual(attempts, [{"account": "alpha", "outcome": scenario},
                                       {"account": "beta", "outcome": "ok"}])
        fixture.assertEqual(runs[-1].get("checkpoint_key"), None if scenario == "auth" else "parser")
        fixture.assertEqual(len(runs), 2 if scenario == "timeout" else 1)
        prompt = fixture.assert_handoff()
        context = json.loads(prompt.split("[checkpoint]", 1)[1].splitlines()[1])
        fixture.assertEqual(context["status"], scenario)
        fixture.assertEqual(context.get("files", []), [] if scenario == "auth" else ["result.py"])
        fixture.assertEqual(context["note"], "Finished parser. Next run tests. token=<redacted> password=<redacted>")
        return {"attempts": attempts, "runs": len(runs), "task_key": runs[-1].get("checkpoint_key"),
                "brief": BRIEF, "checkpoint": context}
    finally:
        fixture.doCleanups()


def for_comparison(data):
    """Validate the live clock fields, then compare all other fields exactly."""
    for scenario in data.values():
        checkpoint = scenario["checkpoint"]
        stamps = [checkpoint.pop("note_updated_at")]
        stamps.extend(entry.pop("recorded_at") for entry in checkpoint["history"])
        for stamp in stamps:
            if datetime.datetime.fromisoformat(stamp).utcoffset() != datetime.timedelta(0):
                raise ValueError("Expected a UTC checkpoint timestamp")
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare with the published demo records")
    args = parser.parse_args()
    data = {name: capture(name) for name in ("quota", "auth", "timeout")}
    if args.check:
        path = Path(__file__).resolve().parents[1] / "docs" / "handoffs.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        try:
            matches = for_comparison(saved) == for_comparison(data)
        except (KeyError, TypeError, ValueError):
            sys.exit("Missing or invalid checkpoint timestamps. Regenerate the demo with python3 examples/handoff.py.")
        if not matches:
            sys.exit("Demo recordings differ. Inspect the output of python3 examples/handoff.py.")
        print("All three handoffs match docs/handoffs.json.")
    else:
        print(json.dumps(data, indent=2))
