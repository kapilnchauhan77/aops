"""Portable optional AOPS local tools. Setup is explicit and never runs project code."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
HOME = Path(os.environ.get("AOPS_HOME", Path.home() / ".agent-ops")).expanduser() / "toolkit"
DATA = HOME / "data"
PY = HOME / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
NPM = HOME / "npm" / "node_modules"
NODE = shutil.which("node") or "node"
SYSTEM = sys.executable
CHROME = next(
    (
        p
        for p in (
            Path(shutil.which("chrome") or "/nonexistent"),
            Path(shutil.which("google-chrome") or "/nonexistent"),
            Path(shutil.which("chromium") or "/nonexistent"),
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
        )
        if p.is_file()
    ),
    None,
)
IMP = next(
    (
        p
        for p in (
            Path(shutil.which("impeccable") or "/nonexistent"),
            Path.home() / ".impeccable/bin/0.1.46/impeccable",
        )
        if p.is_file()
    ),
    None,
)
HF = NPM / "hyperframes/bin/hyperframes.mjs"
COPY = DATA / "taste/copy-lint.mjs"
CHECKLIST = DATA / "gstack/checklist.md"
WEBTEST = DATA / "webapp-testing/SKILL.md"
DOC = {".pptx", ".pdf", ".docx", ".xlsx", ".html", ".htm", ".txt", ".md", ".csv", ".json"}
HTML = {".html", ".htm"}
TOPICS = {
    "general": "Regression checks",
    "data": "SQL & Data Safety",
    "race": "Race Conditions & Concurrency",
    "ai": "LLM Output Trust Boundary",
    "python": "Shell Injection",
    "enum": "Enum & Value",
    "async": "Async/Sync Mixing",
    "dates": "Time Window Safety",
    "tests": "Timing-Dependent Tests",
    "types": "Type Coercion",
    "ui": "View/Frontend",
    "ci": "Distribution & CI/CD",
}
CATALOG = {
    "design": "Impeccable + Taste Skill | inspect local HTML and website copy",
    "ui": "Playwright + axe-core | responsive checks and optional screenshots",
    "webtest": "Anthropic Skills | local Playwright webapp testing instructions",
    "leads": "Scrapling | extract unverified business contacts from saved HTML",
    "read": "Microsoft MarkItDown | read local Office files, PDFs and HTML as Markdown",
    "docs": "Context7 MCP | online lookup using only an explicit public query",
    "review": "gstack | focused, read-only review checklist by topic",
    "logs": "Headroom | summarize local text logs without changing originals",
    "video": "HyperFrames | lint or render trusted local HTML compositions",
}


def file(value, extensions=None, mb=32):
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"Expected a local file: {value}")
    if extensions and path.suffix.lower() not in extensions:
        raise ValueError("Supported file types: " + ", ".join(sorted(extensions)))
    if path.stat().st_size > mb * 1024 * 1024:
        raise ValueError(f"Limit is {mb} MiB per file")
    return path


def run(argv, *, timeout=90, stream=False, stdin=None):
    argv = [str(x) for x in argv]
    env = dict(
        os.environ,
        DO_NOT_TRACK="1",
        HYPERFRAMES_NO_TELEMETRY="1",
        HYPERFRAMES_BROWSER_PATH=str(CHROME or ""),
        PLAYWRIGHT_BROWSERS_PATH=str(HOME / "playwright-browsers"),
        AOPS_HOME=str(HOME.parent),
        HYPERFRAMES_NO_CAPTURE_DOTENV="1",
        HYPERFRAMES_NO_UPDATE_CHECK="1",
        NO_COLOR="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    for key in ("NODE_OPTIONS", "NODE_PATH", "PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)
    exe = Path(argv[0])
    if not exe.is_file() and shutil.which(argv[0]) is None:
        raise ValueError(f"Missing local executable {argv[0]}. Run aops tools doctor.")
    return subprocess.run(
        argv,
        stdin=stdin if stdin is not None else subprocess.DEVNULL,
        env=env,
        capture_output=not stream,
        timeout=timeout,
        text=True,
    )


def parsed(cmd, ok):
    res = run(cmd)
    if res.returncode not in ok:
        raise ValueError(f"{Path(str(cmd[0])).name} failed ({res.returncode}): " + res.stderr[:240])
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Expected machine-readable output from {cmd[0]}") from exc


def design(args):
    target = file(args.file, HTML, 8)
    if not IMP or not COPY.is_file():
        raise ValueError(
            "Design needs system Impeccable 0.1.46 and toolkit/data/taste/copy-lint.mjs. Run setup design."
        )
    checks = parsed([IMP, "detect", "--json", "--no-config", target], (0, 1, 2))
    taste = parsed([NODE, COPY, "--json", target], (0, 1))
    files = taste.get("files") if isinstance(taste, dict) else None
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        raise ValueError("Unexpected detector output.")
    findings = files[0].get("findings")
    for rows in (checks, findings):
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Unexpected detector output.")
    result = {
        "file": str(target),
        "impeccable_count": len(checks),
        "taste_count": len(findings),
        "impeccable": checks
        if args.full
        else [{k: f.get(k) for k in ("antipattern", "line", "severity", "name")} for f in checks[:20]],
        "taste": findings
        if args.full
        else [{k: f.get(k) for k in ("id", "sev", "count", "msg")} for f in findings[:20]],
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(
        any(f.get("severity") in ("error", "warning") for f in checks)
        or any(f.get("sev") in ("WARN", "FAIL") for f in findings)
    )


def ui(args):
    target = args.target
    if target.startswith(("https://", "http://")):
        u = urlsplit(target)
        if not u.hostname or u.username or u.password:
            raise ValueError("Use an explicit HTTP(S) URL without credentials.")
    else:
        target = file(target, HTML, 10).as_uri()
    try:
        widths = list(dict.fromkeys(map(int, args.widths.split(","))))
    except ValueError as exc:
        raise ValueError("Widths must be comma-separated integers.") from exc
    if len(widths) > 8 or not widths or not all(280 <= w <= 2560 for w in widths):
        raise ValueError("Use up to eight widths between 280 and 2560.")
    shots = str(Path(args.shots).expanduser().resolve()) if args.shots else ""
    interp = playwright_python()
    if not interp:
        raise ValueError(
            "Playwright is missing. Use the system installation or run aops tools setup playwright npm."
        )
    return run(
        [
            interp,
            "-I",
            "-B",
            ROOT / "browser.py",
            target,
            ",".join(map(str, widths)),
            shots,
            "yes" if args.external else "no",
        ],
        stream=True,
        timeout=60 + 80 * len(widths),
    ).returncode


def playwright_python():
    for interp in (PY, SYSTEM):
        if (
            Path(interp).is_file()
            and run([interp, "-I", "-B", "-c", "import playwright.sync_api"]).returncode == 0
        ):
            return interp
    return None


def review(args):
    if not CHECKLIST.is_file():
        raise ValueError("Review checklist missing. Run setup review.")
    source = CHECKLIST.read_text().split("## Sideways sweep")[0]
    items = re.split(r"^#### ", source, flags=re.M)[1:]
    general = re.findall(r"^[1-4]\. \*\*.+$", source.partition("## Review Categories")[0], re.M)
    if len(general) == 4:
        items.append("Regression checks\n" + "\n".join(general))
    else:
        fallback = next((v for v in items if v.startswith("Completeness Gaps")), None)
        if fallback:
            items.append("Regression checks\n" + fallback)
    print("gstack review prompts. Use only relevant checks. Verify any finding against the actual change.")
    for topic in dict.fromkeys(args.topics):
        block = next((v for v in items if v.startswith(TOPICS[topic])), None)
        if not block:
            raise ValueError(f"Missing checklist section: {topic}")
        print("\n" + block.split("\n### ")[0].strip())


def video(args):
    path = Path(args.project).expanduser().resolve()
    if path.is_dir():
        file(path / "index.html", HTML, 12)
    else:
        file(path, HTML, 12)
    if args.action == "lint":
        if args.output:
            raise ValueError("--output only applies to render")
        return run([NODE, HF, "lint", path, "--json"], stream=True, timeout=120).returncode
    if not path.is_dir() or not args.output:
        raise ValueError("Use render PROJECT_DIR --output NEW_FILE.mp4")
    target = Path(args.output).expanduser().absolute()
    if (
        target.suffix.lower() != ".mp4"
        or target.exists()
        or target.is_symlink()
        or not target.parent.is_dir()
    ):
        raise ValueError("Choose a new .mp4 file under an existing directory.")
    report = parsed([NODE, HF, "lint", path, "--json"], (0, 1))
    if report.get("ok") is not True:
        print(json.dumps(report, indent=2))
        return 1
    result = run(
        [
            NODE,
            HF,
            "render",
            path,
            "--output",
            target,
            "--quality",
            args.quality,
            "--fps",
            str(args.fps),
            "--workers",
            "1",
            "--refuse-outside-files",
        ],
        stream=True,
        timeout=3600,
    )
    if not result.returncode and (not target.is_file() or not target.stat().st_size):
        raise ValueError("HyperFrames returned without a video file.")
    return result.returncode


def doctor():
    py_ok = PY.is_file()
    statuses = {
        "design": bool(IMP and COPY.is_file() and Path(NODE).is_file()),
        "ui": bool(playwright_python()) and (NPM / "axe-core/axe.min.js").is_file(),
        "webtest": WEBTEST.is_file() and (WEBTEST.parent / "scripts/with_server.py").is_file(),
        "leads": py_ok,
        "read": py_ok,
        "docs": (ROOT / "context7.py").is_file(),
        "review": CHECKLIST.is_file(),
        "logs": py_ok and any((HOME / "venv").glob("lib/python*/site-packages/headroom")),
        "video": Path(NODE).is_file()
        and HF.is_file()
        and CHROME is not None
        and bool(shutil.which("ffmpeg") and shutil.which("ffprobe")),
    }
    for key, module in [("read", "markitdown"), ("leads", "scrapling"), ("logs", "headroom")]:
        if statuses[key]:
            interp = PY
            mod = module.split(".")[0]
            statuses[key] = (
                run(
                    [
                        interp,
                        "-I",
                        "-B",
                        "-c",
                        f"import importlib.util; assert importlib.util.find_spec({mod!r})",
                    ]
                ).returncode
                == 0
            )
    print("Local prerequisites only. Context7 requires a live connection for queries.")
    for k in CATALOG:
        print(f"{k:10} {'available' if statuses[k] else 'missing dependency'}")
    return int(not all(statuses.values()))


def setup(args):
    """Install only requested pinned integrations; this command may use the network."""
    if "AOPS_DEPTH" in os.environ or "AOPS_ROLE" in os.environ:
        raise ValueError("Setup is parent-only and cannot run from a routed task.")
    groups = set(args.groups or ["all"])
    allowed = {"python", "native", "npm", "playwright", "design", "review", "webtest"}
    if "all" in groups:
        groups = allowed
    unknown = groups - allowed
    if unknown:
        raise ValueError("Unknown setup group: " + ", ".join(sorted(unknown)))
    HOME.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    if groups & {"python", "native", "playwright"}:
        import venv

        uv = shutil.which("uv")
        if not PY.is_file():
            if uv:
                res = run([uv, "venv", "--python", "3.12", HOME / "venv"], timeout=300, stream=True)
                if res.returncode:
                    return res.returncode
            else:
                venv.EnvBuilder(with_pip=True).create(HOME / "venv")
        manifests = []
        if "python" in groups:
            manifests.append((ROOT / "requirements.txt", True, False))
        if "native" in groups:
            manifests.append((ROOT / "native.in", True, True))
        for manifest, hashes, no_deps in manifests:
            cmd = [uv, "pip", "install", "--python", PY] if uv else [PY, "-I", "-m", "pip", "install"]
            if hashes:
                cmd.append("--require-hashes")
            if no_deps:
                cmd.append("--no-deps")
            cmd += ["--only-binary", ":all:", "-r", manifest]
            res = run(cmd, timeout=1800, stream=True)
            if res.returncode:
                return res.returncode
        if "playwright" in groups:
            cmd = (
                [uv, "pip", "install", "--python", PY, "playwright==1.58.0"]
                if uv
                else [PY, "-I", "-m", "pip", "install", "playwright==1.58.0"]
            )
            res = run(cmd, timeout=1800, stream=True)
            if res.returncode:
                return res.returncode
            if not CHROME:
                res = run([PY, "-I", "-m", "playwright", "install", "chromium"], timeout=1800, stream=True)
                if res.returncode:
                    return res.returncode
    if "npm" in groups:
        if not shutil.which("npm"):
            raise ValueError("npm is required for setup npm.")
        target = HOME / "npm"
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "npm/package.json", target / "package.json")
        shutil.copyfile(ROOT / "npm/package-lock.json", target / "package-lock.json")
        res = run(
            ["npm", "ci", "--ignore-scripts", "--prefix", target, "--cache", HOME / "npm-cache"],
            timeout=1800,
            stream=True,
        )
        if res.returncode:
            return res.returncode
    repos = {
        "design": (
            "https://github.com/leonxlnx/taste-skill.git",
            "952435f63acece7d2fcb4b4d3c1786c1c43603e0",
            ("skills/taste-skill/scripts/copy-lint.mjs", "taste/copy-lint.mjs"),
        ),
        "review": (
            "https://github.com/garrytan/gstack.git",
            "f1f2864c8d2a7c80a115edd58c04e8fde48f1249",
            ("review/checklist.md", "gstack/checklist.md"),
        ),
        "webtest": (
            "https://github.com/anthropics/skills.git",
            "c82f95bc9d46711013adb11f692bcd915f559ce0",
            ("skills/webapp-testing/SKILL.md", "webapp-testing/SKILL.md"),
        ),
    }
    for group in sorted(groups & repos.keys()):
        url, commit, mapping = repos[group]
        files = [mapping]
        if group == "webtest":
            files.append(
                ("skills/webapp-testing/scripts/with_server.py", "webapp-testing/scripts/with_server.py")
            )
        with tempfile.TemporaryDirectory(dir=HOME) as checkout:
            git = ["git", "-C", checkout, "-c", "core.hooksPath=/dev/null"]
            for command in (["init", "--quiet"], ["fetch", "--quiet", "--depth=1", "--no-tags", url, commit]):
                result = run(git + command, timeout=300, stream=True)
                if result.returncode:
                    return result.returncode
            for src, dst in files:
                blob = run(git + ["show", commit + ":" + src])
                if blob.returncode or not blob.stdout.strip():
                    raise ValueError(f"Pinned setup source is missing {src}.")
                dest = DATA / dst
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(blob.stdout, encoding="utf-8")
    print("Setup completed for: " + ", ".join(sorted(groups)))
    return 0


def parser():
    p = argparse.ArgumentParser(
        prog="kit.py",
        description="Optional local tools for AOPS. Keep private material out of online queries.",
    )
    subs = p.add_subparsers(dest="cmd")
    subs.add_parser("list", help="List tools and their purpose")
    subs.add_parser("doctor", help="Check local dependencies without network requests")
    s = subs.add_parser("setup", help="Explicitly install pinned tool dependencies")
    s.add_argument(
        "groups", nargs="*", help="all, python, native, npm, playwright, design, review or webtest"
    )
    for key, description in CATALOG.items():
        c = subs.add_parser(key, help=description, description=description)
        if key == "design":
            c.add_argument("file")
            c.add_argument("--full", action="store_true")
        elif key == "ui":
            c.add_argument("target")
            c.add_argument("--widths", default="320,390,768,1440")
            c.add_argument("--shots")
            c.add_argument("--external", action="store_true")
        elif key == "leads":
            c.add_argument("pages", nargs="+")
        elif key == "read":
            c.add_argument("file", help="Local " + ", ".join(sorted(DOC)))
        elif key == "docs":
            c.add_argument("library")
            c.add_argument("question")
        elif key == "logs":
            c.add_argument("file", help="UTF-8 log file or - for stdin")
        elif key == "review":
            c.add_argument("topics", nargs="+", choices=list(TOPICS))
        elif key == "video":
            c.add_argument("action", choices=["lint", "render"])
            c.add_argument("project")
            c.add_argument("--output")
            c.add_argument("--quality", choices=["draft", "standard", "high"], default="draft")
            c.add_argument("--fps", type=int, choices=[24, 25, 30, 50, 60], default=30)
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if os.environ.get("AOPS_ROLE") == "review":
        raise ValueError("Independent reviewers can only use supplied review materials.")
    if ("AOPS_DEPTH" in os.environ or "AOPS_ROLE" in os.environ) and (
        os.environ.get("AOPS_ROLE") != "build" or os.environ.get("AOPS_ACCESS") not in ("read", "write")
    ):
        raise ValueError("Missing routed task role or access level.")
    if os.environ.get("AOPS_ACCESS") == "read" and (
        getattr(args, "shots", None) or getattr(args, "action", None) == "render" or args.cmd == "setup"
    ):
        raise ValueError("Screenshots, renders and setup require task write access.")
    if args.cmd in (None, "list"):
        for name, description in CATALOG.items():
            print(f"{name:10} {description}")
        print("Use aops tools COMMAND --help for options.")
        return 0
    if args.cmd == "doctor":
        return doctor()
    if args.cmd == "setup":
        return setup(args)
    if args.cmd == "design":
        return design(args)
    if args.cmd == "ui":
        return ui(args)
    if args.cmd == "review":
        return review(args)
    if args.cmd == "webtest":
        if not WEBTEST.is_file():
            raise ValueError("Webtest instructions missing. Run setup webtest.")
        print("Local skill:", WEBTEST)
        print(WEBTEST.read_text())
        return 0
    if args.cmd == "video":
        return video(args)
    if args.cmd == "docs":
        return run(
            [SYSTEM, "-I", "-B", ROOT / "context7.py", args.library, args.question], stream=True
        ).returncode
    if args.cmd == "logs":
        source = "-" if args.file == "-" else file(args.file, mb=8)
        return run(
            [PY, "-I", "-B", ROOT / "logs.py", source],
            stream=True,
            stdin=sys.stdin if source == "-" else None,
        ).returncode
    if args.cmd == "leads" and len(args.pages) > 40:
        raise ValueError("Supply at most 40 saved pages per run.")
    inputs = [file(v, HTML, 5) for v in args.pages] if args.cmd == "leads" else [file(args.file, DOC, 32)]
    return run(
        [PY, "-I", "-B", ROOT / "documents.py", args.cmd, *inputs], stream=True, timeout=120
    ).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as err:
        print("kit.py:", err, file=sys.stderr)
        sys.exit(2)
