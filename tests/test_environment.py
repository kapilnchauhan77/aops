import json
import pathlib
import runpy
import tempfile
import unittest
from unittest import mock


MODULE = pathlib.Path(__file__).resolve().parents[1] / "aops_tools" / "environment.py"
ENV = runpy.run_path(str(MODULE))
inspect = ENV["inspect_repository"]
FIELDS = {"languages", "managers", "tools", "tests", "scripts", "configs", "warnings"}
NO_LINT = ENV["W_NO_LINT"]
NO_TESTS = ENV["W_NO_TESTS"]


class Repo(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = pathlib.Path(holder.name) / "repo"
        self.root.mkdir()
        self.outside = pathlib.Path(holder.name) / "outside"
        self.outside.mkdir()

    def write(self, name, text="", base=None):
        path = (base or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def inspect(self):
        return inspect(self.root)


class Inventory(Repo):
    def test_python_project(self):
        self.write("pyproject.toml", '[project]\nname = "x"\n[tool.ruff]\nline-length = 100\n[tool.mypy]\nstrict = true\n')
        self.write("requirements-dev.txt", "pytest>=8\n")
        self.write("uv.lock")
        self.write("app/main.py")
        self.write("tests/test_main.py")
        self.assertEqual(self.inspect(), {
            "languages": ["Python"], "managers": ["uv"], "tools": ["mypy", "ruff"],
            "tests": ["pytest"], "scripts": [],
            "configs": ["pyproject.toml", "requirements-dev.txt", "uv.lock"], "warnings": [],
        })

    def test_unittest_is_inferred_only_without_pytest(self):
        self.write("tests/test_a.py")
        self.write("ruff.toml")
        self.assertEqual(self.inspect()["tests"], ["unittest"])
        self.write("setup.cfg", "[tool:pytest]\naddopts = -q\n")
        self.assertEqual(self.inspect()["tests"], ["pytest"])

    def test_javascript_monorepo(self):
        self.write("package.json", json.dumps({
            "packageManager": "pnpm@9.1.0",
            "scripts": {"lint": "eslint .", "test": "node --test", "deploy": "x", "test:unit": "y"},
            "devDependencies": {"eslint": "^9", "typescript": "^5"},
        }))
        self.write("pnpm-lock.yaml")
        self.write("packages/web/package.json", json.dumps({
            "scripts": {"typecheck": "tsc", "format:check": "prettier -c ."},
            "devDependencies": {"vitest": "^2", "@playwright/test": "^1"},
        }))
        self.write("packages/web/src/index.tsx")
        self.write("packages/web/.prettierrc.json")
        self.write("eslint.config.mjs")
        self.write("tsconfig.json")
        self.assertEqual(self.inspect(), {
            "languages": ["JavaScript", "TypeScript"], "managers": ["pnpm"],
            "tools": ["eslint", "prettier", "tsc"],
            "tests": ["node-test", "playwright", "vitest"],
            "scripts": ["format:check", "lint", "test", "test:unit", "typecheck"],
            "configs": [
                "eslint.config.mjs", "package.json", "packages/web/.prettierrc.json",
                "packages/web/package.json", "pnpm-lock.yaml", "tsconfig.json",
            ],
            "warnings": [],
        })

    def test_package_json_alone_defaults_to_npm(self):
        self.write("package.json", "{}")
        result = self.inspect()
        self.assertEqual((result["managers"], result["languages"]), (["npm"], ["JavaScript"]))

    def test_mixed_languages_and_toolchains(self):
        self.write("go.mod")
        self.write("cmd/main_test.go")
        self.write(".golangci.yml")
        self.write("rust/Cargo.toml")
        self.write("rust/clippy.toml")
        self.write("ruby/Gemfile", "gem 'rubocop-rails'\ngem \"rspec\"\n")
        self.write("native/a.cpp")
        self.write("native/b.h")
        self.write("scripts/run.sh")
        self.write("App/App.csproj")
        result = self.inspect()
        self.assertEqual(result["languages"], ["C", "C#", "C++", "Go", "Ruby", "Rust", "Shell"])
        self.assertEqual(result["managers"], ["bundler", "cargo", "dotnet", "go"])
        self.assertEqual(result["tools"], ["clippy", "golangci-lint", "rubocop"])
        self.assertEqual(result["tests"], ["cargo test", "go test", "rspec"])
        self.assertEqual(result["configs"], [
            ".golangci.yml", "go.mod", "ruby/Gemfile", "rust/Cargo.toml", "rust/clippy.toml",
        ])

    def test_extension_alone_does_not_imply_a_tool(self):
        self.write("a.py")
        self.write("b.js")
        self.write("c.ts")
        result = self.inspect()
        self.assertEqual(result["tools"], [])
        self.assertEqual(result["warnings"], sorted([NO_LINT, NO_TESTS]))

    def test_output_never_carries_values_or_secrets(self):
        canaries = ("SECRET-VALUE-123", "private-script", "left-pad", "alice@example.com", "TOKEN-XYZ")
        self.write("package.json", json.dumps({
            "scripts": {"lint": "echo SECRET-VALUE-123", "private-script": "x", "alice@example.com": "x"},
            "dependencies": {"left-pad": "1.0.0"},
            "author": "alice@example.com",
        }))
        self.write(".env", "TOKEN-XYZ=1")
        self.write(".npmrc", "//registry/:_authToken=TOKEN-XYZ")
        self.write("id_rsa", "TOKEN-XYZ")
        self.write("deploy.pem", "TOKEN-XYZ")
        self.write("secrets/prod.py", "TOKEN-XYZ")
        self.write("credentials.py", "TOKEN-XYZ")
        result = self.inspect()
        dumped = json.dumps(result)
        for text in (*canaries, str(self.root), ".env", ".npmrc", "id_rsa", "secrets", "credentials"):
            self.assertNotIn(text, dumped)
        self.assertEqual(result["scripts"], ["lint"])
        self.assertEqual(set(result), FIELDS)

    def test_nothing_from_the_project_runs(self):
        marker = self.outside / "ran"
        for name in ("conftest.py", "setup.py", "jest.config.js"):
            self.write(name, f"open({str(marker)!r}, 'w').write('x')\n")
        with mock.patch("subprocess.Popen", side_effect=AssertionError("started a process")):
            result = self.inspect()
        self.assertFalse(marker.exists())
        self.assertEqual(result["tests"], ["jest", "pytest"])


    @unittest.skipUnless(ENV["tomllib"], "requires the standard TOML reader")
    def test_inline_development_dependencies(self):
        self.write("pyproject.toml", '[project]\ndependencies = ["other"]\n'
                   '[project.optional-dependencies]\ndev = ["black", "pytest>=8"]\n'
                   '[dependency-groups]\nlint = ["ruff==0.9", {include-group = "base"}]')
        result = self.inspect()
        self.assertEqual(result["tools"], ["black", "ruff"])
        self.assertEqual(result["tests"], ["pytest"])


class Unsafe(Repo):
    def test_caches_vendored_hidden_and_symlinked_trees_are_ignored(self):
        for name in ("node_modules/pkg/package.json", "vendor/x/pyproject.toml", "dist/a.ts",
                     ".cache/eslint.config.js", ".venv/lib/a.py", "venv/b.py",
                     "mine/pyvenv.cfg", "mine/lib/c.py", "pkg.egg-info/d.py"):
            self.write(name)
        self.write("pyproject.toml", "[tool.ruff]\n", base=self.outside)
        self.write("outside.py", base=self.outside)
        self.write("real/package.json", "{}", base=self.outside)
        (self.root / "linked").symlink_to(self.outside, target_is_directory=True)
        (self.root / "package.json").symlink_to(self.outside / "real" / "package.json")
        (self.root / "link.py").symlink_to(self.outside / "outside.py")
        self.assertEqual(self.inspect(), {
            "languages": [], "managers": [], "tools": [], "tests": [], "scripts": [],
            "configs": [], "warnings": [ENV["W_EMPTY"]],
        })

    def test_malformed_manifest_is_reported_without_its_text(self):
        self.write("package.json", '{"scripts": SECRET-VALUE-123')
        result = self.inspect()
        self.assertIn(ENV["W_MALFORMED"], result["warnings"])
        self.assertNotIn("SECRET-VALUE-123", json.dumps(result))
        self.assertEqual(result["languages"], ["JavaScript"])
        self.write("package.json", "[1, 2]")
        self.assertIn(ENV["W_MALFORMED"], self.inspect()["warnings"])

    @unittest.skipIf(ENV["tomllib"] is None, "needs tomllib")
    def test_invalid_toml_is_reported(self):
        self.write("pyproject.toml", "[tool.ruff\nx = ")
        self.assertIn(ENV["W_MALFORMED"], self.inspect()["warnings"])

    def test_oversized_manifest_is_skipped(self):
        self.write("pyproject.toml", "[tool.ruff]\n" + "#" * ENV["MAX_FILE"])
        result = self.inspect()
        self.assertIn(ENV["W_OVERSIZED"], result["warnings"])
        self.assertEqual((result["tools"], result["languages"]), ([], ["Python"]))

    def test_total_read_budget(self):
        for index in range(3):
            self.write(f"p{index}/package.json", '{"devDependencies": {"eslint": "1"}}')
        with mock.patch.dict(inspect.__globals__, MAX_BYTES=60):
            result = self.inspect()
        self.assertIn(ENV["W_LIMIT"], result["warnings"])

    def test_entry_and_depth_limits_warn(self):
        for index in range(6):
            self.write(f"f{index}.py")
        with mock.patch.dict(inspect.__globals__, MAX_ENTRIES=3):
            self.assertIn(ENV["W_LIMIT"], self.inspect()["warnings"])
        deep = "/".join("d" * (ENV["MAX_DEPTH"] + 2))
        self.write(f"{deep}/package.json", "{}")
        result = self.inspect()
        self.assertNotIn("JavaScript", result["languages"])
        self.assertIn(ENV["W_LIMIT"], result["warnings"])

    def test_config_list_is_capped(self):
        for index in range(4):
            self.write(f"p{index}/package.json", "{}")
        with mock.patch.dict(inspect.__globals__, MAX_CONFIGS=2):
            result = self.inspect()
        self.assertEqual(len(result["configs"]), 2)
        self.assertIn(ENV["W_LIMIT"], result["warnings"])

    def test_unusual_directory_names_keep_the_scan_but_omit_the_path(self):
        self.write("my project/package.json", "{}")
        result = self.inspect()
        self.assertEqual(result["languages"], ["JavaScript"])
        self.assertEqual(result["configs"], [])
        self.assertIn(ENV["W_PATH"], result["warnings"])
        self.assertNotIn("my project", json.dumps(result))

    def test_missing_root_and_file_root(self):
        for target in (self.root / "absent", self.write("file.txt")):
            with self.subTest(target=target.name):
                self.assertIn(ENV["W_ROOT"], inspect(target)["warnings"])

    def test_unreadable_directory_is_reported(self):
        self.write("a/b.py")
        with mock.patch("os.scandir", side_effect=PermissionError):
            self.assertIn(ENV["W_UNREADABLE"], self.inspect()["warnings"])


class Locks(Repo):
    def test_conflicting_locks_in_one_directory_warn(self):
        self.write("package-lock.json")
        self.write("yarn.lock")
        self.write("uv.lock")
        self.write("poetry.lock")
        result = self.inspect()
        self.assertEqual(result["warnings"].count(ENV["W_CONFLICT"]), 1)
        self.assertEqual(result["managers"], ["npm", "poetry", "uv", "yarn"])

    def test_different_locks_in_different_directories_do_not_warn(self):
        self.write("a/package-lock.json")
        self.write("b/yarn.lock")
        self.write("npm-shrinkwrap.json")
        self.write("package-lock.json")
        self.write("bun.lock")
        self.write("bun.lockb")
        warnings = self.inspect()["warnings"]
        self.assertIn(ENV["W_CONFLICT"], warnings)
        (self.root / "bun.lock").unlink()
        (self.root / "bun.lockb").unlink()
        self.assertNotIn(ENV["W_CONFLICT"], self.inspect()["warnings"])

    def test_result_is_stable_and_serializable(self):
        for name in ("z/package.json", "a/pyproject.toml", "m/go.mod", "eslint.config.js"):
            self.write(name, "{}" if name.endswith("json") else "")
        first = self.inspect()
        self.assertEqual(json.dumps(first), json.dumps(self.inspect()))
        for field in FIELDS:
            self.assertEqual(first[field], sorted(first[field]))


TOOL_FILES = {
    "ruff.toml": "ruff", ".ruff.toml": "ruff", "mypy.ini": "mypy", ".mypy.ini": "mypy",
    ".flake8": "flake8", "pyrightconfig.json": "pyright", ".pylintrc": "pylint",
    "pylintrc": "pylint", ".isort.cfg": "isort", ".pre-commit-config.yaml": "pre-commit",
    "eslint.config.js": "eslint", "eslint.config.ts": "eslint", ".eslintrc": "eslint",
    ".eslintrc.json": "eslint", ".eslintrc.cjs": "eslint", ".eslintrc.yml": "eslint",
    ".prettierrc": "prettier", ".prettierrc.yaml": "prettier", "prettier.config.mjs": "prettier",
    "biome.json": "biome", "biome.jsonc": "biome", "tsconfig.json": "tsc",
    ".stylelintrc": "stylelint", ".stylelintrc.json": "stylelint", "stylelint.config.js": "stylelint",
    ".golangci.yml": "golangci-lint", ".golangci.toml": "golangci-lint", "clippy.toml": "clippy",
    ".clippy.toml": "clippy", "rustfmt.toml": "rustfmt", ".rustfmt.toml": "rustfmt",
    ".rubocop.yml": "rubocop", ".shellcheckrc": "shellcheck", ".swiftlint.yml": "swiftlint",
    "phpstan.neon": "phpstan", "phpstan.neon.dist": "phpstan", "phpcs.xml": "phpcs",
    ".phpcs.xml.dist": "phpcs", "analysis_options.yaml": "dart-analyze",
    ".clang-format": "clang-format", ".clang-tidy": "clang-tidy",
}
TEST_FILES = {
    "pytest.ini": "pytest", "conftest.py": "pytest", "jest.config.ts": "jest",
    "jest.config.json": "jest", "vitest.config.mjs": "vitest", "playwright.config.ts": "playwright",
    "cypress.config.js": "cypress", ".mocharc.json": "mocha", ".mocharc.cjs": "mocha",
    "phpunit.xml": "phpunit", "phpunit.xml.dist": "phpunit", ".rspec": "rspec",
}
EXTENSIONS = {
    "a.py": "Python", "a.js": "JavaScript", "a.mjs": "JavaScript", "a.cjs": "JavaScript",
    "a.jsx": "JavaScript", "a.ts": "TypeScript", "a.tsx": "TypeScript", "a.mts": "TypeScript",
    "a.cts": "TypeScript", "a.go": "Go", "a.rs": "Rust", "a.rb": "Ruby", "a.java": "Java",
    "a.kt": "Kotlin", "a.kts": "Kotlin", "a.swift": "Swift", "a.c": "C", "a.h": "C",
    "a.cc": "C++", "a.cpp": "C++", "a.cxx": "C++", "a.hpp": "C++", "a.hh": "C++",
    "a.cs": "C#", "A.csproj": "C#", "A.sln": "C#", "a.sh": "Shell", "a.bash": "Shell",
    "a.zsh": "Shell", "a.php": "PHP", "a.dart": "Dart", "A.PY": "Python",
}
MANIFESTS = {
    "go.mod": ("Go", "go"), "Cargo.toml": ("Rust", "cargo"), "Gemfile": ("Ruby", "bundler"),
    "composer.json": ("PHP", "composer"), "pubspec.yaml": ("Dart", "pub"),
    "pom.xml": ("Java", "maven"), "build.gradle": ("Java", "gradle"),
    "build.gradle.kts": ("Kotlin", "gradle"), "Package.swift": ("Swift", "swift"),
    "Pipfile": ("Python", "pipenv"),
}
LOCKS = {
    "package-lock.json": "npm", "npm-shrinkwrap.json": "npm", "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn", "bun.lock": "bun", "bun.lockb": "bun", "uv.lock": "uv",
    "poetry.lock": "poetry", "pdm.lock": "pdm", "Pipfile.lock": "pipenv",
}
PLAIN_CONFIGS = ("Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock", "pubspec.lock",
                 "Package.resolved", "setup.py", "setup.cfg", "tox.ini", "requirements.txt",
                 "dev-requirements.txt", "requirements_test.txt")
SKIPPED = ("node_modules", "vendor", "third_party", "Pods", "Carthage", "bower_components",
           "dist", "build", "out", "target", "coverage", "htmlcov", "venv", "site-packages",
           "__pycache__", "DerivedData")
DEPENDENCIES = {
    "eslint": "eslint", "prettier": "prettier", "@biomejs/biome": "biome", "typescript": "tsc",
    "stylelint": "stylelint", "jest": "jest", "vitest": "vitest", "mocha": "mocha",
    "cypress": "cypress", "playwright": "playwright", "@playwright/test": "playwright",
}


class Tables(Repo):
    def each(self, mapping, build):
        original = self.root
        for key, expected in mapping.items():
            with self.subTest(key), tempfile.TemporaryDirectory() as folder:
                try:
                    self.root = pathlib.Path(folder)
                    build(key)
                    yield key, expected, self.inspect()
                finally:
                    self.root = original

    def test_config_files_name_their_tool_or_test_framework(self):
        for name, label, result in self.each({**TOOL_FILES, **TEST_FILES}, self.write):
            field = "tests" if name in TEST_FILES else "tools"
            self.assertEqual(result[field], [label])
            self.assertIn(name, result["configs"])

    def test_extensions(self):
        for name, language, result in self.each(EXTENSIONS, self.write):
            self.assertEqual(result["languages"], [language])
            self.assertEqual(result["configs"], [])

    def test_manifests(self):
        for name, (language, manager), result in self.each(MANIFESTS, self.write):
            self.assertEqual((result["languages"], result["managers"]), ([language], [manager]))
            self.assertEqual(result["configs"], [name])

    def test_lockfiles(self):
        for name, manager, result in self.each(LOCKS, self.write):
            self.assertEqual(result["managers"], [manager])
            self.assertEqual(result["configs"], [name])

    def test_plain_configs_are_listed(self):
        for name, _, result in self.each(dict.fromkeys(PLAIN_CONFIGS), self.write):
            self.assertEqual(result["configs"], [name])

    def test_skipped_directories(self):
        for name, _, result in self.each(dict.fromkeys(SKIPPED), lambda d: self.write(f"{d}/a.py")):
            self.assertEqual(result["languages"], [])

    def test_dependency_names(self):
        def declare(name):
            self.write("package.json", json.dumps({"devDependencies": {name: "1"}}))
        for name, label, result in self.each(DEPENDENCIES, declare):
            self.assertEqual(result["tests" if label in ("jest", "vitest", "mocha", "cypress", "playwright") else "tools"], [label])
        for key in ("dependencies", "peerDependencies", "optionalDependencies"):
            self.write("package.json", json.dumps({key: {"eslint": "1"}}))
            self.assertEqual(self.inspect()["tools"], ["eslint"])
        self.write("package.json", json.dumps({"eslintConfig": {}, "jest": {}}))
        result = self.inspect()
        self.assertEqual((result["tools"], result["tests"]), (["eslint"], ["jest"]))

    def test_package_manager_field(self):
        for manager in ("npm", "pnpm", "yarn", "bun"):
            self.write("package.json", json.dumps({"packageManager": f"{manager}@1.0.0"}))
            self.assertEqual(self.inspect()["managers"], [manager])
        self.write("package.json", json.dumps({"packageManager": "other@1"}))
        self.assertEqual(self.inspect()["managers"], ["npm"])

    def test_script_names_are_a_fixed_set(self):
        names = ("lint", "lint:fix", "test", "test:unit", "test:e2e", "test:integration", "test:ci",
                 "typecheck", "type-check", "tsc", "format", "format:check", "check", "build",
                 "verify", "ci", "coverage")
        self.write("package.json", json.dumps({"scripts": {**dict.fromkeys(names, "x"), "start": "x", "Lint": "x"}}))
        self.assertEqual(self.inspect()["scripts"], sorted(names))

    def test_python_sections_declarations_and_managers(self):
        for section, manager in (("poetry", "poetry"), ("uv", "uv"), ("pdm", "pdm")):
            self.write("pyproject.toml", f"[tool.{section}]\nx = 1\n")
            self.assertEqual(self.inspect()["managers"], [manager])
        self.write("pyproject.toml", "[tool.black]\n[tool.pylint.main]\n[tool.isort]\n[tool.pyright]\n[tool.pytest.ini_options]\n")
        result = self.inspect()
        self.assertEqual(result["tools"], ["black", "isort", "pylint", "pyright"])
        self.assertEqual((result["tests"], result["managers"]), (["pytest"], ["pip"]))
        self.write("setup.cfg", "[flake8]\n[mypy-foo]\n[isort]\n")
        self.write("pyproject.toml", "")
        self.assertEqual(self.inspect()["tools"], ["flake8", "isort", "mypy"])
        self.write("tox.ini", "[pytest]\n")
        self.assertEqual(self.inspect()["tests"], ["pytest"])
        self.write("requirements.txt", "# note\nblack==24\nflake8[x]\n'pyright'\npytest-cov\nruff_extra\n")
        self.write("setup.cfg", "")
        self.write("tox.ini", "")
        result = self.inspect()
        self.assertEqual(result["tools"], ["black", "flake8", "pyright"])
        self.assertEqual(result["tests"], [])

    def test_pip_is_only_the_fallback(self):
        self.write("requirements.txt")
        self.assertEqual(self.inspect()["managers"], ["pip"])
        self.write("uv.lock")
        self.assertEqual(self.inspect()["managers"], ["uv"])

    def test_pipfile_is_a_manager_and_is_read(self):
        self.write("Pipfile", '[dev-packages]\nblack = "*"\n')
        self.write("setup.py")
        result = self.inspect()
        self.assertEqual((result["managers"], result["tools"]), (["pipenv"], ["black"]))

    def test_typescript_follows_its_compiler(self):
        self.write("tsconfig.json")
        self.assertEqual(self.inspect()["languages"], ["TypeScript"])

    def test_gemfile_declarations(self):
        self.write("Gemfile", "gem 'rspec-core'\n# gem 'rubocop'\ngem 'rails'\n")
        result = self.inspect()
        self.assertEqual((result["tools"], result["tests"]), ([], ["rspec"]))


class Limits(Repo):
    def test_read_size_boundary(self):
        limit = ENV["MAX_FILE"]
        body = '{"devDependencies": {"eslint": "1"}}'
        self.write("package.json", body + " " * (limit - len(body)))
        result = self.inspect()
        self.assertEqual(result["tools"], ["eslint"])
        self.assertNotIn(ENV["W_OVERSIZED"], result["warnings"])
        self.write("package.json", body + " " * (limit - len(body) + 1))
        self.assertIn(ENV["W_OVERSIZED"], self.inspect()["warnings"])

    def test_read_budget_allows_the_first_read(self):
        self.write("package.json", '{"devDependencies": {"eslint": "1"}}')
        with mock.patch.dict(inspect.__globals__, MAX_BYTES=1):
            result = self.inspect()
        self.assertEqual(result["tools"], ["eslint"])
        self.assertNotIn(ENV["W_LIMIT"], result["warnings"])

    def test_entry_limit_is_exact(self):
        for index in range(3):
            self.write(f"f{index}.py")
        with mock.patch.dict(inspect.__globals__, MAX_ENTRIES=3):
            self.assertNotIn(ENV["W_LIMIT"], self.inspect()["warnings"])
        self.write("f3.py")
        with mock.patch.dict(inspect.__globals__, MAX_ENTRIES=3):
            self.assertIn(ENV["W_LIMIT"], self.inspect()["warnings"])

    def test_invalid_utf8_manifest_is_still_read(self):
        (self.root / "pyproject.toml").write_bytes(b"[tool.ruff]\n# \xff\xfe\n")
        self.assertEqual(self.inspect()["tools"], ["ruff"])

    def test_read_refuses_a_symlink(self):
        target = self.write("real.json", "{}", base=self.outside)
        link = self.root / "package.json"
        link.symlink_to(target)
        found = ENV["Found"]()
        self.assertIsNone(ENV["read"](link, found))
        self.assertIn(ENV["W_UNREADABLE"], found.warnings)


if __name__ == "__main__":
    unittest.main()
