#!/usr/bin/env python3
"""Native Claude identity: the login a lane start passes on, the registry and inbox that reach a Claude.

tycswap's own rules, read from tyclab/tycswap internal/paths (GetBackupRoot) and internal/cli
(startOverride): its store is $XDG_DATA_HOME/tycswap when that is absolute after a leading ~ is
expanded, else ~/.local/share/tycswap; of CLAUDE_SECURESTORAGE_CONFIG_DIR only the Fable store, a
Mythos login folder and a per-session link are tycswap's own placement, and an empty value names
~/.claude (Claude Code's own reading), a choice like any other folder.
"""

import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

import claude_inbox
import claude_lane
from session_common import Refusal


SID = "a9bf94d0-5e28-4f53-9de3-12ea67da2c84"
KEY = "CLAUDE_SECURESTORAGE_CONFIG_DIR"


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.proc = self.base / "proc"
        self.proc.mkdir()
        environ = {k: v for k, v in os.environ.items()
                   if k not in ("FLAKELAB_TYCSWAP_ROOT", "XDG_DATA_HOME", "CLAUDE_CONFIG_DIR", KEY)}
        patcher = patch.dict(os.environ, {**environ, "HOME": str(self.home),
                                          "FLAKELAB_PROC_ROOT": str(self.proc)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)


class LaneLogin(Base):
    """What a lane drops as tycswap's placement of its caller, and what it passes on as chosen."""

    def test_the_store_is_found_where_tycswap_finds_it(self):
        self.assertEqual(claude_lane.tycswap_root(), self.home / ".local/share/tycswap")
        os.environ["XDG_DATA_HOME"] = str(self.base / "data")
        self.assertEqual(claude_lane.tycswap_root(), self.base / "data/tycswap")
        os.environ["XDG_DATA_HOME"] = "~/data"
        self.assertEqual(claude_lane.tycswap_root(), self.home / "data/tycswap", "a leading ~ is expanded")
        os.environ["XDG_DATA_HOME"] = "relative/data"
        self.assertEqual(claude_lane.tycswap_root(), self.home / ".local/share/tycswap", "a relative value is ignored")

    def test_only_tycswap_s_own_placements_are_dropped(self):
        root = claude_lane.tycswap_root()
        placed = [root / "fable/store", root / "mythos/accounts" / ("ab" * 32), root / "links" / f"4242-777-{'c' * 32}"]
        for value in placed:
            with self.subTest(value=value):
                self.assertTrue(claude_lane.inherited(KEY, str(value)))
        chosen = ["", str(root), str(root / "sessions/2-b_example.com"), str(root / "links/notes"),
                  str(root / "mythos/accounts/short"), str(root / "links" / f"4242-777-{'c' * 32}") + "/",
                  str(self.base / "elsewhere")]
        for value in chosen:
            with self.subTest(value=value):
                self.assertFalse(claude_lane.inherited(KEY, value), "the caller's own choice is passed on")
        self.assertFalse(claude_lane.inherited("CLAUDE_CONFIG_DIR", str(root / "fable/store")))

    def test_a_lane_keeps_the_caller_s_choice_and_drops_tycswap_s_placement(self):
        root = claude_lane.tycswap_root()
        chosen = claude_lane.chosen({KEY: "", "CLAUDE_CONFIG_DIR": str(self.base / "profile"), "PATH": "/bin"})
        self.assertEqual(chosen, {KEY: "", "CLAUDE_CONFIG_DIR": str(self.base / "profile")})
        self.assertEqual(claude_lane.chosen({KEY: str(root / "fable/store")}), {})


class ClaudeProcess(Base):
    def claude(self, pid, config=None, executable=None):
        """A running native Claude as /proc and its registry show it."""
        process = self.proc / str(pid)
        process.mkdir()
        (process / "stat").write_text(f"{pid} (claude) S 1 " + "0 " * 17 + "777 0\n")
        if executable is None:
            executable = self.home / ".local/share/claude/versions/2.1.332"
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.touch()
        (process / "exe").symlink_to(executable)
        environ = [b"PATH=/bin"] + ([b"CLAUDE_CONFIG_DIR=" + os.fsencode(config)] if config else [])
        (process / "environ").write_bytes(b"\0".join(environ) + b"\0")
        registry = Path(config or self.home / ".claude") / "sessions"
        registry.mkdir(parents=True, exist_ok=True)
        row = {"pid": pid, "sessionId": SID, "procStart": "777", "version": "2.1.332", "status": "idle"}
        (registry / f"{pid}.json").write_text(json.dumps(row))
        return row


class InboxRegistry(ClaudeProcess):
    """A Claude the session table finds by its process is reachable by its inbox too."""

    def test_a_running_custom_profile_s_registry_is_searched(self):
        profile = self.base / "custom profile"
        row = self.claude(4100, config=str(profile))
        self.assertIn(profile / "sessions", claude_inbox.registry_dirs())
        self.assertEqual(claude_inbox.registry(SID), row)

    def test_a_profile_is_read_only_from_this_user_s_claude(self):
        profile = self.base / "other tool"
        self.claude(4200, config=str(profile), executable=Path("/bin/sh"))
        self.assertNotIn(profile / "sessions", claude_inbox.registry_dirs())
        with self.assertRaises(Refusal):
            claude_inbox.registry(SID)


class InboxRefusals(ClaudeProcess):
    """The inbox reaches one live Claude of this user, and says when nothing was sent.

    A real Unix socket stands in for Claude's inbox: this process listens, so the peer a connection
    reports is this process, and the fake /proc entry of the registry row is this pid."""

    def setUp(self):
        super().setUp()
        self.pid = os.getpid()
        self.row = self.claude(self.pid)
        self.inbox = self.base / "inbox.sock"
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(self.server.close)
        self.server.bind(str(self.inbox))
        self.server.listen(1)
        self.server.settimeout(5)
        self.received = []
        self.serving = None
        self.set(messagingSocketPath=str(self.inbox))

    def set(self, **fields):
        self.row.update(fields)
        (self.home / ".claude/sessions" / f"{self.pid}.json").write_text(json.dumps(self.row))

    def serve(self):
        """Accept one connection, keep what it sends, and close without a reply."""
        def run():
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                data = b""
                while chunk := connection.recv(4096):
                    data += chunk
                self.received.append(data)
        self.serving = threading.Thread(target=run, daemon=True)
        self.serving.start()

    def connections(self):
        """How many connections reached the inbox that nobody accepted."""
        self.server.setblocking(False)
        count = 0
        try:
            while True:
                self.server.accept()[0].close()
                count += 1
        except BlockingIOError:
            return count

    def test_a_stale_wrong_or_duplicate_row_reaches_no_claude(self):
        self.set(procStart="776")
        with self.assertRaises(Refusal):
            claude_inbox.registry(SID)
        self.set(procStart="777")
        exe = self.proc / str(self.pid) / "exe"
        exe.unlink()
        exe.symlink_to("/bin/sh")
        with self.assertRaises(Refusal):
            claude_inbox.registry(SID)
        exe.unlink()
        exe.symlink_to(self.home / ".local/share/claude/versions/2.1.332")
        self.assertEqual(claude_inbox.registry(SID), self.row)
        (self.home / ".claude/sessions/duplicate.json").write_text(json.dumps(self.row))
        with self.assertRaisesRegex(Refusal, "found 2"):
            claude_inbox.registry(SID)

    def test_a_waiting_claude_is_never_connected(self):
        self.set(status="waiting")
        with self.assertRaisesRegex(Refusal, "No message sent while native Claude is waiting"):
            claude_inbox.message(SID, "must stay a message")
        self.assertEqual(self.connections(), 0)

    def test_the_frame_is_the_message_alone_and_no_receipt_is_invented(self):
        self.set(status="busy")
        self.serve()
        result = claude_inbox.message(SID, "/compact is peer text here", "now")
        self.serving.join(5)
        self.assertEqual([json.loads(data) for data in self.received],
                         [{"type": "user", "session_id": SID, "message": {"content": "/compact is peer text here"},
                           "from": "flakelab sessions", "priority": "now"}])
        self.assertEqual(result, {"session": SID, "submitted": True, "delivery_acknowledged": False,
                                  "priority": "now"})

    def test_a_claude_that_starts_waiting_after_the_connect_gets_nothing(self):
        self.serve()
        rows = iter([self.row, {**self.row, "status": "waiting"}])
        with self.assertRaisesRegex(Refusal, "No message sent while native Claude is waiting"):
            claude_inbox.message(SID, "text", lookup=lambda session: next(rows))
        self.serving.join(5)
        self.assertEqual(self.received, [b""], "connected, then closed without a byte")

    def test_another_process_on_the_socket_gets_nothing(self):
        self.set(pid=self.pid + 1)
        (self.proc / str(self.pid + 1)).symlink_to(self.proc / str(self.pid))
        self.serve()
        with self.assertRaisesRegex(Refusal, "peer identity changed; no message sent"):
            claude_inbox.message(SID, "text", lookup=lambda session: self.row)
        self.serving.join(5)
        self.assertEqual(self.received, [b""])

    def test_a_wake_reaches_only_the_idle_claude_it_checked(self):
        self.set(status="busy")
        with self.assertRaisesRegex(Refusal, "No message sent while native Claude is busy"):
            claude_inbox.message(SID, "wake", idle_only=True)
        self.set(status="idle")
        with self.assertRaisesRegex(Refusal, "changed after the wake guard; no message sent"):
            claude_inbox.message(SID, "wake", expected_native={"pid": self.pid, "procStart": "776"})
        self.assertEqual(self.connections(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
