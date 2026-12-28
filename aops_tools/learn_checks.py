"""Build narrowly scoped checks, pin approved inputs and reuse the differential runner."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import sys
import time


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read_file(path, limit=32 << 20):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular file.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("File exceeds the local check size limit.")
    return data


def relative(root, name):
    if not name or len(name) > 256 or not re.fullmatch(r"[\w][\w./@ +-]*", name):
        raise ValueError("Use a project-relative path without wildcards.")
    path = root / name
    if path.resolve() != path or path.relative_to(root).as_posix() != name or ".." in path.parts:
        raise ValueError("Paths must stay in the project without symlinks.")
    return path


def fingerprint(root, name):
    return digest(read_file(relative(root, name)))


def program_hash(name):
    path = Path(name).resolve(strict=True)
    if not os.access(path, os.X_OK):
        raise ValueError("Check executable is unavailable.")
    return digest(read_file(path, 256 << 20))


def _test_command(root, name, output, runner):
    test = relative(root, name)
    if runner == "pytest" and test.suffix == ".py":
        python = root / ".venv/bin/python"
        return [str(python) if python.is_file() else sys.executable, "-I", "-B", "-m", "pytest",
                "-q", "-p", "no:cacheprovider", "--color=no", "--tb=short", name]
    if runner == "bun" and test.suffix in {".js", ".ts", ".tsx"} and shutil.which("bun"):
        return [str(Path(shutil.which("bun")).resolve()), "test", "./" + name]
    if runner:
        raise ValueError("The runner does not match the supplied test or is missing.")
    if test.suffix == ".py":
        # Isolated Python, with the same project imports for red, green and future runs.
        return [sys.executable, "-I", "-B", "-c",
                "import runpy,sys;sys.path.insert(0,'.');runpy.run_path(sys.argv[1],run_name='__main__')",
                name]
    if re.search(r"\.spec\.[cm]?[tj]sx?$", name):
        program = (root / "node_modules/.bin/playwright").resolve(strict=True)
        if not program.is_relative_to(root):
            raise ValueError("Install Playwright in this project or pin an explicit check plan.")
        return [str(program), "test", "^" + re.escape(str(test)) + "$", "--workers=1", "--forbid-only",
                "--reporter=line", "--output", str(output)]
    if test.suffix in {".js", ".cjs", ".mjs"} and shutil.which("node"):
        return [str(Path(shutil.which("node")).resolve()), "--test", name]
    raise ValueError("Use a Python script, Node test, Playwright spec or a pinned check plan.")


class Guards:
    def __init__(self, root, store):
        self.root = root
        self.store = store
        self.fast = runpy.run_path(str(Path(__file__).with_name("fast_checks.py")))

    def fingerprint(self, name):
        return fingerprint(self.root, name)

    def command(self, rule):
        ident, guard = rule["id"], rule["guard"]
        if "page" in guard:
            helper = Path(__file__).with_name("learn_browser.py").resolve()
            runpy.run_path(str(helper))["target"](self.root, guard["page"])
            if digest(read_file(helper) + read_file(helper.with_name("browser.py"))) != guard["adapter"]:
                raise ValueError("The approved browser checker changed.")
            return [guard["python"], "-I", "-B", str(helper), guard["page"], guard["shots"]]
        test = guard["test"]
        if fingerprint(self.root, test) != guard["test_hash"]:
            raise ValueError("The approved test changed. Inspect it and approve a fresh check.")
        return _test_command(self.root, test, self.store / ("results-" + ident), guard.get("runner"))

    def check(self, rule):
        guard = rule["guard"]
        if "plan" in guard:
            raw = read_file(guard["plan"], 256 << 10)
            if digest(raw) != guard["plan_hash"]:
                raise ValueError("The approved check plan changed.")
            parsed = self.fast["_parse_plan"](raw)
            if len(parsed) != 1 or not self.fast["_select"](parsed, [rule["path"]])[0]:
                raise ValueError("Use one approved check covering the reported path.")
            return json.loads(raw)["checks"][0]
        return {"id": rule["id"], "kind": "test", "argv": self.command(rule),
                "covers": [rule["path"]], "claim": "A locally approved regression check completed."}

    def build(self, ident, path, test=None, plan=None, sha=None, page=None, shots=False, runner=None):
        if sum(bool(x) for x in (test, plan, page)) != 1 or bool(plan) != bool(sha):
            raise ValueError("Choose --test, --page or both --check-plan and --check-sha256.")
        if test:
            if test == path:
                raise ValueError("The test and changed source must be different files.")
            guard = {"test": test, "test_hash": fingerprint(self.root, test), "runner": runner}
        elif page:
            helper = Path(__file__).with_name("learn_browser.py").resolve()
            runpy.run_path(str(helper))["target"](self.root, page)
            kit = runpy.run_path(str(helper.with_name("kit.py")))
            python = kit["playwright_python"]()
            if not python or not (kit["NPM"] / "axe-core/axe.min.js").is_file():
                raise ValueError("Set up Playwright and axe-core with aops tools setup playwright npm.")
            folder = self.store.parent.parent / "learn-evidence" / self.store.name / ident
            guard = {"page": page, "shots": str(folder) if shots else "", "python": str(python),
                     "adapter": digest(read_file(helper) + read_file(helper.with_name("browser.py")))}
        else:
            # Retain a reference and hash, never the command arguments.
            guard = {"plan": str(Path(plan).expanduser().absolute()), "plan_hash": sha}
        check = self.check({"id": ident, "path": path, "guard": guard})
        self.fast["_parse_plan"](canonical({"version": 1, "checks": [check]}))
        guard["program_hash"] = program_hash(check["argv"][0])
        guard["check_hash"] = digest(canonical(check))
        return guard

    def load(self, rule):
        check = self.check(rule)
        if digest(canonical(check)) != rule["guard"]["check_hash"]:
            raise ValueError("The check definition changed. Inspect and approve it again.")
        check["id"] = rule["id"]
        # An approval is scoped to the displayed file even for plans with broad globs.
        check["covers"] = [rule["path"]]
        return check

    def validate(self, rule, check):
        if program_hash(check["argv"][0]) != rule["guard"]["program_hash"]:
            raise ValueError("The approved executable changed.")

    def probe(self, rule, expect=None):
        check = self.load(rule)
        self.validate(rule, check)
        raw = canonical({"version": 1, "checks": [check]})
        deadline = time.monotonic() + 20
        if expect is not None:
            result = self.fast["check_counterexample"](self.root, raw, expect, deadline)
            if result["reason"] != "expected_assertion":
                raise ValueError("Expected assertion not reproduced. Check the marker, input and test setup.")
        else:
            result = self.fast["run_checks"](self.root, raw, [rule["path"]], deadline)
            if result["status"] != "passed":
                raise ValueError("The pinned test did not pass. Keep the incident open.")
        if check != self.load(rule):
            raise ValueError("The test changed while running.")
        self.validate(rule, check)
        return result["elapsed_s"]

    def execute(self, rules, paths, deadline, manual=False):
        checks, hits = [], set()
        for rule in rules:
            if rule.get("path") and rule["path"] not in paths and not manual:
                continue
            check = self.load(rule)
            raw = canonical({"version": 1, "checks": [check]})
            parsed = self.fast["_parse_plan"](raw)
            if manual and not paths:
                raise ValueError("Supply --path for a manual plan check.")
            selected, rest = self.fast["_select"](parsed, self.fast["_parse_changed"](paths))
            if selected:
                hits.update(set(paths) - set(rest))
                self.validate(rule, check)
                checks.append(check)
        if not checks:
            if manual:
                raise ValueError("The rule does not cover the requested path.")
            return None
        result = self.fast["run_checks"](self.root, canonical({"version": 1, "checks": checks}),
                                         sorted(hits), deadline)
        result["scope"] = "learned"
        return result
