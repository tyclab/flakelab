#!/usr/bin/env python3
"""Native source-shaped retained-helper fixtures; no clients or agent turns."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import herdr_helpers as helpers


PARENT = "10000000-0000-4000-8000-000000000001"
CHILD = "10000000-0000-4000-8000-000000000002"
NESTED = "10000000-0000-4000-8000-000000000003"
OTHER = "10000000-0000-4000-8000-000000000004"


def fingerprints(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def inventory(self, tool, parent=PARENT):
        return helpers.inventory({"session": parent, "tool": tool}, home=self.home)

    def claude_parent(self, parent=PARENT, project="project"):
        path = self.home / ".claude/projects" / project / f"{parent}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"type":"user","message":{"content":"task"}}\n')
        directory = path.with_suffix("") / "subagents"
        directory.mkdir(parents=True)
        return directory

    def test_claude_native_sidecars_and_nested_history_stay_byte_identical(self):
        directory = self.claude_parent()
        (directory / "nested").mkdir()
        # Installed Claude 2.1.332 Hg()/xFe()/hun(): sidecar name and fields;
        # hun() mirrors the same fields as type=agent_metadata in the stream.
        (directory / "agent-a123.jsonl").write_text('{"type":"assistant"}\n')
        (directory / "agent-a123.meta.json").write_text(json.dumps({
            "agentType": "general-purpose", "name": "helper", "spawnDepth": 1,
            "model": "claude-fable-5-2", "effort": "xhigh", "finished": True}))
        (directory / "nested/agent-a456.jsonl").write_text('{"type":"assistant"}\n')
        (directory / "nested/agent-a456.meta.json").write_text(json.dumps({
            "agentType": "general-purpose", "parentAgentId": "a123", "spawnDepth": 2}))
        other = self.claude_parent(OTHER)
        (other / "agent-a789.jsonl").write_text("other parent")
        before = fingerprints(self.home)
        result = self.inventory("claude")
        self.assertEqual(result["count"], 2)
        self.assertEqual([r["id"] for r in result["helpers"]], ["a123", "a456"])
        self.assertEqual(result["helpers"][1]["parentAgentId"], "a123")
        self.assertEqual(result["helpers"][0]["effort"], "xhigh")
        self.assertTrue(result["helpers"][0]["finished"])
        self.assertEqual(before, fingerprints(self.home))

    def test_claude_partial_sidecar_does_not_hide_retained_helper(self):
        directory = self.claude_parent()
        (directory / "agent-a123.meta.json").write_text('{"agentType":')
        result = self.inventory("claude")
        self.assertEqual(result["count"], 1)
        self.assertFalse(result["helpers"][0]["metadata_available"])
        self.assertNotIn("transcript", result["helpers"][0])

    def test_claude_missing_or_ambiguous_parent_is_unknown(self):
        self.assertIsNone(self.inventory("claude")["count"])
        self.claude_parent()
        self.assertEqual(self.inventory("claude")["count"], 0)
        self.claude_parent(project="another")
        self.assertIsNone(self.inventory("claude")["count"])

    def codex_database(self, directory=None):
        directory = directory or self.home / ".codex"
        directory.mkdir(parents=True)
        path = directory / "state_5.sqlite"
        connection = sqlite3.connect(path)
        # Released rust-v0.172.0 state/runtime/threads.rs and installed schema.
        connection.executescript("""
            CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL,
                model TEXT, reasoning_effort TEXT, agent_path TEXT,
                agent_nickname TEXT, archived INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE thread_spawn_edges (parent_thread_id TEXT NOT NULL,
                child_thread_id TEXT NOT NULL PRIMARY KEY, status TEXT NOT NULL);
            CREATE INDEX idx_thread_spawn_edges_parent_status
                ON thread_spawn_edges(parent_thread_id, status);
        """)
        for ident in (PARENT, CHILD, NESTED, OTHER):
            rollout = directory / f"rollout-{ident}.jsonl"
            rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": ident}}) + "\n")
            connection.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?)",
                               (ident, str(rollout), "gpt-6-astra", "ultra", "/root/helper", "Helper", ident == NESTED))
        connection.executemany("INSERT INTO thread_spawn_edges VALUES (?,?,?)",
                               [(PARENT, CHILD, "open"), (CHILD, NESTED, "closed"), (OTHER, OTHER, "open")])
        connection.commit()
        connection.close()
        return path

    def test_codex_index_counts_only_exact_descendants_including_closed_history(self):
        self.codex_database()
        before = fingerprints(self.home)
        result = self.inventory("codex")
        self.assertEqual(result["count"], 2)
        self.assertEqual([r["id"] for r in result["helpers"]], [CHILD, NESTED])
        self.assertEqual(result["helpers"][1]["edge_status"], "closed")
        self.assertEqual(result["helpers"][1]["archived"], 1)
        self.assertEqual(result["helpers"][1]["parent"], CHILD)
        self.assertEqual(result["helpers"][0]["effort"], "ultra")
        self.assertEqual(before, fingerprints(self.home))

    def test_codex_reads_uncheckpointed_metadata_without_writing_rows(self):
        path = self.codex_database()
        with sqlite3.connect(path) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("UPDATE threads SET agent_nickname='WAL helper' WHERE id=?", (CHILD,))
            writer.commit()
            before = {p: p.read_bytes() for p in (path, Path(str(path) + "-wal"))}
            self.assertEqual(self.inventory("codex")["helpers"][0]["name"], "WAL helper")
            self.assertTrue(all(path.read_bytes() == value for path, value in before.items()))

    def test_codex_custom_sqlite_home_and_missing_index_are_not_guessed(self):
        self.assertIsNone(self.inventory("codex")["count"])
        custom = self.home / "local-db"
        self.codex_database(custom)
        codex_home = self.home / ".codex"
        codex_home.mkdir()
        (codex_home / "config.toml").write_text("sqlite_home = " + json.dumps(str(custom)))
        self.assertEqual(self.inventory("codex")["count"], 2)
        self.assertIsNone(self.inventory("codex", "20000000-0000-4000-8000-000000000001")["count"])
        self.assertIsNone(self.inventory("codex", OTHER)["count"])

    def test_invalid_parent_never_becomes_a_path_or_database_query(self):
        with patch.object(helpers, "_claude") as reader:
            self.assertIsNone(self.inventory("claude", "../../other")["count"])
            reader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
