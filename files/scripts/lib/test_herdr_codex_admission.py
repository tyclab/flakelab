"""Codex 0.172.0 persisted goal/queue admission and real owned-process release."""

import copy
import io
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import codex_threads as codex
import herdr_codex_admission as admission
from herdr_sessions import Store

SID = "01a224d6-a9a0-71b1-a215-e16d13a11d4b"
OTHER = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"


class Server:
    # Shapes from rust-v0.172.0 protocol/v2/thread.rs: ThreadGoalGetResponse,
    # ThreadQueueListResponse, QueuedSubmission; pagination uses the real client.
    pages = codex.Server.pages
    need = codex.Server.need
    version = "0.172.0"

    def __init__(self, goal=None, queue=None, loaded=None):
        self.goal = goal
        self.queue = queue or {None: {"data": [], "nextCursor": None}}
        self.loaded = loaded or []
        self.calls = []

    def where(self):
        return "fixture 0.172.0"

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "thread/loaded/list":
            return {"data": self.loaded, "nextCursor": None}
        if method == "thread/goal/get":
            return {"goal": copy.deepcopy(self.goal)}
        if method == "thread/queue/list":
            return copy.deepcopy(self.queue[params.get("cursor")])
        raise AssertionError("Admission must not load or mutate native state: " + method)

    def close(self):
        pass


class Admission(unittest.TestCase):
    def check(self, server):
        before = copy.deepcopy((server.goal, server.queue, server.loaded))
        with patch.object(admission.codex, "Server", return_value=server) as connect:
            result = admission.check(SID)
        connect.assert_called_once_with(experimental=True)
        self.assertEqual((server.goal, server.queue, server.loaded), before)
        self.assertTrue(all(method in ("thread/loaded/list", "thread/goal/get", "thread/queue/list")
                            for method, _ in server.calls))
        return result

    def test_empty_queue_and_nonactive_goal_are_read_without_loading(self):
        for status in (None, "paused", "blocked", "usageLimited", "budgetLimited", "complete"):
            with self.subTest(status=status):
                server = Server(goal={"status": status} if status else None)
                result = self.check(server)
                self.assertFalse(result["held"])
                self.assertFalse(result["native_loaded"])
                self.assertEqual([method for method, _ in server.calls],
                                 ["thread/loaded/list", "thread/goal/get", "thread/queue/list"])

    def test_active_goal_and_every_queued_page_hold_without_mutating_native_state(self):
        queue = {None: {"data": [{"id": "first", "input": [{"type": "text", "text": "private first"}]}], "nextCursor": "page2"},
                 "page2": {"data": [{"id": "second", "input": [{"type": "text", "text": "private second"}]}], "nextCursor": None}}
        result = self.check(Server(goal={"status": "active", "objective": "native objective"}, queue=queue))
        self.assertTrue(result["held"])
        self.assertEqual(result["queued_messages"], 2)
        self.assertIn("an active goal and 2 queued messages", result["reason"])
        self.assertEqual(result["command"], "flakelab sessions --resume-held " + SID)
        self.assertNotIn("private", str(result))
        self.assertNotIn("objective", str(result))

    def test_already_loaded_goal_is_not_restarted_or_silently_exempted(self):
        result = self.check(Server(goal={"status": "active"}, loaded=[SID]))
        self.assertTrue(result["held"])
        self.assertIn("was not restarted or interrupted", result["reason"])

    def test_unknown_goal_malformed_queue_and_repeated_cursor_fail_closed(self):
        for server in (Server(goal={"status": "new-status"}), Server(goal={}),
                       Server(queue={None: {"data": [{}], "nextCursor": None}}),
                       Server(queue={None: {"data": [], "nextCursor": "loop"},
                                     "loop": {"data": [], "nextCursor": "loop"}})):
            with self.subTest(server=server):
                result = self.check(server)
                self.assertTrue(result["held"])
                self.assertIn("could not be verified", result["reason"])

    def test_missing_native_api_stays_visibly_held(self):
        server = Server()
        original = server.call

        def missing(method, params):
            if method == "thread/queue/list":
                raise codex.RpcError("thread/queue/list: experimental method unavailable", -32601)
            return original(method, params)

        with patch.object(server, "call", side_effect=missing):
            result = self.check(server)
        self.assertTrue(result["held"])
        self.assertIn("experimental method unavailable", result["reason"])

    def test_status_report_uses_supported_blocked_state_and_encoded_fields(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            admission.report({"reason": "an active goal", "command": admission.command(SID)})
            admission.report()
        text = output.getvalue()
        self.assertIn("\x1b]7501;state=blocked:kind=question:app=flakelab:", text)
        self.assertTrue(text.endswith("\x1b]7501;state=clear\x1b\\"))


class HeldLauncher(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.machine = self.root / "machine-id"
        self.machine.write_text("a" * 32)
        env = patch.dict(os.environ, {"FLAKELAB_MACHINE_ID_FILE": str(self.machine)})
        env.start()
        self.addCleanup(env.stop)
        self.store = Store(self.root / "save.json")
        self.store.put({"key": "held", "session": SID, "tool": "codex", "open": True, "phase": "restoring"})
        self.store.put({"key": "other", "session": OTHER, "tool": "codex", "open": True, "phase": "running"})

    def spawn(self):
        program = ("import sys; from pathlib import Path; from herdr_sessions import Store; "
                   "from herdr_codex_admission import await_release, command; "
                   "s=Store(Path(sys.argv[1])); "
                   "await_release(s,'held',{'held':True,'reason':'an active goal',"
                   f"'command':command('{SID}')}},announce=lambda _: print('READY',flush=True)); "
                   "s.update('held',continued=True)")
        child = subprocess.Popen([sys.executable, "-u", "-c", program, str(self.store.path)],
                                 env={**os.environ, "PYTHONPATH": str(Path(__file__).parent)},
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def cleanup():
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=5)

        self.addCleanup(cleanup)
        data = b""
        while b"READY\n" not in data:
            if not select.select([child.stdout], [], [], 5)[0]:
                self.fail("Owned test holder did not become ready")
            chunk = os.read(child.stdout.fileno(), 65536)
            if not chunk:
                self.fail(child.stderr.read().decode())
            data += chunk
        self.assertIn(b"Explicit resume may continue work", data)
        return child

    def test_exact_pidfd_release_is_single_use_and_does_not_release_another_record(self):
        child = self.spawn()
        other_before = self.store.find("other")
        result = admission.release(self.store, SID)
        self.assertEqual(result["state"], "release_requested")
        self.assertIn("may continue work", result["notice"])
        child.wait(timeout=5)
        self.assertEqual(child.returncode, 0)
        self.assertTrue(self.store.find("held")["continued"])
        self.assertIn("restore_hold", self.store.find("held"))  # Visible until the launcher actually spawns.
        self.assertEqual(self.store.find("held")["phase"], "restoring")
        self.assertNotIn("hold_release", self.store.find("held"))
        self.assertEqual(self.store.find("other"), other_before)
        with self.assertRaises(admission.Refusal):
            admission.release(self.store, SID)

    def test_restarted_holder_rotates_nonce_and_old_release_cannot_admit_work(self):
        first = self.spawn()
        old = self.store.find("held")["restore_hold"]
        first.terminate()
        first.wait(timeout=5)
        second = self.spawn()
        current = self.store.find("held")["restore_hold"]
        self.assertNotEqual(old["nonce"], current["nonce"])
        self.assertNotEqual(old["pid"], current["pid"])
        stale = {key: old[key] for key in ("nonce", "session", "pid", "start", "exe")}
        self.store.update("held", hold_release=stale)
        before_signal = self.store.path.stat().st_mtime_ns
        os.kill(second.pid, signal.SIGUSR1)
        # Even a rejected signal commits the unchanged Store transaction. Wait
        # for that observable acknowledgment before checking no work admitted.
        deadline = time.monotonic() + 5
        while self.store.path.stat().st_mtime_ns == before_signal:
            if time.monotonic() >= deadline:
                self.fail("Owned holder did not inspect the stale release")
            time.sleep(0.01)
        self.assertIsNone(second.poll())
        self.assertNotIn("continued", self.store.find("held"))
        admission.release(self.store, SID)
        second.wait(timeout=5)
        self.assertEqual(second.returncode, 0)
        self.assertTrue(self.store.find("held")["continued"])

    def test_changed_process_identity_and_closed_record_never_signal(self):
        child = self.spawn()
        hold = self.store.find("held")["restore_hold"]
        self.store.update("held", restore_hold={**hold, "start": "wrong"})
        with patch.object(signal, "pidfd_send_signal") as send, self.assertRaises(admission.Refusal):
            admission.release(self.store, SID)
        send.assert_not_called()
        self.store.update("held", restore_hold=hold, open=False, phase="closed")
        with patch.object(signal, "pidfd_send_signal") as send, self.assertRaises(admission.Refusal):
            admission.release(self.store, SID)
        send.assert_not_called()
        self.assertIsNone(child.poll())

    def test_claude_requires_a_launch_failure_hold(self):
        self.store.update("held", tool="claude")
        before = self.store.read()
        with self.assertRaisesRegex(admission.Refusal, "failed native launch"):
            admission.await_release(self.store, "held", {"held": True, "reason": "an active goal"})
        self.assertEqual(self.store.read(), before)

    def test_tool_change_cannot_release_existing_holder(self):
        child = self.spawn()
        self.store.update("held", tool="claude")
        with patch.object(signal, "pidfd_send_signal") as send, self.assertRaises(admission.Refusal):
            admission.release(self.store, SID)
        send.assert_not_called()
        self.assertIsNone(child.poll())


if __name__ == "__main__":
    unittest.main()
