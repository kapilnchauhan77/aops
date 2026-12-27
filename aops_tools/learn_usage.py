"""Bounded, local event receipts. Only host code supplies categories and result codes."""
from collections import Counter
import secrets
import time


LIMIT = 256
FEEDBACK = ("useful", "noisy", "missed")


def record(state, kind, outcome, *, rule=None, elapsed=0, source=None):
    if not state["enabled"] and not state.get("environment"):
        return
    event = {"id": secrets.token_hex(6), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "kind": kind, "outcome": outcome, "elapsed_ms": round(elapsed * 1000)}
    if rule:
        event["rule"] = rule
    if source:
        event["source"] = source
    events = state.setdefault("usage", [])
    events.append(event)
    del events[:-LIMIT]
    return event


def feedback(state, event_id, outcome):
    for item in state.get("usage", []):
        if item["id"] == event_id:
            item["feedback"] = outcome
            return item
    raise ValueError("Unknown or expired event in this project. Use aops learn usage.")


def report(states, limit=12):
    events, pending = [], set()
    counts, votes, kinds, instructions = Counter(), Counter(), Counter(), Counter()
    repeats = 0
    active, stored = 0, 0
    for project, state in enumerate(states):
        stored += bool(state.get("usage"))
        active += bool(state["enabled"] or state.get("environment"))
        for event in state.get("usage", []):
            events.append(event)
            kinds[event["kind"]] += 1
            if event.get("feedback"):
                votes[event["feedback"]] += 1
            if event["kind"] == "instruction":
                instructions[event["outcome"]] += 1
            if event["kind"] in {"guard", "setup"}:
                outcome = event["outcome"]
                counts[outcome] += 1
                if event["kind"] == "guard" and event.get("rule"):
                    key = (project, event["rule"])
                    if outcome == "failed":
                        pending.add(key)
                    elif outcome == "passed" and key in pending:
                        repeats += 1
                        pending.remove(key)
    if not events:
        guidance = "No recorded use in selected projects. Run aops setup or aops learn enable where you choose."
    elif votes["noisy"] or votes["missed"]:
        guidance = "Inspect the flagged events. Narrow a noisy trigger or reproduce a miss before changing a rule."
    elif counts["timeout"] or counts["blocked"] or instructions["skipped"]:
        guidance = "Inspect deadlines and pinned inputs. Blocked checks and skipped instructions need attention."
    elif not votes:
        guidance = "Usefulness is unknown. A passing check or a later fix alone cannot establish value."
    else:
        guidance = "Usefulness is based only on the events you rated."
    events.reverse()
    events.sort(key=lambda item: item["at"], reverse=True)
    return {"active_projects": active, "projects_with_history": stored, "retention_per_project": LIMIT,
            "events": len(events), "by_kind": dict(kinds), "checks": dict(counts),
            "instructions": dict(instructions),
            "guard_failures_followed_by_pass": repeats, "feedback": dict(votes),
            "guidance": guidance, "recent": events[:limit]}
