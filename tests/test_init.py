import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILES = ("operators.yaml", "routing.yaml")


def example(name):
    return (ROOT / "examples" / name).read_bytes()


def write_edited_config(path, name):
    contents = b"# Local edit\n" + example(name)
    path.write_bytes(contents)
    path.chmod(0o600)
    return contents


class InitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.registry = self.home / "registry"
        self.work = self.home / "standalone"
        self.work.mkdir()
        self.script = self.work / "aops"
        shutil.copyfile(ROOT / "bin/aops", self.script)

    def cli(self, *args, code=0, registry=None):
        env = dict(HOME=str(self.home), PATH=str(self.work),
                   AOPS_HOME=str(registry or self.registry))
        result = subprocess.run([sys.executable, self.script, *args], cwd=self.work,
                                env=env, capture_output=True, text=True, timeout=15,
                                umask=0)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        self.assertNotIn("invalid choice", result.stderr)

    def test_init_creates_private_config_from_standalone_script(self):
        self.cli("init")
        self.assertEqual(stat.S_IMODE(self.registry.stat().st_mode), 0o700)
        for name in CONFIG_FILES:
            with self.subTest(name=name):
                path = self.registry / name
                mode = path.lstat().st_mode
                self.assertTrue(stat.S_ISREG(mode))
                self.assertEqual(stat.S_IMODE(mode), 0o600)
                self.assertEqual(path.read_bytes(), example(name))

        operators = (self.registry / "operators.yaml").read_bytes()
        self.assertRegex(operators, rb"(?m)^auto_discover: false$")
        for operator in (b"codex", b"claude"):
            self.assertRegex(operators, rb"(?m)^  " + operator + rb":\n(?:    .*\n)*?    enabled: false$")
        self.cli("validate")

    def test_enabling_an_operator_keeps_registry_private(self):
        self.cli("init")
        mock_cli = self.work / "codex"
        mock_cli.write_text("#!/bin/sh\nexit 0\n")
        mock_cli.chmod(0o700)
        self.cli("operator", "enable", "codex")
        operators = self.registry / "operators.yaml"
        self.assertEqual(stat.S_IMODE(operators.stat().st_mode), 0o600)
        self.assertIn("auto_discover: false", operators.read_text())

    def test_new_registry_skips_discovery_and_legacy_registry_keeps_it(self):
        self.cli("init")
        with patch.dict(os.environ, {"HOME": str(self.home), "AOPS_HOME": str(self.registry)}, clear=True):
            module = runpy.run_path(str(self.script))
            reg = module["Registry"]()
            auto = module["auto_discover"]
            task = reg.task("quick-lookup")
            probe = unittest.mock.Mock(return_value=(reg, [], None))
            with patch.dict(auto.__globals__, read_state=lambda: {}, discover=probe):
                auto(reg, *task, None, None, None, None, [], False)
                probe.assert_not_called()
                del reg.ops_doc["auto_discover"]
                auto(reg, *task, None, None, None, None, [], False)
                probe.assert_called_once()

    def test_reinit_preserves_both_edited_files(self):
        self.registry.mkdir(mode=0o700)
        edited = {name: write_edited_config(self.registry / name, name) for name in CONFIG_FILES}

        self.cli("init")

        for name, contents in edited.items():
            self.assertEqual((self.registry / name).read_bytes(), contents)

    def test_init_refuses_either_partial_pair(self):
        for present, missing in (CONFIG_FILES, CONFIG_FILES[::-1]):
            with self.subTest(present=present):
                registry = self.home / present.removesuffix(".yaml")
                registry.mkdir(mode=0o700)
                path = registry / present
                contents = write_edited_config(path, present)

                self.cli("init", code=2, registry=registry)

                self.assertEqual(path.read_bytes(), contents)
                self.assertFalse(os.path.lexists(registry / missing))

    def test_init_refuses_links_in_complete_pairs(self):
        for linked, regular in (CONFIG_FILES, CONFIG_FILES[::-1]):
            for link_type in ("symbolic", "hard"):
                with self.subTest(linked=linked, link_type=link_type):
                    registry = self.home / f"{link_type}-{linked}"
                    registry.mkdir(mode=0o700)
                    path = registry / linked
                    peer = registry / regular
                    target = self.home / f"target-{registry.name}"
                    target_contents = write_edited_config(target, linked)
                    peer_contents = write_edited_config(peer, regular)
                    if link_type == "symbolic":
                        path.symlink_to(target)
                    else:
                        path.hardlink_to(target)

                    self.cli("init", code=2, registry=registry)

                    self.assertEqual(path.is_symlink(), link_type == "symbolic")
                    self.assertTrue(path.samefile(target))
                    self.assertEqual(target.read_bytes(), target_contents)
                    self.assertEqual(peer.read_bytes(), peer_contents)

    def test_init_refuses_broken_symlinks_without_creating_either_file(self):
        for linked, missing in (CONFIG_FILES, CONFIG_FILES[::-1]):
            with self.subTest(linked=linked):
                registry = self.home / linked.removesuffix(".yaml")
                registry.mkdir(mode=0o700)
                path = registry / linked
                target = self.home / f"missing-{linked}"
                path.symlink_to(target)

                self.cli("init", code=2, registry=registry)

                self.assertEqual(path.readlink(), target)
                self.assertFalse(os.path.lexists(target))
                self.assertFalse(os.path.lexists(registry / missing))
