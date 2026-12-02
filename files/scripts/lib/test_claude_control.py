#!/usr/bin/env python3
"""Native identity/control regressions and measured Herdr first-paint fixtures.

Paints: hc 0.1.21, Claude 2.1.332, 2026-11-29 private-core pilot. Native
non-input printable content is blanked; modes, styles, cursor and borders remain.
Source: herdrdev/herdr-core 6e298462, ghostty-vt::paint and viewers::paint_state.
"""

import io
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import claude_control as claude
import claude_statusline


SID = "a9bf94d0-5e28-4f53-9de3-12ea67da2c84"
FIXTURE = json.loads((Path(__file__).parent / "testdata/herdr/claude-input-paints.json").read_text())
PAINT = FIXTURE["plain_with_dim_suggestion"].encode()
COLS, ROWS = FIXTURE["cols"], FIXTURE["rows"]


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.proc = self.home / "proc"
        self.registry = self.home / ".claude/sessions"
        self.registry.mkdir(parents=True)
        self.native = {"sessionId": SID, "pid": 123, "procStart": "456", "version": "2.1.332", "status": "idle"}
        self.process(123, 100)
        self.process(100, 1)
        self.write()
        self.addCleanup(patch.stopall)
        patch.object(claude, "HOME", self.home).start()
        patch.object(claude, "PROC", self.proc).start()

    def process(self, pid, ppid):
        root = self.proc / str(pid)
        root.mkdir(parents=True, exist_ok=True)
        (root / "stat").write_text(f"{pid} (claude name) S {ppid} " + "0 " * 17 + "456 0\n")
        executable = self.home / ".local/share/claude/versions/2.1.332"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.touch()
        (root / "exe").symlink_to(executable)

    def write(self, name="123.json"):
        (self.registry / name).write_text(json.dumps(self.native))

    def test_exact_registry_and_supervised_descendant(self):
        self.assertEqual(claude.registry(SID), self.native)
        info = {"pid": 100, "state": "live", "labels": {"flakelab.session": SID}, "status": {"state": "done"}}
        self.assertEqual(claude.observe({"session": SID}, info)["state"], "idle")
        info["pid"] = 999
        with self.assertRaises(claude.Refusal):
            claude.observe({"session": SID}, info)

    def test_stale_pid_wrong_executable_and_duplicate_refuse(self):
        self.native["procStart"] = "455"
        self.write()
        with self.assertRaises(claude.Refusal):
            claude.registry(SID)
        self.native["procStart"] = "456"
        self.write()
        executable = self.proc / "123/exe"
        executable.unlink()
        executable.symlink_to("/bin/sh")
        with self.assertRaises(claude.Refusal):
            claude.registry(SID)
        executable.unlink()
        executable.symlink_to(self.home / ".local/share/claude/versions/2.1.332")
        self.write("duplicate.json")
        with self.assertRaises(claude.Refusal):
            claude.registry(SID)



    def test_current_follows_same_pid_native_conversation_switch(self):
        new = "b9bf94d0-5e28-4f53-9de3-12ea67da2c84"
        self.native["sessionId"] = new
        self.write()
        result = claude.current({"pid": 100, "state": "live"})
        self.assertEqual(result["session"], new)
        self.write("duplicate.json")
        with self.assertRaises(claude.Refusal):
            claude.current({"pid": 100, "state": "live"})

    def test_session_start_emitter_is_verified_even_while_registry_names_the_previous_session(self):
        self.process(124, 123)
        observed = claude.hook_emitter({"pid": 100, "state": "live"}, callback_pid=124)
        self.assertEqual((observed["pid"], observed["procStart"], observed["sessionId"]), (123, "456", SID))

    def test_nested_session_start_cannot_claim_its_outer_terminal(self):
        self.process(124, 123)
        self.process(125, 124)
        (self.registry / "124.json").write_text(json.dumps({**self.native, "pid": 124,
                "sessionId": "b9bf94d0-5e28-4f53-9de3-12ea67da2c84"}))
        with self.assertRaisesRegex(claude.Refusal, "owning native"):
            claude.hook_emitter({"pid": 100, "state": "live"}, callback_pid=125)
        self.process(126, 123)
        self.assertEqual(claude.hook_emitter({"pid": 100, "state": "live"}, callback_pid=126)["pid"], 123)

    def test_session_start_outside_the_native_process_tree_is_refused(self):
        self.process(124, 1)
        with self.assertRaisesRegex(claude.Refusal, "owning native"):
            claude.hook_emitter({"pid": 100, "state": "live"}, callback_pid=124)

    def test_explicit_config_directory_resolves_the_terminal_native_registry(self):
        profile = self.home / "profile"
        (profile / "sessions").mkdir(parents=True)
        (self.registry / "123.json").rename(profile / "sessions/123.json")
        (self.proc / "100/environ").write_bytes(f"CLAUDE_CONFIG_DIR={profile}\0".encode())
        (self.proc / "100/task/100").mkdir(parents=True)
        (self.proc / "100/task/100/children").write_text("123")
        self.assertEqual(claude.current({"pid": 100, "state": "live"})["session"], SID)
        self.assertEqual(claude.registry({"session": SID, "terminal_pid": 100}), self.native)

class MessageTests(unittest.TestCase):
    def test_native_waiting_never_connects(self):
        with patch.object(claude, "registry", return_value={"status": "waiting"}), patch.object(claude.socket, "socket") as connect:
            with self.assertRaises(claude.Refusal):
                claude.message(SID, "Must stay a message")
            connect.assert_not_called()

    def test_peer_message_contains_no_authority_or_receipt(self):
        native = {"pid": 123, "procStart": "456", "status": "busy", "messagingSocketPath": "/tmp/native.sock"}
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 123, os.getuid(), os.getgid())
        connection.recv.return_value = b""
        with patch.object(claude, "registry", return_value=native), patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=0o140600, st_uid=os.getuid())), patch.object(claude.socket, "socket", return_value=connection):
            result = claude.message(SID, "/compact is peer text here", "now")
        frame = json.loads(connection.sendall.call_args.args[0])
        self.assertEqual(frame, {"type": "user", "session_id": SID,
                               "message": {"content": "/compact is peer text here"},
                               "from": "flakelab sessions", "priority": "now"})
        self.assertFalse(result["delivery_acknowledged"])

    def test_waiting_race_refuses_before_write(self):
        native = {"pid": 123, "procStart": "456", "status": "idle", "messagingSocketPath": "/tmp/native.sock"}
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 123, os.getuid(), os.getgid())
        with patch.object(claude, "registry", side_effect=[native, {**native, "status": "waiting"}]), patch.object(Path, "lstat", return_value=SimpleNamespace(st_mode=0o140600, st_uid=os.getuid())), patch.object(claude.socket, "socket", return_value=connection):
            with self.assertRaises(claude.Refusal):
                claude.message(SID, "text")
        connection.sendall.assert_not_called()

    def test_wake_cannot_follow_a_new_process_or_a_busy_turn(self):
        native = {"pid": 123, "procStart": "456", "status": "busy"}
        with patch.object(claude, "registry", return_value=native), patch.object(claude.socket, "socket") as connect:
            with self.assertRaises(claude.Refusal):
                claude.message(SID, "wake", idle_only=True)
            with self.assertRaises(claude.Refusal):
                claude.message(SID, "wake", expected_native={"pid": 122, "procStart": "456"})
        connect.assert_not_called()


class PaintTests(unittest.TestCase):
    def test_measured_dim_and_default_alternate_screen(self):
        self.assertEqual(claude.input_text(PAINT, COLS, ROWS), "")
        self.assertEqual(claude.input_text(FIXTURE["native_alternate_screen"].encode(), COLS, ROWS), "")

    def test_typed_text_color_component_two_and_resets(self):
        for prefix in (b"\x1b[22m", b"\x1b[0m", b"\x1b[0;38;2;2;2;2m", b"\x1b[0;38;5;2m"):
            paint = PAINT.replace(b"\x1b[2msuggested next input", prefix + b"/exit")
            self.assertEqual(claude.input_text(paint, COLS, ROWS), "/exit")

    def test_unsupported_attributes_missing_border_and_cursor_refuse(self):
        for paint in (PAINT.replace(b"\x1b[2m", b"\x1b[8m"), PAINT.replace(b"\x1b[2m", b"\x1b[38;2;1m"), PAINT.replace(b"\x1b[3;3H", b"\x1b[5;3H"), PAINT.replace("─".encode(), b" "), PAINT.replace(b"\x1b[3;3H", b"\x1b[3;4H")):
            with self.assertRaises(claude.Refusal):
                claude.input_text(paint, COLS, ROWS)

    def frame(self, channel, kind, data):
        return struct.pack("<IBI", channel, kind, len(data)) + data

    def capture(self, paint, split=None, resize=None):
        terminal = {"address": "t7", "pid": 123, "cols": COLS, "rows": ROWS, "title": "pilot-ansi-source"}
        hello = json.dumps({"result": {"core": {"id": "private-core"}}}).encode() + b"\n"
        reply = json.dumps({"id": 1, "result": {"channel": 7, "terminal": terminal}}).encode()
        data = hello + self.frame(0, 0, reply)
        data += self.frame(7, 3, resize or struct.pack("<HH", COLS, ROWS))
        for chunk in ([paint] if split is None else [paint[:split], paint[split:]]):
            data += self.frame(7, 0, chunk)
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.makefile.return_value = io.BytesIO(data)
        with patch.object(claude.socket, "socket", return_value=connection):
            result = claude.snapshot(SimpleNamespace(id="private-core", socket="/tmp/private.sock"), terminal)
        # Observation may send channel-0 RPC and credits, never terminal input.
        for call in connection.sendall.call_args_list[1:]:
            channel, kind, _ = struct.unpack("<IBI", call.args[0][:9])
            self.assertTrue(channel == 0 or kind == 1)
        return result

    def test_full_grid_trailer_handles_fragmentation(self):
        for split in (1, len(PAINT) // 2, len(PAINT) - 4):
            result = self.capture(PAINT, split)
            self.assertTrue(result.endswith(b"\x1b]2;pilot-ansi-source\x1b\\"))
            self.assertEqual(claude.input_text(result, COLS, ROWS), "")

    def test_truncation_resize_and_live_output_fail_closed(self):
        for kwargs in ({"paint": PAINT[:-1]}, {"paint": PAINT + b"live update"}, {"paint": PAINT, "resize": struct.pack("<HH", 80, 24)}):
            with self.assertRaises(claude.Refusal):
                self.capture(**kwargs)


class LifecycleTests(unittest.TestCase):
    def test_native_command_is_submitted_only_after_both_input_guards(self):
        session = {"session": SID, "terminal": "t7"}
        state = {"native": {"pid": 123, "procStart": "456"}}
        core = MagicMock()
        events = []
        core.call.side_effect = lambda method, params: events.append(params["keys"])
        with patch.object(claude, "input_guard", return_value=state):
            claude.lifecycle(session, core, "/exit")
        self.assertEqual(events, [list("/exit"), ["enter"]])

    def test_second_guard_failure_never_sends_enter(self):
        core = MagicMock()
        with patch.object(claude, "input_guard", side_effect=[{"native": {"pid": 123, "procStart": "456"}}, claude.Refusal("approval opened")]):
            with self.assertRaises(claude.Refusal):
                claude.lifecycle({"session": SID, "terminal": "t7"}, core, "/exit")
        self.assertEqual(core.call.call_count, 1)
        self.assertEqual(core.call.call_args.args[1]["keys"], list("/exit"))

    def test_only_lifecycle_commands_and_matching_identity_submit(self):
        core = MagicMock()
        with self.assertRaises(claude.Refusal):
            claude.lifecycle({"session": SID}, core, "hello")
        core.call.assert_not_called()
        with patch.object(claude, "input_guard", side_effect=[{"native": {"pid": 123, "procStart": "456"}}, {"native": {"pid": 124, "procStart": "456"}}]):
            with self.assertRaises(claude.Refusal):
                claude.lifecycle({"session": SID, "terminal": "t7"}, core, "/compact")
        self.assertEqual(core.call.call_count, 1)


class WakeTests(unittest.TestCase):
    def setUp(self):
        self.row = {"session": SID, "terminal": "t7"}
        self.core = MagicMock()
        self.info = {"cols": COLS, "rows": ROWS, "status": {"state": "blocked", "kind": "error"}}
        self.core.call.return_value = self.info
        self.native = {"pid": 123, "procStart": "456", "status": "idle"}
        self.observed = {"state": "waiting_for_input", "native": self.native}
        self.parked = PAINT.replace(b"status", "  ⚠ Usage limit reached · limit resets 3am".encode())

    def test_same_banner_policy_allows_error_blocked_idle_peer_wake(self):
        with patch.object(claude, "observe", return_value=self.observed), patch.object(claude, "snapshot", return_value=self.parked), patch.object(claude, "message", return_value={"submitted": True}) as message:
            screen = claude.wake_screen(self.row, self.core)
            self.assertIn("\x1b[2msuggested next input\x1b[22m", screen)
            result = claude.wake(self.row, self.core, "account has room")
        self.assertTrue(result["submitted"])
        message.assert_called_once_with(self.row, "account has room", idle_only=True, expected_native=self.native)
        self.assertTrue(all(call.args[0] == "terminal.get" for call in self.core.call.call_args_list))

    def test_missing_banner_typed_input_and_dialog_never_wake(self):
        for paint in (PAINT, self.parked.replace(b"\x1b[2msuggested next input", b"typed draft"),
                      self.parked.replace(b"limit resets 3am", b"limit resets 3am\r\nDo you want to proceed?")):
            with self.subTest(paint=paint[-100:]), patch.object(claude, "observe", return_value=self.observed), patch.object(claude, "snapshot", return_value=paint), patch.object(claude, "message") as message:
                with self.assertRaises(claude.Refusal):
                    claude.wake(self.row, self.core, "account has room")
                message.assert_not_called()

    def test_busy_or_permission_state_cannot_be_treated_as_quota(self):
        for state in ({"state": "working", "native": {**self.native, "status": "busy"}},
                      {"state": "waiting_for_approval", "native": {**self.native, "status": "waiting"}}):
            with patch.object(claude, "observe", return_value=state), patch.object(claude, "snapshot") as snapshot:
                with self.assertRaises(claude.Refusal):
                    claude.wake(self.row, self.core, "account has room")
                snapshot.assert_not_called()


class StatuslineTests(unittest.TestCase):
    def test_native_callback_forwards_exact_stdout_and_exit_status(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            descriptor = root / "status.json"
            command = shlex.join([sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.exit(7)"])
            descriptor.write_text(json.dumps({"sources": [], "settings": {"statusLine": {"command": command}}}))
            payload = b'{"model":{"id":"fixture"}}\n'
            proc = subprocess.run([sys.executable, str(Path(claude_statusline.__file__)), str(descriptor)],
                                  cwd=root, env={"HOME": str(root), "PATH": os.environ["PATH"]},
                                  input=payload, capture_output=True)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (7, payload, b""))

    def test_file_statusline_edits_are_read_on_each_callback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".claude").mkdir()
            settings = root / ".claude/settings.json"
            descriptor = root / "status.json"
            descriptor.write_text(json.dumps({"sources": ["user"], "settings": {}}))
            for value in ("first", "second"):
                command = shlex.join([shutil.which("printf"), value])
                settings.write_text(json.dumps({"statusLine": {"command": command}}))
                proc = subprocess.run([sys.executable, str(Path(claude_statusline.__file__)), str(descriptor)],
                                      cwd=root, env={"HOME": str(root), "PATH": os.environ["PATH"]},
                                      input=b'{}', capture_output=True)
                self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, value.encode(), b""))

    def test_verified_capture_keeps_original_command_input_and_exit_status(self):
        payload = {"session_id": SID, "model": {"id": "claude-opus-5-5"}, "effort": {"level": "xhigh"}}
        data = (json.dumps(payload) + "\n").encode()
        with patch.object(claude_statusline, "capture_payload", return_value=True) as identity, \
                patch.object(claude_statusline.claude_selection, "capture") as selection, \
                patch.object(claude_statusline.subprocess, "run", return_value=SimpleNamespace(returncode=7)) as command:
            self.assertEqual(claude_statusline.run({"command": "printf original"}, data), 7)
        identity.assert_called_once_with(payload)
        selection.assert_called_once_with(payload)
        self.assertEqual(command.call_args.args[0][-2:], ["-c", "printf original"])
        self.assertEqual(command.call_args.kwargs, {"input": data})

    def test_stale_capture_still_runs_the_original_statusline(self):
        with patch.object(claude_statusline, "capture_payload", side_effect=claude.Refusal("stale")), \
                patch.object(claude_statusline.claude_selection, "capture") as selection, \
                patch.object(claude_statusline.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as command:
            self.assertEqual(claude_statusline.run({"command": "printf original"}, b'{}'), 0)
        selection.assert_not_called()
        command.assert_called_once()


if __name__ == "__main__":
    unittest.main()
