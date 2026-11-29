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
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import herdr_claude as claude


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
        self.selection = patch.object(claude.claude_selection, "read", return_value={}).start()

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

    def test_actual_model_effort_ignores_compact_stdout_and_sidechain(self):
        path = self.home / f".claude/projects/test/{SID}.jsonl"
        path.parent.mkdir(parents=True)
        rows = [
            {"type": "assistant", "message": {"model": "claude-fable-5-2"}, "effort": "high", "perTurnEffort": "xhigh"},
            {"type": "assistant", "isSidechain": True, "message": {"model": "other"}},
            {"type": "user", "rowSource": "local", "message": {"content": "<local-command-stdout>Compacted</local-command-stdout>"}},
        ]
        path.write_text("\n".join(map(json.dumps, rows)))
        result = claude.metadata(SID)
        self.assertEqual((result["last_model"], result["last_effort"]), ("claude-fable-5-2", "xhigh"))
        self.assertEqual(result["selection_state"], "unobserved")
        self.assertNotIn("model", result)
        self.assertNotIn("effort", result)
        # The same old assistant remains after a native session-only /model or
        # effort change. Only the statusline callback observes the new setting.
        self.selection.return_value = {"model": "claude-opus-5-5", "effort": "high",
                                       "version": "2.1.332", "observed_at": "now", "native": {}}
        selected = claude.metadata(SID)
        self.assertEqual((selected["model"], selected["effort"]), ("claude-opus-5-5", "high"))
        self.assertEqual(selected["last_model"], "claude-fable-5-2")

    def test_blank_session_has_no_invented_model_or_effort(self):
        self.assertEqual(claude.metadata(SID), {"selection_state": "unobserved"})
        self.selection.return_value = {"model": "claude-fable-5-2", "effort": None,
                                       "version": "2.1.332", "observed_at": "now", "native": {}}
        result = claude.metadata(SID)
        self.assertEqual(result["selection_state"], "captured")
        self.assertIn("effort", result)
        self.assertIsNone(result["effort"])

    def test_current_follows_same_pid_native_conversation_switch(self):
        new = "b9bf94d0-5e28-4f53-9de3-12ea67da2c84"
        self.native["sessionId"] = new
        self.write()
        result = claude.current({"pid": 100, "state": "live"})
        self.assertEqual(result["session"], new)
        self.selection.assert_called_with(new, self.native)
        self.write("duplicate.json")
        with self.assertRaises(claude.Refusal):
            claude.current({"pid": 100, "state": "live"})

    def test_input_marker_ignores_restore_compact_and_tool_bookkeeping(self):
        path = self.home / f".claude/projects/test/{SID}.jsonl"
        path.parent.mkdir(parents=True)
        human = {"type": "user", "uuid": SID, "origin": {"kind": "human"},
                 "promptSource": "typed", "message": {"content": "human task"}}
        rows = [human]
        later = "b9bf94d0-5e28-4f53-9de3-12ea67da2c84"
        for change in ({"rowSource": "local"}, {"rowSource": "harness"},
                       {"isCompactSummary": True}, {"isVisibleInTranscriptOnly": True},
                       {"isReplay": True}, {"isMeta": True},
                       {"message": {"content": [{"type": "tool_result", "content": "done"}]}},
                       {"origin": {"kind": "system"}}):
            rows.append({**human, "uuid": later, **change})
        path.write_text("\n".join(map(json.dumps, rows)))
        self.assertEqual(claude.input_marker(SID), SID)
        # Native 2.1.332 records accepted peer inputs as meta/system prompts,
        # but origin.kind=peer distinguishes them from harness messages.
        rows.append({**human, "uuid": later, "isMeta": True, "origin": {"kind": "peer"},
                     "promptSource": "system", "turnOrigin": "peer"})
        path.write_text("\n".join(map(json.dumps, rows)))
        self.assertEqual(claude.input_marker(SID), later)
        with path.open("a") as stream:
            stream.write('\n{"type":"user","uuid":')
        self.assertEqual(claude.input_marker(SID), later)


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
    def test_durable_callback_runs_after_guards_before_enter_and_can_abort(self):
        session = {"session": SID, "terminal": "t7"}
        state = {"native": {"pid": 123, "procStart": "456"}}
        core = MagicMock()
        events = []
        core.call.side_effect = lambda method, params: events.append(params["keys"])
        with patch.object(claude, "input_guard", return_value=state):
            claude.lifecycle(session, core, "/exit", before_submit=lambda: events.append("durable intent"))
        self.assertEqual(events, [list("/exit"), "durable intent", ["enter"]])
        events.clear()
        with patch.object(claude, "input_guard", return_value=state):
            with self.assertRaises(OSError):
                claude.lifecycle(session, core, "/exit", before_submit=MagicMock(side_effect=OSError("save failed")))
        self.assertEqual(events, [list("/exit")])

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


if __name__ == "__main__":
    unittest.main()
