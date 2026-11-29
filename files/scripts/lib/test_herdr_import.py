"""Explicit graph import against native record shapes and the real atomic Store."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import codex_threads as codex
import herdr_claude as claude
import herdr_import as importer
from herdr_sessions import Store

LEAD = "01a224d6-a9a0-71b1-a215-e16d13a11d4b"
WORKER = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"


class Core:
    id = "private-core"
    socket = "/fixture/core.sock"

    def __init__(self):
        self.terminals, self.calls = [], []

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "hello":
            return {"core": {"id": self.id}}
        if method == "terminal.list":
            assert params == {"all": True}
            return {"terminals": copy.deepcopy(self.terminals)}
        raise AssertionError("Import must never mutate a core: " + method)


class Import(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        machine = self.root / "machine-id"
        machine.write_text("a" * 32)
        env = patch.dict(os.environ, {"FLAKELAB_MACHINE_ID_FILE": str(machine)})
        env.start()
        self.addCleanup(env.stop)
        self.store = Store(self.root / "save.json")
        self.core = Core()
        self.lead = {"session": LEAD, "tool": "codex", "cwd": str(self.root), "name": "lead",
                     "model": "gpt-6-astra", "effort": "ultra", "parent": None}
        self.worker = {**self.lead, "session": WORKER, "name": "worker", "parent": LEAD}
        self.manifest = {"version": 1, "sessions": [self.worker, self.lead]}
        native = patch.object(importer, "native", side_effect=lambda row, terminal=None:
                              {**{key: row[key] for key in ("model", "effort", "cwd")}, "live_elsewhere": []})
        self.probe = native.start()
        self.addCleanup(native.stop)

    def run_import(self, apply=False):
        return importer.import_manifest(self.store, self.core, self.manifest, apply=apply)

    def saved(self, sid):
        return self.store.find(sid)

    def bind(self, sid, address, parent=None):
        row = self.saved(sid)
        self.store.update(row["key"], terminal=address, phase="running")
        self.core.terminals.append({"address": address, "state": "live", "name": row["core_name"],
                                    "parent": parent, "pid": 100,
                                    "labels": {"flakelab.record": row["key"], "flakelab.session": sid}})

    def test_check_is_read_only_and_plan_is_parent_first(self):
        plan = self.run_import()
        self.assertTrue(plan["ready"])
        self.assertFalse(plan["applied"])
        self.assertEqual([row["session"] for row in plan["plan"]], [LEAD, WORKER])
        self.assertEqual(list(self.root.glob("save*")), [])
        self.assertEqual([method for method, _ in self.core.calls], ["hello", "terminal.list"])

    def test_apply_is_atomic_explicit_and_idempotent_without_lifecycle_work(self):
        plan = self.run_import(True)
        self.assertTrue(plan["applied"])
        rows = list(self.store.read()["sessions"].values())
        self.assertEqual([row["session"] for row in rows], [LEAD, WORKER])
        self.assertEqual(rows[1]["parent_key"], rows[0]["key"])
        for row in rows:
            self.assertEqual(row["phase"], "created")
            self.assertIsNone(row["terminal"])
            self.assertFalse(row["wake_allowed"])
            self.assertNotIn("initial_prompt", row)
            self.assertEqual((row["model"], row["effort"]), ("gpt-6-astra", "ultra"))
        before = self.store.path.read_bytes()
        again = self.run_import(True)
        self.assertTrue(again["applied"])
        self.assertEqual([row["action"] for row in again["plan"]], ["keep", "keep"])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertTrue(all(method in ("hello", "terminal.list") for method, _ in self.core.calls))

    def test_live_claude_blocks_the_whole_batch_until_separately_stopped(self):
        self.worker["tool"] = "claude"
        self.probe.side_effect = lambda row, terminal=None: {"live_elsewhere": [123] if row["tool"] == "claude" else []}
        result = self.run_import(True)
        self.assertFalse(result["ready"])
        self.assertFalse(result["applied"])
        self.assertIn("approved stop", result["plan"][1]["blockers"][0])
        self.assertEqual(result["plan"][1]["native"]["live_elsewhere"], [123])
        self.assertFalse(self.store.path.exists())
        self.probe.side_effect = lambda *_: {"live_elsewhere": []}
        self.assertTrue(self.run_import(True)["applied"])

    def test_unknown_parent_cycle_duplicate_and_missing_settings_refuse_before_native_reads(self):
        variants = [
            {"version": 1, "sessions": [self.worker]},
            {"version": 1, "sessions": [{**self.lead, "parent": WORKER}, self.worker]},
            {"version": 1, "sessions": [self.lead, self.lead]},
            {"version": 1, "sessions": [{key: value for key, value in self.lead.items() if key != "parent"}]},
            {"version": 1, "sessions": [{**self.lead, "effort": None}]},
            {"version": 1, "sessions": [{**self.lead, "core": "untrusted-target"}]},
        ]
        for manifest in variants:
            with self.subTest(manifest=manifest), self.assertRaises(importer.Refusal):
                importer.import_manifest(self.store, self.core, manifest, apply=True)
        self.probe.assert_not_called()
        self.assertFalse(self.core.calls)
        self.assertFalse(self.store.path.exists())

    def test_closed_tombstone_or_changed_saved_metadata_is_never_overwritten(self):
        self.run_import(True)
        for changes in ({"open": False, "phase": "closed"}, {"model": "other"}, {"parent_key": "wrong"},
                        {"socket": "/other/core.sock"}, {"current_session": WORKER}, {"phase": "launch_failed"},
                        {"phase": "running", "terminal": None}):
            row = self.saved(LEAD)
            self.store.put({**row, **changes})
            before = self.store.path.read_bytes()
            result = self.run_import(True)
            self.assertFalse(result["ready"])
            self.assertEqual(self.store.path.read_bytes(), before)
            self.store.put(row)

    def test_existing_managed_binding_is_kept_but_wrong_core_parent_is_not_relabelled(self):
        self.run_import(True)
        self.bind(LEAD, "t1")
        self.bind(WORKER, "t2", "t1")
        # An unrelated ordinary shell must not be mistaken for a root's parent.
        self.core.terminals.append({"address": "t9", "state": "live", "parent": None, "labels": {}})
        before = self.store.path.read_bytes()
        result = self.run_import(True)
        self.assertTrue(result["ready"])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertTrue(all(call.args[1] is not None for call in self.probe.call_args_list[-2:]))
        self.core.terminals[1]["parent"] = "t9"
        self.assertFalse(self.run_import(True)["ready"])
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_foreign_core_binding_or_stable_name_collision_blocks_new_import(self):
        key = self.run_import()["plan"][0]["key"]
        for terminal in ({"labels": {"flakelab.session": LEAD, "flakelab.record": "foreign"}},
                         {"labels": {"flakelab.record": key}},
                         {"labels": {}, "name": uuid.UUID(key).hex}):
            self.core.terminals = [{"address": "t9", "state": "live", "parent": None, **terminal}]
            result = self.run_import(True)
            self.assertFalse(result["ready"])
            self.assertFalse(self.store.path.exists())

    def test_changed_verified_core_identity_refuses_before_native_reads(self):
        with patch.object(self.core, "call", return_value={"core": {"id": "different-core"}}), \
                self.assertRaisesRegex(importer.Refusal, "identity changed"):
            self.run_import(True)
        self.probe.assert_not_called()
        self.assertFalse(self.store.path.exists())

    def test_duplicate_existing_native_ids_are_never_chosen_by_guess(self):
        self.run_import(True)
        self.store.put({**self.saved(LEAD), "key": "another-record"})
        before = self.store.path.read_bytes()
        result = self.run_import(True)
        self.assertFalse(result["ready"])
        self.assertIn("More than one saved record", result["plan"][0]["blockers"][0])
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_native_current_model_conflict_or_missing_history_blocks_without_partial_save(self):
        for probe in (lambda *_: {"model": "different-current-model", "live_elsewhere": []},
                      lambda *_: {"effort": "max", "live_elsewhere": []}):
            self.probe.side_effect = probe
            self.assertFalse(self.run_import(True)["ready"])
            self.assertFalse(self.store.path.exists())
        self.probe.side_effect = [dict(live_elsewhere=[]), importer.Refusal("native history missing")]
        result = self.run_import(True)
        self.assertIn("native history missing", result["plan"][1]["blockers"])
        self.assertFalse(self.store.path.exists())

    def test_native_null_settings_use_only_explicit_manifest_values(self):
        self.probe.side_effect = lambda *_: {"model": None, "effort": None, "live_elsewhere": []}
        self.assertTrue(self.run_import(True)["ready"])
        self.assertEqual((self.saved(LEAD)["model"], self.saved(LEAD)["effort"]), ("gpt-6-astra", "ultra"))

    def test_captured_unsupported_effort_is_known_and_conflicts_with_requested_effort(self):
        self.probe.side_effect = lambda *_: {"effort": None, "known_fields": ["effort"], "live_elsewhere": []}
        result = self.run_import(True)
        self.assertFalse(result["ready"])
        self.assertIn("Known current native effort", result["plan"][0]["blockers"][0])
        self.assertFalse(self.store.path.exists())

    def test_explicit_null_claude_effort_imports_only_captured_native_no_effort(self):
        self.worker.update(tool="claude", effort=None)
        self.probe.side_effect = lambda row, terminal=None: {
            "model": row["model"], "effort": row["effort"], "known_fields": ["model", "effort"],
            "selection_state": "captured", "live_elsewhere": []}
        result = self.run_import(True)
        self.assertTrue(result["ready"])
        self.assertTrue(result["applied"])
        self.assertIsNone(self.saved(WORKER)["effort"])
        self.assertEqual(self.saved(WORKER)["parent_key"], self.saved(LEAD)["key"])
        before = self.store.path.read_bytes()
        self.assertTrue(self.run_import(True)["ready"])
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_unobserved_null_claude_effort_blocks_whole_graph_without_writes(self):
        self.worker.update(tool="claude", effort=None)
        for observed in ({"effort": None}, {}, {"effort": "high", "known_fields": ["effort"]}):
            with self.subTest(observed=observed):
                self.probe.side_effect = lambda row, terminal=None: (
                    {**observed, "live_elsewhere": []} if row["tool"] == "claude" else {"live_elsewhere": []})
                result = self.run_import(True)
                self.assertFalse(result["ready"])
                self.assertIn("captured native selection with no effort", result["plan"][1]["blockers"][0])
                self.assertFalse(self.store.path.exists())

    def test_concurrent_saved_change_aborts_the_atomic_add(self):
        self.store.put({"key": "unrelated", "session": "other", "open": True})

        def changed(row, terminal=None):
            if row["session"] == WORKER:
                self.store.update("unrelated", open=False)
            return {"live_elsewhere": []}

        self.probe.side_effect = changed
        with self.assertRaisesRegex(importer.Refusal, "changed during import"):
            self.run_import(True)
        self.assertEqual(self.store.read()["sessions"], {"unrelated": {"key": "unrelated", "session": "other", "open": False}})


class Native(unittest.TestCase):
    def test_codex_read_allows_loaded_external_runtime_without_load_or_turn(self):
        class Server:
            need = codex.Server.need

            def __init__(self):
                self.calls = []
                self.thread = {"id": LEAD, "ephemeral": False, "parentThreadId": None, "source": "vscode",
                               "status": {"type": "active", "activeFlags": []}, "model": "gpt-6-astra",
                               "reasoningEffort": "ultra", "cwd": "/fixture"}

            def call(self, method, params):
                self.calls.append((method, params))
                if method != "thread/read":
                    raise AssertionError(method)
                return {"thread": self.thread}

            def close(self):
                pass

        server = Server()
        with patch.object(importer.codex, "Server", return_value=server):
            result = importer.native({"tool": "codex", "session": LEAD})
            self.assertTrue(result["loaded"])
            self.assertEqual(result["native_state"], "working")
            self.assertEqual(server.calls, [("thread/read", {"threadId": LEAD, "includeTurns": False})])
            server.thread["parentThreadId"] = WORKER
            with self.assertRaisesRegex(importer.Refusal, "internal helpers"):
                importer.native({"tool": "codex", "session": LEAD})

    def test_claude_exact_transcript_live_process_and_sidechain_detection(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            path = home / ".claude/projects/test" / (LEAD + ".jsonl")
            path.parent.mkdir(parents=True)
            event = {"type": "assistant", "sessionId": LEAD, "cwd": str(home), "isSidechain": False,
                     "message": {"model": "claude-fable-5-2"}, "perTurnEffort": "ultra"}
            path.write_text(json.dumps(event) + "\n")
            registry = home / ".claude/sessions/123.json"
            registry.parent.mkdir(parents=True)
            registry.write_text(json.dumps({"sessionId": LEAD, "pid": 123, "procStart": "456", "version": "2.1.332"}))
            proc = home / "proc/123"
            proc.mkdir(parents=True)
            (proc / "stat").write_text("123 (claude) S 100 " + "0 " * 17 + "456 0\n")
            executable = home / ".local/share/claude/versions/2.1.332"
            executable.parent.mkdir(parents=True)
            executable.touch()
            (proc / "exe").symlink_to(executable)
            with patch.object(claude, "HOME", home), patch.object(claude, "PROC", home / "proc"), \
                    patch.object(claude, "metadata", return_value={"model": "old-last-assistant", "effort": "low"}) as metadata:
                row = {"tool": "claude", "session": LEAD}
                observed = importer.native(row)
                self.assertEqual(observed["live_elsewhere"], [123])
                self.assertNotIn("model", observed)
                self.assertEqual(observed["selection_state"], "unobserved")
                metadata.return_value = {"model": "claude-fable-5-2", "effort": None, "selection_state": "captured"}
                observed = importer.native(row)
                self.assertEqual(observed["model"], "claude-fable-5-2")
                self.assertIn("effort", observed["known_fields"])
                self.assertIsNone(observed["effort"])
                self.assertEqual(importer.native(row, {"pid": 100})["live_elsewhere"], [])
                path.write_text(json.dumps({**event, "isSidechain": True}) + "\n")
                with self.assertRaisesRegex(importer.Refusal, "internal helper"):
                    importer.native(row)


if __name__ == "__main__":
    unittest.main()
