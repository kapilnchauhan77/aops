"""Inspect a repository without executing it. Only an approved configuration may run checks."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import time

HELPERS = Path(__file__).parent
FILES = runpy.run_path(str(HELPERS / "learn_checks.py"))
WEB = (".js", ".cjs", ".mjs", ".jsx", ".ts", ".tsx", ".mts", ".cts")
PYTHON = (".py", ".pyi")
# Fixed commands only. Never run package-manager scripts found in a checkout.
TOOLS = {
    "ruff": (PYTHON, ("check", "--no-cache", "--no-fix")),
    "ruff-basic": (PYTHON, ("check", "--isolated", "--no-cache", "--no-fix", "--select", "E9,F63,F7,F82")),
    "black": (PYTHON, ("--check", "--quiet")),
    "flake8": (PYTHON, ()),
    "eslint": (WEB, ("--no-fix", "--no-cache")),
    "prettier": (WEB + (".css", ".scss", ".json", ".html"), ("--check",)),
    "biome": (WEB + (".json", ".css"), ("check",)),
    "stylelint": ((".css", ".scss"), ()),
    "shellcheck": ((".sh", ".bash"), ()),
    "rustfmt": ((".rs",), ("--check", "--config", "skip_children=true")),
}
BASE = ("Unresolved merge markers", "Python syntax", "JSON syntax")
MARKERS = re.compile(rb"(?m)^(?:<<<<<<< |>>>>>>> |\|\|\|\|\|\|\| )")
IGNORE = {".git", "node_modules", ".venv", "venv", "target", ".env"}


def sha(value):
    return hashlib.sha256(FILES["canonical"](value)).hexdigest()


def discover(root, name):
    for folder in (root / "node_modules/.bin", root / ".venv/bin", root / "venv/bin"):
        path = folder / name
        if path.is_file() and os.access(path, os.X_OK) and path.resolve().is_relative_to(root):
            return str(path)
    external = shutil.which(name)
    if external and os.path.isabs(external) and not Path(external).resolve().is_relative_to(root):
        return external
    return None


def project_file(root, name):
    file = root / name
    if (not name or file == root or not file.is_relative_to(root) or ".." in file.parts
            or file.resolve() != file or Path(name).is_absolute() or IGNORE.intersection(Path(name).parts)
            or file.name.startswith(".env") or len(name) > 1024):
        raise ValueError("Expected a project file without redirects or secrets.")
    return file


def pin(root, name):
    return FILES["digest"](FILES["read_file"](project_file(root, name), 8 << 20))


def preview(project, basic=False):
    root = project.root
    detector = runpy.run_path(str(HELPERS / "environment.py"))
    report = detector["inspect_repository"](root)
    tools, missing, manual = {}, [], []
    configs = {}
    if not basic:
        incomplete = ("W_ROOT", "W_LIMIT", "W_UNREADABLE", "W_MALFORMED", "W_OVERSIZED", "W_PATH", "W_CONFLICT")
        if any(detector[k] in report["warnings"] for k in incomplete):
            missing.append("complete, consistent configuration")
        for name in report["configs"]:
            try:
                configs[name] = pin(root, name)
            except (ValueError, OSError):
                missing.append("unreadable configuration")
        configured = set(report["tools"])
        if ("Python" in report["languages"] and not configured.intersection({"ruff", "flake8", "pylint"})
                and discover(root, "ruff")):
            configured.add("ruff-basic")
        for name in sorted(configured):
            path = discover(root, name.removesuffix("-basic"))
            if not path:
                missing.append(name)
            if name not in TOOLS:
                manual.append(name)
            elif path:
                try:
                    tools[name] = [path, FILES["program_hash"](path)]
                except (ValueError, OSError):
                    missing.append(name)
    policy = {"version": 1, "basic": basic, "configs": configs, "tools": tools,
              "commands": sha({name: TOOLS[name] for name in tools})}
    digest = sha([project.store.name, policy, BASE])
    report.update(basic=basic, baseline=list(BASE), ready=sorted(tools), missing=sorted(set(missing)),
                  manual=manual, digest=digest,
                  commands={name: [row[0], *TOOLS[name][1], "<changed files>"] for name, row in tools.items()})
    if report["missing"]:
        report["warnings"].append("Resolve missing tools or select --basic for syntax and conflict checks only.")
    if manual:
        report["warnings"].append("Use a separately approved plan for tools listed under manual.")
    return report, policy


def unchanged(root, policy):
    try:
        return (policy["version"] == 1
                and policy["commands"] == sha({name: TOOLS[name] for name in policy["tools"]})
                and all(pin(root, name) == digest for name, digest in policy["configs"].items())
                and all(FILES["program_hash"](path) == value for path, value in policy["tools"].values()))
    except (ValueError, OSError, KeyError):
        return False


def baseline(root, names, deadline):
    sources, python = [], set()
    for name in sorted(set(names)):
        if time.monotonic() >= deadline:
            return sources, python, "timeout", "deadline_exceeded"
        path = project_file(root, name)
        if not path.exists():
            continue  # Deleted files cannot be passed to a linter.
        raw = FILES["read_file"](path, 8 << 20)
        if b"\0" in raw[:8192] and path.suffix not in PYTHON + (".json",):
            continue
        if MARKERS.search(raw):
            return sources, python, "failed", "conflict_markers"
        try:
            if path.suffix in PYTHON or (not path.suffix and re.match(rb"^#![^\n]*\bpython[.0-9]*\b", raw)):
                compile(raw, name, "exec", dont_inherit=True)
                python.add(name)
            elif path.suffix == ".json" and path.name not in {"tsconfig.json", "jsconfig.json"}:
                json.loads(raw)
        except (ValueError, SyntaxError, UnicodeError, RecursionError):
            return sources, python, "failed", "syntax_error"
        sources.append(name)
    return sources, python, "passed", "checked"


def execute(root, policy, paths, deadline):
    start = time.monotonic()
    result = {"status": "blocked", "checks": [], "uncovered": [], "elapsed_s": 0}
    row = {"id": "project-baseline", "kind": "repository", "status": "blocked",
           "reason": "setup_changed", "elapsed_s": 0}
    result["checks"].append(row)
    try:
        if not unchanged(root, policy):
            return result
        if policy["tools"]:
            detector = runpy.run_path(str(HELPERS / "environment.py"))
            inventory = detector["inspect_repository"](root)
            if set(inventory["configs"]) != set(policy["configs"]):
                return result
        files, python, status, reason = baseline(root, paths, deadline)
        row.update(status=status, reason=reason, matched=len(files), elapsed_s=round(time.monotonic() - start, 3))
        result["status"] = status
        if status != "passed":
            return result
        plan = []
        matched = set()
        for name, (path, _) in policy["tools"].items():
            extensions, flags = TOOLS[name]
            targets = sorted(python) if extensions == PYTHON else [f for f in files if f.endswith(extensions)]
            matched.update(targets)
            for offset in range(0, len(targets), 40):
                chunk = targets[offset:offset + 40]
                plan.append({"id": f"setup-{name}-{offset}", "kind": "test",
                             "argv": [path, *flags, *("./" + f for f in chunk)], "covers": chunk,
                             "claim": f"{name} reported no errors on the selected files."})
        if plan:
            raw = FILES["canonical"]({"version": 1, "checks": plan})
            fast = runpy.run_path(str(HELPERS / "fast_checks.py"))
            checked = fast["run_checks"](root, raw, sorted(matched), deadline, isolated=True)
            result["checks"].extend(checked["checks"])
            result["status"] = checked["status"]
        if not unchanged(root, policy):
            result["status"] = "blocked"
            row.update(status="blocked", reason="setup_changed")
    except (OSError, ValueError, RuntimeError):
        result["status"] = "blocked"
        row.update(status="blocked", reason="cannot_verify_project_inputs")
    finally:
        result["elapsed_s"] = round(time.monotonic() - start, 3)
    return result


def setup(project, basic=False, apply=None, remove=False):
    if remove:
        with project.edit(require=False) as state:
            state.pop("environment", None)
        return {"configured": False}
    report, policy = preview(project, basic)
    if apply:
        if report["digest"] != apply or report["missing"]:
            raise ValueError("Setup changed or tools are missing. Inspect aops setup and approve the new digest.")
        with project.edit(require=False) as state:
            state["environment"] = policy
    report["configured"] = project.read().get("environment") == policy
    return report
