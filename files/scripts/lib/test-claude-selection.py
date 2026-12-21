#!/usr/bin/env python3
"""Native 2.1.332 statusline shape (h9r/fys), with no conversation content."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import claude_selection as selection


SID = "a9bf94d0-5e28-4f53-9de3-12ea67da2c84"
NEXT = "b9bf94d0-5e28-4f53-9de3-12ea67da2c84"
BOOT = "c9bf94d0-5e28-4f53-9de3-12ea67da2c84"
PAYLOAD = {"session_id": SID, "version": "2.1.332",
           "model": {"id": "claude-fable-5-2", "display_name": "Fable 5.2"},
           "effort": {"level": "xhigh"}, "context_window": {"current_usage": None},
           "workspace": {"current_dir": "/private/project"}, "rate_limits": {"private": "unused"}}


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.proc = self.home / "proc"
        machine = self.home / "machine-id"
        machine.write_text("a" * 32)
        boot = self.proc / "sys/kernel/random/boot_id"
        boot.parent.mkdir(parents=True)
        boot.write_text(BOOT)
        self.native = {"pid": 123, "procStart": "456", "sessionId": SID, "version": "2.1.332"}
        self.process(124, 123, "/bin/sh")
        self.process(123, 1, str(self.home / ".local/share/claude/versions/2.1.332"))
        self.registry = self.home / ".claude/sessions/123.json"
        self.registry.parent.mkdir(parents=True)
        self.registry.write_text(json.dumps(self.native))
        for name, value in (("HOME", self.home), ("PROC", self.proc), ("MACHINE", machine)):
            mock = patch.object(selection, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(selection.os, "getppid", return_value=124)
        mock.start()
        self.addCleanup(mock.stop)

    def process(self, pid, ppid, executable):
        process = self.proc / str(pid)
        process.mkdir(parents=True)
        (process / "stat").write_text(f"{pid} (native name) S {ppid} " + "0 " * 17 + "456 0\n")
        (process / "exe").symlink_to(executable)

    def test_blank_start_and_current_changes_without_an_assistant(self):
        self.assertEqual(selection.read(SID), {})
        self.assertTrue(selection.capture(PAYLOAD))
        initial = selection.read(SID, self.native)
        self.assertEqual((initial["model"], initial["effort"]), ("claude-fable-5-2", "xhigh"))
        changed = {**PAYLOAD, "model": {"id": "claude-opus-5-5"}, "effort": {"level": "high"}}
        self.assertTrue(selection.capture(changed))
        current = selection.read(SID, self.native)
        self.assertEqual((current["model"], current["effort"]), ("claude-opus-5-5", "high"))
        self.assertFalse((self.home / ".claude/projects").exists())

    def test_allowlist_private_atomic_file_and_null_effort(self):
        payload = {key: value for key, value in PAYLOAD.items() if key != "effort"}
        with patch.object(selection.os, "replace", wraps=os.replace) as replace:
            self.assertTrue(selection.capture(payload))
        replace.assert_called_once()
        path = selection._path(SID)
        data = json.loads(path.read_text())
        self.assertEqual(set(data), {"session", "model", "effort", "version", "native", "observed_at"})
        self.assertIsNone(data["effort"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertNotIn("private", path.read_text())

    def test_recovery_reads_previous_process_but_live_reader_rejects_it(self):
        selection.capture(PAYLOAD)
        self.assertEqual(selection.read(SID)["model"], "claude-fable-5-2")
        for field, value in (("pid", 125), ("procStart", "457"), ("version", "2.1.333")):
            self.assertEqual(selection.read(SID, {**self.native, field: value}), {})
        (self.proc / "sys/kernel/random/boot_id").write_text(NEXT)
        self.assertEqual(selection.read(SID, self.native), {})
        self.assertEqual(selection.read(SID)["effort"], "xhigh")

    def test_resume_same_pid_uses_new_registry_uuid_and_rejects_old_callback(self):
        self.registry.write_text(json.dumps({**self.native, "sessionId": NEXT}))
        self.assertFalse(selection.capture(PAYLOAD))
        self.assertTrue(selection.capture({**PAYLOAD, "session_id": NEXT}))
        self.assertEqual(selection.read(SID), {})
        self.assertEqual(selection.read(NEXT, {**self.native, "sessionId": NEXT})["model"], "claude-fable-5-2")
        self.assertFalse(selection.capture({**PAYLOAD, "session_id": "../outside"}))

    def test_stale_identity_and_changed_identity_during_write_do_not_publish(self):
        self.registry.write_text(json.dumps({**self.native, "procStart": "455"}))
        self.assertFalse(selection.capture(PAYLOAD))
        identity = {"pid": 123, "procStart": "456", "boot": BOOT}
        with patch.object(selection, "_native_ancestor", side_effect=[identity, None]):
            self.assertFalse(selection.capture(PAYLOAD))
        self.assertEqual(list(selection._path(SID).parent.iterdir()), [])

    def test_read_lists_each_selection_a_save_restores(self):
        import contextlib
        import io
        self.assertTrue(selection.capture(PAYLOAD))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(selection.main(["read", SID, NEXT, "not-a-session"]), 0)
        self.assertEqual(out.getvalue().splitlines(), [f"{SID}\x1fclaude-fable-5-2\x1fxhigh"])


if __name__ == "__main__":
    unittest.main()
