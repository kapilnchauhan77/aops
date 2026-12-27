"""Bounded local check runner for AOPS differential reviews.

The caller loads this file with runpy only after an explicit opt-in and calls
run_checks(root, plan_bytes, changed, deadline). The caller supplies the plan
bytes after its own pin check, the changed paths (deletions included), a
trusted checkout and one absolute time.monotonic() deadline shared by the run.

What a result says: each check reports how an approved command exited. A pass
is an exit status and nothing more. This module never reads program text,
diffs or checkout files to decide what to run or whether something is proved.
The only text it inspects is the Lean diagnostic stream, where a reported
`sorry` turns an exit 0 into a failure. Each check carries a proof_limit
sentence that says what a pass does not show.

Stdlib only. No discovery, downloads, shells or environment pass-through.
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import pathlib
import platform
import posixpath
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

PLAN_VERSION = 1
PLAN_LIMIT = 256 * 1024
MAX_CHECKS = 64
MAX_COVERS = 64
MAX_ASSUMPTIONS = 16
MAX_ARGV = 64
MAX_ARG_LENGTH = 4096
MAX_ARGV_TOTAL = 32768
MAX_TEXT = 300
MAX_PATTERN = 256
MAX_PATTERN_SEGMENTS = 32
MAX_CHANGED = 5000
MAX_PATH = 1024
MAX_PATH_SEGMENTS = 128
MAX_PARALLEL = 2
MAX_CHECK_SECONDS = 3600.0
REAP_SECONDS = 0.5
POLL_SECONDS = 0.05

KINDS = ("100x", "lean", "native", "rattle", "test")
STATUSES = ("passed", "failed", "blocked", "timeout")

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_LEAN_OPTION = re.compile(r"(--json|-j[1-8]|-D[A-Za-z][A-Za-z0-9_.]*=[A-Za-z0-9_.-]+)\Z")
_BAZEL_OPTION = re.compile(
    r"(--fetch=false|--nofetch|--keep_going|--noshow_progress|--curses=no|--color=no"
    r"|--config=[A-Za-z0-9_.-]+|--jobs=[1-8]|--compilation_mode=(fastbuild|dbg|opt))\Z"
)
_BAZEL_FETCH_OFF = ("--fetch=false", "--nofetch")
_BAZEL_TARGET = re.compile(
    r"//(?:[A-Za-z0-9_][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]*)*)?"
    r":[A-Za-z0-9_][A-Za-z0-9_.+/-]*\Z"
)
_DEV_TARGET = re.compile(r"\.dev(?![A-Za-z0-9])")
_SORRY = re.compile(rb"declaration uses [`']sorry[`']")

# Program names the plan may not name, for every kind. This is a guard on the
# basename of the named file and of its resolved target. It is not a sandbox:
# an approved interpreter can still start anything. Trust comes from the pin.
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "env"})
_INSTALLERS = frozenset(
    {"curl", "wget", "brew", "pip", "pip3", "elan", "elan-init", "rustup",
     "rustup-init", "apt", "apt-get", "gem", "bazelisk", "conda", "nix"}
)
_DENIED_PROGRAMS = _SHELLS | _INSTALLERS

# Only these variables reach a check. Tokens and cloud credentials are absent.
_ENV_KEEP = (
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR",
    "ELAN_HOME", "LEAN_PATH", "AOPS_HOME",
)

PROOF_LIMITS = {
    "test": "Exit status of an approved command. It shows no more than that command asserts.",
    "lean": (
        "Lean exited 0 with no sorry warning in its diagnostics. It does not check axioms, "
        "imports, or that the file states the claim."
    ),
    "rattle": "Bazel build or test status for the named targets. A successful target is not a proof of its contract.",
    "native": (
        "Exit status of a prebuilt binary on this machine. It does not show the binary "
        "matches the checked-out source."
    ),
    "100x": "Read-only evidence for matched paths. No ledger commands or mutations were run.",
}


# ---------------------------------------------------------------------------
# Plan validation. Every error is a ValueError that names a field, never a value.
# ---------------------------------------------------------------------------


def _unique_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("plan has a duplicate key")
        out[key] = value
    return out


def _reject_constant(_name):
    raise ValueError("plan has a non-finite number")


def _text(value, limit, what):
    if type(value) is not str or not value or len(value) > limit:
        raise ValueError(f"{what} must be a short non-empty string")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{what} has control characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{what} is not valid text") from None
    return value


def _relative_segments(value, what, limit_segments):
    """Split a relative POSIX path into safe segments."""
    if type(value) is not str or not value or len(value) > MAX_PATH:
        raise ValueError(f"{what} must be a short relative path")
    if value.startswith("/") or "\\" in value:
        raise ValueError(f"{what} must be a relative POSIX path")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{what} has control characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{what} is not valid text") from None
    segments = value.split("/")
    if len(segments) > limit_segments or any(s in ("", ".", "..") for s in segments):
        raise ValueError(f"{what} must be a normalized relative path")
    return tuple(segments)


def _parse_pattern(value):
    if type(value) is str and len(value) > MAX_PATTERN:
        raise ValueError("covers pattern is too long")
    segments = _relative_segments(value, "covers pattern", MAX_PATTERN_SEGMENTS)
    for seg in segments:
        if any(c in seg for c in "[]{}"):
            raise ValueError("covers pattern allows only * ? and ** segments")
        if "**" in seg and seg != "**":
            raise ValueError("covers pattern uses ** outside a whole segment")
    return segments


def _absolute(value, what):
    """An absolute, normalized POSIX path with no NUL."""
    if (
        type(value) is not str
        or not value.startswith("/")
        or len(value) > MAX_ARG_LENGTH
        or "\0" in value
        or posixpath.normpath(value) != value
        or value == "/"
    ):
        raise ValueError(f"{what} must be an absolute normalized path")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{what} is not valid text") from None
    return value


def _argv(raw):
    if type(raw) is not list or not 1 <= len(raw) <= MAX_ARGV:
        raise ValueError("argv must be a short list")
    total = 0
    for arg in raw:
        if type(arg) is not str or len(arg) > MAX_ARG_LENGTH or "\0" in arg:
            raise ValueError("argv entries must be short strings")
        try:
            arg.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("argv entries must be valid text") from None
        total += len(arg) + 1
    if total > MAX_ARGV_TOTAL:
        raise ValueError("argv is too long")
    program = _absolute(raw[0], "argv[0]")
    if posixpath.basename(program).lower() in _DENIED_PROGRAMS:
        raise ValueError("argv[0] names a shell or installer")
    return tuple(raw)


def _shape_lean(argv):
    if posixpath.basename(argv[0]) != "lean" or len(argv) < 2:
        raise ValueError("lean needs an absolute lean program and a .lean file")
    *options, source = argv[1:]
    if not source.endswith(".lean") or len(source) <= len("/.lean"):
        raise ValueError("lean needs a final .lean file")
    _absolute(source, "lean file")
    for option in options:
        if option.startswith("--root="):
            _absolute(option[len("--root="):], "lean --root")
        elif not _LEAN_OPTION.match(option):
            raise ValueError("lean option is not allowed")


def _shape_rattle(argv):
    if posixpath.basename(argv[0]) != "bazel" or len(argv) < 4 or argv[1] not in ("build", "test"):
        raise ValueError("rattle needs an absolute bazel build or test with targets")
    rest = list(argv[2:])
    options = [a for a in rest if a.startswith("-")]
    targets = [a for a in rest if not a.startswith("-")]
    # Options come first, so no argument can follow a target as an option value.
    if rest[: len(options)] != options:
        raise ValueError("rattle options must precede targets")
    if not options or not 1 <= len(targets) <= 8:
        raise ValueError("rattle needs options and 1 to 8 targets")
    if not all(_BAZEL_OPTION.match(o) for o in options):
        raise ValueError("rattle option is not allowed")
    # The last option wins over any --config expansion, so fetching stays off.
    if options[-1] not in _BAZEL_FETCH_OFF:
        raise ValueError("rattle must end its options with a fetch-disabling flag")
    for target in targets:
        if not _BAZEL_TARGET.match(target) or "..." in target:
            raise ValueError("rattle target must be an explicit //package:name label")
        if target.rsplit(":", 1)[1] in ("all", "all-targets"):
            raise ValueError("rattle target must not be a wildcard")
        if _DEV_TARGET.search(target):
            raise ValueError("rattle target must not be a .dev target")


def _shape_100x(argv):
    if posixpath.basename(argv[0]) != "100x" or argv[1:] != ("proof",):
        raise ValueError("100x needs the absolute AOPS 100x helper and proof")


def _parse_check(index, raw):
    if type(raw) is not dict:
        raise ValueError(f"checks[{index}] must be an object")
    required = {"id", "kind", "covers", "argv", "claim"}
    keys = set(raw)
    if not required <= keys or not keys <= required | {"assumptions"}:
        raise ValueError(f"checks[{index}] has missing or unknown keys")
    ident = raw["id"]
    if type(ident) is not str or not _ID.match(ident):
        raise ValueError(f"checks[{index}].id is not a safe identifier")
    kind = raw["kind"]
    if type(kind) is not str or kind not in KINDS:
        raise ValueError(f"checks[{index}].kind is not supported")
    covers = raw["covers"]
    if type(covers) is not list or not 1 <= len(covers) <= MAX_COVERS:
        raise ValueError(f"checks[{index}].covers must be a short list")
    patterns = tuple(_parse_pattern(c) for c in covers)
    argv = _argv(raw["argv"])
    if kind == "lean":
        _shape_lean(argv)
    elif kind == "rattle":
        _shape_rattle(argv)
    elif kind == "100x":
        _shape_100x(argv)
    claim = _text(raw["claim"], MAX_TEXT, f"checks[{index}].claim")
    assumptions = raw.get("assumptions", [])
    if type(assumptions) is not list or len(assumptions) > MAX_ASSUMPTIONS:
        raise ValueError(f"checks[{index}].assumptions must be a short list")
    assumptions = tuple(_text(a, MAX_TEXT, "assumption") for a in assumptions)
    return {
        "id": ident,
        "kind": kind,
        "patterns": patterns,
        "argv": argv,
        "claim": claim,
        "assumptions": assumptions,
    }


def _parse_plan(plan_bytes):
    if type(plan_bytes) is not bytes:
        raise ValueError("plan must be bytes")
    if not plan_bytes or len(plan_bytes) > PLAN_LIMIT:
        raise ValueError("plan size is outside the allowed range")
    try:
        doc = json.loads(
            plan_bytes.decode("utf-8"),
            object_pairs_hook=_unique_pairs,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, RecursionError):
        raise ValueError("plan is not valid UTF-8 JSON") from None
    if type(doc) is not dict or set(doc) != {"version", "checks"}:
        raise ValueError("plan must have exactly version and checks")
    if type(doc["version"]) is not int or doc["version"] != PLAN_VERSION:
        raise ValueError("plan version is not supported")
    raw_checks = doc["checks"]
    if type(raw_checks) is not list or not 1 <= len(raw_checks) <= MAX_CHECKS:
        raise ValueError("plan checks must be a short non-empty list")
    checks = [_parse_check(i, raw) for i, raw in enumerate(raw_checks)]
    if len({c["id"] for c in checks}) != len(checks):
        raise ValueError("plan has a duplicate check id")
    return sorted(checks, key=lambda c: c["id"])


def _parse_changed(changed):
    if type(changed) is not list or len(changed) > MAX_CHANGED:
        raise ValueError("changed must be a list of paths")
    paths = set()
    for path in changed:
        _relative_segments(path, "changed path", MAX_PATH_SEGMENTS)
        paths.add(path)
    return sorted(paths)


def _parse_root(root):
    if not isinstance(root, pathlib.PurePath):
        raise ValueError("root must be a pathlib.Path")
    root = pathlib.Path(root)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("root must be an existing absolute directory")
    return root


def _parse_deadline(deadline):
    if type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise ValueError("deadline must be a finite number")
    return float(deadline)


# ---------------------------------------------------------------------------
# Selection. Matching is by relative path only. Nothing is read from disk.
# ---------------------------------------------------------------------------


def _match_segment(pattern, text):
    """Match one segment where * is any run and ? is one character."""
    p = t = 0
    star = -1
    mark = 0
    while t < len(text):
        if p < len(pattern) and pattern[p] != "*" and (pattern[p] == "?" or pattern[p] == text[t]):
            p += 1
            t += 1
        elif p < len(pattern) and pattern[p] == "*":
            star = p
            mark = t
            p += 1
        elif star != -1:
            p = star + 1
            mark += 1
            t = mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


def _match_path(pattern, segments):
    """A whole-segment ** spans zero or more directories, or one or more at the end."""
    memo = {}

    def go(i, j):
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == len(pattern):
            result = j == len(segments)
        elif pattern[i] == "**":
            if i == len(pattern) - 1:
                result = j < len(segments)
            else:
                result = any(go(i + 1, k) for k in range(j, len(segments) + 1))
        else:
            result = (
                j < len(segments)
                and _match_segment(pattern[i], segments[j])
                and go(i + 1, j + 1)
            )
        memo[key] = result
        return result

    return go(0, 0)


def _select(checks, paths):
    split = {p: tuple(p.split("/")) for p in paths}
    selected = []
    covered = set()
    for check in checks:
        hits = [
            p for p in paths if any(_match_path(pat, split[p]) for pat in check["patterns"])
        ]
        if hits:
            if check["kind"] == "100x":
                # verify run writes the ledger and executes repository commands. The AOPS
                # proof subcommand only inspects evidence for the affected files.
                check = {**check, "argv": (*check["argv"], *("./" + p for p in hits))}
            selected.append((check, len(hits)))
            covered.update(hits)
    return selected, [p for p in paths if p not in covered]


# ---------------------------------------------------------------------------
# Prerequisites. Anything missing is "blocked", never a pass.
# ---------------------------------------------------------------------------

_MACHO_CPU = {0x01000007: "x86_64", 0x0100000C: "arm64", 7: "i386", 12: "arm"}
_ELF_CPU = {62: "x86_64", 183: "arm64", 3: "i386", 40: "arm", 243: "riscv"}


def _host_cpu():
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    return machine


def _machine_code_state(path):
    """Return None when the file is machine code this host can run, else a reason."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(512)
    except OSError:
        return "program_missing"
    cpus = None
    host_os = None
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"):
        host_os = "darwin"
        order = "big" if head[0] == 0xFE else "little"
        cpus = {_MACHO_CPU.get(int.from_bytes(head[4:8], order), "unknown")}
    elif head[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        # Java class files share the first four bytes. Their version field is >= 45.
        count = int.from_bytes(head[4:8], "big")
        entry = 20 if head[3] == 0xBE else 32
        if 1 <= count <= 8 and len(head) >= 8 + entry * count:
            host_os = "darwin"
            cpus = {
                _MACHO_CPU.get(int.from_bytes(head[8 + entry * n: 12 + entry * n], "big"), "unknown")
                for n in range(count)
            }
    elif head[:4] == b"\x7fELF" and len(head) >= 20 and head[5] in (1, 2):
        order = "little" if head[5] == 1 else "big"
        if int.from_bytes(head[16:18], order) in (2, 3):
            host_os = "linux"
            cpus = {_ELF_CPU.get(int.from_bytes(head[18:20], order), "unknown")}
    if cpus is None:
        return "not_machine_code"
    here = "darwin" if sys.platform == "darwin" else "linux" if sys.platform.startswith("linux") else sys.platform
    if host_os != here or _host_cpu() not in cpus:
        return "incompatible_architecture"
    return None


def _prerequisite(check, root):
    argv = check["argv"]
    program = argv[0]
    try:
        info = os.stat(program)
    except OSError:
        return "program_missing"
    if not stat.S_ISREG(info.st_mode):
        return "program_missing"
    if not os.access(program, os.X_OK):
        return "program_not_executable"
    if posixpath.basename(os.path.realpath(program)).lower() in _DENIED_PROGRAMS:
        return "program_refused"
    kind = check["kind"]
    if kind == "lean":
        if not os.path.isfile(argv[-1]):
            return "input_missing"
        for option in argv[1:-1]:
            if option.startswith("--root=") and not os.path.isdir(option[len("--root="):]):
                return "input_missing"
    elif kind == "rattle":
        if not any((root / name).is_file() for name in ("MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel")):
            return "no_workspace"
    elif kind == "native":
        return _machine_code_state(program)
    elif kind == "100x":
        if not (root / "verify" / "ledger.tsv").is_file():
            return "no_ledger"
    return None


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _environment():
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def _drain(fd, state):
    """Discard output. Retain only the requested diagnostic flags."""
    marker = state.get("marker")
    tail = b""
    while True:
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            return
        if not chunk:
            return
        window = tail + chunk
        if _SORRY.search(window):
            state["sorry"] = True
        if marker and marker.search(window):
            state["matched"] = True
        tail = window[-512:]


def _record(check, matched, status, reason, started, exit_code=None, **extra):
    record = {
        "id": check["id"],
        "kind": check["kind"],
        "status": status,
        "elapsed_s": round(max(0.0, time.monotonic() - started), 3),
        "exit_code": exit_code,
        "reason": reason,
        "matched": matched,
        "claim": check["claim"],
        "assumptions": list(check["assumptions"]),
        "proof_limit": PROOF_LIMITS[check["kind"]],
    }
    record.update(extra)
    return record


def _run_one(check, matched, root, deadline, cancel, live, lock, marker=None):
    started = time.monotonic()
    try:
        if cancel.is_set() or started >= deadline:
            return _record(check, matched, "timeout", "deadline_before_start", started)
        missing = _prerequisite(check, root)
        if missing:
            return _record(check, matched, "blocked", missing, started)
        scan = check["kind"] == "lean" or marker is not None
        try:
            proc = subprocess.Popen(
                list(check["argv"]),
                cwd=str(root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if scan else subprocess.DEVNULL,
                stderr=subprocess.STDOUT if scan else subprocess.DEVNULL,
                env=check.get("isolated_env") or _environment(),
                close_fds=True,
                shell=False,
                start_new_session=True,
            )
        except (OSError, ValueError):
            return _record(check, matched, "blocked", "spawn_failed", started)
        with lock:
            live[proc.pid] = proc
        state = {"sorry": False, "marker": marker}
        reader = None
        if scan:
            reader = threading.Thread(target=_drain, args=(proc.stdout.fileno(), state), daemon=True)
            reader.start()
        limit = min(deadline, started + MAX_CHECK_SECONDS)
        outcome = "exited"
        try:
            while True:
                if cancel.is_set():
                    outcome = "cancelled"
                    break
                remaining = limit - time.monotonic()
                if remaining <= 0:
                    outcome = "timeout"
                    break
                try:
                    proc.wait(timeout=min(POLL_SECONDS, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            # Stop the whole group: on timeout to end the run, on exit to end strays.
            _kill_group(proc)
            reaped = True
            if outcome != "exited" or proc.returncode is None:
                try:
                    proc.wait(timeout=REAP_SECONDS)
                except subprocess.TimeoutExpired:
                    reaped = False
        finally:
            with lock:
                live.pop(proc.pid, None)
            if reader is not None:
                reader.join(timeout=min(0.5, max(0.0, deadline - time.monotonic())))
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
        if outcome == "cancelled":
            return _record(check, matched, "timeout", "cancelled", started, reaped=reaped)
        if outcome == "timeout":
            reason = "deadline_exceeded" if time.monotonic() >= deadline else "check_time_cap"
            return _record(check, matched, "timeout", reason, started, reaped=reaped)
        code = proc.returncode
        if marker is not None and code == 1 and state.get("matched") and not reader.is_alive():
            return _record(check, matched, "failed", "expected_assertion", started, code)
        if code == 0:
            if reader is not None and reader.is_alive():
                return _record(check, matched, "blocked", "diagnostics_incomplete", started, code)
            if check["kind"] == "lean" and state["sorry"]:
                return _record(check, matched, "failed", "sorry_reported", started, 0)
            return _record(check, matched, "passed", "exit_0", started, 0)
        return _record(
            check, matched, "failed", "signal" if code < 0 else "nonzero_exit", started, code
        )
    except Exception:  # noqa: BLE001 - an unknown outcome must never become a pass
        return _record(check, matched, "failed", "internal_error", started)


def check_counterexample(root, plan_bytes, expect, deadline):
    """An approved failing test must emit the named assertion. Never retain the output."""
    checks = _parse_plan(plan_bytes)
    if len(checks) != 1 or checks[0]["kind"] != "test" or not re.fullmatch(r"[\w .:-]{4,120}", expect):
        raise ValueError("Use one test and a short unique assertion message.")
    marker = re.compile(rb"(?:^|\n)\s*(?:E\s+)?AssertionError(?: \[ERR_ASSERTION\])?: " +
                        re.escape(expect.encode()) + rb"\r?\n")
    return _run_one(checks[0], 1, _parse_root(root), _parse_deadline(deadline),
                    threading.Event(), {}, threading.Lock(), marker)


def _dispatch(selected, root, deadline):
    if not selected:
        return []
    cancel = threading.Event()
    live = {}
    lock = threading.Lock()
    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=MAX_PARALLEL, thread_name_prefix="fast-checks"
    )
    try:
        futures = [
            pool.submit(_run_one, check, matched, root, deadline, cancel, live, lock)
            for check, matched in selected
        ]
        return [future.result() for future in futures]
    except BaseException:
        cancel.set()
        with lock:
            for proc in list(live.values()):
                _kill_group(proc)
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _overall(records, uncovered):
    statuses = {r["status"] for r in records}
    for status in ("failed", "timeout", "blocked"):
        if status in statuses:
            return status
    if not records or uncovered:
        return "incomplete"
    return "passed"


def run_checks(root: pathlib.Path, plan_bytes: bytes, changed: list[str], deadline: float, *, isolated=False) -> dict:
    """Run every plan check whose covers match a changed path, once each.

    Raises ValueError for any invalid input before a process starts. The result
    has exactly status, checks, uncovered and elapsed_s. status is "passed"
    only when at least one check ran, all passed and every changed path is
    matched by some check. A passed check means exit status 0 and nothing more.
    """
    started = time.monotonic()
    root = _parse_root(root)
    checks = _parse_plan(plan_bytes)
    paths = _parse_changed(changed)
    deadline = _parse_deadline(deadline)
    selected, uncovered = _select(checks, paths)
    if isolated:
        # Repository tools get no caller accounts, personal configuration or writable project cache.
        with tempfile.TemporaryDirectory(prefix="aops-lint-") as home:
            path = os.pathsep.join(item for item in os.get_exec_path()
                                  if os.path.isabs(item) and not pathlib.Path(item).resolve().is_relative_to(root))
            clean = {"HOME": home, "XDG_CACHE_HOME": home, "XDG_CONFIG_HOME": home, "TMPDIR": home,
                     "CI": "1", "PATH": path, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                     "PIP_NO_INDEX": "1", "npm_config_offline": "true", "CARGO_NET_OFFLINE": "true"}
            selected = [({**check, "isolated_env": clean}, count) for check, count in selected]
            records = _dispatch(selected, root, deadline)
    else:
        records = _dispatch(selected, root, deadline)
    records.sort(key=lambda r: r["id"])
    return {
        "status": _overall(records, uncovered),
        "checks": records,
        "uncovered": uncovered,
        "elapsed_s": round(time.monotonic() - started, 3),
    }
