"""Interrupted creation and closed intent use the real durable Store contract."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from herdr_core import Refusal, RpcError
import herdr_recovery as recovery
from herdr_sessions import Store

OLD = "01a224d6-a9a0-71b1-a215-e16d13a11d4b"
NEW = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"
CHILD = "01a224f6-8abc-7cf2-b963-285d87734d39"


class Core:
    id = "private-core"
    socket = "/fixture/private.sock"

    def __init__(self):
        self.terminals = {}
        self.calls = []

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "terminal.list":
            assert params["all"] is True
            return {"terminals": [copy.deepcopy(info) for info in self.terminals.values()
                                  if info["labels"].get("flakelab.record") == params["labels"]["flakelab.record"]]}
        if method == "terminal.get":
            if params["terminal"] not in self.terminals:
                raise RpcError({"message": "not found", "data": {"kind": "not_found"}})
            return copy.deepcopy(self.terminals[params["terminal"]])
        raise AssertionError("Reconciliation may only read terminal facts: " + method)

    def add(self, row, address=None, **changes):
        address = address or "t" + str(len(self.terminals) + 1)
        self.terminals[address] = {"address": address, "state": "live", "parent": None,
                                   "title": row["session"], "name": row.get("core_name", row["name"]),
                                   "labels": {"flakelab.record": row["key"], "flakelab.session": row["session"]},
                                   **changes}
        return copy.deepcopy(self.terminals[address])


class Recovery(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.machine = self.base / "machine-id"
        self.machine.write_text("a" * 32)
        env = patch.dict(os.environ, {"FLAKELAB_MACHINE_ID_FILE": str(self.machine), "HOSTNAME": "same-hostname"})
        env.start()
        self.addCleanup(env.stop)
        self.store = Store(self.base / "records.json")
        self.core = Core()
        self.created = []

    def row(self, key="lead", session=OLD, **changes):
        value = {"key": key, "session": session, "tool": "codex", "model": "gpt-6-astra", "effort": "ultra",
                 "name": key, "core_name": "native-" + key, "core": self.core.id, "socket": self.core.socket,
                 "parent": None, "parent_key": None, "terminal": None, "cwd": "/fixture",
                 "open": True, "phase": "created", **changes}
        self.store.put(value)
        return value

    def launch(self, store, core, row, parent_terminal=None):
        self.assertIs(store, self.store)
        self.assertNotIn("initial_prompt", row)
        self.assertEqual(row["phase"], "restoring")
        self.assertFalse(row["wake_allowed"])
        self.assertEqual(store.find(row["key"])["phase"], "restoring")
        self.created.append(copy.deepcopy(row))
        return core.add(row, parent=parent_terminal)

    def run_recovery(self, callback=None):
        result = recovery.reconcile(self.store, self.core, callback or self.launch)
        return {row["key"]: row for row in result}

    def test_lost_create_resumes_known_id_without_replaying_brief(self):
        self.row(tool="claude", initial_prompt="an interrupted brief must not run again")
        result = self.run_recovery()
        self.assertEqual(result["lead"]["state"], "restored")
        self.assertEqual(self.created[0]["session"], OLD)
        self.assertEqual(self.created[0]["core_name"], "native-lead")
        self.assertNotIn("initial_prompt", self.store.find("lead"))
        self.assertEqual(self.store.find("lead")["terminal"], "t1")
        self.run_recovery()
        self.assertEqual(len(self.created), 1)

    def test_lost_reply_reconciles_its_exact_label_without_duplicate(self):
        self.row()

        def unknown(*args, **kwargs):
            self.launch(*args, **kwargs)
            raise Refusal("Connection ended after terminal.run; outcome unknown")

        self.assertEqual(self.run_recovery(unknown)["lead"]["state"], "restored")
        self.assertEqual(self.run_recovery()["lead"]["state"], "reused")
        self.assertEqual(len(self.created), 1)

    def test_existing_terminal_after_prior_uncertain_reply_is_reused(self):
        row = self.row(phase="restoring")
        self.core.add(row, address="t7")
        self.assertEqual(self.run_recovery()["lead"]["terminal"], "t7")
        self.assertEqual(self.created, [])

    def test_parent_is_bound_before_child_even_when_rows_are_reversed(self):
        self.row("child", CHILD, parent=OLD, parent_key="lead")
        self.row()
        result = self.run_recovery()
        self.assertEqual([row["key"] for row in self.created], ["lead", "child"])
        self.assertEqual(self.core.terminals[result["child"]["terminal"]]["parent"], result["lead"]["terminal"])

    def test_closed_and_normally_finished_or_removed_bindings_stay_closed(self):
        self.row("closed", open=False)
        finished = self.row("finished", terminal="t1", phase="running")
        self.core.add(finished, address="t1", state="finished", reason="exited", keep=True)
        self.row("removed", terminal="t2", phase="running")
        result = self.run_recovery()
        self.assertTrue(all(row["state"] == "closed" for row in result.values()))
        self.assertEqual(self.created, [])
        self.assertTrue(all(not row["open"] for row in self.store.read()["sessions"].values()))

    def test_kept_lost_terminal_remains_for_native_core_recovery(self):
        row = self.row(terminal="t1", phase="running")
        self.core.add(row, address="t1", state="finished", reason="holder_lost", keep=True)
        self.assertEqual(self.run_recovery()["lead"]["state"], "pending")
        self.assertTrue(self.store.find("lead")["open"])
        self.assertEqual(self.created, [])

    def test_finished_switched_terminal_closes_shadow_not_saved_original_owner(self):
        owner = self.row(terminal="t1", phase="running", current_session=NEW)
        self.core.add(owner, address="t1", state="finished", reason="exited", keep=True)
        self.row("shadow", NEW, terminal="t1", binding_key="lead", phase="displaced")
        self.row("worker", CHILD, terminal="t2", parent=OLD, parent_key="lead", phase="running")
        self.core.add(self.store.find("worker"), address="t2", parent="t1")
        result = self.run_recovery()
        self.assertEqual(result["lead"]["state"], "unavailable")
        self.assertEqual(result["shadow"]["state"], "closed")
        self.assertEqual(result["worker"]["state"], "reused")
        self.assertTrue(self.store.find("lead")["open"])
        self.assertFalse(self.store.find("shadow")["open"])
        self.assertEqual(self.created, [])

    def test_unknown_native_id_or_missing_parent_never_creates(self):
        self.row("uncertain", session=None, phase="uncertain")
        self.row("orphan", CHILD, parent=OLD, parent_key="missing")
        result = self.run_recovery()
        self.assertIn("unknown", result["uncertain"]["error"])
        self.assertIn("parent", result["orphan"]["error"])
        self.assertEqual(self.created, [])

    def test_ambiguous_or_foreign_labels_are_not_guessed(self):
        row = self.row()
        self.core.add(row, address="t1")
        self.core.add(row, address="t2")
        self.assertIn("More than one", self.run_recovery()["lead"]["error"])
        self.store.update("lead", terminal="t3")
        self.core.add({**row, "key": "different-record"}, address="t3")
        self.assertIn("another conversation", self.run_recovery()["lead"]["error"])
        self.assertEqual(self.created, [])

    def test_displaced_waits_for_old_owner_in_its_original_terminal(self):
        owner = self.row(terminal="t1", phase="running", current_session=NEW)
        self.core.add(owner, address="t1", title=NEW)
        self.row("shadow", NEW, terminal="t1", binding_key="lead", phase="displaced")
        self.assertIn("another conversation", self.run_recovery()["shadow"]["error"])
        self.assertEqual(self.created, [])
        # A core-only restart retained the same native holder and title.
        self.assertIn("another conversation", self.run_recovery()["shadow"]["error"])
        self.store.identity("lead", {"session": OLD, "model": "gpt-6-astra", "effort": "ultra"})
        self.core.terminals["t1"]["title"] = OLD[:29] + "..."
        result = self.run_recovery()
        self.assertEqual(result["shadow"]["state"], "restored")
        self.assertEqual(self.created[0]["binding_key"], "lead")
        self.assertNotIn("binding_key", self.store.find("shadow"))
        self.assertEqual(self.store.find("lead")["terminal"], "t1")

    def test_displaced_owner_dependency_is_ordered_before_creation(self):
        self.row("shadow", NEW, binding_key="lead", phase="displaced")
        self.row()
        self.run_recovery()
        self.assertEqual([row["key"] for row in self.created], ["lead", "shadow"])

    def test_claude_displaced_uses_verified_native_registry_not_terminal_title(self):
        owner = self.row(tool="claude", terminal="t1", phase="running")
        self.core.add(owner, address="t1", title="Claude task title")
        self.row("shadow", NEW, tool="claude", terminal="t1", binding_key="lead", phase="displaced")
        with patch("herdr_claude.current", return_value={"session": NEW}):
            self.assertIn("another conversation", self.run_recovery()["shadow"]["error"])
        self.assertEqual(self.created, [])
        with patch("herdr_claude.current", return_value={"session": OLD}):
            self.assertEqual(self.run_recovery()["shadow"]["state"], "restored")
        self.assertEqual(self.store.find("lead")["terminal"], "t1")
        self.assertNotEqual(self.store.find("shadow")["terminal"], "t1")

    def test_new_owner_terminal_cannot_reparent_existing_workers(self):
        owner = self.row(terminal="t2", phase="running")
        self.core.add(owner, address="t2")
        self.row("shadow", NEW, terminal="t1", binding_key="lead", phase="displaced")
        self.assertIn("changed terminal", self.run_recovery()["shadow"]["error"])
        self.assertEqual(self.created, [])

    def test_callback_cannot_overwrite_a_concurrent_close(self):
        self.row()

        def close_during_create(*args, **kwargs):
            result = self.launch(*args, **kwargs)
            self.store.update("lead", open=False, phase="closed")
            return result

        self.assertIn("intent was not overwritten", self.run_recovery(close_during_create)["lead"]["error"])
        self.assertFalse(self.store.find("lead")["open"])

    def test_same_hostname_does_not_override_machine_or_core_identity(self):
        self.row(core="different-core")
        self.assertIn("another Herdr core", self.run_recovery()["lead"]["error"])
        self.assertEqual(self.core.calls, [])
        before = json.loads(self.store.path.read_text())
        self.machine.write_text("b" * 32)
        with self.assertRaisesRegex(Refusal, "another machine"):
            self.run_recovery()
        self.assertEqual(json.loads(self.store.path.read_text()), before)
        self.assertEqual(self.created, [])


if __name__ == "__main__":
    unittest.main()
