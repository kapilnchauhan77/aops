import json
import math
import os
import pathlib
import runpy
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock


MODULE = pathlib.Path(__file__).resolve().parents[1] / "aops_tools" / "fast_checks.py"
PY = sys.executable
TOP_KEYS = {"status", "checks", "uncovered", "elapsed_s"}
CHECK_KEYS = {
    "id", "kind", "status", "elapsed_s", "exit_code", "reason", "matched",
    "claim", "assumptions", "proof_limit",
}

# Fixture program. The mode and the record directory arrive as arguments because
# checks do not inherit the caller's environment.
PROBE = r"""
import os, signal, subprocess, sys, time
from pathlib import Path

mode, out, name = sys.argv[1:4]
out = Path(out)
(out / (name + ".ran")).write_text("1")
if mode == "ok":
    sys.exit(0)
if mode == "exit":
    sys.exit(int(sys.argv[4]))
if mode == "kill":
    os.kill(os.getpid(), signal.SIGKILL)
if mode == "noisy":
    sys.stdout.write("STDOUT-CANARY-77\n" * 20000)
    sys.stdout.flush()
    sys.stderr.write("STDERR-CANARY-77\n" * 20000)
    sys.exit(0)
if mode == "env":
    (out / (name + ".env")).write_text(
        "%s|%s|%s" % (
            "AOPS_TEST_SECRET" in os.environ, os.getcwd(), os.environ.get("PYTHONDONTWRITEBYTECODE")
        )
    )
    sys.exit(0)
if mode == "hang":
    child = subprocess.Popen(["sleep", "60"])
    (out / (name + ".child")).write_text(str(child.pid))
    time.sleep(60)
if mode == "conc":
    run = out / "running"
    run.mkdir(exist_ok=True)
    (run / name).write_text("1")
    seen = len(list(run.iterdir()))
    (out / (name + ".seen")).write_text(str(seen))
    time.sleep(0.4)
    (run / name).unlink()
    sys.exit(0)
if mode == "stray":
    child = subprocess.Popen(["sleep", "60"])
    (out / (name + ".child")).write_text(str(child.pid))
    sys.exit(0)
"""

# Fake tools record how they were called, then print what the real tool would.
TOOL = r"""#!%s
import json, os, sys
from pathlib import Path
here = Path(os.path.abspath(__file__)).parent
(here / (Path(sys.argv[0]).name + ".called")).write_text(
    json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()})
)
text = (here / "tool-output").read_text() if (here / "tool-output").exists() else ""
sys.stdout.write(text)
sys.exit(int((here / "tool-exit").read_text()) if (here / "tool-exit").exists() else 0)
"""


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def gone_within(pid, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return not pid_alive(pid)


class FastChecksCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = runpy.run_path(str(MODULE))
        cls.run_checks = staticmethod(cls.module["run_checks"])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = pathlib.Path(self._tmp.name).resolve()
        self.root = base / "checkout"
        self.root.mkdir()
        self.out = base / "records"
        self.out.mkdir()
        self.tools = base / "tools"
        self.tools.mkdir()
        self.probe = base / "probe.py"
        self.probe.write_text(PROBE)

    # -- helpers -------------------------------------------------------
    def probe_check(self, ident, covers, mode="ok", *extra, kind="test"):
        return {
            "id": ident,
            "kind": kind,
            "covers": covers,
            "argv": [PY, str(self.probe), mode, str(self.out), ident, *map(str, extra)],
            "claim": f"claim for {ident}",
        }

    def tool(self, name, output=None, exit_code=None):
        path = self.tools / name
        path.write_text(TOOL % PY)
        path.chmod(0o755)
        if output is not None:
            (self.tools / "tool-output").write_text(output)
        if exit_code is not None:
            (self.tools / "tool-exit").write_text(str(exit_code))
        return str(path)

    def called(self, name):
        return json.loads((self.tools / (name + ".called")).read_text())

    @staticmethod
    def plan(*checks):
        return json.dumps({"version": 1, "checks": list(checks)}).encode()

    def run_plan(self, checks, changed, seconds=30.0, root=None):
        return self.run_checks(
            root or self.root, self.plan(*checks), changed, time.monotonic() + seconds
        )

    def ran(self, ident):
        return (self.out / (ident + ".ran")).exists()

    def by_id(self, result):
        return {c["id"]: c for c in result["checks"]}

    # -- selection and dispatch ---------------------------------------
    def test_selection_runs_each_matching_check_once_and_reports_uncovered(self):
        checks = [
            self.probe_check("zz-docs", ["docs/**"]),
            self.probe_check("a-src", ["src/*.py", "src/a.py"]),
            self.probe_check("m-shared", ["shared/*.py"]),
        ]
        checks[1]["assumptions"] = ["a-src assumes a clean checkout"]
        changed = ["src/a.py", "src/b.py", "gone/removed.py", "docs/x/y.md", "README.md"]
        result = self.run_plan(checks, changed)
        self.assertEqual(set(result), TOP_KEYS)
        self.assertEqual([c["id"] for c in result["checks"]], ["a-src", "zz-docs"])
        self.assertTrue(self.ran("a-src") and self.ran("zz-docs"))
        self.assertFalse(self.ran("m-shared"))
        self.assertEqual(result["uncovered"], ["README.md", "gone/removed.py"])
        self.assertEqual(result["status"], "incomplete")
        by_id = self.by_id(result)
        self.assertEqual(by_id["a-src"]["matched"], 2)
        self.assertEqual(by_id["zz-docs"]["matched"], 1)
        for record in result["checks"]:
            self.assertEqual(set(record), CHECK_KEYS)
            self.assertEqual((record["status"], record["exit_code"]), ("passed", 0))
        self.assertEqual(result["checks"][0]["claim"], "claim for a-src")
        self.assertEqual(result["checks"][0]["assumptions"], ["a-src assumes a clean checkout"])
        self.assertEqual(result["checks"][1]["assumptions"], [])

    def test_deleted_path_selects_and_full_cover_passes(self):
        result = self.run_plan(
            [self.probe_check("old", ["gone/*.py"]), self.probe_check("docs", ["docs/**", "**/*.md"])],
            ["gone/removed.py", "docs/a.md", "notes/b.md"],
        )
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["uncovered"], [])
        self.assertTrue(self.ran("old") and self.ran("docs"))

    def test_glob_boundaries(self):
        cases = [
            ("src/*.py", "src/a.py", True),
            ("src/*.py", "src/deep/a.py", False),
            ("src/*.py", "src/a.pyc", False),
            ("lib/**/x.c", "lib/x.c", True),
            ("lib/**/x.c", "lib/a/b/x.c", True),
            ("lib/**/x.c", "lib/a/y.c", False),
            ("top/**", "top", False),
            ("top/**", "top/a", True),
            ("q?.txt", "qa.txt", True),
            ("q?.txt", "q.txt", False),
            ("q?.txt", "qab.txt", False),
            ("pre*", "pre", True),
            ("pre*", "prefix", True),
            ("pre*", "xpre", False),
            ("a/*/c", "a/b/c", True),
            ("a/*/c", "a/c", False),
        ]
        for pattern, path, expected in cases:
            with self.subTest(pattern=pattern, path=path):
                result = self.run_plan([self.probe_check("glob", [pattern])], [path])
                self.assertEqual(result["uncovered"] == [], expected)

    def test_nothing_selected_is_incomplete_never_passed(self):
        result = self.run_plan([self.probe_check("c", ["src/**"])], ["other/file.txt"])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["checks"], [])
        self.assertEqual(result["uncovered"], ["other/file.txt"])
        self.assertEqual(self.run_plan([self.probe_check("c", ["src/**"])], [])["status"], "incomplete")

    def test_receipt_is_deterministic_for_reordered_plans(self):
        checks = [self.probe_check(i, ["src/**"]) for i in ("b", "c", "a")]
        first = self.run_plan(checks, ["src/q.py"])
        second = self.run_plan(list(reversed(checks)), ["src/q.py"])
        for result in (first, second):
            result.pop("elapsed_s")
            for record in result["checks"]:
                record.pop("elapsed_s")
        self.assertEqual(first, second)
        self.assertEqual([c["id"] for c in first["checks"]], ["a", "b", "c"])

    # -- refusals before any spawn ------------------------------------
    def bad_plans(self):
        good = self.probe_check("ok", ["src/**"])
        lean = {"id": "l", "kind": "lean", "covers": ["a/*"], "claim": "c",
                "argv": ["/opt/bin/lean", "/work/Proof.lean"]}
        rattle = {"id": "r", "kind": "rattle", "covers": ["a/*"], "claim": "c",
                  "argv": ["/opt/bin/bazel", "build", "--nofetch", "//rattle:core"]}
        native = {"id": "n", "kind": "native", "covers": ["a/*"], "claim": "c",
                  "argv": ["/opt/bin/rattle-bin", "--selftest"]}
        hundred = {"id": "h", "kind": "100x", "covers": ["a/*"], "claim": "c",
                   "argv": ["/opt/bin/100x", "proof"]}

        def with_(base, **changes):
            return {**base, **changes}

        def doc(*checks, **top):
            return json.dumps({"version": 1, "checks": list(checks), **top}).encode()

        yield "duplicate key", b'{"version":1,"version":1,"checks":[]}'
        yield "duplicate nested key", (
            b'{"version":1,"checks":[{"id":"a","id":"b","kind":"test","covers":["a"],'
            b'"argv":["/bin/true"],"claim":"c"}]}'
        )
        yield "duplicate id", doc(good, good)
        yield "unknown top key", doc(good, extra=1)
        yield "unknown check key", doc(with_(good, env={}))
        yield "missing claim", doc({k: v for k, v in good.items() if k != "claim"})
        yield "version 2", json.dumps({"version": 2, "checks": [good]}).encode()
        yield "version true", json.dumps({"version": True, "checks": [good]}).encode()
        yield "version float", b'{"version":1.0,"checks":[]}'
        yield "empty checks", doc()
        yield "not json", b"{nope"
        yield "bom", b"\xef\xbb\xbf" + doc(good)
        yield "bad utf8", b'{"version":1,"checks":"\xff"}'
        yield "nan", b'{"version":NaN,"checks":[]}'
        yield "lone surrogate", doc(with_(good, claim="x")).replace(b'"x"', b'"\\ud800"')
        yield "deep nesting", b"[" * 100000 + b"]" * 100000
        yield "oversized", b" " * (256 * 1024 + 1)
        yield "empty", b""
        yield "top level list", b"[]"
        yield "bad kind", doc(with_(good, kind="shell"))
        yield "kind not string", doc(with_(good, kind=["test"]))
        yield "unsafe id", doc(with_(good, id="../x"))
        yield "empty id", doc(with_(good, id=""))
        yield "relative argv0", doc(with_(good, argv=["python3", "-V"]))
        yield "argv0 with dotdot", doc(with_(good, argv=["/usr/../bin/true"]))
        yield "shell argv0", doc(with_(good, argv=["/bin/sh", "-c", "true"]))
        yield "env argv0", doc(with_(good, argv=["/usr/bin/env", "true"]))
        yield "installer argv0", doc(with_(good, argv=["/usr/bin/curl", "http://x"]))
        yield "argv not strings", doc(with_(good, argv=["/bin/true", 1]))
        yield "argv empty", doc(with_(good, argv=[]))
        yield "argv too long", doc(with_(good, argv=["/bin/true"] + ["a"] * 64))
        yield "argv nul", doc(with_(good, argv=["/bin/true", "a\u0000b"]))
        yield "covers empty", doc(with_(good, covers=[]))
        yield "covers absolute", doc(with_(good, covers=["/src/a"]))
        yield "covers dotdot", doc(with_(good, covers=["src/../a"]))
        yield "covers backslash", doc(with_(good, covers=["src\\a"]))
        yield "covers mixed doublestar", doc(with_(good, covers=["src/a**"]))
        yield "covers class", doc(with_(good, covers=["src/[ab]"]))
        yield "covers trailing slash", doc(with_(good, covers=["src/"]))
        yield "covers not list", doc(with_(good, covers="src/**"))
        yield "claim empty", doc(with_(good, claim=""))
        yield "claim newline", doc(with_(good, claim="a\nb"))
        yield "claim too long", doc(with_(good, claim="x" * 301))
        yield "assumptions not strings", doc(with_(good, assumptions=[1]))
        yield "assumptions too many", doc(with_(good, assumptions=["a"] * 17))
        yield "lean run", doc(with_(lean, argv=["/opt/bin/lean", "--run", "/work/Proof.lean"]))
        yield "lean not lean file", doc(with_(lean, argv=["/opt/bin/lean", "/work/Proof.txt"]))
        yield "lean relative file", doc(with_(lean, argv=["/opt/bin/lean", "Proof.lean"]))
        yield "lean wrong program", doc(with_(lean, argv=["/opt/bin/lake", "/work/Proof.lean"]))
        yield "lean file not last", doc(with_(lean, argv=["/opt/bin/lean", "/work/Proof.lean", "--json"]))
        yield "lean output flag", doc(with_(lean, argv=["/opt/bin/lean", "-o", "/work/Proof.lean"]))
        yield "lean no file", doc(with_(lean, argv=["/opt/bin/lean"]))
        yield "rattle no fetch flag", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--keep_going", "//a:b"]))
        yield "rattle fetch not last", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch", "--config=x", "//a:b"]))
        yield "rattle fetch true", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--fetch", "//a:b"]))
        yield "rattle wrong subcommand", doc(with_(rattle, argv=["/opt/bin/bazel", "run", "--nofetch", "//a:b"]))
        yield "rattle code without proofs", doc(with_(rattle, argv=[
            "/opt/bin/bazel", "build", "--output_groups=code", "--nofetch", "//a:b"]))
        yield "rattle startup option", doc(with_(rattle, argv=["/opt/bin/bazel", "--output_base=/x", "build", "--nofetch", "//a:b"]))
        yield "rattle bazelisk", doc(with_(rattle, argv=["/opt/bin/bazelisk", "build", "--nofetch", "//a:b"]))
        yield "rattle recursive target", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch", "//a/..."]))
        yield "rattle all target", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch", "//a:all"]))
        yield "rattle star target", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch", "//a:*"]))
        yield "rattle package only", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch", "//a"]))
        yield "rattle external target", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch", "@dep//a:b"]))
        yield "rattle dev target", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch", "//a:core.dev"]))
        yield "rattle dev package", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch", "//a.dev/x:core"]))
        yield "rattle no target", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--nofetch"]))
        yield "rattle target before option", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "//a:b", "--nofetch"]))
        yield "rattle override repo", doc(with_(rattle, argv=["/opt/bin/bazel", "build", "--override_repository=x=/y", "--nofetch", "//a:b"]))
        yield "native relative", doc(with_(native, argv=["rattle-bin"]))
        yield "100x extra file", doc(with_(hundred, argv=["/opt/bin/100x", "proof", "../x"]))
        yield "100x untrusted ledger", doc(with_(hundred, argv=["/opt/bin/100x", "verify", "run", "id"]))
        yield "100x wrong program", doc(with_(hundred, argv=["/opt/bin/other", "proof"]))
        yield "invalid check after valid one", doc(good, with_(good, id="two", kind="nope"))

    def test_invalid_plans_raise_before_any_process_starts(self):
        for label, plan in self.bad_plans():
            with self.subTest(label), mock.patch("subprocess.Popen") as popen:
                with self.assertRaises(ValueError):
                    self.run_checks(self.root, plan, ["src/a.py"], time.monotonic() + 30)
                popen.assert_not_called()
        self.assertEqual(list(self.out.iterdir()), [])

    def test_invalid_other_inputs_raise_before_any_process_starts(self):
        good = self.plan(self.probe_check("ok", ["src/**"]))
        future = time.monotonic() + 30
        cases = {
            "plan as str": (self.root, good.decode(), ["src/a.py"], future),
            "plan as bytearray": (self.root, bytearray(good), ["src/a.py"], future),
            "root as str": (str(self.root), good, ["src/a.py"], future),
            "root missing": (self.root / "none", good, ["src/a.py"], future),
            "root relative": (pathlib.Path("."), good, ["src/a.py"], future),
            "changed as str": (self.root, good, "src/a.py", future),
            "changed absolute": (self.root, good, ["/src/a.py"], future),
            "changed dotdot": (self.root, good, ["src/../a.py"], future),
            "changed dot": (self.root, good, ["./src/a.py"], future),
            "changed backslash": (self.root, good, ["src\\a.py"], future),
            "changed empty path": (self.root, good, [""], future),
            "changed double slash": (self.root, good, ["src//a.py"], future),
            "changed trailing slash": (self.root, good, ["src/"], future),
            "changed not str": (self.root, good, [b"src/a.py"], future),
            "changed control": (self.root, good, ["src/a\n.py"], future),
            "changed too many": (self.root, good, [f"p/{i}" for i in range(5001)], future),
            "deadline nan": (self.root, good, ["src/a.py"], math.nan),
            "deadline inf": (self.root, good, ["src/a.py"], math.inf),
            "deadline bool": (self.root, good, ["src/a.py"], True),
            "deadline str": (self.root, good, ["src/a.py"], "soon"),
            "deadline none": (self.root, good, ["src/a.py"], None),
        }
        for label, args in cases.items():
            with self.subTest(label), mock.patch("subprocess.Popen") as popen:
                with self.assertRaises(ValueError):
                    self.run_checks(*args)
                popen.assert_not_called()
        self.assertEqual(list(self.out.iterdir()), [])

    # -- blocked prerequisites ----------------------------------------
    def test_missing_prerequisites_are_blocked_never_passed(self):
        missing = "/nonexistent-aops-fast-checks"
        not_exec = self.tools / "plain"
        not_exec.write_text("x")
        script = self.tools / "script-bin"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        wrong_arch = self.tools / "other-arch"
        elf_or_macho = (
            b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x01000007 if self.module["_host_cpu"]() == "arm64" else 0x0100000C)
            if sys.platform == "darwin"
            else b"\x7fELF\x02\x01\x01\x00" + b"\0" * 8 + struct.pack("<HH", 2, 183 if self.module["_host_cpu"]() == "x86_64" else 62)
        )
        wrong_arch.write_bytes(elf_or_macho + b"\0" * 64)
        wrong_arch.chmod(0o755)
        foreign = self.tools / "foreign-os"
        foreign.write_bytes(
            (b"\x7fELF\x02\x01\x01\x00" + b"\0" * 8 + struct.pack("<HH", 2, 62))
            if sys.platform == "darwin"
            else (b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x01000007))
            + b"\0" * 64
        )
        foreign.chmod(0o755)
        lean = self.tool("lean")
        bazel = self.tool("bazel")
        hundred_x = self.tools / "bin100"
        hundred_x.mkdir()
        hundred_x_prog = hundred_x / "100x"
        hundred_x_prog.write_text(TOOL % PY)
        hundred_x_prog.chmod(0o755)
        cases = [
            ("program_missing", "test", [missing, "x"]),
            ("program_missing", "test", [str(self.tools)]),
            ("program_not_executable", "test", [str(not_exec)]),
            ("no_workspace", "rattle", [bazel, "build", "--nofetch", "//a:b"]),
            ("no_ledger", "100x", [str(hundred_x_prog), "proof"]),
            ("input_missing", "lean", [lean, str(self.root / "Absent.lean")]),
            ("input_missing", "lean", [lean, f"--root={self.root}/nope", str(self.tools / "Present.lean")]),
            ("not_machine_code", "native", [str(script)]),
            ("incompatible_architecture", "native", [str(wrong_arch)]),
        ]
        (self.tools / "Present.lean").write_text("x")
        for reason, kind, argv in cases:
            with self.subTest(reason, argv=argv[0]):
                check = {"id": "c", "kind": kind, "covers": ["src/**"], "argv": argv, "claim": "c"}
                result = self.run_plan([check], ["src/a.py"])
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["checks"][0]["status"], "blocked")
                self.assertEqual(result["checks"][0]["reason"], reason)
                self.assertIsNone(result["checks"][0]["exit_code"])
        with self.subTest("foreign os"):
            check = {"id": "c", "kind": "native", "covers": ["src/**"], "argv": [str(foreign)], "claim": "c"}
            result = self.run_plan([check], ["src/a.py"])
            self.assertEqual(result["checks"][0]["reason"], "incompatible_architecture")
        for name in ("lean", "bazel", "bin100"):
            self.assertFalse((self.tools / (name + ".called")).exists())

    def test_symlink_to_a_shell_is_refused_at_run_time(self):
        link = self.tools / "harmless"
        link.symlink_to("/bin/sh")
        check = {"id": "c", "kind": "test", "covers": ["src/**"], "argv": [str(link)], "claim": "c"}
        result = self.run_plan([check], ["src/a.py"])
        self.assertEqual(result["checks"][0]["reason"], "program_refused")
        self.assertEqual(result["status"], "blocked")

    # -- exit handling ------------------------------------------------
    def test_failures_dominate_passes_and_keep_exit_codes(self):
        checks = [
            self.probe_check("a-pass", ["src/**"]),
            self.probe_check("b-fail", ["src/**"], "exit", 3),
            self.probe_check("c-signal", ["src/**"], "kill"),
        ]
        result = self.run_plan(checks, ["src/a.py"])
        by_id = self.by_id(result)
        self.assertEqual(result["status"], "failed")
        self.assertEqual((by_id["a-pass"]["status"], by_id["a-pass"]["exit_code"]), ("passed", 0))
        self.assertEqual(
            (by_id["b-fail"]["status"], by_id["b-fail"]["exit_code"], by_id["b-fail"]["reason"]),
            ("failed", 3, "nonzero_exit"),
        )
        self.assertEqual(
            (by_id["c-signal"]["status"], by_id["c-signal"]["exit_code"], by_id["c-signal"]["reason"]),
            ("failed", -9, "signal"),
        )

    def test_a_failure_in_one_check_does_not_hide_uncovered_files(self):
        result = self.run_plan([self.probe_check("f", ["src/**"], "exit", 1)], ["src/a.py", "other.txt"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["uncovered"], ["other.txt"])

    def test_unexpected_error_in_a_check_is_a_failure_not_a_pass(self):
        real = os.stat

        def boom(path, *args, **kwargs):
            if path == PY:
                raise RuntimeError("unexpected")
            return real(path, *args, **kwargs)

        with mock.patch("os.stat", side_effect=boom):
            result = self.run_plan([self.probe_check("x", ["src/**"])], ["src/a.py"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["checks"][0]["reason"], "internal_error")
        self.assertNotIn("unexpected", json.dumps(result))

    # -- tool shapes dispatch with the right arguments ----------------
    def test_lean_dispatch_and_sorry_is_not_a_pass(self):
        lean = self.tool("lean")
        source = self.tools / "Proof.lean"
        source.write_text("theorem t : True := trivial\n")
        check = {"id": "lean-proof", "kind": "lean", "covers": ["proofs/*.lean"],
                 "argv": [lean, "--json", str(source)], "claim": "t holds"}
        result = self.run_plan([check], ["proofs/a.lean"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(self.called("lean"), {"argv": ["--json", str(source)], "cwd": str(self.root)})
        self.assertIn("axioms", result["checks"][0]["proof_limit"])
        for text in ("warning: declaration uses 'sorry'\n", "warning: declaration uses `sorry`\n"):
            with self.subTest(text):
                self.tool("lean", output="x" * 100000 + text)
                result = self.run_plan([check], ["proofs/a.lean"])
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["checks"][0]["reason"], "sorry_reported")
                self.assertEqual(result["checks"][0]["exit_code"], 0)

    def test_lean_failure_status_is_reported(self):
        lean = self.tool("lean", exit_code=1)
        source = self.tools / "Proof.lean"
        source.write_text("x")
        check = {"id": "l", "kind": "lean", "covers": ["p/*"], "argv": [lean, str(source)], "claim": "c"}
        result = self.run_plan([check], ["p/a"])
        self.assertEqual((result["status"], result["checks"][0]["exit_code"]), ("failed", 1))

    def test_rattle_runs_bazel_build_in_checkout_with_fetching_off(self):
        bazel = self.tool("bazel")
        (self.root / "MODULE.bazel").write_text("")
        argv = [bazel, "build", "--config=ci", "--jobs=2", "--nofetch", "//rattle:core", "//rattle/x:bin"]
        check = {"id": "rattle-build", "kind": "rattle", "covers": ["rattle/**"], "argv": argv, "claim": "builds"}
        result = self.run_plan([check], ["rattle/core.rs"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(self.called("bazel"), {"argv": argv[1:], "cwd": str(self.root)})
        self.assertIn("not a proof", result["checks"][0]["proof_limit"])

    def test_rattle_propagates_failed_compiled_test(self):
        bazel = self.tool("bazel", exit_code=3)
        (self.root / "MODULE.bazel").touch()
        argv = [bazel, "test", "--nofetch", "//tests/runner/stack:stack_test"]
        check = {"id": "stack", "kind": "rattle", "covers": ["stack/**"], "argv": argv, "claim": "Stack order"}
        result = self.run_plan([check], ["stack/src/lib.rt"])
        self.assertEqual(self.called("bazel")["argv"], argv[1:])
        self.assertEqual((result["status"], result["checks"][0]["exit_code"]), ("failed", 3))

    def test_native_runs_prebuilt_machine_code_on_this_host(self):
        binary = os.path.realpath(sys.executable)
        check = {"id": "native", "kind": "native", "covers": ["src/**"], "argv": [binary, "-c", "raise SystemExit(5)"],
                 "claim": "binary works"}
        result = self.run_plan([check], ["src/a.py"])
        self.assertEqual(result["checks"][0]["status"], "failed")
        self.assertEqual(result["checks"][0]["exit_code"], 5)
        check["argv"] = [binary, "-c", "pass"]
        result = self.run_plan([check], ["src/a.py"])
        self.assertEqual((result["status"], result["checks"][0]["exit_code"]), ("passed", 0))
        self.assertIn("matches the checked-out source", result["checks"][0]["proof_limit"])

    def test_100x_inspects_only_matching_files_without_executing_ledger_commands(self):
        (self.root / "verify").mkdir()
        (self.root / "verify" / "ledger.tsv").write_text("")
        hundred = self.tools / "bin"
        hundred.mkdir()
        prog = hundred / "100x"
        prog.write_text(TOOL % PY)
        prog.chmod(0o755)
        check = {"id": "h", "kind": "100x", "covers": ["bin/*"], "argv": [str(prog), "proof"],
                 "claim": "ledger row holds"}
        result = self.run_plan([check], ["bin/aops"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(
            json.loads((hundred / "100x.called").read_text()),
            {"argv": ["proof", "./bin/aops"], "cwd": str(self.root)},
        )
        self.assertIn("Read-only evidence", result["checks"][0]["proof_limit"])

    # -- environment and evidence -------------------------------------
    def test_unrelated_credentials_do_not_reach_checks(self):
        with mock.patch.dict(os.environ, {"AOPS_TEST_SECRET": "tok-123", "PATH": os.environ.get("PATH", "")}):
            result = self.run_plan([self.probe_check("e", ["src/**"], "env")], ["src/a.py"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual((self.out / "e.env").read_text(), f"False|{self.root}|1")

    def test_result_carries_no_output_paths_commands_or_environment(self):
        canary_arg = "ARG-CANARY-77"
        check = self.probe_check("quiet", ["src/**"], "noisy", canary_arg)
        with mock.patch.dict(os.environ, {"AOPS_TEST_SECRET": "ENV-CANARY-77"}):
            result = self.run_plan([check], ["src/a.py"])
        self.assertEqual(result["status"], "passed")
        dumped = json.dumps(result)
        for canary in ("STDOUT-CANARY-77", "STDERR-CANARY-77", canary_arg, "ENV-CANARY-77",
                       str(self.root), str(self.out), str(self.probe), PY, "AOPS_TEST_SECRET"):
            self.assertNotIn(canary, dumped)

    def test_stray_children_of_a_finished_check_are_stopped(self):
        result = self.run_plan([self.probe_check("s", ["src/**"], "stray")], ["src/a.py"])
        self.assertEqual(result["status"], "passed")
        child = int((self.out / "s.child").read_text())
        self.assertTrue(gone_within(child, 3))

    # -- deadline and parallelism -------------------------------------
    def test_deadline_stops_running_groups_and_skips_queued_checks(self):
        checks = [self.probe_check(i, ["src/**"], "hang") for i in ("a", "b", "c")]
        started = time.monotonic()
        result = self.run_checks(self.root, self.plan(*checks), ["src/x.py"], started + 1.0)
        wall = time.monotonic() - started
        self.assertLess(wall, 6.0)
        self.assertEqual(result["status"], "timeout")
        by_id = self.by_id(result)
        for ident in ("a", "b"):
            self.assertEqual((by_id[ident]["status"], by_id[ident]["reason"]), ("timeout", "deadline_exceeded"))
            self.assertIsNone(by_id[ident]["exit_code"])
            self.assertTrue(by_id[ident]["reaped"])
            self.assertTrue(gone_within(int((self.out / (ident + ".child")).read_text()), 3))
        self.assertEqual((by_id["c"]["status"], by_id["c"]["reason"]), ("timeout", "deadline_before_start"))
        self.assertFalse(self.ran("c"))

    def test_expired_deadline_starts_nothing(self):
        with mock.patch("subprocess.Popen") as popen:
            result = self.run_checks(
                self.root, self.plan(self.probe_check("x", ["src/**"])), ["src/a.py"], time.monotonic() - 1
            )
        popen.assert_not_called()
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["checks"][0]["reason"], "deadline_before_start")

    def test_timeout_outranks_blocked_but_not_failed(self):
        slow = self.probe_check("slow", ["src/**"], "hang")
        blocked = {"id": "gone", "kind": "test", "covers": ["src/**"], "argv": ["/nonexistent-aops"], "claim": "c"}
        failing = self.probe_check("fail", ["src/**"], "exit", 1)
        result = self.run_plan([slow, blocked], ["src/a.py"], seconds=0.8)
        self.assertEqual(result["status"], "timeout")
        result = self.run_plan([slow, blocked, failing], ["src/a.py"], seconds=0.8)
        self.assertEqual(result["status"], "failed")

    def test_interrupt_propagates_and_leaves_no_running_group(self):
        checks = [self.probe_check(i, ["src/**"], "hang") for i in ("a", "b")]
        started = time.monotonic()
        with mock.patch("concurrent.futures.Future.result", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_plan(checks, ["src/a.py"], seconds=60)
        self.assertLess(time.monotonic() - started, 15)
        for child in self.out.glob("*.child"):
            self.assertTrue(gone_within(int(child.read_text()), 3))

    def test_at_most_two_checks_run_at_once(self):
        checks = [self.probe_check(f"c{i}", ["src/**"], "conc") for i in range(5)]
        result = self.run_plan(checks, ["src/a.py"])
        self.assertEqual(result["status"], "passed")
        seen = [int((self.out / f"c{i}.seen").read_text()) for i in range(5)]
        self.assertEqual(max(seen), 2)


if __name__ == "__main__":
    unittest.main()
