"""Failed native launches retain the terminal and require an explicit retry."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import herdr_claude as claude
import herdr_launch_hold as admission
import herdr_supervisor as supervisor
from herdr_core import Refusal
from herdr_sessions import Store
from test_herdr_launch_hold import stamp

SID = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
CORE = "a" * 32


class CoreFixture:
    def __init__(self, path, expected):
        if path != "/fixture/core.sock" or expected != CORE:
            raise Refusal("Foreign core")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def call(self, method, params):
        if method != "terminal.get" or params != {"terminal": "t1"}:
            raise AssertionError("Supervisor must only verify its own terminal")
        return {"address": "t1", "state": "live", "labels": {"flakelab.record": "held"}}


def fixture(path, failure):
    store = Store(Path(path))
    attempts = []

    def launch_once(*, initial, leased):
        try:
            with store.lease("held"):
                raise AssertionError("Supervisor released its lifetime lease")
        except Refusal:
            pass
        attempts.append({"initial": initial, "leased": leased, "pid": os.getpid(),
                         "brief": store.find("held").get("initial_prompt") if initial else None})
        store.update("held", attempts=attempts)
        if failure in ("live", "recovered"):
            store.exited("held", 0)
            return 0
        if len(attempts) == 1:
            if failure == "prepare":
                raise OSError("Native executable unavailable")
            if failure == "switched":
                store.identity("held", {"session": OTHER, "model": "other-model", "effort": "high"})
            return 1
        if failure == "twice" and len(attempts) == 2:
            return 2
        if failure == "switched":
            if store.find("held").get("current_session") != OTHER:
                raise AssertionError("Supervisor erased the displaced native identity")
            store.identity("held", {"session": SID})
        store.exited("held", 0)
        return 0

    def guard(_):
        if failure == "live" and store.find("held")["phase"] != "restoring":
            raise Refusal("This Claude conversation already has a live native process")

    with patch.object(supervisor, "Core", CoreFixture), patch.object(supervisor, "assert_no_live_claude", side_effect=guard):
        result = supervisor.supervise(store, "held", launch_once, initial=failure != "live")
    raise SystemExit(result)


class Supervisor(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        machine = self.root / "machine-id"
        machine.write_text("b" * 32)
        environment = patch.dict(os.environ, {"FLAKELAB_MACHINE_ID_FILE": str(machine),
                                              "HC_TERMINAL_ID": "t1", "HC_TERMINAL_SOCKET": "/fixture/core.sock"})
        environment.start()
        self.addCleanup(environment.stop)
        self.store = Store(self.root / "save.json")
        self.store.put({"key": "held", "session": SID, "tool": "claude", "open": True, "phase": "created",
                        "core": CORE, "socket": "/fixture/core.sock", "terminal": "t1",
                        "initial_prompt": "Original brief must run only once"})
        core = patch.object(supervisor, "Core", CoreFixture)
        core.start()
        self.addCleanup(core.stop)
        self.holders = []
        self.addCleanup(self.stop_holders)

    def spawn(self, failure="exit"):
        child = subprocess.Popen([sys.executable, "-u", __file__, "--fixture", str(self.store.path), failure],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.holders.append(child)
        self.wait_hold(child)
        return child

    def stop_holders(self):
        while self.holders:
            child = self.holders.pop()
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=5)

    @contextmanager
    def subtest(self, **params):
        # A failed subtest's holder keeps its lease; stop it before the next
        # subtest, or that one fails too, with "already has a running launcher".
        with self.subTest(**params):
            try:
                yield
            finally:
                self.stop_holders()

    def wait_hold(self, child):
        data = b""
        deadline = time.monotonic() + 5
        while b"\x1b\\" not in data:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([child.stdout], [], [], remaining)[0]:
                self.fail("Owned supervisor did not publish its hold")
            chunk = os.read(child.stdout.fileno(), 65536)
            if not chunk:
                self.fail(child.stderr.read().decode())
            data += chunk
        self.assertIn(b"Explicit resume may continue work", data)
        self.assertIn(b"state=blocked:kind=question:app=flakelab", data)

    def test_failed_launch_stays_live_with_lease_until_single_explicit_resume(self):
        for tool, failure in (("claude", "exit"), ("codex", "prepare")):
            with self.subtest(tool=tool):
                self.store.update("held", tool=tool, open=True, phase="created")
                with self.store.edit() as rows:
                    for field in ("restore_hold", "hold_release", "launch_error"):
                        rows["held"].pop(field, None)
                child = self.spawn(failure)
                row = self.store.find("held")
                self.assertEqual(row["phase"], "held")
                self.assertEqual(row["restore_hold"]["kind"], "launch_failure")
                self.assertEqual(row["restore_hold"]["tool"], tool)
                self.assertEqual(len(row["attempts"]), 1)
                self.assertIsNone(child.poll())
                with self.assertRaises(Refusal), self.store.lease("held"):
                    pass
                # A signal without the instance-bound release is not permission.
                before = stamp(self.store.path)
                os.kill(child.pid, signal.SIGUSR1)
                deadline = time.monotonic() + 5
                while stamp(self.store.path) == before:
                    if time.monotonic() >= deadline:
                        self.fail("Holder did not inspect an unrequested signal")
                    time.sleep(0.01)
                self.assertEqual(len(self.store.find("held")["attempts"]), 1)
                admission.release(self.store, SID)
                child.wait(timeout=5)
                self.assertEqual(child.returncode, 0)
                attempts = self.store.find("held")["attempts"]
                self.assertEqual([attempt["initial"] for attempt in attempts], [True, False])
                self.assertTrue(all(attempt["leased"] for attempt in attempts))
                self.assertEqual({attempt["pid"] for attempt in attempts}, {child.pid})
                self.assertIsNotNone(attempts[0]["brief"])
                self.assertIsNone(attempts[1]["brief"])
                with self.assertRaises(Refusal):
                    admission.release(self.store, SID)
                with self.store.lease("held"):
                    pass

    def test_each_failed_retry_requires_a_fresh_release(self):
        child = self.spawn("twice")
        first = self.store.find("held")["restore_hold"]
        admission.release(self.store, SID)
        self.wait_hold(child)
        second = self.store.find("held")["restore_hold"]
        self.assertNotEqual(first["nonce"], second["nonce"])
        self.assertEqual(first["pid"], second["pid"])
        self.assertEqual(len(self.store.find("held")["attempts"]), 2)
        self.assertIsNone(child.poll())
        admission.release(self.store, SID)
        child.wait(timeout=5)
        self.assertEqual(child.returncode, 0)
        self.assertEqual(len(self.store.find("held")["attempts"]), 3)

    def test_new_holder_never_inherits_a_failed_holders_release(self):
        for phase in ("held", "release_requested", "restoring", "launch_failed"):
            with self.subtest(phase=phase):
                old = {"kind": "launch_failure", "session": SID, "tool": "claude", "reason": "Previous start failed",
                       "command": admission.command(SID), "nonce": "0" * 64, "pid": 1, "start": "old", "exe": "/old"}
                self.store.update("held", open=True, phase=phase, restore_hold=old, attempts=[],
                                  hold_release={field: old[field] for field in ("nonce", "session", "pid", "start", "exe")})
                if phase == "launch_failed":
                    with self.store.edit() as rows:
                        rows["held"].pop("restore_hold")
                        rows["held"]["launch_error"] = "Previous start failed"
                child = self.spawn("recovered")
                row = self.store.find("held")
                self.assertEqual(row["attempts"], [])
                self.assertIsNone(child.poll())
                self.assertNotEqual(row["restore_hold"]["nonce"], old["nonce"])
                self.assertEqual(row["restore_hold"]["pid"], child.pid)
                self.assertNotIn("hold_release", row)
                admission.release(self.store, SID)
                child.wait(timeout=5)
                self.assertEqual(child.returncode, 0)
                attempts = self.store.find("held")["attempts"]
                self.assertEqual(len(attempts), 1)
                self.assertFalse(attempts[0]["initial"])
                self.assertIsNone(attempts[0]["brief"])

    def test_closed_and_invalid_records_never_launch_or_install_holds(self):
        for changes in ({"open": False}, {"session": None}, {"session": "unknown"}, {"tool": "shell"}):
            with self.subTest(changes=changes):
                self.store.update("held", open=True, session=SID, tool="claude", current_session=None)
                self.store.update("held", **changes)
                before = self.store.read()
                launch = Mock()
                with patch.object(admission, "await_release") as held, self.assertRaises(Refusal):
                    supervisor.supervise(self.store, "held", launch)
                launch.assert_not_called()
                held.assert_not_called()
                self.assertEqual(self.store.read(), before)

    def test_foreign_terminal_environment_or_core_label_never_writes(self):
        cases = ({"HC_TERMINAL_ID": "t2"}, {"HC_TERMINAL_SOCKET": "/foreign.sock"}, {})
        for environment in cases:
            with self.subTest(environment=environment):
                before = self.store.read()
                launch = Mock()
                with patch.dict(os.environ, environment), patch.object(CoreFixture, "call", return_value={
                        "address": "t1", "state": "live", "labels": {"flakelab.record": "foreign"}}), \
                        self.assertRaises(Refusal):
                    supervisor.supervise(self.store, "held", launch, initial=True)
                launch.assert_not_called()
                self.assertEqual(self.store.read(), before)

    def test_unknown_identity_after_initial_failure_is_retained_without_retry(self):
        self.store.update("held", session=None)
        launch = Mock(side_effect=OSError("native start unavailable"))
        with patch.object(admission, "await_release") as held, self.assertRaisesRegex(Refusal, "cannot retry"):
            supervisor.supervise(self.store, "held", launch, initial=True)
        launch.assert_called_once_with(initial=True, leased=True)
        held.assert_not_called()
        row = self.store.find("held")
        self.assertTrue(row["open"])
        self.assertEqual(row["phase"], "launch_failed")
        self.assertNotIn("restore_hold", row)

    def test_normal_exit_and_explicit_close_remain_final(self):
        for code in (0, 1):
            self.store.update("held", open=True)

            def launch(**_):
                self.store.exited("held", code)
                return code

            with patch.object(admission, "await_release") as held:
                self.assertEqual(supervisor.supervise(self.store, "held", launch, initial=True), code)
            held.assert_not_called()
            self.assertFalse(self.store.find("held")["open"])

    def family(self):
        self.store.update("held", name="lead", model="original-model", effort="ultra")
        self.store.put({"key": "worker", "session": "33333333-3333-4333-8333-333333333333", "open": True,
                        "tool": "claude", "parent_key": "held", "parent": SID, "terminal": "t2"})

    def test_native_switch_then_failure_retains_both_histories_and_retries_original_in_place(self):
        self.family()
        worker = self.store.find("worker")
        child = self.spawn("switched")
        owner = self.store.find("held")
        other = self.store.find(OTHER)
        self.assertEqual(owner["session"], SID)
        self.assertEqual(owner["current_session"], OTHER)
        self.assertEqual(owner["restore_hold"]["session"], SID)
        self.assertIn("remains saved separately", owner["restore_hold"]["reason"])
        self.assertEqual(other["phase"], "displaced")
        self.assertTrue(other["open"])
        self.assertEqual(self.store.find("worker"), worker)
        admission.release(self.store, SID)
        child.wait(timeout=5)
        self.assertEqual(child.returncode, 0)
        owner = self.store.find("held")
        other = self.store.find(OTHER)
        self.assertNotIn("current_session", owner)
        self.assertEqual(owner["terminal"], "t1")
        self.assertEqual([attempt["initial"] for attempt in owner["attempts"]], [True, False])
        self.assertTrue(other["open"])
        self.assertEqual(other["phase"], "displaced")
        self.assertEqual(other["model"], "other-model")
        self.assertIsNone(other["terminal"])
        self.assertEqual(self.store.find("worker"), worker)

    def test_validated_cold_mismatch_recovers_original_without_extra_hold(self):
        for tool in ("claude", "codex"):
            with self.subTest(tool=tool):
                self.family()
                self.store.update("held", tool=tool)
                self.store.identity("held", {"session": OTHER, "model": "other-model"})
                self.store.update(self.store.find(OTHER)["key"], tool=tool, terminal="t1")
                worker = self.store.find("worker")

                def launch(*, initial, leased):
                    self.assertFalse(initial)
                    self.assertTrue(leased)
                    self.assertEqual(self.store.find("held")["session"], SID)
                    self.assertEqual(self.store.find("held")["current_session"], OTHER)
                    self.store.identity("held", {"session": SID})
                    return 0

                with patch.object(supervisor, "assert_no_live_claude") as guard, \
                        patch.object(admission, "await_release") as held:
                    self.assertEqual(supervisor.supervise(self.store, "held", launch), 0)
                held.assert_not_called()
                self.assertEqual([call.args[0]["session"] for call in guard.call_args_list],
                                 [SID, OTHER] if tool == "claude" else [])
                self.assertTrue(self.store.find(OTHER)["open"])
                self.assertEqual(self.store.find(OTHER)["phase"], "displaced")
                self.assertEqual(self.store.find("worker"), worker)

    def test_invalid_displaced_binding_holds_original_without_launch_or_erasure(self):
        self.family()
        self.store.identity("held", {"session": OTHER})
        self.store.update(self.store.find(OTHER)["key"], core="foreign")
        launch = Mock()
        with patch.object(admission, "await_release", side_effect=Refusal("fixture hold reached")) as held, \
                self.assertRaisesRegex(Refusal, "fixture hold reached"):
            supervisor.supervise(self.store, "held", launch)
        launch.assert_not_called()
        self.assertEqual(held.call_args.args[2]["session"], SID)
        self.assertIn("no exact open displaced record", held.call_args.args[2]["reason"])
        self.assertEqual(self.store.find("held")["current_session"], OTHER)
        self.assertTrue(self.store.find(OTHER)["open"])

    def test_cold_claude_mismatch_with_live_displaced_native_holds_both_records(self):
        self.family()
        self.store.identity("held", {"session": OTHER})
        launch = Mock()

        def live_other(row):
            if row["session"] == OTHER:
                raise Refusal("Displaced native conversation is still live")

        with patch.object(supervisor, "assert_no_live_claude", side_effect=live_other), \
                patch.object(admission, "await_release", side_effect=Refusal("fixture hold reached")) as held, \
                self.assertRaisesRegex(Refusal, "fixture hold reached"):
            supervisor.supervise(self.store, "held", launch)
        launch.assert_not_called()
        self.assertIn("still live", held.call_args.args[2]["reason"])
        self.assertEqual(self.store.find("held")["current_session"], OTHER)
        self.assertTrue(self.store.find(OTHER)["open"])

    def test_claude_guard_uses_exact_uuid_and_verified_native_process_without_transcript(self):
        registry = self.root / ".claude/sessions"
        registry.mkdir(parents=True)
        (registry / "1.json").write_text(json.dumps({"sessionId": OTHER, "pid": 1}))
        (registry / "2.json").write_text(json.dumps({"sessionId": SID, "pid": 2}))
        with patch.object(claude, "HOME", self.root), patch.object(claude, "_process", return_value=False) as process:
            supervisor.assert_no_live_claude(self.store.find("held"))
            process.assert_called_once_with({"sessionId": SID, "pid": 2})
        with patch.object(claude, "HOME", self.root), patch.object(claude, "_process", return_value=True), \
                self.assertRaisesRegex(Refusal, "already has a live native"):
            supervisor.assert_no_live_claude(self.store.find("held"))

    def test_live_claude_elsewhere_keeps_holder_alive_without_starting_native(self):
        child = self.spawn("live")
        self.assertIsNone(child.poll())
        row = self.store.find("held")
        self.assertNotIn("attempts", row)
        self.assertEqual(row["phase"], "held")
        self.assertIn("already has a live native process", row["restore_hold"]["reason"])
        admission.release(self.store, SID)
        child.wait(timeout=5)
        self.assertEqual(child.returncode, 0)
        attempts = self.store.find("held")["attempts"]
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts[0]["initial"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--fixture":
        fixture(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
