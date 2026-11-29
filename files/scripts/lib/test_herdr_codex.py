"""Codex observation uses native protocol facts and an isolated Herdr socket."""

import copy
import json
import os
from pathlib import Path
import queue
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

import herdr_codex as hc

SID = "01a224d6-a9a0-71b1-a215-e16d13a11d4b"
OTHER = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"


class Native:
    def __init__(self):
        self.threads = {SID: {"id": SID, "model": "gpt-6-astra", "reasoningEffort": "ultra",
                              "cwd": "/fixture", "name": "lead"}}
        self.calls = []

    def pages(self, method, params):
        self.calls.append((method, params))
        assert method == "thread/loaded/list"
        return list(self.threads)

    def call(self, method, params):
        self.calls.append((method, params))
        assert method == "thread/read"
        return {"thread": copy.deepcopy(self.threads[params["threadId"]])}

    def need(self, value, key, *_):
        return value[key]

    def close(self):
        pass


class PrivateCore:
    # Herdr v0.1.22 api.rs/events.rs: initial result {seq, terminals, channel};
    # subsequent event params {seq, type, terminal, data}, heartbeat {seq},
    # missed {seq, terminals}. No invented full-record field on every event.
    def __init__(self, path):
        self.path = str(path)
        self.id = "fixture-core"
        self.info = {"address": "t1", "state": "live", "title": "", "labels": {"flakelab.record": "record"}}
        self.lock = threading.RLock()
        self.connections = []
        self.subscribers = []
        self.calls = []
        self.stop = threading.Event()
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.path)
        self.listener.listen()
        self.listener.settimeout(0.1)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.connections.append(conn)
            threading.Thread(target=self.client, args=(conn,), daemon=True).start()

    def client(self, conn):
        try:
            with conn, conn.makefile("rb") as stream:
                for line in stream:
                    request = json.loads(line)
                    method, params = request["method"], request["params"]
                    with self.lock:
                        self.calls.append((method, params))
                        if method == "hello":
                            result = {"core": {"id": self.id}}
                        elif method == "terminal.get":
                            result = copy.deepcopy(self.info)
                        elif method == "events.subscribe":
                            result = {"seq": 10, "terminals": [copy.deepcopy(self.info)], "channel": None}
                        else:
                            raise AssertionError(method)
                        self.send(conn, {"jsonrpc": "2.0", "id": request["id"], "result": result})
                        if method == "events.subscribe":
                            self.subscribers.append(conn)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    @staticmethod
    def send(conn, value):
        conn.sendall(json.dumps(value).encode() + b"\n")

    def event(self, method, params, **changes):
        with self.lock:
            self.info.update(changes)
            for conn in self.subscribers:
                self.send(conn, {"jsonrpc": "2.0", "method": method, "params": params})

    def close(self):
        self.stop.set()
        self.listener.close()
        for conn in self.connections:
            try:
                conn.shutdown(socket.SHUT_RDWR)
                conn.close()
            except OSError:
                pass
        self.thread.join(2)


class NativeCase(unittest.TestCase):
    def setUp(self):
        self.native = Native()
        self.patch = patch.object(hc.codex, "Server", return_value=self.native)
        self.patch.start()
        self.addCleanup(self.patch.stop)


class Identity(NativeCase):
    def test_no_task_argv_opens_shared_native_tui_without_a_turn(self):
        with patch.dict(os.environ, {"CODEX_HOME": "/fixture/codex"}):
            command = hc.argv(model="gpt-6-astra", effort="ultra")
        self.assertEqual(command, ["codex", "--remote", "unix:///fixture/codex/app-server-control/app-server-control.sock",
                                   "-c", 'tui.terminal_title=["thread-id"]', "--model", "gpt-6-astra",
                                   "-c", 'model_reasoning_effort="ultra"'])
        self.assertEqual(self.native.calls, [])
        self.assertIn("resume", hc.argv(SID))
        with self.assertRaises(hc.Refusal):
            hc.argv("")

    def test_metadata_uses_actual_settings_and_never_invents_missing_values(self):
        self.native.threads[SID].update(model="gpt-6.2-astra", reasoningEffort="max")
        self.assertEqual(hc.metadata(SID), {"session": SID, "model": "gpt-6.2-astra", "effort": "max",
                                            "cwd": "/fixture", "name": "lead"})
        self.native.threads[SID]["reasoningEffort"] = None
        with self.assertRaisesRegex(hc.Refusal, "not published"):
            hc.metadata(SID)
        self.assertIsNone(hc.metadata(SID, allow_missing=True)["effort"])
        self.native.threads[SID]["reasoningEffort"] = 3
        with self.assertRaisesRegex(hc.Refusal, "not published"):
            hc.metadata(SID, allow_missing=True)
        self.native.threads[SID]["id"] = OTHER
        with self.assertRaisesRegex(hc.Refusal, "different native"):
            hc.metadata(SID)
        self.assertTrue(all(method == "thread/read" for method, _ in self.native.calls))

    def test_full_and_short_titles_require_one_loaded_native_match(self):
        self.assertEqual(hc.resolve(SID[:29] + "...")["session"], SID)
        self.native.threads[OTHER] = {**self.native.threads[SID], "id": OTHER}
        with self.assertRaisesRegex(hc.Refusal, "2 loaded"):
            hc.resolve(SID[:29] + "...")
        self.assertEqual(hc.resolve(SID)["session"], SID)
        with self.assertRaisesRegex(hc.Refusal, "native conversation title"):
            hc.resolve("codex " + SID)
        self.native.threads.clear()
        with self.assertRaisesRegex(hc.Refusal, "0 loaded"):
            hc.resolve(SID)


class Follow(NativeCase):
    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.core = PrivateCore(Path(temporary.name) / "core.sock")
        self.addCleanup(self.core.close)
        self.stop = threading.Event()
        self.identities = queue.Queue()
        self.errors = queue.Queue()

    def start(self, callback=None, expected=None):
        thread = hc.follow(self.core.path, expected or self.core.id, "t1",
                           callback or self.identities.put, self.errors.put, self.stop)

        def finish():
            self.stop.set()
            thread.join(4)
            self.assertFalse(thread.is_alive(), "observer did not stop")

        self.addCleanup(finish)
        return thread

    def test_pending_first_id_then_settings_refresh_and_stop(self):
        thread = self.start()
        self.assertIn("native conversation title", self.errors.get(timeout=3))
        self.core.event("event", {"seq": 11, "type": "title", "terminal": "t1", "data": {"title": SID}}, title=SID)
        self.assertEqual(self.identities.get(timeout=3)["session"], SID)
        self.native.threads[SID]["reasoningEffort"] = "max"
        self.core.event("heartbeat", {"seq": 11})
        self.assertEqual(self.identities.get(timeout=3)["effort"], "max")
        self.stop.set()
        thread.join(3)
        self.assertFalse(thread.is_alive())

    def test_native_registry_identity_changes_without_a_title_change(self):
        # Claude's registry updates sessionId in the same PID file on /resume;
        # the terminal title need not contain either UUID.
        selected = {"session": SID, "model": "claude-fable-5-2", "effort": "xhigh"}
        thread = hc.follow(self.core.path, self.core.id, "t1", self.identities.put,
                           self.errors.put, self.stop, identity_reader=lambda _: dict(selected))
        try:
            self.assertEqual(self.identities.get(timeout=3)["session"], SID)
            selected.update(session=OTHER, effort="high")
            self.core.event("heartbeat", {"seq": 11})
            changed = self.identities.get(timeout=3)
            self.assertEqual((changed["session"], changed["effort"]), (OTHER, "high"))
            self.assertEqual(self.native.calls, [])
        finally:
            self.stop.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(all(method in ("hello", "events.subscribe", "terminal.get") for method, _ in self.core.calls))

    def test_missed_snapshot_skips_old_events_and_switches_identity(self):
        self.core.info["title"] = SID
        self.start()
        self.assertEqual(self.identities.get(timeout=3)["session"], SID)
        self.native.threads[OTHER] = {**self.native.threads[SID], "id": OTHER}
        self.core.event("missed", {"seq": 20, "terminals": [{**self.core.info, "title": OTHER}]}, title=OTHER)
        self.assertEqual(self.identities.get(timeout=3)["session"], OTHER)
        self.native.threads[OTHER]["reasoningEffort"] = "max"
        self.core.event("event", {"seq": 19, "type": "finished", "terminal": "t1", "data": {"reason": "exited"}})
        self.core.event("event", {"seq": 21, "type": "status", "terminal": "t1", "data": {"status": {"state": "done"}}})
        self.assertEqual(self.identities.get(timeout=3)["effort"], "max")
        self.assertTrue(self.identities.empty())

    def test_native_title_can_precede_loaded_thread_publication(self):
        self.core.info["title"] = SID
        saved = self.native.threads.pop(SID)
        self.start()
        self.assertIn("0 loaded", self.errors.get(timeout=3))
        self.native.threads[SID] = saved
        self.assertEqual(self.identities.get(timeout=3)["session"], SID)

    def test_callback_refusal_does_not_become_a_successful_binding(self):
        self.core.info["title"] = SID
        calls = []
        repeated = threading.Event()

        def bind(row):
            calls.append(row)
            if len(calls) == 2:
                repeated.set()
            raise hc.Refusal("Conversation is closed; preserve its tombstone")

        self.start(bind)
        self.assertIn("tombstone", self.errors.get(timeout=3))
        self.core.event("heartbeat", {"seq": 10})
        self.assertTrue(repeated.wait(3))
        self.assertTrue(self.identities.empty())

    def test_core_identity_mismatch_never_subscribes_or_reads_native_state(self):
        self.start(expected="different-core")
        self.assertIn("identity changed", self.errors.get(timeout=3))
        self.assertEqual(self.native.calls, [])
        self.assertEqual([m for m, _ in self.core.calls], ["hello"])

    def test_disconnect_keeps_last_identity_and_reports_unavailable(self):
        self.core.info["title"] = SID
        self.start()
        self.assertEqual(self.identities.get(timeout=3)["session"], SID)
        self.core.close()
        self.assertIn("disconnected", self.errors.get(timeout=3))
        self.assertTrue(self.identities.empty())
        self.stop.set()

    def test_title_switch_during_resolution_cannot_persist_old_identity(self):
        self.core.info["title"] = SID
        resolve = hc.resolve

        def switched(title):
            result = resolve(title)
            self.core.info["title"] = OTHER
            return result

        with patch.object(hc, "resolve", side_effect=switched):
            self.start()
            self.assertIn("changed conversation", self.errors.get(timeout=3))
            self.assertTrue(self.identities.empty())
            self.stop.set()


if __name__ == "__main__":
    unittest.main()
