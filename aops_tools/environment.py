"""Read-only inventory of a repository's languages, package managers, checks and tests.

Never runs, imports or installs anything from the project. It lists directory entries,
reads a few bounded manifests and reports fixed labels, never their contents.
"""
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None


MAX_DEPTH = 6
MAX_ENTRIES = 20000
MAX_FILE = 256 * 1024
MAX_BYTES = 16 * 1024 * 1024
MAX_CONFIGS = 200

W_ROOT = "The repository root could not be read."
W_LIMIT = "The scan stopped at its size limit, so the inventory may be incomplete."
W_UNREADABLE = "Some directories or files could not be read."
W_MALFORMED = "A manifest could not be parsed and was skipped."
W_OVERSIZED = "A manifest was larger than the read limit and was skipped."
W_CONFLICT = "Conflicting package manager lockfiles were found in one directory."
W_PATH = "Some configuration paths were omitted because of unusual characters."
W_EMPTY = "No supported source files or manifests were found."
W_NO_TESTS = "No test framework or test files were detected."
W_NO_LINT = "No lint, format or type check configuration was detected."

EXTENSIONS = {
    ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript",
    ".cts": "TypeScript", ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".java": "Java",
    ".kt": "Kotlin", ".kts": "Kotlin", ".swift": "Swift", ".c": "C", ".h": "C",
    ".cc": "C++", ".cpp": "C++", ".cxx": "C++", ".hpp": "C++", ".hh": "C++",
    ".cs": "C#", ".csproj": "C#", ".sln": "C#", ".sh": "Shell", ".bash": "Shell",
    ".zsh": "Shell", ".php": "PHP", ".dart": "Dart",
}
MANIFESTS = {
    "go.mod": ("Go", "go"), "Cargo.toml": ("Rust", "cargo"), "Gemfile": ("Ruby", "bundler"),
    "composer.json": ("PHP", "composer"), "pubspec.yaml": ("Dart", "pub"),
    "pom.xml": ("Java", "maven"), "build.gradle": ("Java", "gradle"),
    "build.gradle.kts": ("Kotlin", "gradle"), "Package.swift": ("Swift", "swift"),
    "Pipfile": ("Python", "pipenv"),
}
JS_LOCKS = {
    "package-lock.json": "npm", "npm-shrinkwrap.json": "npm", "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn", "bun.lock": "bun", "bun.lockb": "bun",
}
PY_LOCKS = {"uv.lock": "uv", "poetry.lock": "poetry", "pdm.lock": "pdm", "Pipfile.lock": "pipenv"}
OTHER_LOCKS = {"Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock", "pubspec.lock", "Package.resolved"}
PY_MANIFESTS = {"pyproject.toml", "setup.py", "setup.cfg"}
JS_MANAGERS = {"npm", "pnpm", "yarn", "bun"}
PY_MANAGERS = {"uv", "poetry", "pdm", "pipenv", "pip"}
CONFIG_NAMES = {*MANIFESTS, *JS_LOCKS, *PY_LOCKS, *OTHER_LOCKS, *PY_MANIFESTS, "package.json", "tox.ini"}
READ_NAMES = {"package.json", "pyproject.toml", "setup.cfg", "tox.ini", "Pipfile", "Gemfile"}
REQUIREMENTS = re.compile(r"[\w.-]*requirements[\w.-]*\.txt", re.ASCII)

TEST_IDS = {"pytest", "jest", "vitest", "mocha", "cypress", "playwright", "rspec", "phpunit"}
FILE_RULES = [(re.compile(pattern, re.ASCII), label) for pattern, label in (
    (r"ruff\.toml|\.ruff\.toml", "ruff"),
    (r"mypy\.ini|\.mypy\.ini", "mypy"),
    (r"\.flake8", "flake8"),
    (r"pyrightconfig\.json", "pyright"),
    (r"\.?pylintrc", "pylint"),
    (r"\.isort\.cfg", "isort"),
    (r"\.pre-commit-config\.yaml", "pre-commit"),
    (r"eslint\.config\.[cm]?[jt]s|\.eslintrc(?:\.(?:json|ya?ml|[cm]?js))?", "eslint"),
    (r"\.prettierrc(?:\.(?:json|json5|ya?ml|toml|[cm]?js))?|prettier\.config\.[cm]?[jt]s", "prettier"),
    (r"biome\.jsonc?", "biome"),
    (r"tsconfig\.json", "tsc"),
    (r"\.stylelintrc(?:\.\w+)?|stylelint\.config\.[cm]?js", "stylelint"),
    (r"\.golangci\.(?:ya?ml|toml|json)", "golangci-lint"),
    (r"\.?clippy\.toml", "clippy"),
    (r"\.?rustfmt\.toml", "rustfmt"),
    (r"\.rubocop\.yml", "rubocop"),
    (r"\.shellcheckrc", "shellcheck"),
    (r"\.swiftlint\.yml", "swiftlint"),
    (r"phpstan\.neon(?:\.dist)?", "phpstan"),
    (r"\.?phpcs\.xml(?:\.dist)?", "phpcs"),
    (r"analysis_options\.yaml", "dart-analyze"),
    (r"\.clang-format", "clang-format"),
    (r"\.clang-tidy", "clang-tidy"),
    (r"pytest\.ini|conftest\.py", "pytest"),
    (r"jest\.config\.(?:[cm]?[jt]s|json)", "jest"),
    (r"vitest\.config\.[cm]?[jt]s", "vitest"),
    (r"playwright\.config\.[cm]?[jt]s", "playwright"),
    (r"cypress\.config\.[cm]?[jt]s", "cypress"),
    (r"\.mocharc(?:\.(?:json|ya?ml|[cm]?js))?", "mocha"),
    (r"phpunit\.xml(?:\.dist)?", "phpunit"),
    (r"\.rspec", "rspec"),
)]

DEPS = {
    "eslint": "eslint", "eslintConfig": "eslint", "prettier": "prettier",
    "@biomejs/biome": "biome", "typescript": "tsc", "stylelint": "stylelint",
    "jest": "jest", "vitest": "vitest", "mocha": "mocha", "cypress": "cypress",
    "playwright": "playwright", "@playwright/test": "playwright",
}
DEP_KEYS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
SCRIPT_NAMES = {
    "lint", "lint:fix", "test", "test:unit", "test:e2e", "test:integration", "test:ci",
    "typecheck", "type-check", "tsc", "format", "format:check", "check", "build",
    "verify", "ci", "coverage",
}
PY_DECLARED = re.compile(
    r"(?im)^[ \t]*[\"']?(ruff|mypy|black|flake8|pyright|pylint|isort|pytest)(?![\w.-])")
TOML_SECTIONS = re.compile(
    r"(?m)^\[tool\.(ruff|mypy|black|pyright|pylint|isort|pytest|poetry|uv|pdm)(?=[.\]])")
INI_SECTIONS = re.compile(r"(?m)^\[(?:tool:)?(flake8|mypy|isort|pytest)(?=[\]-])")
GEM_DECLARED = re.compile(r"(?m)^[ \t]*gem[ \t]+[\"'](rspec|rubocop)(?:-[\w-]+)?[\"']")

SKIP_DIRS = {
    "node_modules", "vendor", "third_party", "Pods", "Carthage", "bower_components",
    "dist", "build", "out", "target", "coverage", "htmlcov", "venv", "site-packages",
    "__pycache__", "DerivedData",
}
SECRET = re.compile(
    r"(?i)^\.env|\.(?:pem|key|p12|pfx|jks|keystore)$|^id_(?:rsa|dsa|ecdsa|ed25519)"
    r"|secret|credential|passw(?:or)?d|^\.(?:npmrc|pypirc|netrc)$")
SAFE_PATH = re.compile(r"[\w.+-]+(?:/[\w.+-]+)*", re.ASCII)


class Found:
    def __init__(self):
        self.languages, self.managers, self.tools, self.tests = set(), set(), set(), set()
        self.scripts, self.configs, self.warnings = set(), set(), set()
        self.py_manifest = self.js_manifest = self.py_tests = False
        self.bytes_read = 0

    def warn(self, message):
        self.warnings.add(message)

    def label(self, name):
        (self.tests if name in TEST_IDS else self.tools).add(name)

    def config(self, rel, name):
        path = f"{rel}/{name}" if rel else name
        if not SAFE_PATH.fullmatch(path):
            self.warn(W_PATH)
        elif len(self.configs) >= MAX_CONFIGS:
            self.warn(W_LIMIT)
        else:
            self.configs.add(path)

    def result(self):
        if self.py_manifest and not self.managers & PY_MANAGERS:
            self.managers.add("pip")
        if self.js_manifest and not self.managers & JS_MANAGERS:
            self.managers.add("npm")
        if self.py_tests and "pytest" not in self.tests:
            self.tests.add("unittest")
        if "tsc" in self.tools:
            self.languages.add("TypeScript")
        if not self.languages:
            self.warn(W_EMPTY)
        else:
            if not self.tests:
                self.warn(W_NO_TESTS)
            if not self.tools:
                self.warn(W_NO_LINT)
        return {
            "languages": sorted(self.languages), "managers": sorted(self.managers),
            "tools": sorted(self.tools), "tests": sorted(self.tests),
            "scripts": sorted(self.scripts), "configs": sorted(self.configs),
            "warnings": sorted(self.warnings),
        }


def walk(root, found):
    """Yield (relative directory, file names) in a fixed order within the size limits."""
    seen = 0
    pending = [("", 0)]
    while pending:
        rel, depth = pending.pop()
        try:
            with os.scandir(root / rel) as listing:
                entries = list(islice(listing, MAX_ENTRIES - seen + 1))
                if len(entries) + seen > MAX_ENTRIES:
                    found.warn(W_LIMIT)
                    return
                entries.sort(key=lambda entry: entry.name)
        except OSError:
            found.warn(W_UNREADABLE)
            continue
        files, dirs = [], []
        for entry in entries:
            seen += 1
            if entry.is_symlink() or SECRET.search(entry.name):
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name.startswith(".") or entry.name in SKIP_DIRS or entry.name.endswith(".egg-info"):
                    continue
                if depth >= MAX_DEPTH:
                    found.warn(W_LIMIT)
                else:
                    dirs.append(entry.name)
            elif entry.is_file(follow_symlinks=False):
                files.append(entry.name)
        if "pyvenv.cfg" in files:
            continue
        yield rel, files
        pending.extend((f"{rel}/{name}" if rel else name, depth + 1) for name in reversed(dirs))


def read(path, found):
    if found.bytes_read >= MAX_BYTES:
        found.warn(W_LIMIT)
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            data = stream.read(MAX_FILE + 1)
    except OSError:
        found.warn(W_UNREADABLE)
        return None
    found.bytes_read += len(data)
    if len(data) > MAX_FILE:
        found.warn(W_OVERSIZED)
        return None
    return data.decode("utf-8", "replace")


def read_package(text, found):
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        found.warn(W_MALFORMED)
        return
    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        found.scripts.update(name for name in scripts if name in SCRIPT_NAMES)
        if isinstance(scripts.get("test"), str) and "node --test" in scripts["test"]:
            found.tests.add("node-test")
    names = set(data)
    for key in DEP_KEYS:
        if isinstance(data.get(key), dict):
            names.update(data[key])
    for name in names & DEPS.keys():
        found.label(DEPS[name])
    manager = data.get("packageManager")
    manager = manager.split("@")[0] if isinstance(manager, str) else None
    if manager in JS_MANAGERS:
        found.managers.add(manager)


def read_python(name, text, found):
    sections = None
    if name == "pyproject.toml":
        sections = TOML_SECTIONS
        if tomllib is not None:
            try:
                data = tomllib.loads(text)
                groups = data.get("dependency-groups", {})
                project = data.get("project", {})
                if isinstance(project, dict) and isinstance(groups, dict):
                    optional = project.get("optional-dependencies", {})
                    packages = [project.get("dependencies", []), *groups.values()]
                    if isinstance(optional, dict):
                        packages.extend(optional.values())
                    for entries in packages:
                        if isinstance(entries, list):
                            for entry in entries:
                                match = PY_DECLARED.match(entry) if isinstance(entry, str) else None
                                if match:
                                    found.label(match[1].lower())
            except (ValueError, RecursionError):
                found.warn(W_MALFORMED)
    elif name in ("setup.cfg", "tox.ini"):
        sections = INI_SECTIONS
    for section in sections.findall(text) if sections else ():
        if section in ("poetry", "uv", "pdm"):
            found.managers.add(section)
        else:
            found.label(section)
    for declared in PY_DECLARED.findall(text):
        found.label(declared.lower())


def read_directory(root, rel, names, found):
    js_locks, py_locks = set(), set()
    for name in names:
        extension = os.path.splitext(name)[1].lower()
        label = next((label for pattern, label in FILE_RULES if pattern.fullmatch(name)), None)
        is_requirements = bool(REQUIREMENTS.fullmatch(name))
        if EXTENSIONS.get(extension):
            found.languages.add(EXTENSIONS[extension])
        if extension in (".csproj", ".sln"):
            found.managers.add("dotnet")
        if label or name in CONFIG_NAMES or is_requirements:
            found.config(rel, name)
        if label:
            found.label(label)
        if name in MANIFESTS:
            found.languages.add(MANIFESTS[name][0])
            found.managers.add(MANIFESTS[name][1])
        if name == "Cargo.toml":
            found.tests.add("cargo test")
        if name.endswith("_test.go"):
            found.tests.add("go test")
        if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")):
            found.py_tests = True
        if name in JS_LOCKS:
            js_locks.add(JS_LOCKS[name])
        if name in PY_LOCKS:
            py_locks.add(PY_LOCKS[name])
        if name == "package.json":
            found.js_manifest = True
            found.languages.add("JavaScript")
        if name in PY_MANIFESTS or is_requirements:
            found.py_manifest = True
            found.languages.add("Python")
        if name in READ_NAMES or is_requirements:
            text = read(root / rel / name, found)
            if text is None:
                continue
            if name == "package.json":
                read_package(text, found)
            elif name == "Gemfile":
                for gem in GEM_DECLARED.findall(text):
                    found.label(gem)
            else:
                read_python(name, text, found)
    found.managers.update(js_locks | py_locks)
    if len(js_locks) > 1 or len(py_locks) > 1:
        found.warn(W_CONFLICT)


def inspect_repository(root):
    root = Path(root)
    found = Found()
    if root.is_symlink() or not root.is_dir():
        found.warn(W_ROOT)
    else:
        for rel, names in walk(root, found):
            read_directory(root, rel, names, found)
    return found.result()
