#!/usr/bin/env python3
"""Exercise the rendered helper against mutable configuration fixtures."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

HELPER = Path(__file__).with_name("herdr_config.py")


class ConfigMergeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "config"

    def merge(self, kind, desired, previous=(), ok=True):
        result = subprocess.run([sys.executable, str(HELPER), kind, str(self.path), json.dumps(desired), json.dumps(previous)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result

    def test_core_retains_comments_and_other_settings(self):
        self.path.write_text('# User preference\nhistory_mb = 12\nrestore_screen = true\n# Shell comment\nshell = ["old", "-l"]\n')
        self.merge("core", {"shell": ["/store/recover"]})
        self.assertEqual(tomllib.loads(self.path.read_text()), {"history_mb": 12, "restore_screen": True, "shell": ["/store/recover"]})
        self.assertIn("# User preference", self.path.read_text())
        self.assertIn("# Shell comment", self.path.read_text())

    def test_core_disable_removes_only_recorded_fields(self):
        self.path.write_text('shell = ["managed"]\nhistory_mb = 12\n')
        self.merge("core", {}, ["shell"])
        self.assertEqual(tomllib.loads(self.path.read_text()), {"history_mb": 12})

    def test_program_runs_preserve_presentation_and_other_programs(self):
        original = {"shells": ["custom"], "programs": {"claude": {"name": "Mine", "run": ["old"], "color": "red"}, "other": {"run": ["custom"]}}}
        original["programs"]["agy"] = {"run": ["agy"]}
        self.path.write_text(json.dumps(original))
        runs = {tool: ["flakelab", "sessions", "--here", tool] for tool in ("claude", "codex", "agy")}
        self.merge("programs", runs, ["claude", "codex", "agy"])
        result = json.loads(self.path.read_text())
        self.assertEqual(result["shells"], original["shells"])
        self.assertEqual(result["programs"]["other"], original["programs"]["other"])
        self.assertEqual(result["programs"]["claude"]["name"], "Mine")
        self.assertEqual(result["programs"]["claude"]["color"], "red")
        for tool, command in runs.items():
            self.assertEqual(result["programs"][tool]["run"], command)
        self.merge("programs", {}, list(runs))
        result = json.loads(self.path.read_text())
        self.assertEqual(result, {"shells": ["custom"], "programs": {"claude": {"name": "Mine", "color": "red"}, "other": {"run": ["custom"]}}})

    def test_unmanaged_noop_does_not_create_file_or_parse_user_content(self):
        self.merge("core", {})
        self.assertFalse(self.path.exists())
        self.path.write_text("not parseable user text")
        self.merge("programs", {})
        self.assertEqual(self.path.read_text(), "not parseable user text")

    def test_corrupt_input_is_not_replaced(self):
        for kind, text in [("core", "shell = ["), ("programs", '{"programs":')]:
            with self.subTest(kind=kind):
                self.path.write_text(text)
                self.merge(kind, {"shell": ["recover"]} if kind == "core" else {"claude": ["run"]}, ok=False)
                self.assertEqual(self.path.read_text(), text)
                self.assertEqual(list(self.root.glob(".flakelab-*")), [])

    def test_mutable_symlink_and_mode_survive(self):
        target = self.root / "real-config"
        target.write_text("history_mb = 9\n")
        target.chmod(0o640)
        self.path.symlink_to(target)
        self.merge("core", {"shell": ["recover"]})
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        self.assertEqual(tomllib.loads(target.read_text())["shell"], ["recover"])

    def test_store_link_is_refused(self):
        self.path.symlink_to("/nix/store/flakelab-test-readonly-config")
        result = self.merge("core", {"shell": ["recover"]}, ok=False)
        self.assertIn("Nix store link", result.stderr)
        self.assertTrue(self.path.is_symlink())

    def test_unchanged_render_keeps_inode(self):
        self.merge("core", {"shell": ["recover"]})
        old = self.path.stat()
        self.merge("core", {"shell": ["recover"]}, ["shell"])
        new = self.path.stat()
        self.assertEqual((old.st_ino, old.st_mtime_ns), (new.st_ino, new.st_mtime_ns))


if __name__ == "__main__":
    unittest.main()
