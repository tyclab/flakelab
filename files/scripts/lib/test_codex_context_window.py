import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import codex_context_window as window
from codex_context_args import classify
from codex_threads import Refusal, Server, WebSocket, control_socket, local_socket

SID = "019a1830-e442-774b-b234-369c75cbabd3"


class Shared:
    """The subset of native replies used to prepare a chat. Any other RPC fails the test."""

    pages = Server.pages
    need = Server.need

    def __init__(self, cwd):
        self.saved = cwd
        self.config = {"projects": {cwd: {"trust_level": "trusted"}}, "model_context_window": 872000}
        self.loaded = [[]]
        self.calls = []
        self.close = Mock()

    def where(self):
        return "offline fixture"

    def call(self, method, params):
        self.calls.append((method, params))
        if method == "config/read":
            return {"config": self.config}
        if method == "thread/loaded/list":
            return {"data": self.loaded.pop(0), "nextCursor": None}
        if method in {"thread/read", "thread/resume", "thread/start"}:
            return {"thread": {"id": SID, "cwd": self.saved}}
        if method == "thread/name/set":
            return {}
        raise AssertionError(f"Unexpected RPC: {method}")


class Prepare(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.cwd = self.base / "workspace\nname"
        self.cwd.mkdir()
        self.other = self.base / "another"
        self.other.mkdir()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"CODEX_HOME": str(self.base)}).start()
        control_socket().parent.mkdir()
        self.server = Shared(str(self.cwd))
        patch.object(window, "trust_keys", side_effect=lambda cwd: [cwd, str(self.base)]).start()

    def launch(self, *args, size=640000, explicit=True):
        cwd = ["-C", str(self.cwd)] if explicit else []
        with patch("os.getcwd", return_value=str(self.cwd)):
            return classify([*cwd, "-c", f"model_context_window={size}", *args])

    def test_matching_default_uses_native_start_even_before_project_trust(self):
        self.server.config["projects"] = {}
        args = self.launch("--no-alt-screen", "--", "-literal prompt", size=872000)
        self.assertEqual(window.prepare(self.server, args), (args.argv, None))
        self.assertEqual([m for m, _ in self.server.calls], ["config/read"])

    def test_start_creates_a_named_empty_rollout_with_model_and_only_the_requested_config(self):
        args = self.launch("-m", "chosen", "--", "-prompt")
        self.assertEqual(window.prepare(self.server, args), (["resume", SID, *args.argv], SID))
        self.assertEqual([c for c in self.server.calls if c[0] != "config/read"], [
            ("thread/start", {"cwd": str(self.cwd), "config": {"model_context_window": 640000}, "model": "chosen"}),
            ("thread/name/set", {"threadId": SID, "name": "New chat in workspacename"}),
        ])

    def test_unknown_or_explicitly_untrusted_project_keeps_all_native_trust_decisions(self):
        for projects in ({}, {str(self.cwd): {"trust_level": "untrusted"}, str(self.base): {"trust_level": "trusted"}}):
            with self.subTest(projects=projects):
                self.server.calls.clear()
                self.server.config["projects"] = projects
                with self.assertRaises(Refusal):
                    window.prepare(self.server, self.launch("hello"))
                self.assertEqual({m for m, _ in self.server.calls}, {"config/read"})

    def test_resume_waits_for_same_id_without_holding_other_launchers_while_waiting(self):
        self.server.loaded = [[SID], [SID], []]
        self.server.saved = str(self.other)
        args = self.launch("resume", SID, "follow up")
        method = self.server.call
        fd = os.open(control_socket().parent, os.O_RDONLY)
        self.addCleanup(os.close, fd)

        def call(name, params):
            if name in {"thread/loaded/list", "thread/resume"}:
                # Another launcher has its own descriptor for this same directory.
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return method(name, params)

        def wait(_):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)

        with (patch.object(self.server, "call", side_effect=call),
              patch.object(window.time, "sleep", side_effect=wait) as sleep, contextlib.redirect_stderr(io.StringIO()) as stderr):
            self.assertEqual(window.prepare(self.server, args), (args.attach_argv(SID), SID))
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(stderr.getvalue().count("Waiting"), 1)
        self.assertEqual([c for c in self.server.calls if c[0] == "thread/resume"],
                         [("thread/resume", {"threadId": SID, "excludeTurns": True, "cwd": str(self.cwd), "config": {"model_context_window": 640000}})])

    def test_resume_uses_saved_or_current_directory_for_both_rpc_and_native_attachment(self):
        args = self.launch("resume", SID, "--", "-message", explicit=False)
        self.server.saved = str(self.other)
        self.server.config["projects"][str(self.other)] = {"trust_level": "trusted"}
        for policy, answer, expected in (("current", "", self.cwd), ("session", "", self.other),
                                         (None, "bad\n1\n", self.other), (None, "2\n", self.cwd)):
            with self.subTest(policy=policy, answer=answer):
                self.server.config["tui"] = {"resume_cwd": policy}
                self.server.loaded = [[]]
                with (patch.object(window.sys, "stdin", io.StringIO(answer)), contextlib.redirect_stderr(io.StringIO())):
                    self.assertEqual(window.prepare(self.server, args), (["--cd", str(expected), *args.attach_argv(SID)], SID))
                self.assertEqual(self.server.calls[-1][1]["cwd"], str(expected))

    def test_cwd_selection_can_cancel_and_trust_is_checked_in_selected_directory(self):
        args = self.launch("resume", SID, explicit=False)
        self.server.saved = str(self.other)
        with patch.object(window.sys, "stdin", io.StringIO("q\n")), contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(window.prepare(self.server, args))
        self.server.config["tui"] = {"resume_cwd": "session"}
        with self.assertRaisesRegex(Refusal, "trust prompt"):
            window.prepare(self.server, args)
        self.assertNotIn("thread/resume", [m for m, _ in self.server.calls])

    def test_cold_managed_start_rechecks_native_socket_identity_after_start(self):
        private = self.base / "daemon"
        private.mkdir(mode=0o700)
        alias = control_socket()
        target = private / hashlib.sha256(os.fsencode(alias)).hexdigest()
        with socket.socket(socket.AF_UNIX) as fixture:
            def run(args, **kwargs):
                if args[0] == "stat":
                    return subprocess.CompletedProcess(args, 0, stdout=b"ef53")
                self.assertEqual(args, ["/native", "app-server", "daemon", "start"])
                self.assertEqual(kwargs["cwd"], str(self.cwd))
                alias.symlink_to(target)
                fixture.bind(str(target))
                return subprocess.CompletedProcess(args, 0)

            with (patch.object(window, "daemon_autostarts", return_value=True),
                  patch.object(window, "local_socket", side_effect=lambda alias, **kw: local_socket(alias, private, **kw)),
                  patch.object(window.subprocess, "run", side_effect=run),
                  patch.object(window, "Server", return_value=self.server) as connect):
                self.assertIs(window.open_shared("/native", self.launch()), self.server)
            connect.assert_called_once_with(socket_path=target)

    def test_foreign_socket_at_canonical_alias_refuses_before_daemon_start_or_rpc(self):
        with (socket.socket(socket.AF_UNIX) as forwarded, patch.object(window, "daemon_autostarts", return_value=True),
              patch.object(window.subprocess, "run") as run, patch.object(window, "Server") as connect):
            forwarded.bind(str(control_socket()))
            with self.assertRaisesRegex(Refusal, "local daemon"):
                window.open_shared("/native", self.launch())
        run.assert_not_called()
        connect.assert_not_called()

    def test_non_interactive_input_and_explicit_embedded_mode_pass_through_native(self):
        for tty, args in [(False, ["-c", "model_context_window=640000"]), (True, ["--no-daemon", "-c", "model_context_window=640000"])]:
            with (self.subTest(tty=tty, args=args), patch.object(os, "isatty", return_value=tty),
                  patch.object(window, "open_shared") as connect, patch.object(os, "execv") as execute):
                window.main(["/native", *args])
                execute.assert_called_once_with("/native", ["/native", *args])
                connect.assert_not_called()

    def test_native_client_execs_directly_with_the_prepared_uuid_or_original_default_start(self):
        for size in (640000, 872000):
            with (self.subTest(size=size), patch.object(os, "isatty", return_value=True),
                  patch.object(window, "open_shared", return_value=self.server),
                  patch.object(window, "local_socket", return_value=Path("/fixture/verified")), patch.object(window, "handoff") as hold,
                  patch.object(os, "execv") as execute):
                self.server.close.reset_mock()
                args = ["-C", str(self.cwd), "hello"]
                window.main(["/native", "-c", f"model_context_window={size}", *args])
                expected = ["/native", "--remote", "unix://"]
                if size == 640000:
                    expected += ["resume", SID]
                    hold.assert_called_once_with(self.server, SID)
                    self.server.close.assert_not_called()
                else:
                    hold.assert_not_called()
                    self.server.close.assert_called_once_with()
                execute.assert_called_once_with("/native", [*expected, *args])


def send_frame(sock, opcode, data):
    assert len(data) < 126
    sock.sendall(bytes([0x80 | opcode, len(data)]) + data)


def read_client_frame(stream):
    head = stream.read(2)
    if not head:
        return None
    opcode, length = head
    assert length & 128
    mask = stream.read(4)
    data = bytes(c ^ mask[i % 4] for i, c in enumerate(stream.read(length & 127)))
    return opcode & 15, data


class Handoff(unittest.TestCase):
    def setUp(self):
        self.ws = WebSocket.__new__(WebSocket)
        self.ws.sock, self.peer = socket.socketpair()
        self.ws.sock.setblocking(False)
        self.ws.buffer = b""
        self.addCleanup(self.ws.sock.close)
        self.addCleanup(self.peer.close)
        self.peer.settimeout(5)
        self.stream = self.peer.makefile("rb")
        self.addCleanup(self.stream.close)
        self.server = Server.__new__(Server)
        self.server.ws = self.ws

    def test_detached_subscription_stops_only_on_exact_thread_turn_and_sends_one_close(self):
        window.handoff(self.server, SID)
        for message in ({"id": 8, "method": "item/commandExecution/requestApproval", "params": {"threadId": SID}},
                        {"method": "turn/started", "params": {"threadId": "other"}}):
            send_frame(self.peer, 1, json.dumps(message).encode())
        send_frame(self.peer, 9, b"still subscribed")
        self.assertEqual(read_client_frame(self.stream), (10, b"still subscribed"))
        send_frame(self.peer, 1, json.dumps({"method": "turn/started", "params": {"threadId": SID}}).encode())
        self.assertEqual(read_client_frame(self.stream), (8, b""))
        self.assertIsNone(read_client_frame(self.stream))

    def test_exiting_native_pid_releases_idle_subscription_even_midframe(self):
        finished, release = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(release)
                window.handoff(self.server, SID)
                os.read(finished, 1)
            finally:
                os._exit(0)
        os.close(finished)
        self.ws.sock.close()
        try:
            send_frame(self.peer, 9, b"ready")
            self.assertEqual(read_client_frame(self.stream), (10, b"ready"))
            self.peer.sendall(b"\x81\x10partial")
        finally:
            os.close(release)
            os.waitpid(pid, 0)
        self.assertEqual(read_client_frame(self.stream), (8, b""))
        # Closing with unread inbound bytes can report a reset after the close frame.
        try:
            final_frame = read_client_frame(self.stream)
        except ConnectionResetError:
            final_frame = None
        self.assertIsNone(final_frame)


if __name__ == "__main__":
    unittest.main()
