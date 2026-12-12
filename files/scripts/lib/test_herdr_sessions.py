"""Recovery and control regressions against recorded native protocol shapes."""

import copy
import fcntl
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import herdr_sessions as hs
import herdr_codex
import herdr_claude
import herdr_helpers
import herdr_supervisor

SID = "01a224d6-a9a0-71b1-a215-e16d13a11d4b"
LEAD = "0b0e5d1a-2c3d-4e5f-8a9b-0c1d2e3f4a5b"
LEAD_SPACE = "flakelab-lead-claude-0b0e5d1a"
AGY = "0f1a7316-b4c8-4ae4-a724-884beade03d4"


def lead_caller(terminal=None, tool="claude", session=LEAD):
    return {"tool": tool, "session": session, "pid": 4242, "start": 99, "terminal": terminal}


class Core:
    id = "private-core"
    socket = "/private/core.sock"

    def __init__(self, record):
        self.calls = []
        self.info = {"address": "t2", "state": "live", "title": SID, "pid": os.getpid(),
                     "parent": "t1" if record.get("parent_key") else None,
                     "labels": {"flakelab.record": record["key"], "flakelab.session": SID}}
        self.others = {}
        self.document = {"value": {"spaces": [{"id": "private", "name": "Private", "tabs": []}]}, "version": 4}

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "terminal.get":
            if params["terminal"] == self.info["address"]:
                return self.info
            if params["terminal"] in self.others:
                return self.others[params["terminal"]]
            raise hs.RpcError({"data": {"kind": "not_found"}, "message": "Missing terminal"})
        if method == "terminal.list":
            labels = params.get("labels", {})
            return {"terminals": [value for value in [self.info, *self.others.values()]
                                  if all(value.get("labels", {}).get(k) == v for k, v in labels.items())]}
        if method == "terminal.run":
            address = "t" + str(10 + len(self.others))
            value = {"address": address, "state": "live", "labels": params["labels"],
                     "parent": params.get("parent"), "title": params["labels"]["flakelab.session"]}
            self.others[address] = value
            return value
        if method == "terminal.label":
            value = self.info if params["terminal"] == self.info["address"] else self.others[params["terminal"]]
            value["labels"].update(params["labels"])
            return value
        if method in ("terminal.keep", "events.subscribe"):
            return {}
        if method == "terminal.kill":
            self.info = {**self.info, "state": "finished", "reason": "killed", "signal": 1}
            return self.info
        if method == "doc.get":
            return copy.deepcopy(self.document)
        if method == "doc.set":
            self.document = {"value": params["value"], "version": params["version"] + 1}
            return {"version": self.document["version"]}
        raise AssertionError(method)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class Server:
    pages = hs.codex.Server.pages
    version = "0.172.0"

    def __init__(self):
        self.calls = []
        self.goal = None
        self.queued = []
        self.loaded = []
        self.thread = {"id": SID, "model": "gpt-6-astra", "reasoningEffort": "ultra",
                       "status": {"type": "idle"}, "turns": []}

    def need(self, obj, key, *args):
        return obj[key]

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "thread/read":
            return {"thread": copy.deepcopy(self.thread)}
        if method in ("turn/start", "turn/steer"):
            return {"turn": {"id": "running-turn", "status": "inProgress"}}
        if method == "thread/compact/start":
            return {}
        if method == "thread/goal/get":
            return {"goal": copy.deepcopy(self.goal)}
        if method == "thread/queue/list":
            return {"data": copy.deepcopy(self.queued), "nextCursor": None}
        if method == "thread/loaded/list":
            return {"data": self.loaded, "nextCursor": None}
        if method == "thread/backgroundTerminals/list":
            return {"data": [], "nextCursor": None}
        raise AssertionError(method)

    def close(self):
        pass


class Sessions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.machine = self.base / "machine-id"
        self.machine.write_text("a" * 32)
        # A private HOME: the box's own agy-lane.json (flakelab.agy.remoteControl) decides no test.
        self.env = patch.dict(os.environ, {"FLAKELAB_MACHINE_ID_FILE": str(self.machine), "HOME": str(self.base / "home"),
                                          "HC_TERMINAL_ID": "t2", "HC_TERMINAL_SOCKET": "/private/core.sock"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.store = hs.Store(self.base / "records.json")
        self.row = {"key": "record-1", "session": SID, "tool": "codex", "model": "gpt-6-astra", "effort": "ultra",
                    "cwd": str(self.base), "name": "worker", "parent": "parent-native", "parent_key": "parent-key",
                    "core": "private-core", "socket": "/private/core.sock", "terminal": "t2", "open": True,
                    "phase": "running"}
        self.store.put(self.row)
        self.core = Core(self.row)
        self.server = Server()
        self.native = patch.object(hs.codex, "Server", return_value=self.server)
        self.native.start()
        self.addCleanup(self.native.stop)
        for stub in (
            patch.object(hs, "ensure_codex"),
            patch.object(herdr_helpers, "inventory", return_value={"count": 0, "helpers": []}),
            patch.object(herdr_codex, "metadata", return_value={"session": SID, "model": "gpt-6-astra", "effort": "ultra"}),
            patch.object(herdr_codex, "follow", return_value=SimpleNamespace(join=lambda **_: None)),
            patch.object(herdr_claude, "metadata", return_value={"model": "claude-fable-5-2", "effort": "xhigh", "transcript": str(self.base / "native.jsonl")}),
            patch.object(herdr_claude, "input_marker", return_value="previous-input", create=True),
            patch.object(herdr_claude, "current", return_value={"session": SID}),
            # A person's shell by default, whatever agent runs the suite.
            patch.object(hs.session_map, "caller", return_value=None),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    def lead_home(self, *registry):
        """HOME holding Claude registry files, one per pid as Claude Code writes them."""
        home = self.base / "home"
        (home / ".claude/sessions").mkdir(parents=True, exist_ok=True)
        for pid, entry in enumerate(registry, 100):
            (home / ".claude/sessions" / f"{pid}.json").write_text(json.dumps(entry))
        env = patch.dict(os.environ, {"HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CODEX_HOME", None)
        return home

    def start_lead(self, caller, **env):
        args = SimpleNamespace(tool="claude", directory=str(self.base), prompt="the brief", prompt_file=None,
                               model=None, effort=None, name=None, parent=None, trust=False)
        with patch.dict(os.environ, env), patch.object(hs, "Core", return_value=self.core), \
                patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs.session_map, "caller", return_value=caller):
            return hs.start(args, self.store)

    def spaces(self):
        return {item["id"]: item for item in self.core.document["value"]["spaces"]}

    def run_labels(self):
        return [params["labels"] for method, params in self.core.calls if method == "terminal.run"]

    def test_recovery_argv_preserves_native_identity_without_input(self):
        for tool in ("codex", "claude"):
            with self.subTest(tool=tool):
                row = {**self.row, "tool": tool}
                argv = hs.native_argv(row)
                self.assertIn(SID, argv)
                self.assertIn("gpt-6-astra", argv)
                self.assertIn("ultra", " ".join(argv))
                self.assertNotIn("--session-id", argv)
                self.assertNotIn("--no-daemon", argv)
                self.assertNotIn("continue", argv)
                self.assertIn("--remote" if tool == "codex" else "--resume", argv)

    def test_missing_id_never_becomes_new_conversation(self):
        for sid in (None, "", "wrong"):
            with self.assertRaises(hs.Refusal):
                hs.native_argv({**self.row, "session": sid})

    def test_claude_initial_prompt_is_separated_with_double_dash(self):
        row = {"tool": "claude", "session": SID, "model": "opus", "effort": "high"}
        self.assertEqual(
            hs.native_argv(row, prompt="--flag-like", new=True),
            ["claude", "--session-id", SID, "--model", "opus", "--effort", "high", "--", "--flag-like"],
        )
        self.assertEqual(hs.native_argv({"tool": "claude", "session": SID}, prompt="", new=True),
                         ["claude", "--session-id", SID])
        self.assertEqual(hs.native_argv({"tool": "claude", "session": SID}),
                         ["claude", "--resume", SID])
        codex_argv = hs.native_argv({"tool": "codex", "session": None}, prompt="--flag-like", new=True)
        self.assertNotIn("--", codex_argv)
        self.assertNotIn("--flag-like", codex_argv)
        agy_argv = hs.native_argv({"tool": "agy", "session": None}, prompt="--flag-like", new=True)
        self.assertEqual(agy_argv, ["agy", "-i", "--flag-like"])

    def test_claude_recovery_never_uses_last_reply_as_missing_current_settings(self):
        self.store.update(self.row["key"], tool="claude", model=None, effort=None)
        historical = {"transcript": "/fixture/native.jsonl", "selection_state": "unobserved",
                      "last_model": "claude-fable-5-2", "last_effort": "xhigh"}
        with patch.object(hs, "for_record", return_value=self.core), \
                patch.object(herdr_claude, "metadata", return_value=historical), \
                patch.object(hs.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(hs.Refusal, "Neither native selection"):
                hs.launch(self.store, self.row["key"])
        popen.assert_not_called()
        self.assertTrue(self.store.find(self.row["key"])["open"])

    def test_claude_captured_null_effort_clears_old_saved_level(self):
        self.store.update(self.row["key"], tool="claude")
        selected = {"transcript": "/fixture/native.jsonl", "selection_state": "captured",
                    "model": "claude-no-effort-fixture", "effort": None}
        with patch.object(hs, "for_record", return_value=self.core), \
                patch.object(herdr_claude, "metadata", return_value=selected), \
                patch.object(hs.subprocess, "Popen", return_value=SimpleNamespace(wait=lambda: 0)) as popen:
            hs.launch(self.store, self.row["key"])
        self.assertNotIn("--effort", popen.call_args.args[0])
        self.assertIsNone(self.store.find(self.row["key"])["effort"])

    def test_message_does_not_override_a_more_recent_native_selection(self):
        self.server.thread.update(model="gpt-6.2-astra", reasoningEffort="max")
        hs.message(self.row, self.core, "An explicit new message")
        sent = next(params for method, params in self.server.calls if method == "turn/start")
        self.assertEqual(sent["threadId"], SID)
        self.assertNotIn("model", sent)
        self.assertNotIn("effort", sent)

    def test_read_and_attach_refuse_switched_native_conversation_for_both_tools(self):
        actual = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"
        for tool in ("codex", "claude"):
            self.store.update(self.row["key"], tool=tool)
            self.core.info["title"] = actual
            with patch.object(hs, "Store", return_value=self.store), \
                    patch.object(hs, "for_record", return_value=self.core), \
                    patch.object(herdr_claude, "current", return_value={"session": actual}), \
                    patch.object(hs.subprocess, "run") as attach:
                for flag in ("--read", "--attach"):
                    with self.subTest(tool=tool, flag=flag), self.assertRaises(hs.Refusal) as error:
                        hs.dispatch([flag, SID])
                    self.assertIn(SID, str(error.exception))
                    self.assertIn(actual, str(error.exception))
            attach.assert_not_called()
        self.assertFalse(any(method == "terminal.read" for method, _ in self.core.calls))

    def test_crash_before_first_exec_does_not_replay_brief(self):
        self.store.update(self.row["key"], tool="claude", phase="created", initial_prompt="Do the original work")
        child = SimpleNamespace(wait=lambda: -9)
        with patch.object(hs, "for_record", return_value=self.core), patch.object(hs.subprocess, "Popen", return_value=child) as popen:
            hs.launch(self.store, self.row["key"], initial=False)
        argv = popen.call_args.args[0]
        self.assertIn("--resume", argv)
        self.assertNotIn("Do the original work", argv)
        saved = self.store.find(self.row["key"])
        self.assertTrue(saved["open"])
        self.assertNotIn("initial_prompt", saved)
        self.assertFalse(self.server.calls)

    def test_normal_exit_stays_closed_and_cannot_restore(self):
        with patch.object(hs, "for_record", return_value=self.core), patch.object(hs.subprocess, "Popen", return_value=SimpleNamespace(wait=lambda: 0)):
            hs.launch(self.store, self.row["key"])
        self.assertFalse(self.store.find(self.row["key"])["open"])
        with patch.object(hs.subprocess, "Popen") as popen, self.assertRaises(hs.Refusal):
            hs.launch(self.store, self.row["key"])
        popen.assert_not_called()

    def test_concurrent_recovery_cannot_spawn_twice(self):
        with self.store.lease(self.row["key"]), patch.object(hs.subprocess, "Popen") as popen:
            with self.assertRaises(hs.Refusal):
                hs.launch(self.store, self.row["key"])
        popen.assert_not_called()

    def test_close_during_native_metadata_read_prevents_launch(self):
        def metadata(*_, **__):
            self.store.update(self.row["key"], open=False, phase="closed")
            return {"session": SID, "model": "gpt-6-astra", "effort": "ultra"}

        with patch.object(hs, "for_record", return_value=self.core), patch.object(herdr_codex, "metadata", side_effect=metadata), \
                patch.object(hs.subprocess, "Popen") as popen, self.assertRaises(hs.Refusal):
            hs.launch(self.store, self.row["key"])
        popen.assert_not_called()
        self.assertEqual(self.store.find(self.row["key"])["phase"], "closed")

    def test_other_machine_save_is_rejected(self):
        self.machine.write_text("b" * 32)
        with self.assertRaises(hs.Refusal):
            self.store.read()

    def test_different_terminal_record_is_never_controlled(self):
        self.core.info["labels"]["flakelab.record"] = "someone-else"
        with self.assertRaises(hs.Refusal):
            hs.message(self.row, self.core, "do work")
        self.assertFalse(self.server.calls)

    def test_switched_native_conversation_is_never_controlled_as_old_id(self):
        self.core.info["title"] = "01a224d4-9429-7981-afc2-666d030684d9"
        with self.assertRaises(hs.Refusal):
            hs.message(self.row, self.core, "do work")
        self.assertEqual([m for m, _ in self.server.calls], ["thread/read"])

    def test_idle_message_targets_exact_thread_without_overriding_native_settings(self):
        hs.message(self.row, self.core, "read the brief")
        method, params = self.server.calls[-1]
        self.assertEqual(method, "turn/start")
        self.assertEqual(params, {"threadId": SID,
                                  "input": [{"type": "text", "text": "read the brief"}]})
        self.assertEqual([method for method, _ in self.core.calls], ["terminal.get"])

    def test_closed_implicit_parent_never_becomes_an_unparented_new_lead(self):
        self.store.update(self.row["key"], open=False, phase="closed")
        with patch.dict(os.environ, {"CODEX_THREAD_ID": SID, "HC_TERMINAL_ID": "t1"}):
            with self.assertRaisesRegex(hs.Refusal, "closed or ambiguous"):
                hs.parent_record(self.store)
        self.assertFalse(self.core.calls)

    def test_conversation_resumed_outside_herdr_starts_workers_as_any_outside_session(self):
        # Its Herdr record is closed and it runs in another terminal now (claude --resume): the record is history.
        self.store.update(self.row["key"], open=False, phase="closed")
        for variable in ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID"):
            with patch.dict(os.environ, {variable: SID}):
                for other in ({"CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID"} - {variable}) | {"HC_TERMINAL_ID", "HC_TERMINAL_SOCKET"}:
                    os.environ.pop(other, None)
                self.assertIsNone(hs.parent_record(self.store))
        self.assertFalse(self.core.calls)

    def test_running_message_steers_only_observed_turn(self):
        self.server.thread.update(status={"type": "active", "activeFlags": []},
                                  turns=[{"id": "old-turn", "status": "completed"}, {"id": "running-turn", "status": "inProgress"}])
        hs.message(self.row, self.core, "new constraint", True)
        method, params = self.server.calls[-1]
        self.assertEqual(method, "turn/steer")
        self.assertEqual(params["expectedTurnId"], "running-turn")
        self.assertNotIn("turn/start", [m for m, _ in self.server.calls])

    def test_waiting_question_and_approval_cannot_receive_control(self):
        for flag in ("waitingOnApproval", "waitingOnUserInput"):
            for action in (lambda: hs.message(self.row, self.core, "yes"),
                           lambda: hs.compact(self.row, self.core),
                           lambda: hs.close(self.row, self.core, self.store)):
                self.server.calls.clear()
                self.server.thread["status"] = {"type": "active", "activeFlags": [flag]}
                with self.assertRaises(hs.Refusal):
                    action()
                self.assertEqual([m for m, _ in self.server.calls], ["thread/read"])
                self.assertNotIn("terminal.kill", [m for m, _ in self.core.calls])
                self.assertTrue(self.store.find(self.row["key"])["open"])

    def test_wait_cli_succeeds_only_for_completed_idle_work(self):
        states = {
            "idle": {"type": "idle"},
            "working": {"type": "active", "activeFlags": []},
            "approval": {"type": "active", "activeFlags": ["waitingOnApproval"]},
            "question": {"type": "active", "activeFlags": ["waitingOnUserInput"]},
            "error": {"type": "systemError"},
            "unloaded": {"type": "notLoaded"},
            "held": {"type": "idle"},
            "exited": {"type": "idle"},
        }
        for state, status in states.items():
            with self.subTest(state=state):
                self.store.put(self.row)
                self.server.thread["status"] = status
                self.core.info["state"] = "finished" if state == "exited" else "live"
                if state == "held":
                    self.store.update(self.row["key"], restore_hold=self.hold())
                with patch.object(hs, "Store", return_value=self.store), \
                        patch.object(hs, "for_record", return_value=self.core), \
                        patch("sys.stdout", new_callable=io.StringIO) as output:
                    result = hs.dispatch(["--wait", SID, "--timeout", "0"])
                observed = json.loads(output.getvalue())
                self.assertEqual(observed["state"], state)
                self.assertEqual(observed.get("timeout", False), state == "working")
                self.assertEqual(result, 0 if state == "idle" else 1)
        self.assertTrue(all(method == "thread/read" for method, _ in self.server.calls))
        self.assertTrue(all(method in ("terminal.get", "events.subscribe") for method, _ in self.core.calls))

    def test_state_cli_can_report_working_without_a_failed_exit(self):
        self.server.thread["status"] = {"type": "active", "activeFlags": []}
        with patch.object(hs, "Store", return_value=self.store), \
                patch.object(hs, "for_record", return_value=self.core), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(hs.dispatch(["--state", SID]), 0)
        self.assertEqual(json.loads(output.getvalue())["state"], "working")

    def test_close_preserves_live_workers_and_native_background_jobs(self):
        self.store.put({**self.row, "key": "child", "session": "other", "parent_key": self.row["key"]})
        with self.assertRaises(hs.Refusal):
            hs.close(self.row, self.core, self.store)
        self.assertFalse(self.core.calls)
        self.store.update("child", open=False)
        with patch.object(hs.codex, "close_check", return_value={"finished": False, "reasons": ["runs: compile"]}):
            with self.assertRaises(hs.Refusal):
                hs.close(self.row, self.core, self.store)
        self.assertTrue(self.store.find(self.row["key"])["open"])

    def test_close_intent_survives_lost_kill_reply(self):
        original = self.core.call

        def lost_reply(method, params):
            if method == "terminal.kill":
                self.assertFalse(self.store.find(self.row["key"])["open"])
                raise hs.Refusal("disconnected after kill")
            return original(method, params)

        with patch.object(self.core, "call", side_effect=lost_reply), patch.object(hs.codex, "close_check", return_value={"finished": True}):
            with self.assertRaises(hs.Refusal):
                hs.close(self.row, self.core, self.store)
        self.assertFalse(self.store.find(self.row["key"])["open"])

    def test_close_rechecks_worker_created_during_native_close_check(self):
        worker = {**self.row, "key": "new-worker", "session": "01a224d6-a9a0-71b1-a215-e16d13a11d4c",
                  "name": "new-worker", "terminal": "t3", "parent_key": self.row["key"], "parent": SID}

        def checked(_):
            # Creation may finish while the potentially slow native work check
            # runs. Close must inspect the resulting graph before its intent.
            with self.store.path.with_suffix(".reconcile.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.store.put(worker)
            return {"finished": True}

        with patch.object(hs.codex, "close_check", side_effect=checked), self.assertRaisesRegex(hs.Refusal, "workers first"):
            hs.close(self.row, self.core, self.store)
        self.assertTrue(self.store.find(self.row["key"])["open"])
        self.assertTrue(self.store.find(worker["key"])["open"])
        self.assertNotIn("terminal.kill", [method for method, _ in self.core.calls])

    def test_close_rechecks_native_title_switched_during_close_check(self):
        current = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"

        def checked(_):
            self.core.info["title"] = current
            return {"finished": True}

        with patch.object(hs.codex, "close_check", side_effect=checked), self.assertRaises(hs.Refusal) as failure:
            hs.close(self.row, self.core, self.store)
        self.assertIn(SID, str(failure.exception))
        self.assertIn(current, str(failure.exception))
        self.assertTrue(self.store.find(self.row["key"])["open"])
        self.assertNotIn("terminal.kill", [method for method, _ in self.core.calls])

    def test_close_rechecks_saved_identity_even_if_native_title_is_still_old(self):
        current = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"

        def checked(_):
            self.store.update(self.row["key"], session=current)
            return {"finished": True}

        with patch.object(hs.codex, "close_check", side_effect=checked), self.assertRaises(hs.Refusal):
            hs.close(self.row, self.core, self.store)
        self.assertTrue(self.store.find(self.row["key"])["open"])
        self.assertNotIn("terminal.kill", [method for method, _ in self.core.calls])

    def test_close_rechecks_descendants_at_durable_intent_after_final_native_read(self):
        original = self.core.call
        reads = 0

        def changed(method, params):
            nonlocal reads
            if method == "terminal.get":
                reads += 1
                if reads == 2:
                    self.store.put({**self.row, "key": "late-worker", "name": "late-worker", "parent_key": self.row["key"]})
            return original(method, params)

        with patch.object(self.core, "call", side_effect=changed), \
                patch.object(hs.codex, "close_check", return_value={"finished": True}), self.assertRaises(hs.Refusal):
            hs.close(self.row, self.core, self.store)
        self.assertTrue(self.store.find(self.row["key"])["open"])
        self.assertNotIn("terminal.kill", [method for method, _ in self.core.calls])

    def test_claude_close_callback_rechecks_graph_after_unlocked_input_guards(self):
        row = self.store.update(self.row["key"], tool="claude")
        state = {"state": "idle", "native": {"pid": 123, "procStart": "456"}}
        guards, keys = [], []

        def guard(session, core, expected=""):
            guards.append(expected)
            if len(guards) <= 2:
                with self.store.path.with_suffix(".reconcile.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if expected == "/exit":
                        self.store.put({**row, "key": "claude-worker", "name": "claude-worker", "parent_key": row["key"]})
            return state

        with patch.object(hs, "inspect", return_value=state), patch.object(herdr_claude, "input_guard", side_effect=guard), \
                patch.object(self.core, "call", side_effect=lambda method, params: keys.append(params["keys"])), \
                self.assertRaisesRegex(hs.Refusal, "workers first"):
            hs.close(row, self.core, self.store)
        self.assertEqual(keys, [list("/exit")])
        self.assertTrue(self.store.find(row["key"])["open"])

    def test_mixed_close_routes_every_target_even_when_legacy_target_is_first(self):
        for targets in (("legacy-native-id", SID), (SID, "legacy-native-id")):
            with self.subTest(targets=targets), patch.object(hs, "Store", return_value=self.store), \
                    patch.object(hs, "legacy", return_value=SimpleNamespace(returncode=1)) as legacy, \
                    patch.object(hs, "main", return_value=0) as managed:
                self.assertEqual(hs.dispatch(["--close", *targets]), 1)
            legacy.assert_called_once_with(["--close", "legacy-native-id"], self.store)
            managed.assert_called_once_with(["--close", SID])

    def test_lead_layout_preserves_existing_spaces_and_does_not_duplicate(self):
        lead = {**self.row, "parent": None}
        hs.layout(self.core, lead)
        hs.layout(self.core, lead)
        spaces = self.core.document["value"]["spaces"]
        self.assertEqual(spaces[0], {"id": "private", "name": "Private", "tabs": []})
        self.assertEqual(len(spaces[1]["tabs"]), 1)
        before = copy.deepcopy(self.core.document)
        hs.layout(self.core, self.row)
        self.assertEqual(self.core.document, before)

    def test_lane_of_a_lead_in_a_herdr_tab_goes_into_that_tab_space(self):
        self.lead_home({"sessionId": LEAD, "name": "Lead title", "nameSource": "user", "updatedAt": 1})
        self.core.others["t5"] = {"address": "t5", "state": "live", "labels": {"herdr.space": "private"}}
        row = self.start_lead(lead_caller("t5"))
        self.assertEqual((row["space"], self.store.find(row["key"])["space"]), ("private", "private"))
        self.assertEqual(self.run_labels()[-1]["herdr.space"], "private")
        spaces = self.spaces()
        self.assertEqual(list(spaces), ["private"])
        self.assertEqual(spaces["private"]["name"], "Private", "a space a person made keeps its name")
        self.assertEqual([tab["id"] for tab in spaces["private"]["tabs"]], ["lead-" + row["key"]])

    def test_lead_tab_space_counts_only_on_this_core_and_while_it_exists(self):
        self.lead_home()
        self.core.others["t5"] = {"address": "t5", "state": "live", "labels": {"herdr.space": "private"}}
        self.core.others["t6"] = {"address": "t6", "state": "live", "labels": {"herdr.space": "closed-space"}}
        cases = {"another core": ("t5", "/other/core.sock"), "space gone": ("t6", self.core.socket),
                 "terminal not on this core": ("t9", self.core.socket)}
        for case, (tid, sock) in cases.items():
            with self.subTest(case):
                row = self.start_lead(lead_caller(tid), HC_TERMINAL_SOCKET=sock)
                self.assertEqual(row["space"], LEAD_SPACE)
                self.assertEqual(self.run_labels()[-1]["herdr.space"], LEAD_SPACE)
                self.assertNotIn("closed-space", self.spaces())
                self.assertEqual(self.spaces()["private"]["tabs"], [])

    def test_lead_outside_herdr_gets_a_space_named_by_its_conversation_title(self):
        self.lead_home(
            {"sessionId": LEAD, "name": "Old title", "nameSource": "auto", "updatedAt": 100},
            {"sessionId": LEAD, "name": "Tycstation open MRs", "nameSource": "user", "updatedAt": 200},
            {"sessionId": LEAD, "name": "git-93", "nameSource": "derived", "updatedAt": 300},
            {"sessionId": SID, "name": "Another conversation", "nameSource": "user", "updatedAt": 400})
        row = self.start_lead(lead_caller())
        self.assertEqual(row["space"], LEAD_SPACE)
        space = self.spaces()[LEAD_SPACE]
        self.assertEqual(space["name"], "Tycstation open MRs")
        self.assertEqual([tab["id"] for tab in space["tabs"]], ["lead-" + row["key"]])
        self.assertEqual(self.run_labels()[-1]["herdr.space"], LEAD_SPACE)

    def test_lead_title_is_read_by_conversation_id_for_each_tool(self):
        home = self.lead_home({"sessionId": LEAD, "name": "git-93", "nameSource": "derived", "updatedAt": 1})
        (home / ".codex").mkdir()
        (home / ".codex/session_index.jsonl").write_text("".join(json.dumps(entry) + "\n" for entry in (
            {"id": SID, "thread_name": "First name"}, {"id": LEAD, "thread_name": "Other thread"},
            {"id": SID, "thread_name": "Guardian review"})))
        cache = home / ".gemini/antigravity-cli/cache"
        cache.mkdir(parents=True)
        (cache / "conversation_metadata.json").write_text(json.dumps(
            {"conversations": {SID: {"summary": {"Title": "Agy lead"}}}}))
        self.assertIsNone(hs.lead_title(lead_caller()), "a derived name is a folder number, no title")
        self.assertEqual(hs.lead_title(lead_caller(tool="codex", session=SID)), "Guardian review")
        self.assertEqual(hs.lead_title(lead_caller(tool="agy", session=SID)), "Agy lead")
        self.start_lead(lead_caller())
        self.assertEqual(self.spaces()[LEAD_SPACE]["name"], "claude 0b0e5d1a")

    def test_lane_started_from_a_person_shell_goes_to_agents(self):
        self.lead_home()
        for caller in (None, lead_caller(session=None)):
            with self.subTest(caller=caller):
                row = self.start_lead(caller)
                self.assertEqual(row["space"], "flakelab-agents")
                self.assertEqual(self.run_labels()[-1]["herdr.space"], "flakelab-agents")
                self.assertEqual(self.spaces()["flakelab-agents"]["name"], "Agents")
        self.assertFalse([space for space in self.spaces() if space.startswith("flakelab-lead-")])

    def test_worker_gets_no_space_label_or_tab(self):
        args = SimpleNamespace(tool="codex", directory=str(self.base), prompt="", prompt_file=None,
                               parent=SID, name="new-worker", model="gpt-6-astra", effort="ultra", trust=False)
        before = copy.deepcopy(self.core.document)
        with patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs, "parent_record", return_value=self.row), \
                patch.object(hs.session_map, "caller", return_value=lead_caller("t2")):
            row = hs.start(args, self.store)
        self.assertEqual(row["parent"], SID)
        self.assertNotIn("space", row)
        self.assertNotIn("herdr.space", self.run_labels()[-1])
        self.assertEqual(self.core.document, before)

    def test_space_is_written_with_its_name_after_its_record_and_before_the_terminal_runs(self):
        self.lead_home({"sessionId": LEAD, "name": "Lead title", "nameSource": "user", "updatedAt": 1})
        original, seen = self.core.call, []

        def recording(method, params):
            if method == "doc.set":
                named = {item["id"]: item.get("name") for item in params["value"]["spaces"]}.get(LEAD_SPACE)
                saved = LEAD_SPACE in {row.get("space") for row in self.store.read()["sessions"].values() if row["open"]}
                seen.append(("doc.set", named, saved))
            elif method in ("terminal.run", "terminal.label"):
                seen.append((method,))
            return original(method, params)

        with patch.object(self.core, "call", side_effect=recording):
            self.start_lead(lead_caller())
        self.assertEqual(seen[0], ("doc.set", "Lead title", True))
        self.assertEqual(seen[1], ("terminal.run",))

    def test_restore_keeps_the_record_space_and_old_records_stay_in_agents(self):
        self.lead_home({"sessionId": LEAD, "name": "Lead title", "nameSource": "user", "updatedAt": 1})
        lead = self.store.update(self.row["key"], parent=None, parent_key=None, space=LEAD_SPACE, caller=lead_caller())
        old = {key: value for key, value in lead.items() if key != "space"}  # every lane started before spaces
        hs.restore_terminal(self.store, self.core, lead)
        hs.restore_terminal(self.store, self.core, old)
        hs.restore_terminal(self.store, self.core, {**lead, "parent": SID}, parent_terminal="t1")
        labels = self.run_labels()
        self.assertEqual([item.get("herdr.space") for item in labels], [LEAD_SPACE, "flakelab-agents", None])
        self.assertEqual(self.spaces()[LEAD_SPACE]["name"], "Lead title")
        hs.layout(self.core, old)
        self.assertEqual([tab["id"] for tab in self.spaces()["flakelab-agents"]["tabs"]], ["lead-" + lead["key"]])
        self.assertEqual(self.spaces()[LEAD_SPACE]["tabs"], [])

    def test_layout_renames_a_lead_space_after_its_lead_title_changed(self):
        home = self.lead_home({"sessionId": LEAD, "name": "First", "nameSource": "auto", "updatedAt": 1})
        row = self.start_lead(lead_caller())
        self.assertEqual(self.spaces()[LEAD_SPACE]["name"], "First")
        registry = home / ".claude/sessions/100.json"
        registry.write_text(json.dumps({"sessionId": LEAD, "name": "Renamed", "nameSource": "user", "updatedAt": 2}))
        hs.layout(self.core, self.store.find(row["key"]))
        self.assertEqual(self.spaces()[LEAD_SPACE]["name"], "Renamed")
        registry.unlink()  # The lead exited: its registry file is gone, its last title stays.
        hs.layout(self.core, self.store.find(row["key"]))
        self.assertEqual(self.spaces()[LEAD_SPACE]["name"], "Renamed")
        self.assertEqual(len(self.spaces()[LEAD_SPACE]["tabs"]), 1)

    def test_a_doc_conflict_is_retried_on_the_new_version_without_losing_either_change(self):
        self.lead_home()
        original, conflicts = self.core.call, []

        def racing(method, params):
            if method == "doc.set" and not conflicts:
                conflicts.append(params["version"])
                # The app wrote in between: its space survives the retry.
                spaces = [*self.core.document["value"]["spaces"], {"id": "sp-new", "name": "New", "tabs": []}]
                self.core.document = {"value": {"spaces": spaces}, "version": self.core.document["version"] + 1}
                raise hs.RpcError({"data": {"kind": "conflict"}, "message": "version changed"})
            return original(method, params)

        with patch.object(self.core, "call", side_effect=racing):
            row = self.start_lead(lead_caller())
        self.assertEqual(conflicts, [4])
        spaces = self.spaces()
        self.assertEqual(spaces["sp-new"]["name"], "New")
        self.assertEqual(spaces[LEAD_SPACE]["name"], "claude 0b0e5d1a")
        self.assertEqual([tab["id"] for tab in spaces[LEAD_SPACE]["tabs"]], ["lead-" + row["key"]])
        self.assertEqual(self.run_labels()[-1]["herdr.space"], LEAD_SPACE)

    def test_an_empty_lead_space_is_removed_only_when_no_open_record_names_it(self):
        starting, ended, busy = ("flakelab-lead-claude-aaaaaaaa", "flakelab-lead-codex-bbbbbbbb",
                                 "flakelab-lead-claude-cccccccc")
        self.store.update(self.row["key"], open=False, phase="closed")
        base = {"tool": "claude", "session": None, "cwd": str(self.base), "parent": None, "parent_key": None,
                "core": self.core.id, "socket": self.core.socket, "terminal": None, "phase": "creating"}
        # A start between writing its space and adding its tab: its record already names the space.
        self.store.put({**base, "key": "starting", "name": "starting", "open": True, "space": starting})
        self.store.put({**base, "key": "ended", "name": "ended", "open": False, "phase": "closed", "space": ended})
        self.core.document["value"]["spaces"] += [
            {"id": "flakelab-agents", "name": "Agents", "tabs": []}, {"id": "sp-person", "name": "Mine", "tabs": []},
            {"id": starting, "name": "Starting", "tabs": []}, {"id": ended, "name": "Ended", "tabs": []},
            {"id": busy, "name": "Busy", "tabs": [{"id": "lead-x", "name": "x", "root": {}}]}]
        with patch.object(hs, "for_record", return_value=self.core):
            hs.snapshot(self.store)
            self.assertEqual(list(self.spaces()), ["private", "flakelab-agents", "sp-person", starting, busy])
            writes = len([method for method, _ in self.core.calls if method == "doc.set"])
            hs.snapshot(self.store)
        self.assertEqual(len([method for method, _ in self.core.calls if method == "doc.set"]), writes,
                         "nothing left to remove: the doc is not written")
        self.store.update("starting", open=False, phase="closed")
        lead = {**self.row, "key": "lead", "parent": None, "parent_key": None, "space": busy, "caller": lead_caller()}
        self.lead_home()
        hs.layout(self.core, lead)
        self.assertIn(starting, self.spaces(), "only a listing removes a space")
        self.assertEqual(len(self.spaces()[busy]["tabs"]), 2)
        with patch.object(hs, "for_record", return_value=self.core):
            hs.snapshot(self.store)
        self.assertEqual(list(self.spaces()), ["private", "flakelab-agents", "sp-person", busy])

    def test_a_listing_leaves_an_unreachable_core_as_it_is(self):
        self.store.update(self.row["key"], open=False, phase="closed", space=LEAD_SPACE,
                          socket=str(self.base / "no-core.sock"))
        self.assertEqual(hs.snapshot(self.store), [])

    def test_only_its_own_lead_space_and_agents_are_named(self):
        other = "flakelab-lead-codex-aaaaaaaa"
        self.lead_home({"sessionId": LEAD, "name": "Lead title", "nameSource": "user", "updatedAt": 1})
        self.core.document["value"]["spaces"] += [{"id": "sp-unnamed", "name": "", "tabs": []},
                                                  {"id": other, "name": "Lead A", "tabs": []}]
        self.core.others["t5"] = {"address": "t5", "state": "live", "labels": {"herdr.space": "sp-unnamed"}}
        self.core.others["t6"] = {"address": "t6", "state": "live", "labels": {"herdr.space": other}}
        for tid, space in (("t5", "sp-unnamed"), ("t6", other)):
            with self.subTest(space=space):
                row = self.start_lead(lead_caller(tid))
                hs.layout(self.core, self.store.find(row["key"]))
                self.assertEqual(row["space"], space)
                self.assertEqual(len(self.spaces()[space]["tabs"]), 1)
        self.assertEqual(self.spaces()["sp-unnamed"]["name"], "", "a person's unnamed space stays unnamed")
        self.assertEqual(self.spaces()[other]["name"], "Lead A", "another lead's space keeps its name")
        self.assertNotIn(LEAD_SPACE, self.spaces())

    def test_its_own_space_added_unnamed_by_the_app_gets_its_name(self):
        self.lead_home()
        self.core.document["value"]["spaces"] += [{"id": LEAD_SPACE, "name": "", "tabs": []},
                                                  {"id": "flakelab-agents", "name": "", "tabs": []}]
        lead = {**self.row, "parent": None, "parent_key": None, "space": LEAD_SPACE, "caller": lead_caller()}
        hs.layout(self.core, lead)
        hs.layout(self.core, {**lead, "key": "old", "space": None})
        self.assertEqual((self.spaces()[LEAD_SPACE]["name"], self.spaces()["flakelab-agents"]["name"]),
                         ("claude 0b0e5d1a", "Agents"))

    def test_a_second_lane_of_the_same_lead_writes_the_doc_before_its_terminal_runs(self):
        # The version moves even though the space is there: a removal that read the doc before this
        # record was saved fails its write and reads the save again.
        self.lead_home()
        self.start_lead(lead_caller())
        original, seen = self.core.call, []

        def recording(method, params):
            if method in ("doc.set", "terminal.run"):
                seen.append(method)
            return original(method, params)

        with patch.object(self.core, "call", side_effect=recording):
            self.start_lead(lead_caller())
        self.assertEqual(seen[:2], ["doc.set", "terminal.run"])

    def test_restore_runs_when_the_doc_cannot_be_written(self):
        self.lead_home()
        lead = self.store.update(self.row["key"], parent=None, parent_key=None, space=LEAD_SPACE, caller=lead_caller())
        original = self.core.call

        def refusing(method, params):
            if method == "doc.set":
                raise hs.RpcError({"data": {"kind": "invalid"}, "message": "document refused"})
            return original(method, params)

        with patch.object(self.core, "call", side_effect=refusing), \
                patch("sys.stderr", new_callable=io.StringIO) as notes:
            info = hs.restore_terminal(self.store, self.core, lead)
        self.assertEqual(info["labels"]["herdr.space"], LEAD_SPACE)
        self.assertIn("document refused", notes.getvalue())

    def test_a_saved_space_that_is_gone_and_not_flakelabs_falls_back_at_restore(self):
        self.lead_home({"sessionId": LEAD, "name": "Lead title", "nameSource": "user", "updatedAt": 1})
        original, order = self.core.call, []

        def recording(method, params):
            if method == "doc.set":
                order.append(self.store.find(self.row["key"])["space"])
            return original(method, params)

        cases = (("sp-closed", lead_caller(), LEAD_SPACE), ("sp-closed", lead_caller(session=None), "flakelab-agents"),
                 ("flakelab-lead-codex-aaaaaaaa", lead_caller(), LEAD_SPACE))
        for saved, caller, expected in cases:
            with self.subTest(saved=saved, caller=caller["session"]):
                lead = self.store.update(self.row["key"], parent=None, parent_key=None, space=saved, caller=caller)
                order.clear()
                with patch.object(self.core, "call", side_effect=recording):
                    info = hs.restore_terminal(self.store, self.core, lead)
                self.assertEqual(info["labels"]["herdr.space"], expected)
                self.assertEqual(self.store.find(self.row["key"])["space"], expected)
                self.assertEqual(order[0], expected, "the record names the space before the doc has it")
                self.assertNotIn(saved, self.spaces())
        self.assertEqual(self.spaces()[LEAD_SPACE]["name"], "Lead title")

    def closed_space_lead(self):
        """This lead in Herdr, its saved space and its terminal's label naming a space since closed."""
        self.lead_home()
        self.store.update(self.row["key"], parent=None, parent_key=None, space="sp-closed", caller=lead_caller(),
                          tool="claude")
        self.core.info["labels"]["herdr.space"] = "sp-closed"
        self.core.document = {"value": {"spaces": [{"id": "private", "name": "Private", "tabs": []}]}, "version": 4}

    def open_views(self, refuse=None):
        """--open; refuse names a method refused at its first call. The record's space at each doc write
        and label, and whether the lead space is in the doc then."""
        original, order, refused = self.core.call, [], []

        def recording(method, params):
            if method == refuse and not refused:
                refused.append(method)
                raise hs.RpcError({"data": {"kind": "invalid"}, "message": "refused"})
            if method in ("doc.set", "terminal.label"):
                in_doc = LEAD_SPACE in {item["id"] for item in (params.get("value") or self.core.document["value"])["spaces"]}
                order.append((method, self.store.find(self.row["key"])["space"], in_doc))
            return original(method, params)

        with patch.object(hs, "reconcile", return_value=[]), patch.object(hs, "for_record", return_value=self.core), \
                patch.object(herdr_claude, "observe", return_value={"state": "idle"}, create=True), \
                patch.object(self.core, "call", side_effect=recording):
            hs.snapshot(self.store, open_views=True)
        return order

    def test_a_saved_space_that_is_gone_and_not_flakelabs_falls_back_at_open(self):
        self.closed_space_lead()
        order = self.open_views()
        self.assertEqual(self.store.find(self.row["key"])["space"], LEAD_SPACE)
        self.assertNotIn("sp-closed", self.spaces())
        self.assertEqual([tab["id"] for tab in self.spaces()[LEAD_SPACE]["tabs"]], ["lead-" + self.row["key"]])
        # As create() places a lane: the record, then the space in the doc, then the live terminal's label.
        self.assertEqual(self.core.info["labels"]["herdr.space"], LEAD_SPACE)
        self.assertEqual(order[:2], [("doc.set", LEAD_SPACE, True), ("terminal.label", LEAD_SPACE, True)])
        self.assertNotIn("terminal.label", [method for method, *_ in self.open_views()], "nothing left to move")

    def test_an_interrupted_move_is_finished_at_the_next_open(self):
        for refuse in ("terminal.label", "doc.set"):
            with self.subTest(refused=refuse):
                self.closed_space_lead()
                self.open_views(refuse)
                self.assertEqual(self.store.find(self.row["key"])["space"], LEAD_SPACE, "the record moved first")
                self.assertEqual(self.core.info["labels"]["herdr.space"], "sp-closed")
                order = self.open_views()
                self.assertEqual(self.core.info["labels"]["herdr.space"], LEAD_SPACE)
                self.assertEqual(order[:2], [("doc.set", LEAD_SPACE, True), ("terminal.label", LEAD_SPACE, True)])
                self.assertNotIn("sp-closed", self.spaces())

    def test_a_finished_terminal_is_not_relabelled_when_its_space_falls_back(self):
        self.closed_space_lead()
        self.core.info.update(state="finished", reason="exited", exit_code=0)
        order = self.open_views()
        self.assertNotIn("terminal.label", [method for method, *_ in order])
        self.assertEqual(self.core.info["labels"]["herdr.space"], "sp-closed")

    def test_reconcile_moves_and_relabels_a_reused_lane(self):
        # At login a lane whose restore reply was lost is reused, not restored: it moves here.
        self.closed_space_lead()
        result = [{"key": self.row["key"], "session": SID, "state": "reused", "terminal": "t2"}]
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs.recovery, "reconcile", return_value=result):
            hs.reconcile(self.store)
        self.assertEqual(self.store.find(self.row["key"])["space"], LEAD_SPACE)
        self.assertEqual(self.core.info["labels"]["herdr.space"], LEAD_SPACE)
        self.assertEqual([tab["id"] for tab in self.spaces()[LEAD_SPACE]["tabs"]], ["lead-" + self.row["key"]])

    def test_here_takes_no_space_choice_and_removes_nothing(self):
        empty = "flakelab-lead-claude-aaaaaaaa"
        self.core.document["value"]["spaces"].append({"id": empty, "name": "Old lead", "tabs": []})
        self.core.info.update(parent=None, labels={"herdr.space": "private"})
        args = SimpleNamespace(tool="claude", directory=str(self.base), prompt="", prompt_file=None,
                               parent=None, name="here-lead", model=None, effort=None, trust=False)
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs.session_map, "caller", return_value=lead_caller("t2")), \
                patch.object(hs, "supervised_launch", side_effect=lambda store, key, initial: store.find(key)):
            row = hs.start(args, self.store, here=True)
        self.assertNotIn("space", row)
        labels = next(params["labels"] for method, params in self.core.calls if method == "terminal.label")
        self.assertEqual(labels["herdr.space"], "flakelab-agents")
        self.assertNotIn("terminal.run", [method for method, _ in self.core.calls])
        self.assertEqual(self.spaces()[empty], {"id": empty, "name": "Old lead", "tabs": []})
        self.assertEqual(self.spaces()["private"]["tabs"], [])

    def test_started_lead_is_reported_and_kept_when_its_tab_cannot_be_added(self):
        # terminal.run has started the lane and its launcher holds the brief: a caller told
        # the start failed would start a second lane.
        args = SimpleNamespace(tool="claude", directory=str(self.base), prompt="the brief", prompt_file=None,
                               model=None, effort=None, name=None, parent=None, trust=False)
        original = self.core.call
        failures = {"doc.get": OSError("document unreadable"),
                    "doc.set": hs.RpcError({"data": {"kind": "invalid"}, "message": "document refused"})}
        for method, error in failures.items():
            def failing(name, params, method=method, error=error):
                if name == method:
                    raise error
                return original(name, params)

            runs = len([name for name, _ in self.core.calls if name == "terminal.run"])
            with self.subTest(method=method), patch.object(hs, "Core", return_value=self.core), \
                    patch.object(hs, "parent_record", return_value=None), \
                    patch.object(self.core, "call", side_effect=failing), \
                    patch("sys.stderr", new_callable=io.StringIO) as notes:
                row = hs.start(args, self.store)
                self.assertEqual(len([name for name, _ in self.core.calls if name == "terminal.run"]), runs + 1)
                self.assertTrue(row["terminal"])
                saved = self.store.find(row["key"])
                self.assertEqual((saved["open"], saved["phase"], saved["terminal"], saved["initial_prompt"]),
                                 (True, "created", row["terminal"], "the brief"))
                self.assertIn(row["terminal"], notes.getvalue())
                self.assertIn(str(error), notes.getvalue())

    def test_start_passes_arguments_after_double_dash_to_the_first_launch_only(self):
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs, "Store", return_value=self.store), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(hs.main(["--dispatch", "--start", "claude", str(self.base), "--",
                                      "--permission-mode", "plan", "two words"]), 0)
        row = self.store.find(json.loads(out.getvalue())["key"])
        with patch.dict(os.environ, {"HC_TERMINAL_ID": row["terminal"]}), patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs.subprocess, "Popen", return_value=SimpleNamespace(wait=lambda: -9)) as popen:
            hs.launch(self.store, row["key"], initial=True)
            first = popen.call_args.args[0]
            hs.launch(self.store, row["key"], initial=False)
            again = popen.call_args.args[0]
        self.assertEqual(first, ["claude", "--session-id", row["session"], "--permission-mode", "plan", "two words"])
        self.assertEqual(again, ["claude", "--resume", row["session"], "--model", "claude-fable-5-2", "--effort", "xhigh"],
                         "a recovery resumes as tmux does: without them")

    def test_start_from_a_session_outside_herdr_saves_it_as_the_caller_and_lists_it(self):
        # A Windows Terminal lead is no Herdr record: no parent, but the map still knows who started the lane.
        lead = {"tool": "claude", "session": "0b0e5d1a-2c3d-4e5f-8a9b-0c1d2e3f4a5b", "pid": 4242, "start": 99,
                "terminal": None}
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs.session_map, "caller", return_value=lead), \
                patch.object(hs, "Store", return_value=self.store), patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(hs.main(["--dispatch", "--start", "claude", str(self.base), "--prompt", "brief"]), 0)
        row = self.store.find(json.loads(out.getvalue())["key"])
        self.assertEqual((row["parent"], row["caller"]), (None, lead))
        self.core.info = {**self.core.others[row["terminal"]], "address": row["terminal"], "pid": os.getpid()}
        with patch.object(herdr_claude, "current", return_value={"session": row["session"]}), \
                patch.object(herdr_claude, "observe", return_value={"state": "idle"}, create=True):
            listed = hs.inspect(row, self.core)
        self.assertEqual(listed["caller"], lead)

    def test_send_and_steer_are_counted_per_sender_for_the_map(self):
        lead = {"tool": "claude", "session": "0b0e5d1a-2c3d-4e5f-8a9b-0c1d2e3f4a5b", "pid": 4242, "start": 99}
        hs.sent(self.store, self.row["key"], sender=lead)
        hs.sent(self.store, self.row["key"], steer=True, sender=lead)
        hs.sent(self.store, self.row["key"], sender=None)  # a person's own shell: allowed, not counted
        saved = self.store.find(self.row["key"])
        self.assertTrue(saved["wake_allowed"])
        entry = saved["messages"]["claude:0b0e5d1a-2c3d-4e5f-8a9b-0c1d2e3f4a5b"]
        self.assertEqual((entry["count"], entry["steer"], entry["session"], entry["pid"]), (2, 1, lead["session"], 4242))
        self.assertEqual(len(saved["messages"]), 1)

    def test_start_refuses_arguments_after_double_dash_beside_a_lane_flag_as_tmux_does(self):
        for flag in (["--prompt", "the brief"], ["--model", "m"], ["--name", "n"], ["--trust"]):
            with self.subTest(flag=flag), patch.object(hs, "Core", return_value=self.core) as core, \
                    patch.object(hs, "Store", return_value=self.store), \
                    self.assertRaisesRegex(hs.Refusal, f"^{flag[0]} cannot be combined with -- args$"):
                hs.main(["--dispatch", "--start", "codex", str(self.base), *flag, "--", "--foo"])
            core.assert_not_called()

    def test_agent_environment_does_not_reuse_tycswap_start_link(self):
        with patch.dict(os.environ, {"TYCSWAP_START_HOLD": "old", "TYCSWAP_START_FAMILY": "old", "CLAUDECODE": "1",
                                     "CLAUDE_CONFIG_DIR": "/old/account", "CLAUDE_CODE_CHILD_SESSION": "1",
                                     "HC_TERMINAL_ID": "t2", "CODEX_HOME": "/shared/codex", "DISPLAY": ":0"}):
            env = hs.clean_agent_env()
        for key in ("TYCSWAP_START_HOLD", "TYCSWAP_START_FAMILY", "CLAUDECODE", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_CHILD_SESSION"):
            self.assertNotIn(key, env)
        self.assertEqual(env["CODEX_HOME"], "/shared/codex")
        self.assertEqual(env["HC_TERMINAL_ID"], "t2")
        self.assertEqual(env["DISPLAY"], ":0")

    def test_atomic_save_never_contains_partial_json(self):
        self.store.update(self.row["key"], model="new-model")
        value = json.loads(self.store.path.read_text())
        self.assertEqual(value["sessions"][self.row["key"]]["model"], "new-model")
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)

    def test_inherited_claude_resume_work_is_not_forwarded(self):
        directives = {"CLAUDE_CODE_RESUME_INTERRUPTED_TURN": "1", "CLAUDE_CODE_RESUME_PROMPT": "old work",
                      "CLAUDE_CODE_RESUME_FROM_SESSION": "old-native-id", "CLAUDE_BG_POST_CLEAR_RESPAWN": "1"}
        with patch.dict(os.environ, {**directives, "CLAUDE_CODE_DISABLE_DEFERRED_TOOL_RESUME": "1"}):
            env = hs.clean_agent_env()
        self.assertTrue(set(directives).isdisjoint(env))
        self.assertEqual(env["CLAUDE_CODE_DISABLE_DEFERRED_TOOL_RESUME"], "1")

    def switched_family(self):
        lead = {**self.row, "key": "lead", "session": "01a224d4-9429-7981-afc2-666d030684d9",
                "terminal": "t1", "parent": None, "parent_key": None, "name": "original-lead"}
        self.store.put(lead)
        worker = self.store.update(self.row["key"], parent_key="lead", parent=lead["session"])
        other = "01a224f6-8abc-7cf2-b963-285d87734d39"
        self.store.identity("lead", {"session": other, "model": "gpt-6-astra", "effort": "ultra", "cwd": str(self.base)})
        return lead, worker, other

    def test_switch_preserves_workers_without_stop_move_message_or_reparent(self):
        lead, worker, current = self.switched_family()
        self.assertEqual(self.store.find(worker["key"]), worker)
        saved = self.store.find("lead")
        self.assertEqual(saved["session"], lead["session"])
        self.assertEqual(saved["current_session"], current)
        self.assertTrue(saved["open"])
        self.assertEqual(self.core.calls, [])
        self.assertEqual(self.server.calls, [])

    def test_worker_message_and_compact_remain_available_during_lead_switch(self):
        _, worker, _ = self.switched_family()
        hs.message(worker, self.core, "worker instruction")
        self.assertEqual(self.server.calls[-1][0], "turn/start")
        hs.compact(worker, self.core)
        self.assertEqual(self.server.calls[-1][0], "thread/compact/start")
        with patch.object(hs.codex, "close_check", return_value={"finished": True}):
            hs.close(worker, self.core, self.store)
        self.assertEqual(self.core.calls[-1][0], "terminal.kill")
        self.assertTrue(self.store.find("lead")["open"])

    def test_lead_and_worker_notices_name_both_conversations(self):
        lead, worker, current = self.switched_family()
        for row in (lead, worker):
            notice = self.store.family_notice(row)
            self.assertIn(lead["session"], notice)
            self.assertIn(current, notice)
            self.assertIn("workers belong", notice)

    def test_same_terminal_original_resume_reunites_without_worker_restart(self):
        lead, worker, current = self.switched_family()
        self.store.identity("lead", {"session": lead["session"], "model": "gpt-6-astra", "effort": "ultra"})
        self.assertIsNone(self.store.family_notice(worker))
        self.assertEqual(self.store.find(worker["key"]), worker)
        displaced = self.store.find(current)
        self.assertTrue(displaced["open"])
        self.assertIsNone(displaced["terminal"])
        self.assertFalse(self.core.calls)

    def test_mismatch_save_retains_both_conversations_and_original_parent(self):
        lead, worker, current = self.switched_family()
        cold = hs.Store(self.store.path)
        self.assertEqual(cold.find("lead")["session"], lead["session"])
        self.assertEqual(cold.find(worker["key"])["parent"], lead["session"])
        self.assertEqual(cold.find(current)["parent"], None)
        self.assertTrue(cold.find(current)["open"])

    def test_native_name_absence_does_not_erase_managed_display_name(self):
        self.store.identity(self.row["key"], {"session": SID, "model": "gpt-6-astra", "effort": "ultra", "name": None})
        self.assertEqual(self.store.find(SID)["name"], "worker")

    def test_stale_lead_refuses_with_both_native_ids_and_worker_can_steer(self):
        lead, worker, current = self.switched_family()
        lead_core = Core(lead)
        lead_core.info.update(address="t1", title=current)
        with self.assertRaises(hs.Refusal) as failure:
            hs.message(self.store.find("lead"), lead_core, "new work")
        self.assertIn(lead["session"], str(failure.exception))
        self.assertIn(current, str(failure.exception))
        self.assertEqual([m for m, _ in self.server.calls], ["thread/read"])
        self.server.thread.update(status={"type": "active", "activeFlags": []},
                                  turns=[{"id": "worker-turn", "status": "inProgress"}])
        hs.message(worker, self.core, "worker constraint", True)
        self.assertEqual(self.server.calls[-1][0], "turn/steer")
        self.assertEqual(self.server.calls[-1][1]["threadId"], SID)

    def test_normal_exit_closes_current_shadow_and_preserves_original_family(self):
        lead, worker, current = self.switched_family()
        self.core.info.update(address="t1", labels={"flakelab.record": "lead", "flakelab.session": lead["session"]})
        with patch.dict(os.environ, {"HC_TERMINAL_ID": "t1"}), patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs.subprocess, "Popen", return_value=SimpleNamespace(wait=lambda: 0)):
            hs.launch(self.store, "lead")
        self.assertFalse(self.store.find(current)["open"])
        self.assertTrue(self.store.find("lead")["open"])
        self.assertTrue(self.store.find("lead")["family_detached"])
        self.assertEqual(self.store.find(worker["key"]), worker)
        self.assertIn("without reparenting", self.store.family_notice(worker))

    def test_repeated_mismatch_does_not_resurrect_closed_shadow(self):
        _, _, current = self.switched_family()
        shadow = self.store.find(current)
        self.store.update(shadow["key"], open=False, phase="closed", terminal=None)
        self.store.identity("lead", {"session": current, "model": "gpt-6-astra", "effort": "ultra"})
        saved = self.store.find(shadow["key"])
        self.assertFalse(saved["open"])
        self.assertIsNone(saved["terminal"])
        self.assertIn("does not reopen", self.store.find("lead")["identity_error"])
        with self.assertRaises(hs.Refusal):
            hs.message(saved, self.core, "cannot reopen via send")
        with self.assertRaises(hs.Refusal):
            hs.compact(saved, self.core)
        self.assertEqual(hs.close(saved, self.core, self.store)["state"], "closed")
        self.assertFalse(self.core.calls)
        self.assertFalse(self.server.calls)

    def test_multiple_switches_detach_prior_shadow_and_keep_its_verified_settings(self):
        _, _, first = self.switched_family()
        third = "01a224f6-8abc-7cf2-b963-285d87734d40"
        self.store.identity("lead", {"session": third, "model": "gpt-6-astra", "effort": "max"})
        self.assertIsNone(self.store.find(first)["terminal"])
        self.assertEqual(self.store.find(first)["effort"], "ultra")
        self.assertEqual(self.store.find(third)["terminal"], "t1")
        self.assertEqual(self.store.find(third)["effort"], "max")

    def test_reconciliation_recovers_worker_under_original_mismatched_terminal(self):
        lead, worker, current = self.switched_family()
        self.core.info.update(address="t1", title=current, parent=None,
                              labels={"flakelab.record": "lead", "flakelab.session": lead["session"]})
        self.store.update(worker["key"], terminal=None, phase="restoring", core_name="worker-stable")
        outcomes = hs.recovery.reconcile(self.store, self.core, hs.restore_terminal)
        self.assertEqual(next(item for item in outcomes if item["key"] == worker["key"])["state"], "restored")
        run = next(p for m, p in self.core.calls if m == "terminal.run")
        self.assertEqual(run["parent"], "t1")
        self.assertEqual(run["labels"]["flakelab.session"], SID)
        self.assertEqual(self.store.find(worker["key"])["parent"], lead["session"])
        self.assertEqual(self.store.find(current)["terminal"], "t1")
        self.assertEqual(sum(m == "terminal.run" for m, _ in self.core.calls), 1)

    def test_original_resume_allows_separate_shadow_restore_without_moving_worker(self):
        lead, worker, current = self.switched_family()
        self.store.identity("lead", {"session": lead["session"], "model": "gpt-6-astra", "effort": "ultra"})
        self.core.others["t1"] = {"address": "t1", "state": "live", "title": lead["session"], "parent": None,
                                  "labels": {"flakelab.record": "lead", "flakelab.session": lead["session"]}}
        outcomes = hs.recovery.reconcile(self.store, self.core, hs.restore_terminal)
        self.assertEqual(next(item for item in outcomes if item["session"] == current)["state"], "restored")
        shadow = self.store.find(current)
        self.assertNotIn("binding_key", shadow)
        self.assertNotEqual(shadow["terminal"], "t1")
        self.assertEqual(self.store.find(worker["key"]), worker)
        self.assertFalse(self.server.calls)

    def test_lost_restore_reply_is_adopted_once_by_label_without_brief(self):
        row = self.store.update(self.row["key"], terminal=None, phase="created", parent=None, parent_key=None,
                                core_name="immutable-name", name="display-changed", initial_prompt="Never replay me")
        self.core.info["labels"]["flakelab.record"] = "unrelated"
        original = self.core.call

        def lost_reply(method, params):
            result = original(method, params)
            if method == "terminal.run":
                raise hs.Refusal("reply lost after creation")
            return result

        with patch.object(self.core, "call", side_effect=lost_reply):
            first = hs.recovery.reconcile(self.store, self.core, hs.restore_terminal)
        second = hs.recovery.reconcile(self.store, self.core, hs.restore_terminal)
        self.assertEqual((first[0]["state"], second[0]["state"]), ("restored", "reused"))
        runs = [p for m, p in self.core.calls if m == "terminal.run"]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["name"], "immutable-name")
        self.assertEqual(runs[0]["argv"][-2:], ["--restore", row["key"]])
        self.assertNotIn("Never replay me", json.dumps(runs))
        self.assertNotIn("initial_prompt", self.store.find(row["key"]))

    def test_start_adoption_lock_released_before_here_native_wait(self):
        args = SimpleNamespace(tool="codex", directory=str(self.base), prompt="", prompt_file=None,
                               parent=None, name="empty-lead", model="gpt-6-astra", effort="ultra", trust=False)
        self.core.info["labels"] = {}
        self.core.info["parent"] = None

        def launched(store, key, initial):
            with store.path.with_suffix(".reconcile.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return store.find(key)

        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs, "supervised_launch", side_effect=launched):
            row = hs.start(args, self.store, here=True)
        self.assertIsNone(row["session"])
        self.assertEqual(row["terminal"], "t2")
        self.assertFalse(self.server.calls)

    def test_new_worker_checks_actual_parent_before_persisting_a_new_record(self):
        args = SimpleNamespace(tool="codex", directory=str(self.base), prompt="", prompt_file=None,
                               parent=SID, name="new-worker", model="gpt-6-astra", effort="ultra", trust=False)
        original = self.store.read()
        self.core.info["title"] = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"
        with patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs, "parent_record", return_value=self.row):
            with self.assertRaisesRegex(hs.Refusal, "runs conversation"):
                hs.start(args, self.store)
        self.assertEqual(self.store.read(), original)
        self.assertFalse(any(method == "terminal.run" for method, _ in self.core.calls))

    def test_open_reconciles_and_explicit_reconcile_dispatches_to_current_core(self):
        with patch.object(hs, "reconcile", return_value=[]) as reconcile, patch.object(hs, "for_record", return_value=self.core):
            hs.snapshot(self.store, open_views=True)
        reconcile.assert_called_once_with(self.store)
        with patch.object(hs, "Store", return_value=self.store), patch.object(hs, "Core", return_value=self.core) as current, \
                patch.object(hs.recovery, "reconcile", return_value=[]) as reconcile, patch("sys.stdout", new_callable=io.StringIO):
            hs.dispatch(["--reconcile"])
        current.assert_called_once_with(expected=None)
        reconcile.assert_called_once_with(self.store, self.core, hs.restore_terminal)

    def test_resume_unknown_id_reports_pending_without_new_session(self):
        self.store.update(self.row["key"], session=None, terminal=None, phase="created")
        with patch.object(hs, "Store", return_value=self.store), patch.object(hs, "legacy", return_value=SimpleNamespace(returncode=0)), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            hs.dispatch(["--resume"])
        self.assertIn("native conversation ID is not yet known", output.getvalue())
        self.assertNotIn("--attach None", output.getvalue())
        self.assertFalse(self.server.calls)

    def test_claude_close_intent_is_written_only_at_submission_and_survives_lost_enter(self):
        row = self.store.update(self.row["key"], tool="claude")
        native = {"pid": 123, "procStart": "456"}
        state = {"state": "idle", "native": native}
        calls = []

        def keys(method, params):
            calls.append(params["keys"])
            saved = self.store.find(row["key"])
            if params["keys"] == ["enter"]:
                self.assertEqual((saved["open"], saved["phase"]), (False, "closing"))
                raise hs.Refusal("Enter response lost")
            self.assertTrue(saved["open"])

        with patch.object(hs, "inspect", return_value=state), patch.object(herdr_claude, "input_guard", return_value=state), \
                patch.object(self.core, "call", side_effect=keys), self.assertRaises(hs.Refusal):
            hs.close(row, self.core, self.store)
        self.assertEqual(calls, [list("/exit"), ["enter"]])
        self.assertEqual(self.store.find(row["key"])["phase"], "closing")

    def test_claude_guard_failure_does_not_close_and_success_reports_pending_exit(self):
        row = self.store.update(self.row["key"], tool="claude")
        state = {"state": "idle", "native": {"pid": 123, "procStart": "456"}}
        with patch.object(hs, "inspect", return_value=state), patch.object(herdr_claude, "input_guard", side_effect=[state, hs.Refusal("draft changed")]), \
                patch.object(self.core, "call"), self.assertRaises(hs.Refusal):
            hs.close(row, self.core, self.store)
        self.assertTrue(self.store.find(row["key"])["open"])
        with patch.object(hs, "inspect", return_value=state), patch.object(herdr_claude, "input_guard", return_value=state), \
                patch.object(self.core, "call"):
            result = hs.close(row, self.core, self.store)
        self.assertEqual(result["state"], "closing")

    def test_save_does_not_close_kept_lost_or_original_mismatched_conversation(self):
        self.core.info.update(state="finished", reason="holder_lost", keep=True)
        with patch.object(hs, "for_record", return_value=self.core):
            hs.snapshot(self.store)
        self.assertTrue(self.store.find(self.row["key"])["open"])
        lead, _, current = self.switched_family()
        self.core.others["t1"] = {"address": "t1", "state": "finished", "reason": "exited", "parent": None,
                                  "labels": {"flakelab.record": "lead", "flakelab.session": lead["session"]}}
        with patch.object(hs, "for_record", return_value=self.core):
            hs.snapshot(self.store)
        self.assertTrue(self.store.find("lead")["open"])
        self.assertFalse(self.store.find(current)["open"])
        self.store.update(self.row["key"], open=False, phase="closed")
        hs.close(self.store.find("lead"), self.core, self.store)
        self.assertFalse(self.store.find("lead")["open"])

    def test_resume_existing_native_work_without_hold_or_added_input(self):
        for loaded in ([], [SID]):
            with self.subTest(loaded=loaded):
                self.server.goal = {"status": "active", "objective": "Existing native goal"}
                self.server.queued = [{"id": "existing-request", "input": [{"type": "text", "text": "Already requested"}]}]
                self.server.loaded = loaded
                before = copy.deepcopy((self.server.goal, self.server.queued))
                self.store.update(self.row["key"], open=True, phase="running", initial_prompt="Never replay")
                with patch.object(hs, "for_record", return_value=self.core), \
                        patch.object(herdr_supervisor, "Core", return_value=self.core), \
                        patch.object(hs.admission, "await_release", side_effect=AssertionError("Unexpected restore hold")) as held, \
                        patch.object(hs.subprocess, "Popen", return_value=SimpleNamespace(wait=lambda: 0)) as popen:
                    self.assertEqual(hs.supervised_launch(self.store, self.row["key"]), 0)
                held.assert_not_called()
                argv = popen.call_args.args[0]
                self.assertIn("resume", argv)
                self.assertIn(SID, argv)
                self.assertNotIn("Never replay", argv)
                self.assertEqual((self.server.goal, self.server.queued), before)
                self.assertFalse(any(method in ("turn/start", "turn/steer", "thread/goal/set", "thread/queue/delete")
                                     for method, _ in self.server.calls))

    def hold(self, reason="Native launch failed"):
        return {"held": True, "kind": "launch_failure", "tool": "codex", "reason": reason, "command": hs.admission.command(SID),
                "session": SID, **hs.admission.process(os.getpid())}

    def test_reconcile_restores_saved_conversation_without_replaying_brief(self):
        self.store.update(self.row["key"], terminal=None, phase="created", parent=None, parent_key=None,
                          core_name="held-native", initial_prompt="do not replay")
        self.core.info["labels"]["flakelab.record"] = "unrelated"
        with patch.object(hs, "Core", return_value=self.core):
            result = hs.reconcile(self.store)
        self.assertEqual(result[0]["state"], "restored")
        runs = [params for method, params in self.core.calls if method == "terminal.run"]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["argv"][-2:], ["--restore", self.row["key"]])
        self.assertEqual(runs[0]["labels"]["flakelab.session"], SID)
        self.assertTrue(self.store.find(self.row["key"])["terminal"])
        self.assertNotIn("initial_prompt", self.store.find(self.row["key"]))
        self.assertFalse(self.server.calls)

    def test_held_state_is_reachable_and_controls_never_type_or_submit_a_turn(self):
        row = self.store.update(self.row["key"], restore_hold=self.hold(), phase="held")
        self.core.info["title"] = "Native launch failed"
        result = hs.inspect(row, self.core, self.store)
        self.assertEqual(result["state"], "held")
        self.assertIn("may continue working", result["notice"])
        self.assertIn(hs.admission.command(SID), result["notice"])
        for action in (lambda: hs.message(row, self.core, "continue"), lambda: hs.compact(row, self.core)):
            with self.assertRaises(hs.Refusal):
                action()
        self.assertFalse(self.server.calls)
        self.assertTrue(all(method == "terminal.get" for method, _ in self.core.calls))

    def test_held_unloaded_conversation_closes_without_release_or_native_mutation(self):
        row = self.store.update(self.row["key"], restore_hold=self.hold(), phase="held")
        self.server.thread["status"] = {"type": "notLoaded"}
        native_before = copy.deepcopy(self.server.thread)
        original = self.core.call

        def killed(method, params):
            if method == "terminal.kill":
                self.assertFalse(self.store.find(row["key"])["open"])
            return original(method, params)

        with patch.object(self.core, "call", side_effect=killed), patch.object(hs.admission, "release") as release, \
                patch.object(hs.subprocess, "Popen") as popen:
            hs.close(row, self.core, self.store)
        self.assertEqual(self.server.thread, native_before)
        self.assertEqual([method for method, _ in self.server.calls],
                         ["thread/read", "thread/loaded/list", "thread/read", "thread/read"])
        self.assertFalse(self.store.find(row["key"])["open"])
        self.assertEqual(self.core.calls[-1], ("terminal.kill", {"terminal": "t2"}))
        release.assert_not_called()
        popen.assert_not_called()

    def test_held_view_cannot_close_already_running_native_work(self):
        row = self.store.update(self.row["key"], restore_hold=self.hold(), phase="held")
        self.server.thread["status"] = {"type": "active", "activeFlags": []}
        with self.assertRaisesRegex(hs.Refusal, "is working"):
            hs.close(row, self.core, self.store)
        self.assertTrue(self.store.find(row["key"])["open"])
        self.assertNotIn("terminal.kill", [method for method, _ in self.core.calls])
        self.assertTrue(all(method in ("thread/read", "thread/loaded/list", "thread/backgroundTerminals/list")
                            for method, _ in self.server.calls))

    def test_held_claude_failure_closes_only_its_wrapper_without_transcript_or_resume(self):
        row = self.store.update(self.row["key"], tool="claude", phase="held",
                                restore_hold={**self.hold(), "kind": "launch_failure", "tool": "claude"})
        with patch.object(herdr_claude, "HOME", self.base), patch.object(herdr_claude, "lifecycle") as lifecycle, \
                patch.object(hs.admission, "release") as release, patch.object(hs.subprocess, "Popen") as popen:
            hs.close(row, self.core, self.store)
        self.assertFalse(self.store.find(row["key"])["open"])
        self.assertEqual(self.store.find(row["key"])["phase"], "closed")
        self.assertEqual(self.core.calls[-1], ("terminal.kill", {"terminal": "t2"}))
        lifecycle.assert_not_called()
        release.assert_not_called()
        popen.assert_not_called()
        self.assertFalse(self.server.calls)

    def test_held_claude_failure_cannot_close_live_native_same_uuid_elsewhere(self):
        row = self.store.update(self.row["key"], tool="claude", phase="held",
                                restore_hold={**self.hold(), "kind": "launch_failure", "tool": "claude"})
        sessions = self.base / ".claude/sessions"
        sessions.mkdir(parents=True)
        (sessions / "111.json").write_text(json.dumps({"sessionId": SID, "pid": 111, "procStart": 222}))
        with patch.object(herdr_claude, "HOME", self.base), patch.object(herdr_claude, "_process", return_value=True), \
                self.assertRaisesRegex(hs.Refusal, "live native process"):
            hs.close(row, self.core, self.store)
        self.assertTrue(self.store.find(row["key"])["open"])
        self.assertNotIn("terminal.kill", [method for method, _ in self.core.calls])
        self.assertFalse(self.server.calls)

    def test_held_close_refuses_a_changed_terminal_process_instance(self):
        row = self.store.update(self.row["key"], tool="claude", phase="held",
                                restore_hold={**self.hold(), "kind": "launch_failure", "tool": "claude"})
        self.core.info["pid"] += 1
        with self.assertRaisesRegex(hs.Refusal, "held launcher process changed"):
            hs.close(row, self.core, self.store)
        self.assertTrue(self.store.find(row["key"])["open"])
        self.assertNotIn("terminal.kill", [method for method, _ in self.core.calls])

    def test_failure_hold_stays_visible_until_retry_spawns(self):
        self.store.update(self.row["key"], restore_hold=self.hold(), phase="restoring")

        def spawn(*_, **__):
            self.assertEqual(hs.inspect(self.store.find(self.row["key"]), self.core)["state"], "held")
            return SimpleNamespace(wait=lambda: 0)

        with patch.object(hs, "for_record", return_value=self.core), patch.object(hs.admission, "report"), \
                patch.object(hs.subprocess, "Popen", side_effect=spawn):
            hs.launch(self.store, self.row["key"])
        self.assertNotIn("restore_hold", self.store.find(self.row["key"]))

    def test_supervised_retry_keeps_lease_and_never_replays_initial_brief(self):
        self.store.update(self.row["key"], tool="claude", phase="created", initial_prompt="Only the first attempt")

        def released(store, key, hold):
            with self.assertRaisesRegex(hs.Refusal, "running launcher"):
                with store.lease(key):
                    self.fail("The failure wait released its launcher lease")
            store.update(key, phase="restoring", restore_hold={**hold, **hs.admission.process(os.getpid()), "nonce": "b" * 64})

        with patch.object(hs, "for_record", return_value=self.core), \
                patch.object(herdr_supervisor, "Core", return_value=self.core), \
                patch.object(herdr_supervisor, "assert_no_live_claude"), \
                patch.object(hs.admission, "await_release", side_effect=released) as held, \
                patch.object(hs.admission, "report"), \
                patch.object(hs.subprocess, "Popen", side_effect=[SimpleNamespace(wait=lambda: 1), SimpleNamespace(wait=lambda: 0)]) as popen:
            self.assertEqual(hs.supervised_launch(self.store, self.row["key"], initial=True), 0)
        held.assert_called_once()
        first, retry = [call.args[0] for call in popen.call_args_list]
        self.assertIn("Only the first attempt", first)
        self.assertNotIn("Only the first attempt", retry)
        self.assertIn("--resume", retry)
        self.assertIn(SID, retry)

    def test_open_parent_names_held_workers_and_their_release_commands(self):
        lead_id = "01a224d4-9429-7981-afc2-666d030684d9"
        lead = {**self.row, "key": "lead", "session": lead_id, "name": "lead", "terminal": "t1",
                "parent": None, "parent_key": None}
        self.store.put(lead)
        self.store.update(self.row["key"], parent=lead_id, parent_key="lead", restore_hold=self.hold(), phase="held")
        self.core.info.update(address="t1", title=lead_id, parent=None,
                              labels={"flakelab.record": "lead", "flakelab.session": lead_id})
        self.server.thread["id"] = lead_id
        result = hs.inspect(lead, self.core, self.store)
        self.assertEqual(result["state"], "idle")
        self.assertEqual(result["held_workers"][0]["session"], SID)
        self.assertIn("Held workers: worker", result["notice"])
        self.assertIn(SID, result["notice"])
        self.assertEqual(result["held_workers"][0]["resume_command"], hs.admission.command(SID))

    def test_resume_held_cli_uses_exact_live_binding_and_never_legacy(self):
        with patch.object(hs, "Store", return_value=self.store), patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs.admission, "release", return_value={"state": "release_requested"}) as release, \
                patch.object(hs, "legacy") as legacy, patch("sys.stdout", new_callable=io.StringIO):
            hs.dispatch(["--resume-held", SID])
        release.assert_called_once_with(self.store, SID)
        legacy.assert_not_called()
        self.core.info["labels"]["flakelab.record"] = "someone-else"
        with patch.object(hs, "Store", return_value=self.store), patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs.admission, "release") as release, self.assertRaises(hs.Refusal):
            hs.main(["--resume-held", SID])
        release.assert_not_called()

    def agy_home(self, settings=None):
        home = self.lead_home()
        cli = home / ".gemini/antigravity-cli"
        (cli / "conversations").mkdir(parents=True)
        if settings is not None:
            (cli / "settings.json").write_text(settings)
        return cli

    def agy_args(self, **values):
        folder = self.base / "agy project"
        folder.mkdir(exist_ok=True)
        return SimpleNamespace(**{"tool": "agy", "directory": str(folder), "prompt": "the brief", "prompt_file": None,
                                  "model": "gemini-4-neon", "effort": "high", "name": None, "parent": None,
                                  "trust": False, "timeout": 0, **values})

    def test_agy_start_trusts_its_folder_first_then_launches_its_brief_once_and_resumes_only_saved(self):
        cli = self.agy_home('{"colorScheme": "dark"}')
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None):
            row = hs.start(self.agy_args(), self.store)
        folder = str((self.base / "agy project").resolve())
        self.assertEqual(json.loads((cli / "settings.json").read_text()),
                         {"colorScheme": "dark", "trustedWorkspaces": [folder]})
        self.assertIn("agy named no conversation within 0 s; the lane runs", row["notice"])
        self.assertEqual(self.run_labels()[-1]["flakelab.tool"], "agy")
        child = SimpleNamespace(pid=4321, wait=lambda: -9)
        option = self.base / "home/.config/flakelab/agy-lane.json"
        option.parent.mkdir(parents=True)
        option.write_text('{"path": ["/plugin/bin"]}')
        with patch.dict(os.environ, {"HC_TERMINAL_ID": row["terminal"], "ANTIGRAVITY_CONVERSATION_ID": AGY}), \
                patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs.agy_lane, "follow", return_value=SimpleNamespace(join=lambda **_: None)) as follow, \
                patch.object(hs.subprocess, "Popen", return_value=child) as popen:
            hs.launch(self.store, row["key"], initial=True)
            first, options = popen.call_args.args[0], popen.call_args.kwargs
            self.assertEqual(follow.call_args.args[0], 4321)
            self.store.update(row["key"], session=AGY, open=True, phase="running")
            with self.assertRaisesRegex(hs.Refusal, "no saved conversation"):
                hs.launch(self.store, row["key"], initial=False)
            (cli / f"conversations/{AGY}.db").write_text("")
            hs.launch(self.store, row["key"], initial=False)
            again = popen.call_args.args[0]
        self.assertEqual(first, ["agy", "--model", "gemini-4-neon", "--effort", "high", "-i", "the brief"])
        self.assertEqual((options["cwd"], options["env"]["PWD"]), (folder, folder))
        # flakelab.agy.lanePath reaches a Herdr lane too: its launcher's environment is agy_lane's.
        self.assertTrue(options["env"]["PATH"].endswith(os.pathsep + "/plugin/bin"), options["env"]["PATH"])
        self.assertNotIn("ANTIGRAVITY_CONVERSATION_ID", options["env"])
        self.assertEqual(again, ["agy", "--conversation", AGY, "--model", "gemini-4-neon", "--effort", "high"])

    def remote_control_on(self):
        option = self.base / "home/.config/flakelab/agy-lane.json"
        option.parent.mkdir(parents=True)
        option.write_text('{"remoteControl": true}')

    def test_agy_remote_control_lane_starts_with_the_flag_and_takes_its_brief_as_its_first_message(self):
        cli = self.agy_home("{}")
        self.remote_control_on()
        states = iter(["starting", "working", "idle"])
        named = lambda store, row, prompted, seconds: store.update(row["key"], session=AGY, open=True, phase="running")
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs, "for_record", return_value=self.core), patch.object(hs.time, "sleep") as nap, \
                patch.object(hs, "agy_identity", side_effect=named) as identity, \
                patch.object(hs, "inspect", side_effect=lambda *_: {"state": next(states)}) as inspect, \
                patch.object(hs, "message", return_value={"submitted": True}) as message:
            row = hs.start(self.agy_args(timeout=5), self.store)
            # agy 1.5.30 drops -i's prompt beside --remote-control: the brief is the lane's first message,
            # sent once agy neither starts nor works.
            self.assertEqual(message.call_args.args[2], "the brief")
            # Its own two waits only: subprocess's wait polls time.sleep too, as often as its child takes.
            self.assertEqual((inspect.call_count, nap.call_args_list.count(unittest.mock.call(0.25))), (3, 2))
            self.assertEqual(row["session"], AGY)
            self.assertEqual(self.store.find(row["key"]).get("initial_prompt"), "")
            # One bound for both waits: past it nothing more is waited for.
            inspect.reset_mock()
            hs.start(self.agy_args(timeout=0, name="unwaited"), self.store)
            inspect.assert_not_called()
            # With the flag agy holds a conversation from its start: the start waits for it without a brief too.
            hs.start(self.agy_args(prompt=None, name="unbriefed"), self.store)
            self.assertIs(identity.call_args.args[2], True)
            # A brief that is not confirmed sent is the starter's to check: the lane runs with Remote Control on.
            states = iter(["idle"])
            message.side_effect = hs.Refusal("Herdr terminal.send: timed out; outcome unknown, not retried")
            with self.assertRaisesRegex(hs.Refusal, "started with Remote Control, but its brief is not confirmed sent "
                                                    r"\(Herdr terminal.send: timed out; outcome unknown, not retried\)"
                                                    ".*--read second .*--send second"):
                hs.start(self.agy_args(timeout=5, name="second"), self.store)
        child = SimpleNamespace(pid=4321, wait=lambda: -9)
        self.store.update(row["key"], session=None, phase="created")
        with patch.dict(os.environ, {"HC_TERMINAL_ID": row["terminal"]}), \
                patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs.agy_lane, "follow", return_value=SimpleNamespace(join=lambda **_: None)), \
                patch.object(hs.subprocess, "Popen", return_value=child) as popen:
            hs.launch(self.store, row["key"], initial=True)
            self.assertEqual(popen.call_args.args[0],
                             ["agy", "--remote-control", "--model", "gemini-4-neon", "--effort", "high"])
            # A first prompt among the words after -- wins over the flag as well.
            self.store.update(row["key"], session=None, phase="created", initial_args=["--add-dir", "x", "-i", "go"])
            hs.launch(self.store, row["key"], initial=True)
            self.assertEqual(popen.call_args.args[0],
                             ["agy", "--model", "gemini-4-neon", "--effort", "high", "--add-dir", "x", "-i", "go"])
            self.store.update(row["key"], session=AGY, open=True, phase="running")
            (cli / f"conversations/{AGY}.db").write_text("")
            hs.launch(self.store, row["key"], initial=False)
            self.assertEqual(popen.call_args.args[0], ["agy", "--remote-control", "--conversation", AGY,
                                                       "--model", "gemini-4-neon", "--effort", "high"])

    def test_agy_first_prompt_wins_over_remote_control_where_the_brief_cannot_be_sent(self):
        self.agy_home("{}")
        self.remote_control_on()
        note = "starts with its first prompt on the command line, so without Remote Control"
        cases = (({"prompt": "/home/me/plan.md is the plan"}, False, "/home/me/plan.md is the plan"),
                 ({}, True, "the brief"),
                 ({"prompt": None, "extra": ["-i", "go"]}, False, ""))
        self.core.info.update(parent=None, labels={"herdr.space": "private"})  # --here: this terminal holds no lane
        for values, here, kept in cases:
            with self.subTest(values=values, here=here), \
                    patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                    patch.object(hs.session_map, "caller", return_value=lead_caller("t2")), \
                    patch.object(hs, "supervised_launch", return_value={}), patch.object(hs, "agy_identity", side_effect=lambda s, r, *_: r), \
                    patch.object(hs, "message") as message, patch("sys.stderr", new_callable=io.StringIO) as said:
                hs.start(self.agy_args(**values), self.store, here=here)
                message.assert_not_called()
                self.assertIn(note, said.getvalue())
                self.assertEqual([r for r in self.store.read()["sessions"].values() if r["tool"] == "agy"][-1]["initial_prompt"], kept)
        # A blank prompt is none: the lane starts with the flag and says nothing.
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs, "agy_identity", side_effect=lambda s, r, *_: r), \
                patch("sys.stderr", new_callable=io.StringIO) as said:
            row = hs.start(self.agy_args(prompt=" \n"), self.store)
        self.assertEqual((said.getvalue(), self.store.find(row["key"])["initial_prompt"]), ("", ""))

    def test_agy_start_keeps_the_brief_on_the_command_line_while_remote_control_is_off(self):
        self.agy_home("{}")
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs, "message") as message, patch("sys.stderr", new_callable=io.StringIO) as said:
            row = hs.start(self.agy_args(), self.store)
        message.assert_not_called()
        self.assertEqual((said.getvalue(), self.store.find(row["key"])["initial_prompt"]), ("", "the brief"))

    def test_agy_start_refuses_an_unreadable_settings_file_before_anything_is_saved(self):
        self.agy_home('{"trustedWorkspaces": [')
        before = self.store.read()["sessions"]
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                self.assertRaisesRegex(hs.Refusal, "not valid JSON"):
            hs.start(self.agy_args(), self.store)
        self.assertEqual(self.store.read()["sessions"], before)
        self.assertNotIn("terminal.run", [method for method, _ in self.core.calls])

    def test_agy_start_waits_for_a_brief_its_launcher_already_took_from_the_record(self):
        brief = self.base / "brief.md"
        brief.write_text("the brief")
        for values in ({}, {"prompt": None, "prompt_file": str(brief)}):
            with self.subTest(values=values), patch.object(hs, "create", return_value={"key": "k", "initial_prompt": ""}), \
                    patch.object(hs, "agy_identity") as identity:
                hs.start(self.agy_args(**values), self.store)
            self.assertIs(identity.call_args.args[2], True)

    def test_agy_start_reports_an_agy_that_ended_before_naming_a_conversation(self):
        row = {**self.row, "tool": "agy", "session": None, "phase": "launching"}
        self.store.put(row)
        naps = []

        def nap(_):
            naps.append(1)
            self.assertLess(len(naps), 5, "waited out --timeout")
            if len(naps) == 1:
                self.store.update(row["key"], phase="launch_failed", launch_error="agy: exit status 1")

        with patch.object(hs.time, "sleep", side_effect=nap), patch.object(hs.time, "monotonic", return_value=0), \
                self.assertRaisesRegex(hs.Refusal, "agy ended before it named a conversation: agy: exit status 1"):
            hs.agy_identity(self.store, self.store.find(row["key"]), True, 30)
        self.store.update(row["key"], phase="launching")
        naps.clear()
        with patch.object(hs.time, "sleep", side_effect=lambda _: self.store.exited(row["key"], 1)), \
                patch.object(hs.time, "monotonic", return_value=0), self.assertRaisesRegex(hs.Refusal, "exit status 1"):
            hs.agy_identity(self.store, self.store.find(row["key"]), True, 30)

    def agy_lane_row(self):
        row = {**self.row, "tool": "agy", "session": AGY, "parent": None, "parent_key": None, "model": None,
               "effort": None}
        self.store.put(row)
        self.core.info["status"] = {"app": "antigravity", "state": "done"}
        sent = []
        original = self.core.call

        def call(method, params):
            if method != "terminal.send":
                return original(method, params)
            sent.append(params["text"])
            if self.core.info["status"].get("state") == "blocked":
                raise hs.RpcError({"data": {"kind": "blocked"}, "message": "terminal is blocked"})
            if params["text"] == "/exit":
                self.store.exited(row["key"], 0)
            return {"started": True, "status": "done", "turn": 1}

        stub = patch.object(self.core, "call", side_effect=call)
        stub.start()
        self.addCleanup(stub.stop)
        return row, sent

    def agy_state(self, state, session=AGY):
        return patch.object(hs.agy_lane, "observe", return_value={"state": state, "session": session, "pid": 80})

    def test_agy_takes_a_message_compact_and_close_only_while_idle_and_never_a_steer(self):
        row, sent = self.agy_lane_row()
        # Before its first hook, agy counts as idle only once it reports idle to Herdr itself.
        for state, status in (("working", {"app": "antigravity", "state": "done"}), ("starting", None)):
            self.core.info["status"] = status
            with self.subTest(state=state), self.agy_state(state), self.assertRaisesRegex(hs.Refusal, state):
                hs.message(row, self.core, "next")
        with self.agy_state("idle"), self.assertRaisesRegex(hs.Refusal, "--steer is not supported"):
            hs.message(row, self.core, "next", steer=True)
        self.core.info["status"] = {"app": "antigravity", "state": "blocked", "kind": "permission"}
        with self.agy_state("working"), self.assertRaisesRegex(hs.Refusal, "waiting_for_approval"):
            hs.compact(row, self.core)
        with self.agy_state("idle", session="6f1c0d2e-2222-4a2b-8c3d-000000000002"), \
                self.assertRaisesRegex(hs.Refusal, "No command was sent"):
            hs.message(row, self.core, "next")
        self.assertEqual(sent, [])
        self.core.info["status"] = {"app": "antigravity", "state": "done"}
        with self.agy_state("idle"):
            self.assertTrue(hs.message(row, self.core, "next")["submitted"])
            hs.compact(row, self.core)
            closed = hs.close(row, self.core, self.store)
        self.assertEqual(sent, ["next", "/compact", "/exit"])
        self.assertEqual((closed["state"], self.store.find(row["key"])["open"]), ("closed", False))

    def test_agy_types_under_herdrs_idle_precondition_where_agy_reports_idle(self):
        row, sent = self.agy_lane_row()
        params = []
        original = self.core.call

        def call(method, values):
            if method == "terminal.send":
                params.append({key: value for key, value in values.items() if key != "text"})
            return original(method, values)

        with patch.object(self.core, "call", side_effect=call), self.agy_state("idle"):
            for status, guard in (("idle", {"if": "idle"}), ("done", {})):
                self.core.info["status"] = {"app": "antigravity", "state": status}
                hs.message(row, self.core, "next")
                self.assertEqual(params.pop(), {"terminal": row["terminal"], **guard})
        self.assertEqual(sent, ["next", "next"])

    def test_a_named_agy_lane_whose_agy_holds_no_conversation_is_not_idle(self):
        row, sent = self.agy_lane_row()
        self.core.info["status"] = {"app": "antigravity", "state": "idle"}
        with self.agy_state("starting", session=None):
            for verb in (lambda: hs.message(row, self.core, "next"), lambda: hs.compact(row, self.core),
                         lambda: hs.close(row, self.core, self.store)):
                with self.subTest(verb=verb), self.assertRaisesRegex(hs.Refusal, "starting"):
                    verb()
        self.assertEqual(sent, [])
        self.assertTrue(self.store.find(row["key"])["open"])

    def test_an_agy_lane_without_agy_is_starting_only_while_its_launcher_runs(self):
        row, sent = self.agy_lane_row()
        self.core.info["status"] = None
        for argv, expected in ((["python3", "/x/lib/herdr_sessions.py", "--launch", row["key"]], "starting"),
                               (["-zsh"], None)):
            procs = SimpleNamespace(argv=lambda pid, argv=argv: argv)
            with self.subTest(argv=argv), self.agy_state("exited", session=None), \
                    patch.object(hs.session_map, "Procs", return_value=procs):
                if expected:
                    self.assertEqual(hs.inspect(row, self.core)["state"], expected)
                else:
                    with self.assertRaisesRegex(hs.Refusal, "neither agy nor its flakelab launcher"):
                        hs.message(row, self.core, "next")
        self.assertEqual(sent, [])

    def test_agy_close_keeps_the_lane_open_when_herdr_typed_nothing(self):
        row, sent = self.agy_lane_row()
        original = self.core.call

        def blocked_at_send(method, params):
            if method == "terminal.send":
                self.core.info["status"] = {"app": "antigravity", "state": "blocked", "kind": "permission"}
            return original(method, params)

        with self.agy_state("idle"), patch.object(self.core, "call", side_effect=blocked_at_send), \
                self.assertRaisesRegex(hs.RpcError, "blocked"):
            hs.close(row, self.core, self.store)
        saved = self.store.find(row["key"])
        self.assertEqual((sent, saved["open"], saved["phase"]), (["/exit"], True, "running"))

    def test_agy_close_leaves_a_record_its_launcher_closed_and_reopens_one_whose_agy_runs_on(self):
        row, sent = self.agy_lane_row()
        original = self.core.call

        def exited_then_refused(method, params):
            if method == "terminal.send":
                self.store.exited(row["key"], 0)
                raise hs.RpcError({"data": {"kind": "blocked"}, "message": "terminal is blocked"})
            return original(method, params)

        with self.agy_state("idle"), patch.object(self.core, "call", side_effect=exited_then_refused), \
                self.assertRaises(hs.RpcError):
            hs.close(row, self.core, self.store)
        saved = self.store.find(row["key"])
        self.assertEqual((saved["open"], saved["phase"]), (False, "closed"))

        self.store.update(row["key"], open=True, phase="running")
        clock = iter(range(0, 100, 5))

        def ignored(method, params):
            if method == "terminal.send":
                sent.append(params["text"])
                return {"started": True}
            return original(method, params)

        with self.agy_state("idle"), patch.object(self.core, "call", side_effect=ignored), \
                patch.object(hs.time, "sleep"), patch.object(hs.time, "monotonic", side_effect=lambda: next(clock)), \
                self.assertRaisesRegex(hs.Refusal, "has not exited after /exit"):
            hs.close(row, self.core, self.store)
        saved = self.store.find(row["key"])
        self.assertEqual((sent[-1], saved["open"], saved["phase"]), ("/exit", True, "running"))

        # agy ended with its terminal before the launcher recorded it: nothing to reopen.
        clock = iter(range(0, 100, 5))

        def gone(method, params):
            if method == "terminal.get" and sent[-1:] == ["/exit"] and len(sent) == 2:
                raise hs.RpcError({"data": {"kind": "not_found"}, "message": "no terminal t1"})
            return ignored(method, params)

        with self.agy_state("idle"), patch.object(self.core, "call", side_effect=gone), \
                patch.object(hs.time, "sleep"), patch.object(hs.time, "monotonic", side_effect=lambda: next(clock)):
            self.assertEqual(hs.close(row, self.core, self.store)["state"], "closing")
        self.assertEqual(self.store.find(row["key"])["phase"], "closing")

    def test_a_timed_out_agy_close_leaves_the_lane_idle_and_closable(self):
        row, sent = self.agy_lane_row()
        (self.base / "run").mkdir(exist_ok=True)
        hold = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.base / "run")})
        hold.start()
        self.addCleanup(hold.stop)
        hs.agy_lane.record(AGY, 80, 8000, "idle", "Stop")
        native = {"session": AGY, "pid": 80, "start": 8000}

        def observe(pid):  # what the hooks' file says, as agy_lane.turn reads it
            return {**native, "state": json.loads(hs.agy_lane.state_file(AGY, 80, 8000).read_text())["state"]}

        original, clock = self.core.call, iter(range(0, 100, 5))

        def ignored(method, params):
            if method == "terminal.send":
                sent.append(params["text"])
                return {"started": True}
            return original(method, params)

        # /exit runs no turn, so no hook would replace a working mark.
        with patch.object(hs.agy_lane, "observe", side_effect=observe), \
                patch.object(self.core, "call", side_effect=ignored), patch.object(hs.time, "sleep"), \
                patch.object(hs.time, "monotonic", side_effect=lambda: next(clock)):
            with self.assertRaisesRegex(hs.Refusal, "has not exited after /exit"):
                hs.close(row, self.core, self.store)
            self.assertEqual(hs.inspect(self.store.find(row["key"]), self.core)["state"], "idle")
            clock = iter(range(0, 100, 5))
            with self.assertRaisesRegex(hs.Refusal, "has not exited after /exit"):
                hs.close(self.store.find(row["key"]), self.core, self.store)
            # A terminal that finished with agy is not a running agy, whatever its last pid holds.
            self.core.info["state"] = "finished"
            clock = iter(range(0, 100, 5))
            with patch.object(hs, "inspect", return_value={"state": "idle", "native": native, "herdr": self.core.info}):
                self.assertEqual(hs.close(self.store.find(row["key"]), self.core, self.store)["state"], "closing")
        self.assertEqual(sent, ["/exit"] * 3)

    def test_agy_close_types_nothing_once_another_agy_runs_in_the_terminal(self):
        row, sent = self.agy_lane_row()
        pids = iter([80, 81])
        with patch.object(hs.agy_lane, "observe",
                          side_effect=lambda pid: {"state": "idle", "session": AGY, "pid": next(pids), "start": 1}), \
                self.assertRaisesRegex(hs.Refusal, "agy changed during close"):
            hs.close(row, self.core, self.store)
        self.assertEqual((sent, self.store.find(row["key"])["open"]), ([], True))

    def test_agy_close_takes_herdrs_precondition_from_what_agy_reported_under_the_lock(self):
        row, sent = self.agy_lane_row()
        params, original = [], self.core.call
        native = {"session": AGY, "pid": 80, "start": 1}
        seen = iter([{"state": "idle", "native": {**native, "status": status}, "herdr": self.core.info}
                     for status in ("idle", "done")])

        def call(method, values):
            if method == "terminal.send":
                params.append(values)
            return original(method, values)

        with patch.object(hs, "inspect", side_effect=lambda *_: next(seen)), \
                patch.object(self.core, "call", side_effect=call):
            hs.close(row, self.core, self.store)
        self.assertEqual(params, [{"terminal": row["terminal"], "text": "/exit"}])

    def test_agy_takes_no_slash_command_as_a_message(self):
        row, sent = self.agy_lane_row()
        for text in ("/usage", "  /model gemini-4-neon"):
            with self.subTest(text=text), self.agy_state("idle"), self.assertRaisesRegex(hs.Refusal, "slash command"):
                hs.message(row, self.core, text)
        self.assertEqual(sent, [])

    def test_agy_start_reads_its_prompt_once(self):
        self.agy_home()
        reads = iter(["the brief", ""])  # a --prompt-file stream gives its text once
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs, "prompt_of", side_effect=lambda args: next(reads)):
            row = hs.start(self.agy_args(), self.store)
        self.assertEqual(self.store.find(row["key"])["initial_prompt"], "the brief")
        self.assertIn("agy named no conversation within 0 s", row["notice"])

    def test_agy_wait_polls_its_hooks_until_the_turn_ends(self):
        row, _ = self.agy_lane_row()
        states = iter(["working", "working", "idle"])
        with patch.object(hs.agy_lane, "observe", side_effect=lambda pid: {"state": next(states), "session": AGY}), \
                patch.object(hs.time, "sleep"):
            self.assertEqual(hs.wait(row, self.core, self.store, 30)["state"], "idle")
        self.assertNotIn("events.subscribe", [method for method, _ in self.core.calls])

    def test_native_help_lists_hold_release_and_close_flags_never_fall_into_legacy(self):
        with patch.object(hs, "Store", return_value=self.store), patch("sys.stdout", new_callable=io.StringIO) as output, \
                self.assertRaises(SystemExit) as exit_status:
            hs.dispatch(["--help"])
        self.assertEqual(exit_status.exception.code, 0)
        self.assertIn("--resume-held", output.getvalue())
        for argv in (["--close", "--force", SID], ["--close", SID, "--archive"]):
            with patch.object(hs, "Store", return_value=self.store), patch.object(hs, "legacy") as legacy, \
                    self.assertRaisesRegex(hs.Refusal, "not supported"):
                hs.dispatch(argv)
            legacy.assert_not_called()
        self.assertFalse(self.core.calls)

    def test_close_force_and_archive_of_tmux_lanes_reach_tmux_and_herdr_records_stay_refused(self):
        # A lane the box started in tmux before the switch keeps its tmux close flags.
        for argv in (["--close", "--force", "@102"], ["--close", "@102", "--archive"],
                     ["--close", "--force", "--archive", "@102", "@103"]):
            with self.subTest(argv=argv), patch.object(hs, "Store", return_value=self.store), \
                    patch.object(hs, "legacy", return_value=SimpleNamespace(returncode=2)) as legacy:
                self.assertEqual(hs.dispatch(argv), 2)
                legacy.assert_called_once_with(argv, self.store)
        # A target that names a saved Herdr record by any of its names refuses the whole close.
        for argv in (["--close", "--force", "@102", SID], ["--close", "--archive", "worker"],
                     ["--close", "--force", "record-1"], ["--close", "--archive", "t2"]):
            with self.subTest(argv=argv), patch.object(hs, "Store", return_value=self.store), \
                    patch.object(hs, "legacy") as legacy, self.assertRaisesRegex(hs.Refusal, "not supported"):
                hs.dispatch(argv)
            legacy.assert_not_called()
        self.assertFalse(self.core.calls)
        self.assertTrue(self.store.find("record-1")["open"])

    def test_close_flags_reach_tmux_for_a_conversation_whose_herdr_record_is_closed(self):
        # It may run in tmux now (legacy() lists it there); only an open record keeps it in Herdr.
        self.store.update(self.row["key"], open=False, phase="closed")
        argv = ["--close", "--force", SID]
        with patch.object(hs, "Store", return_value=self.store), \
                patch.object(hs, "legacy", return_value=SimpleNamespace(returncode=0)) as legacy:
            self.assertEqual(hs.dispatch(argv), 0)
        legacy.assert_called_once_with(argv, self.store)

    def test_here_uses_existing_native_herdr_parent_when_clean_environment_has_no_agent_id(self):
        lead = self.store.update(self.row["key"], terminal="t1", parent=None, parent_key=None, name="lead")
        self.core.others["t1"] = {"address": "t1", "state": "live", "title": SID, "parent": None,
                                  "labels": {"flakelab.record": lead["key"], "flakelab.session": SID}}
        self.core.info.update(parent="t1", labels={})
        args = SimpleNamespace(tool="claude", directory=str(self.base), prompt="", prompt_file=None,
                               parent=None, name="child", model="fable", effort="ultra", trust=False)
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs, "supervised_launch", side_effect=lambda store, key, initial: store.find(key)):
            child = hs.start(args, self.store, here=True)
        self.assertEqual((child["parent"], child["parent_key"]), (SID, lead["key"]))
        self.assertEqual(child["terminal"], "t2")
        self.assertEqual(self.core.info["parent"], "t1")
        self.assertNotIn("terminal.run", [method for method, _ in self.core.calls])

    def test_here_rejects_changed_parent_native_identity_before_adoption(self):
        lead = self.store.update(self.row["key"], terminal="t1", parent=None, parent_key=None)
        self.core.others["t1"] = {"address": "t1", "state": "live", "title": "different conversation", "parent": None,
                                  "labels": {"flakelab.record": lead["key"], "flakelab.session": SID}}
        self.core.info.update(parent="t1", labels={})
        args = SimpleNamespace(tool="claude", directory=str(self.base), prompt="", prompt_file=None,
                               parent=None, name="child", model="fable", effort="ultra", trust=False)
        with patch.object(hs, "Core", return_value=self.core), patch.object(hs, "parent_record", return_value=None), \
                self.assertRaises(hs.Refusal):
            hs.start(args, self.store, here=True)
        self.assertNotIn("terminal.label", [method for method, _ in self.core.calls])
        self.assertEqual(len(self.store.read()["sessions"]), 1)

    def test_here_explicit_parent_cannot_relabel_an_existing_tree_relationship(self):
        lead = self.store.update(self.row["key"], terminal="t3", parent=None, parent_key=None)
        self.core.info.update(parent="t1", labels={})
        args = SimpleNamespace(tool="claude", directory=str(self.base), prompt="", prompt_file=None,
                               parent=SID, name="child", model="fable", effort="ultra", trust=False)
        with patch.object(hs, "for_record", return_value=self.core), patch.object(hs, "parent_record", return_value=lead), \
                self.assertRaisesRegex(hs.Refusal, "cannot reparent"):
            hs.start(args, self.store, here=True)
        self.assertNotIn("terminal.label", [method for method, _ in self.core.calls])
        self.assertEqual(len(self.store.read()["sessions"]), 1)

    def assert_failed_save_kept(self):
        self.core.info.update(state="finished", reason="exited", exit_code=1)
        saved = self.store.find(self.row["key"])
        self.assertTrue(saved["open"])
        self.assertEqual(saved["phase"], "launch_failed")
        self.assertTrue(saved["launch_error"])
        with patch.object(hs, "for_record", return_value=self.core):
            state = hs.snapshot(self.store)
        self.assertEqual(state[0]["state"], "unavailable")
        result = hs.recovery.reconcile(self.store, self.core, hs.restore_terminal)
        self.assertEqual(result[0]["state"], "unavailable")
        self.assertEqual(self.store.find(self.row["key"])["session"], SID)
        self.assertTrue(self.store.find(self.row["key"])["open"])
        self.assertNotIn("terminal.run", [method for method, _ in self.core.calls])
        # Explicit close remains different from a failed launch.
        hs.close(self.store.find(self.row["key"]), self.core, self.store)
        self.assertFalse(self.store.find(self.row["key"])["open"])
        self.assertEqual(hs.recovery.reconcile(self.store, self.core, hs.restore_terminal)[0]["state"], "closed")

    def test_missing_native_metadata_failure_survives_save_until_explicit_close(self):
        with patch.object(hs, "for_record", return_value=self.core), \
                patch.object(herdr_codex, "metadata", side_effect=hs.Refusal("Native model and effort unavailable")), \
                patch.object(hs.subprocess, "Popen") as popen, self.assertRaises(hs.Refusal):
            hs.launch(self.store, self.row["key"])
        popen.assert_not_called()
        self.assert_failed_save_kept()

    def test_missing_claude_transcript_failure_survives_save_until_explicit_close(self):
        self.store.update(self.row["key"], tool="claude")
        with patch.object(hs, "for_record", return_value=self.core), \
                patch.object(herdr_claude, "metadata", return_value={}), \
                patch.object(hs.subprocess, "Popen") as popen, self.assertRaises(hs.Refusal):
            hs.launch(self.store, self.row["key"])
        popen.assert_not_called()
        self.assert_failed_save_kept()

    def test_native_nonzero_exit_is_failed_recovery_not_user_close(self):
        with patch.object(hs, "for_record", return_value=self.core), \
                patch.object(hs.subprocess, "Popen", return_value=SimpleNamespace(wait=lambda: 1)):
            self.assertEqual(hs.launch(self.store, self.row["key"]), 1)
        self.assert_failed_save_kept()

    def test_close_marks_record_without_live_terminal_closed(self):
        stuck = {**self.row, "key": "stuck-key", "session": None, "terminal": None,
                 "name": "curtain-stuck", "open": True, "phase": "uncertain"}
        self.store.put(stuck)
        with patch.object(hs, "Store", return_value=self.store), \
                patch.object(hs, "for_record", side_effect=AssertionError("must not open core")), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(hs.dispatch(["--close", "curtain-stuck"]), 0)
            self.assertEqual(json.loads(output.getvalue()), {"session": None, "state": "closed"})
        saved = self.store.find("stuck-key")
        self.assertEqual((saved["open"], saved["phase"]), (False, "closed"))
        with patch.object(hs, "Store", return_value=self.store), \
                patch.object(hs, "for_record", side_effect=AssertionError("must not open core")), \
                patch.object(hs, "tmux_lane", return_value=False), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(hs.dispatch(["--close", "curtain-stuck"]), 0)
            self.assertEqual(json.loads(output.getvalue()), {"session": None, "state": "closed"})

        created = {**self.row, "key": "unborn-key", "terminal": None, "name": "unborn", "open": True, "phase": "created"}
        self.store.put(created)
        self.assertEqual(hs.close(created, self.core, self.store), {"session": SID, "state": "closed"})
        self.assertFalse(self.store.find("unborn-key")["open"])

        adopted = {**self.row, "key": "adopted-key", "terminal": None, "name": "adopted", "open": True, "phase": "created"}
        self.store.put(adopted)
        self.core.others["t9"] = {"address": "t9", "state": "live", "labels": {"flakelab.record": "adopted-key"}}
        with self.assertRaisesRegex(hs.Refusal, "Terminal t9 is live"):
            hs.close(adopted, self.core, self.store)
        self.assertTrue(self.store.find("adopted-key")["open"])

        parent = {**stuck, "key": "parent-stuck", "name": "parent-stuck"}
        child = {**self.row, "key": "child-open", "session": "01a224d6-a9a0-71b1-a215-e16d13a11d4c",
                 "name": "child-open", "parent_key": "parent-stuck"}
        self.store.put(parent)
        self.store.put(child)
        with self.assertRaisesRegex(hs.Refusal, "Close the saved workers first"):
            hs.close(parent, None, self.store)
        self.assertTrue(self.store.find("parent-stuck")["open"])

    def test_failed_codex_start_records_closed_uncertain_row(self):
        args = SimpleNamespace(tool="codex", directory=str(self.base), prompt="hello", prompt_file=None,
                               model=None, effort=None, name="failed-codex", parent=None, trust=False)
        failed = SimpleNamespace(returncode=1, stdout="", stderr="Error: no trust decision\n")
        with patch.object(hs, "Core", return_value=self.core), \
                patch.object(hs, "ensure_codex"), \
                patch.object(hs, "parent_record", return_value=None), \
                patch.object(hs.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(hs.Refusal, "no trust decision"):
                hs.create(args, self.store)
        saved = self.store.find("failed-codex")
        self.assertEqual((saved["open"], saved["phase"], saved["terminal"], saved["session"], saved["error"]),
                         (False, "uncertain", None, None, "Error: no trust decision"))
        self.assertNotIn("terminal.run", [method for method, _ in self.core.calls])


if __name__ == "__main__":
    unittest.main()
