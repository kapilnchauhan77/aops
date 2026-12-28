"""Normalize the few host events used by project learning. Never read a transcript."""
from pathlib import Path
import re
import runpy


def touched(event, root):
    tool = event.get("tool_name")
    args = event.get("tool_input")
    result = event.get("tool_response")
    if not isinstance(args, dict) or event.get("error"):
        return []
    if isinstance(result, dict) and (result.get("is_error") or result.get("error")
                                    or result.get("success") is False or result.get("exit_code", 0) != 0):
        return []
    if tool in {"Edit", "Write", "MultiEdit"}:
        names = [args.get("file_path")]
    elif tool == "apply_patch":
        patch = args.get("input") or args.get("patch") or args.get("command")
        if not isinstance(patch, str):
            return []
        names = re.findall(r"(?m)^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+)$", patch)
    else:
        return []
    paths = []
    for name in names:
        if not isinstance(name, str) or not name or len(name) > 1024 or "\x00" in name:
            continue
        path = root / name
        if path.is_relative_to(root) and path.resolve() == path:
            paths.append(path.relative_to(root).as_posix())
    return paths


def labels(text, after_approval=False):
    events = runpy.run_path(str(Path(__file__).with_name("learn_events.py")))
    return events["task"](text), events["request"](text, after_approval)


def tool_label(event):
    if event.get("tool_name") in ("Write", "Edit", "MultiEdit", "apply_patch"):
        return None
    return runpy.run_path(str(Path(__file__).with_name("learn_events.py")))["tool"](event)


def context(kind, notes):
    if not notes:
        return {}
    return {"hookSpecificOutput": {"hookEventName": kind, "additionalContext": "\n".join(notes)}}


def usable(name):
    return (isinstance(name, str) and len(name) <= 256 and re.fullmatch(r"[\w][\w./-]*", name)
            and ".." not in Path(name).parts and not re.search(r"(?i)secret|credential|passwd|token|\.env", name))


def candidate(action, event, source, root):
    """Only derive a typed test reference. Discard shell text, arguments and browser data."""
    if not usable(source):
        return None
    if action in ("screenshot", "browser") and source.endswith((".html", ".htm")):
        return {"path": source, "page": source}
    if action != "test":
        return None
    args = event["tool_input"]
    tokens = (args.get("command") or args.get("cmd") or "").split()
    while tokens and tokens[0] in ("slot", "rtk", "proxy"):
        tokens.pop(0)
    if len(tokens) < 2:
        return None
    prefix, test = " ".join(tokens[:-1]), tokens[-1]
    if not usable(test) or source == test:
        return None
    path = root / test
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 2 << 20:
        return None
    hint = {"path": source, "test": test}
    if prefix in ("pytest", "python -m pytest", "python3 -m pytest") and test.endswith(".py"):
        hint["runner"] = "pytest"
    elif prefix == "bun test" and test.endswith((".js", ".ts", ".tsx")):
        hint["runner"] = "bun"
    elif prefix == "node --test" and re.search(r"\.[cm]?js$", test) and ".spec." not in test:
        pass
    elif prefix in ("playwright test", "npx playwright test") and re.search(r"\.spec\.[cm]?[jt]sx?$", test):
        pass
    else:
        return None
    return hint
