"""Opt-in project habits and escaped review defects. No model calls or transcript scans."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import runpy
import secrets
import stat
import sys
import tempfile
import time


TRIGGERS = ("frontend-build", "backend-build", "ui-check", "code-review", "explain",
            "research", "writing", "data-analysis", "planning", "quick-lookup", "video-recording")
ACTIONS = {
    "explain-deeper": "Explain why it works. Include a worked example and a case where the reasoning breaks down.",
    "browser": "Exercise the affected component with the approved browser checks. Report any untested interaction.",
    "screenshot": "Capture the affected view if authorized. Check the screenshot against the requested change.",
    "test": "Run the relevant local regression check. State what failed or remains untested.",
    "fix-findings": "Address verified review findings within the requested change. Respect read-only reviews. "
                    "Reproduce the failure, fix its cause and rerun the affected check before reporting.",
    "check": "Run the approved local check on matching paths.",
    "instruction": "Apply the short user-approved instructions in this project.",
    "miss": "Compare the user's failing steps with the reviewed paths and actual checks. Identify the first "
            "difference, explain why the check missed it and separate evidence from hypotheses. Reproduce it "
            "before editing. Fix the cause within scope and rerun the same regression check.",
}
DIFFERENCES = ("unknown", "scope", "input", "sequence", "environment", "timing", "assertion", "state")
LESSONS = {
    "input": "Check boundary values and distinguish missing, empty and zero inputs.",
    "scope": "Trace the affected call sites beyond the edited file and check what was excluded.",
    "state": "Compare clean and previously saved state, including changes of account.",
    "sequence": "Replay the failing order of actions, including cancellation, retries and navigation.",
    "environment": "Compare the user's runtime, device and configuration with the test environment.",
    "timing": "Check overlapping actions, delayed responses and out-of-order completion.",
    "assertion": "Assert the user-visible result and the persisted state, including the failure path.",
    "unknown": "Identify which step or observation is missing before assigning a cause.",
}
DIAGNOSIS = {
    "unknown": "No matching approval with source evidence. Ask for the failing steps and reviewed revision.",
    "outside-review": "The reported path was outside the recorded review scope. Check path selection and dependencies.",
    "changed-since-review": "The source changed after approval. Reproduce on the reviewed version before assigning a cause.",
    "no-matching-check": "No recorded passing local check matched this path. Compare the user's steps with the review.",
    "check-passed": "A matching check passed. Compare its inputs, order, state and assertions with the failing journey.",
}
ACTIVE = {"auto", "manual", "paused"}
OPEN = {"investigate", "red"}
MAX_RULES = 64


def module(name):
    return runpy.run_path(str(Path(__file__).with_name(name + ".py")))


USAGE = module("learn_usage")
record = USAGE["record"]


def hashed(value):
    return hashlib.sha256(str(value).encode("utf-8", "surrogatepass")).hexdigest()


def session_id(value=None):
    value = value or os.environ.get("AOPS_LEARN_SESSION") or os.environ.get("CODEX_THREAD_ID") or os.environ.get("CLAUDE_SESSION_ID")
    return hashed(value) if isinstance(value, str) and value else None


def latest(mapping, key, value, limit):
    mapping.pop(key, None)
    mapping[key] = value
    while len(mapping) > limit:
        del mapping[next(iter(mapping))]


def empty():
    return {"version": 1, "enabled": False, "seen": {}, "rules": {}, "sessions": {}, "reviews": {}, "usage": []}


def find(state, ident):
    rule = state["rules"].get(ident)
    if not rule:
        raise ValueError("Unknown rule in this project. Use aops learn list.")
    return rule


def private_instruction(path, expected):
    raw = module("learn_checks")["read_file"](path, 900)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Inspect the exact instruction file and pin its SHA-256.")
    text = raw.decode("utf-8").strip()
    if (not text or any(ord(c) < 32 and c != "\n" for c in text)
            or re.search(r"(?i)(?:bearer |private key|api[_-]?key|password|access[_-]?token)", text)):
        raise ValueError("Choose a short plain-text preference without credentials.")
    return text


def instruction(rule):
    if rule["action"] == "instruction":
        return private_instruction(rule["instruction_file"], rule["instruction_digest"])
    return ACTIONS[rule["action"]]


def propose(rule):
    rule["state"] = "proposed"
    ident = rule["id"]
    extra = " --path FILE --test TEST" if rule["action"] == "check" else ""
    if rule["action"] in {"browser", "screenshot"} and "suggested" not in rule:
        extra = " --path FILE --page PAGE"
    if rule["action"] == "instruction":
        extra = " --instruction-file FILE --instruction-sha256 DIGEST"
    detail = ACTIONS[rule["action"]]
    if rule.get("name"):
        detail += " " + rule["name"]
    if "suggested" in rule:
        hint = rule["suggested"]
        target = hint.get("page") or hint.get("test")
        detail = f"I saw this twice. Run {hint.get('runner', 'the local check')} on {target} when {hint['path']} changes?"
    if rule["action"] == "miss":
        detail = f"The same test failed before the fix and passed after it. Rerun it whenever {rule['path']} changes?"
    rule["question"] = (f"After {rule['after']}, should AOPS do this here? {detail} "
                        f"Use aops learn accept {ident}{extra} for automatic use, add --manual for on demand, "
                        f"or use aops learn reject {ident}. Wait for the user's answer.")
    return public(rule)


def public(rule):
    fields = ("id", "after", "action", "state", "question", "path", "difference", "evidence",
              "diagnosis", "review", "verified", "sharing", "lesson", "name")
    return {k: rule[k] for k in fields if k in rule}


def observe(state, after, action, event, hint=None, name=None):
    if after not in TRIGGERS or action not in ACTIONS or action == "miss" or not event:
        return {}
    key = after + "/" + action
    if name or action == "instruction":
        if action not in {"check", "instruction"} or not re.fullmatch("[a-z][a-z0-9-]{0,39}", name or ""):
            raise ValueError("Use a short non-sensitive --name with check or instruction.")
        key += "/" + name
    if hint:
        key += "/" + hashed(sorted(hint.items()))
    if key in state["seen"]:
        if state["seen"][key] == hashed(event):
            return {}
        if any(r.get("key") == key for r in state["rules"].values()):
            return {}
        if len(state["rules"]) >= MAX_RULES:
            raise ValueError("Rule limit reached. Forget unused rules before adding another.")
        ident = secrets.token_hex(6)
        rule = {"id": ident, "key": key, "after": after, "action": action}
        if name:
            rule["name"] = name
        if hint:
            rule["suggested"] = hint
        state["rules"][ident] = rule
        record(state, "proposal", "offered", rule=ident)
        return {"proposal": propose(rule)}
    latest(state["seen"], key, hashed(event), 512)
    return {}


class Learning:
    def __init__(self, home, cwd):
        self.root = Path(cwd).expanduser().resolve(strict=True)
        info = self.root.stat()
        identity = hashed((str(self.root), info.st_dev, info.st_ino))
        self.store = Path(home).expanduser().resolve() / "learn" / identity
        self.file = self.store / "state.json"
        self._guards = None
        self.sid = session_id()
        self.invocation = None

    @property
    def guards(self):
        if self._guards is None:
            self._guards = module("learn_checks")["Guards"](self.root, self.store)
        return self._guards

    def read(self, store=None):
        store = store or self.store
        file = store / "state.json"
        if not file.exists():
            return empty()
        if store.resolve() != store or file.is_symlink():
            raise ValueError("Refusing a redirected learning store.")
        info = file.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or info.st_size > 8 << 20):
            raise ValueError("Unsafe learning state. Inspect permissions and size.")
        state = json.loads(file.read_bytes())
        state.setdefault("usage", [])
        if state.get("version") != 1 or not empty().keys() <= state.keys():
            raise ValueError("Unsupported learning state.")
        return state

    @contextmanager
    def edit(self, require=True):
        if self.store.is_relative_to(self.root) or self.store.resolve() != self.store:
            raise ValueError("Keep AOPS_HOME outside the project and do not redirect its learning store.")
        if require and not self.file.exists():
            raise ValueError("Use aops learn enable in this project first.")
        self.store.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.store.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Learning needs a private, user-owned store.")
        lock = os.open(self.store / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.read()
            if require and not state["enabled"]:
                raise ValueError("Learning is disabled in this project.")
            before = json.dumps(state)
            yield state
            data = json.dumps(state)
            if before == data:
                return
            if len(data) > 8 << 20:
                raise ValueError("Learning store full. Forget old rules.")
            with tempfile.NamedTemporaryFile(dir=self.store, delete=False) as temp:
                temp.write(data.encode())
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, self.file)
        finally:
            os.close(lock)

    def usage(self, all_projects):
        if not all_projects:
            return USAGE["report"]([self.read()])
        stores = self.store.parent
        if not stores.exists():
            return USAGE["report"]([])
        if stores.resolve() != stores:
            raise ValueError("Refusing a redirected learning store.")
        projects = (self.read(p) for p in stores.iterdir() if re.fullmatch("[a-f0-9]{64}", p.name)
                    and not p.is_symlink() and p.is_dir())
        return USAGE["report"](projects)

    def log_checks(self, result, source, kind="guard"):
        """Measurement errors must never turn a failed check into an approval or rerun a command."""
        try:
            with self.edit(require=False) as state:
                if kind == "setup":
                    record(state, kind, result["status"], elapsed=result["elapsed_s"], source=source)
                elif result:
                    for row in result["checks"]:
                        if row["id"] in state["rules"]:
                            record(state, kind, row["status"], rule=row["id"], elapsed=row["elapsed_s"], source=source)
                elif state["enabled"]:
                    record(state, "review", "unmatched", source=source)
        except (ValueError, OSError):
            sys.stderr.write("aops: could not store local usage. The check result is unchanged.\n")

    def run_guards(self, rules, paths, deadline, source):
        try:
            evidence = self.guards.execute(rules, paths, deadline, manual=source == "manual")
        except (OSError, ValueError):
            blocked = [{"id": r["id"], "status": "blocked", "elapsed_s": 0}
                       for r in rules if r["path"] in paths]
            if blocked:
                self.log_checks({"checks": blocked}, source)
            raise
        if evidence:
            self.log_checks(evidence, source)
        return evidence

    def receipt(self, review_id, paths, covered, sid):
        """Only paths whose actual approval is known. Never retain diffs or diagnostic output."""
        if not review_id or not paths or len(paths) > 1000:
            return None
        values = {}
        for name in paths:
            try:
                source = self.fingerprint(name)
            except (OSError, ValueError):
                source = None
            values[hashed(name)] = [source, name in covered]
        ident = hashed(review_id)[:16]
        with self.edit() as state:
            latest(state["reviews"], ident, {"session": sid, "files": values}, 24)
            if sid:
                session = state["sessions"].get(sid, {"turn": hashed(ident), "trigger": "code-review",
                                                      "paths": [], "stopped": True})
                session["approval"] = ident
                latest(state["sessions"], sid, session, 48)
        return ident

    def fingerprint(self, name):
        return self.guards.fingerprint(name)

    def miss(self, state, sid, name=None, difference="unknown", review=None, ident=None):
        if ident:
            rule = find(state, ident)
            if rule["state"] != "investigate":
                raise ValueError("Only an open incident can be diagnosed.")
            review = review or rule.get("review")
        else:
            if len(state["rules"]) >= MAX_RULES:
                raise ValueError("Rule limit reached. Forget unused rules before adding another.")
            if review is None and sid:
                review = next((k for k, v in reversed(state["reviews"].items()) if v["session"] == sid), None)
            rule = {"id": secrets.token_hex(6), "action": "miss", "after": "code-review",
                    "state": "investigate", "session": sid}
        if review and review not in state["reviews"]:
            raise ValueError("Unknown approval in this project. Inspect aops learn list.")
        rule["review"] = review
        if name:
            self.fingerprint(name)
            rule["path"] = name
        if difference != "unknown" or "difference" not in rule:
            rule["difference"] = difference
        evidence = "unknown"
        if review and rule.get("path"):
            entry = state["reviews"][review]["files"].get(hashed(rule["path"]))
            if entry is None:
                evidence = "outside-review"
            elif entry[0] and entry[0] != self.fingerprint(rule["path"]):
                evidence = "changed-since-review"
            elif entry[0]:
                evidence = "check-passed" if entry[1] else "no-matching-check"
        rule.update(evidence=evidence, diagnosis=DIAGNOSIS[evidence], lesson=LESSONS[rule["difference"]])
        state["rules"][rule["id"]] = rule
        if not ident:
            record(state, "miss", evidence, rule=rule["id"])
        return public(rule)

    def prove(self, args):
        red = args.command == "red"
        before = find(self.read(), args.id)
        expected = {"investigate"} if red else {"red", "proposed"}
        if before["action"] != "miss" or before["state"] not in expected:
            raise ValueError("Reproduce an open incident before verifying a fix.")
        rule = dict(before)
        if red:
            if args.path or args.difference:
                self.miss({"rules": {args.id: rule}, "reviews": self.read()["reviews"]}, None,
                          args.path, args.difference or "unknown", ident=args.id)
            if not rule.get("path"):
                raise ValueError("Name the affected file with --path.")
            rule["guard"] = self.guards.build(args.id, rule["path"], test=args.test, runner=args.runner)
        source = self.fingerprint(rule["path"])
        if not red and source == rule["red_source"]:
            raise ValueError("The source has not changed since the failing example.")
        elapsed = self.guards.probe(rule, args.expect if red else None)
        if source != self.fingerprint(rule["path"]):
            raise ValueError("Source changed during verification. Keep the incident open.")
        with self.edit() as state:
            if find(state, args.id) != before:
                raise ValueError("The incident changed while the test was running.")
            state["rules"][args.id] = rule
            record(state, "regression", args.command, rule=args.id, elapsed=elapsed)
            if red:
                rule.update(state="red", red_source=source, marker=hashed(args.expect))
            else:
                rule.update(verified=True, green_source=source)
                propose(rule)
            return {**public(rule), "elapsed_s": elapsed}

    def policy(self, trigger):
        state = self.read()
        if not state["enabled"] and not state.get("environment"):
            return None
        if not state["enabled"]:
            return {"environment": state["environment"], "open": [], "guards": [], "focus": ""}
        return {"environment": state.get("environment"), "open": [public(r) for r in state["rules"].values() if r["state"] in OPEN],
                "guards": self.active(state, trigger),
                "focus": self.instructions(state, "code-review", self.sid)}

    def unchanged(self, rules):
        try:
            for rule in rules:
                self.guards.validate(rule, self.guards.load(rule))
            return True
        except (ValueError, OSError):
            return False

    def approval(self, review_id, paths, covered):
        if not self.read()["enabled"]:
            return None
        return self.receipt(review_id, paths, covered, self.sid)

    def prepare(self, key, body, session, resume=False):
        state = self.read()
        if not state["enabled"]:
            return ""
        self.sid = session_id(session)
        previous = state["sessions"].get(self.sid, {})
        last = previous.get("approval")
        label, action = module("learn_hooks")["labels"](body, bool(last))
        trigger = "explain" if label == "explain" and key in ("writing", "research", "quick-lookup") else key
        deliveries = {}
        note = self.instructions(state, trigger, self.sid, deliveries)
        notices = []
        if action == "miss":
            note += ACTIONS["miss"] + "\n"
            if self.sid and not resume and not previous.get("incident"):
                with self.edit() as fresh:
                    issue = self.miss(fresh, self.sid, review=last)
                notices.append(f"Review miss {issue['id']}. {issue['diagnosis']}")
            action = None
        if self.sid:
            self.invocation = (trigger, action, last, notices, deliveries)
        return note

    def completed(self, run):
        if not self.invocation:
            return []
        trigger, action, last, notices, deliveries = self.invocation
        return notices + self.turn(self.sid, hashed(run), trigger, action, deliveries=deliveries, last=last)

    def instructions(self, state, trigger, sid=None, deliveries=None):
        notes = []
        for rule in state["rules"].values():
            if rule["state"] == "auto" and rule["after"] == trigger and "guard" not in rule:
                try:
                    notes.append(instruction(rule))
                    outcome = "offered"
                except (ValueError, OSError):
                    notes.append(f"Skipped changed or missing preference {rule['id']}. Ask the user to inspect it.")
                    outcome = "skipped"
                if deliveries is not None:
                    deliveries[rule["id"]] = outcome
            if rule["state"] in OPEN and sid and rule.get("session") == sid and trigger == "code-review":
                notes.append(f"Investigate {rule['id']}. {rule['diagnosis']} {ACTIONS['miss']}")
        if not notes:
            return ""
        return ("Local preferences apply within the current request and permissions only. "
                "Respect explicit opt-outs.\n" + "\n".join(dict.fromkeys(notes)) + "\n")

    def turn(self, sid, turn, trigger, action, deliveries=None, last=None):
        completed = deliveries is not None
        notes = []
        with self.edit() as state:
            previous = state["sessions"].get(sid, {})
            if previous.get("turn") == turn:
                return []
            current = {"turn": turn, "trigger": trigger, "paths": []}
            if completed and previous.get("approval") and previous["approval"] != last:
                current["approval"] = previous["approval"]
            if action == "miss":
                incident = self.miss(state, sid, review=last)
                current["incident"] = incident["id"]
                notes.append(f"Review miss {incident['id']}. {incident['diagnosis']} {ACTIONS['miss']} "
                             f"Use aops learn red {incident['id']} --path FILE --test TEST --expect MESSAGE "
                             "and aops learn green after the fix. Ask before permanent activation.")
            elif action and previous.get("trigger"):
                result = observe(state, previous["trigger"], action, sid + previous["turn"])
                if result:
                    notes.append(result["proposal"]["question"])
            if not completed:
                deliveries = {}
                if trigger:
                    note = self.instructions(state, trigger, sid, deliveries)
                    if note:
                        notes.append(note)
            for ident, outcome in deliveries.items():
                if ident in state["rules"]:
                    record(state, "instruction", outcome, rule=ident, source="operator" if completed else "hook")
            if action and action != "miss" and previous.get("trigger"):
                current["origin"] = previous["trigger"]
                current["source"] = previous.get("source")
            latest(state["sessions"], sid, current, 48)
        return notes

    def hook(self, event):
        kind = event.get("hook_event_name")
        if kind not in {"UserPromptSubmit", "PostToolUse", "Stop"} or not event.get("session_id"):
            return {}
        sid = session_id(event["session_id"])
        if not sid or (kind == "UserPromptSubmit" and event.get("stop_hook_active")):
            return {}
        hooks = module("learn_hooks")
        turn = hashed(event["turn_id"]) if event.get("turn_id") else None
        if kind == "UserPromptSubmit":
            last = self.read()["sessions"].get(sid, {}).get("approval")
            label, action = hooks["labels"](event.get("prompt"), bool(last))
            return hooks["context"](kind, self.turn(sid, turn or secrets.token_hex(16), label, action, last=last))
        with self.edit() as state:
            session = state["sessions"].get(sid)
            if not session or (turn and turn != session["turn"]):
                return {}
            if kind == "PostToolUse":
                touched = hooks["touched"](event, self.root)
                if session.get("stopped"):
                    if not touched or not any(r.get("path") in touched for r in self.active(state, session["trigger"])):
                        return {}
                    session.pop("stopped", None)
                action = hooks["tool_label"](event)
                source = session.get("source")
                hint = hooks["candidate"](action, event, source, self.root)
                if hint and hint.get("test"):
                    hint["test_hash"] = self.fingerprint(hint["test"])
                trigger = session.get("origin") or session.get("trigger")
                result = observe(state, trigger, action, sid + session["turn"], hint)
                paths = set(session["paths"])
                for path in touched:
                    paths.add(hashed(path))
                    if hooks["usable"](path):
                        session["source"] = path if len(paths) == 1 else None
                if len(paths) > 512:
                    session["overflow"] = True
                session["paths"] = sorted(paths)[:512]
                return hooks["context"](kind, [result["proposal"]["question"]] if result else [])
            if session.get("stopped"):
                return {}
            session["stopped"] = True
            guards = self.active(state, session["trigger"])
            if not guards or not session["paths"]:
                return {}
        try:
            if session.get("overflow"):
                raise ValueError("Too many edits.")
            touched = set(session["paths"])
            paths = [r["path"] for r in guards if r.get("path") and hashed(r["path"]) in touched]
            evidence = self.run_guards(guards, sorted(set(paths)), time.monotonic() + 3.5, "hook")
            if evidence and evidence["status"] != "passed":
                failed = ", ".join(c["id"] for c in evidence["checks"] if c["status"] != "passed")
                reason = (f"Learned check {failed} did not pass. "
                          "Inspect the failing case within scope. Report any unresolved failure.")
            else:
                return {}
        except (ValueError, OSError):
            reason = "Cannot verify an approved local check. Inspect aops learn list."
        return {"systemMessage": reason} if event.get("stop_hook_active") else {"decision": "block", "reason": reason}

    def active(self, state, trigger=None):
        return [r for r in state["rules"].values() if r["state"] == "auto" and "guard" in r
                and (trigger is None or r["after"] in {trigger, "code-review"})]

    def decide(self, args):
        with self.edit() as state:
            rule = find(state, args.id)
            action = rule["action"]
            old = rule["state"]
            if args.command == "accept":
                if old != "proposed":
                    raise ValueError("Only a proposed rule can be approved.")
                if action == "instruction":
                    if not args.instruction_file or not args.instruction_sha256 or any(
                            (args.path, args.test, args.runner, args.page, args.check_plan, args.check_sha256)):
                        raise ValueError("Approve the exact private preference file and digest only.")
                    path = str(Path(args.instruction_file).expanduser().absolute())
                    private_instruction(path, args.instruction_sha256)
                    rule.update(instruction_file=path, instruction_digest=args.instruction_sha256)
                elif args.instruction_file or args.instruction_sha256:
                    raise ValueError("Use instruction files only for private preferences.")
                if "suggested" in rule:
                    if any((args.path, args.test, args.check_plan, args.check_sha256, args.page, args.runner)):
                        raise ValueError("Inspect and accept the exact suggestion or decline it.")
                    hint = rule.pop("suggested")
                    if hint.get("test") and self.fingerprint(hint["test"]) != hint["test_hash"]:
                        raise ValueError("The suggested test changed. Reassess it before activation.")
                    args.path, args.test, args.page = hint["path"], hint.get("test"), hint.get("page")
                    args.runner = hint.get("runner")
                if action in {"browser", "screenshot"} and not (
                        args.path and (args.page or args.test or args.check_plan)):
                    raise ValueError("Choose --path FILE and --page PAGE, --test TEST or a pinned --check-plan before approval.")
                if action == "miss":
                    if any((args.path, args.test, args.check_plan, args.check_sha256, args.page, args.runner)) or not rule.get("verified"):
                        raise ValueError("Use the same verified regression test.")
                    if self.fingerprint(rule["path"]) != rule["green_source"]:
                        raise ValueError("The fixed source changed. Recheck the fix before approving.")
                    self.guards.validate(rule, self.guards.load(rule))
                elif any((args.path, args.test, args.check_plan, args.check_sha256, args.page, args.runner)) or action == "check":
                    self.fingerprint(args.path)
                    if args.page and action not in {"screenshot", "browser"}:
                        raise ValueError("Only browser or screenshot rules can accept a local page.")
                    rule["guard"] = self.guards.build(args.id, args.path, args.test, args.check_plan,
                                                       args.check_sha256, args.page, action == "screenshot", args.runner)
                    rule["path"] = args.path
                rule.pop("question", None)
                rule["state"] = "manual" if args.manual else "auto"
                record(state, "decision", rule["state"], rule=rule["id"])
                answer = public(rule)
                if rule.get("guard", {}).get("shots"):
                    answer["screenshots"] = rule["guard"]["shots"]
                if action not in ("check", "instruction"):
                    answer["share_question"] = ("Share a generic version on GitHub? The local check stays private. "
                                                f"Preview with aops learn share {args.id} --repo OWNER/REPO. "
                                                "Only publish after a separate yes.")
                return answer
            if args.command == "reject" and old in OPEN | {"proposed"}:
                rule.pop("question", None)
                rule.pop("guard", None)
                rule.pop("suggested", None)
                rule["state"] = "rejected"
            elif args.command == "pause" and old == "auto":
                rule["state"] = "paused"
            elif args.command == "resume" and old == "paused":
                rule["state"] = "auto"
            else:
                raise ValueError("That transition is not available for this rule.")
            record(state, "decision", rule["state"], rule=rule["id"])
            return public(rule)

    def command(self, args):
        command = args.command
        if command in {"enable", "disable", "forget"}:
            with self.edit(require=False) as state:
                if command == "forget":
                    if args.all == bool(args.id):
                        raise ValueError("Forget one ID or use --all.")
                    if args.all:
                        state.update(empty())
                    else:
                        rule = find(state, args.id)
                        state["seen"].pop(rule.get("key"), None)
                        del state["rules"][args.id]
                else:
                    state["enabled"] = command == "enable"
                    if not state["enabled"]:
                        state["sessions"].clear()
                return {"enabled": state["enabled"]}
        if command == "usage":
            return self.usage(args.all_projects)
        if command == "feedback":
            with self.edit(require=False) as state:
                return USAGE["feedback"](state, args.id, args.outcome)
        state = self.read()
        if command == "list":
            return {"enabled": state["enabled"], "rules": [public(r) for r in state["rules"].values()],
                    "reviews": list(state["reviews"])}
        if not state["enabled"]:
            raise ValueError("Use aops learn enable in this project first.")
        if command == "observe":
            with self.edit() as state:
                return observe(state, args.after, args.action, args.event_id, name=args.name)
        if command == "miss":
            with self.edit() as state:
                return self.miss(state, session_id(), args.path, args.difference, args.review, args.id)
        if command in ("red", "green"):
            return self.prove(args)
        if command == "share":
            return module("learn_share")["share"](self, args, ACTIONS)
        if command == "run":
            rule = find(state, args.id)
            if rule["state"] not in {"auto", "manual"}:
                raise ValueError("Choose an approved, unpaused rule.")
            if "guard" not in rule:
                return {"instruction": instruction(rule)}
            seconds = 90 if "page" in rule["guard"] else 20
            return self.run_guards([rule], [rule["path"]], time.monotonic() + seconds, "manual")
        return self.decide(args)


def parser():
    p = argparse.ArgumentParser(prog="aops learn", description="Learn approved project follow-ups. Output is JSON.")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("enable", "disable", "list", "observe", "accept", "reject", "pause", "resume", "forget",
                 "run", "miss", "red", "green", "share", "usage", "feedback", "hook"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--cwd")
        cmd.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
        if name in {"accept", "reject", "pause", "resume", "run", "red", "green", "share"}:
            cmd.add_argument("id")
        if name == "usage":
            cmd.add_argument("--all-projects", action="store_true")
        if name == "feedback":
            cmd.add_argument("id", help="event ID from this project's usage report")
            cmd.add_argument("--outcome", choices=USAGE["FEEDBACK"], required=True)
        if name == "observe":
            cmd.add_argument("--after", choices=TRIGGERS, required=True)
            cmd.add_argument("--action", choices=sorted(ACTIONS.keys() - {"miss"}), required=True)
            cmd.add_argument("--name", help="a stable short name for a check or private instruction")
            cmd.add_argument("--event-id", required=True, help="stable ID of a distinct task or turn")
        if name in ("miss", "red", "accept"):
            cmd.add_argument("--path", help="affected source path relative to this project")
        if name in ("miss", "red"):
            cmd.add_argument("--difference", choices=DIFFERENCES)
        if name == "miss":
            cmd.add_argument("--id", help="add evidence to an open incident")
            cmd.add_argument("--review", help="specific recorded approval ID")
            cmd.set_defaults(difference="unknown")
        if name == "accept":
            cmd.add_argument("--manual", action="store_true")
            cmd.add_argument("--instruction-file")
            cmd.add_argument("--instruction-sha256")
            cmd.add_argument("--check-plan")
            cmd.add_argument("--page", help="local HTML page or loopback URL for Playwright and axe-core")
            cmd.add_argument("--check-sha256")
        if name in ("red", "accept"):
            cmd.add_argument("--test", required=name == "red")
            cmd.add_argument("--runner", choices=("pytest", "bun"))
        if name == "red":
            cmd.add_argument("--expect", required=True, help="unique assertion message, without the error type")
        if name == "forget":
            cmd.add_argument("id", nargs="?")
            cmd.add_argument("--all", action="store_true")
        if name == "share":
            cmd.add_argument("--repo", required=True)
            cmd.add_argument("--confirm", help="digest of the approved preview and destination")
            cmd.add_argument("--reconcile", action="store_true", help="read back an uncertain publication")
    return p


def allowed():
    return not {"AOPS_DEPTH", "AOPS_ROLE"}.intersection(os.environ) and os.environ.get("AOPS_NO_TOOLS") != "1"


def cli(home, argv):
    args = parser().parse_args(argv)
    if args.command == "hook":
        result = {}
        if allowed() and (Path(home) / "learn").is_dir():
            event = json.loads(sys.stdin.buffer.read(2 << 20))
            if isinstance(event, dict) and isinstance(event.get("cwd"), str) and os.path.isabs(event["cwd"]):
                project = Learning(home, event["cwd"])
                if project.read()["enabled"]:
                    result = project.hook(event)
    else:
        if not allowed():
            raise ValueError("Learning is unavailable in routed or tool-disabled runs.")
        result = Learning(home, args.cwd or os.getcwd()).command(args)
    print(json.dumps(result, indent=2))
    return 4 if result.get("status") in {"blocked", "failed", "timeout", "incomplete"} else 0
