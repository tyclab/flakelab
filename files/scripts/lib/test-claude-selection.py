#!/usr/bin/env python3
"""lib/claude_selection.py: the statusline's model and effort per session, and nothing else."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import claude_selection as selection  # noqa: E402

SID = "a9bf94d0-5e28-4f53-9de3-12ea67da2c84"
OTHER = "b9bf94d0-5e28-4f53-9de3-12ea67da2c84"
# Claude 2.1.332's statusline input, its private fields included.
PAYLOAD = {"session_id": SID, "version": "2.1.332", "model": {"id": "claude-fable-5-2", "display_name": "Fable 5.2"},
           "effort": {"level": "xhigh"}, "workspace": {"current_dir": "/private/project"},
           "transcript_path": "/private/transcript.jsonl", "rate_limits": {"private": "unused"}}


class SelectionTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="claude-selection-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.home)], check=False))
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, session=SID):
        return self.home / ".local/state/flakelab/claude-selection" / f"{session}.json"

    def test_the_current_selection_is_kept_and_follows_a_change(self):
        self.assertEqual(selection.read(SID), ("", ""))
        self.assertTrue(selection.capture(PAYLOAD))
        self.assertEqual(selection.read(SID), ("claude-fable-5-2", "xhigh"))
        self.assertTrue(selection.capture({**PAYLOAD, "model": {"id": "claude-opus-5-5[1m]"}, "effort": {"level": "high"}}))
        self.assertEqual(selection.read(SID), ("claude-opus-5-5[1m]", "high"))

    def test_only_model_and_effort_are_stored_privately(self):
        selection.capture(PAYLOAD)
        path = self.record()
        self.assertEqual(json.loads(path.read_text()), {"model": "claude-fable-5-2", "effort": "xhigh"})
        self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), [path.name])

    def test_a_model_without_an_effort_level(self):
        self.assertTrue(selection.capture({key: value for key, value in PAYLOAD.items() if key != "effort"}))
        self.assertEqual(selection.read(SID), ("claude-fable-5-2", ""))

    def test_managed_session_keeps_only_the_private_launch_record_pointer(self):
        with mock.patch.dict(os.environ, {"FLAKELAB_CLAUDE_CONTEXT": "/private/launch.json"}):
            selection.capture(PAYLOAD)
        self.assertEqual(json.loads(self.record().read_text())["launch_context"], "/private/launch.json")
        selection.capture(PAYLOAD)
        self.assertNotIn("launch_context", json.loads(self.record().read_text()))

    def test_what_names_no_valid_selection_is_not_recorded(self):
        for payload in ([], {**PAYLOAD, "session_id": "../outside"}, {**PAYLOAD, "session_id": SID.upper()},
                        {**PAYLOAD, "model": {"id": "--dangerously-skip-permissions"}},
                        {**PAYLOAD, "model": {"id": "opus\nother"}}, {**PAYLOAD, "model": "opus"},
                        {**PAYLOAD, "effort": {"level": "turbo"}}):
            with self.subTest(payload=payload):
                self.assertFalse(selection.capture(payload))
        self.assertFalse((self.home / ".local/state/flakelab/claude-selection").exists())

    def test_a_damaged_record_reads_as_unknown(self):
        selection.capture(PAYLOAD)
        for text in ("not json", '{"model": "-x", "effort": "high"}', '{"model": "opus", "effort": "turbo"}', "[]"):
            with self.subTest(text=text):
                self.record().write_text(text)
                self.assertEqual(selection.read(SID), ("", ""))

    def test_a_new_session_prunes_records_older_than_claudes_retention(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude/settings.json").write_text('{"cleanupPeriodDays": 7}')
        selection.capture({**PAYLOAD, "session_id": OTHER})
        stale = time.time() - 8 * 86400
        os.utime(self.record(OTHER), (stale, stale))
        selection.capture(PAYLOAD)
        self.assertEqual((self.record(OTHER).exists(), selection.read(SID)[0]), (False, "claude-fable-5-2"))

    def test_the_command_line_reads_and_the_statusline_captures(self):
        env = {**os.environ, "HOME": str(self.home)}
        script = str(HERE / "claude_selection.py")
        captured = subprocess.run([sys.executable, script], input=json.dumps(PAYLOAD), text=True, env=env,
                                  capture_output=True)
        broken = subprocess.run([sys.executable, script], input="{", text=True, env=env, capture_output=True)
        read = subprocess.run([sys.executable, script, "read", SID], text=True, env=env, capture_output=True)
        self.assertEqual((captured.returncode, captured.stdout, broken.returncode, broken.stderr, read.stdout),
                         (0, "", 0, "", "claude-fable-5-2\x1fxhigh\n"))


if __name__ == "__main__":
    unittest.main()
