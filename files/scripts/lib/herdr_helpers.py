"""Read retained native helper histories; never load or continue helper runtimes."""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import tomllib
import uuid


def _claude(session, home):
    transcripts = {p.resolve() for p in (home / ".claude/projects").glob(f"*/{session}.jsonl")}
    if len(transcripts) != 1:
        raise ValueError("The native Claude parent transcript is missing or ambiguous")
    parent = transcripts.pop()
    directory = parent.with_suffix("") / "subagents"
    helpers = {}
    # Native 2.1.332 Hg()/xFe(): optional transcript subdirectory, agent-ID.jsonl
    # and agent-ID.meta.json. Sidecars may exist before the first model reply.
    for path in directory.rglob("agent-*"):
        match = re.fullmatch(r"agent-(.+)\.(jsonl|meta\.json)", path.name)
        if not match or not path.is_file():
            continue
        ident, kind = match.groups()
        helper = helpers.setdefault(ident, {"id": ident})
        field = "transcript" if kind == "jsonl" else "metadata_path"
        if field in helper and helper[field] != str(path):
            raise ValueError("Native Claude helper IDs are ambiguous under this parent")
        helper[field] = str(path)
        if kind == "meta.json":
            try:
                meta = json.loads(path.read_text())
            except (OSError, ValueError):
                helper["metadata_available"] = False
                continue
            if not isinstance(meta, dict):
                helper["metadata_available"] = False
                continue
            helper.update({key: meta[key] for key in (
                "name", "agentType", "parentAgentId", "spawnDepth", "model", "effort",
                "finished", "stoppedByUser", "taskKind", "teamName") if key in meta})
            helper["metadata_available"] = True
    return sorted(helpers.values(), key=lambda row: row["id"])


def _codex(session, home):
    codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    config_path = codex_home / "config.toml"
    config = tomllib.loads(config_path.read_text()) if config_path.exists() else {}
    directory = Path(config.get("sqlite_home") or os.environ.get("CODEX_SQLITE_HOME") or codex_home)
    if not directory.is_absolute():
        directory = codex_home / directory
    databases = [(int(match[1]), path) for path in directory.glob("state_*.sqlite")
                 if (match := re.fullmatch(r"state_(\d+)\.sqlite", path.name))]
    if not databases:
        raise ValueError("Native Codex indexed helper metadata is unavailable")
    database = max(databases)[1]
    # mode=ro never creates a database or changes retained rows. Read current WAL
    # state as native clients do; immutable=1 would silently miss live metadata.
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        if not connection.execute("SELECT 1 FROM threads WHERE id = ?", (session,)).fetchone():
            raise ValueError("The native Codex parent is absent from its metadata index")
        # Released rust-v0.172.0 state/runtime/threads.rs uses this indexed edge
        # relation. Include closed edges/archived rows: this counts history.
        rows = connection.execute("""
            WITH RECURSIVE family(id) AS (
                SELECT child_thread_id FROM thread_spawn_edges WHERE parent_thread_id = ?
                UNION
                SELECT edge.child_thread_id FROM thread_spawn_edges AS edge
                JOIN family ON edge.parent_thread_id = family.id
            )
            SELECT family.id, edge.parent_thread_id AS parent, edge.status AS edge_status,
                   threads.agent_nickname AS name, threads.agent_path,
                   threads.model, threads.reasoning_effort AS effort, threads.archived,
                   threads.rollout_path AS transcript
            FROM family JOIN thread_spawn_edges AS edge ON edge.child_thread_id = family.id
            LEFT JOIN threads ON threads.id = family.id ORDER BY family.id
        """, (session,)).fetchall()
        if any(row["id"] == session for row in rows):
            raise ValueError("Native Codex helper ancestry contains a cycle")
        return [dict(row) for row in rows]


def inventory(record, *, home=None):
    """Count retained descendants, including finished ones; not a running count.

    Unavailable native metadata is unknown, never zero. This optional observation
    cannot prevent a parent's ordinary controls or pretend helpers are Herdr PTYs.
    """
    base = {"scope": "retained_native_helpers", "available": False, "count": None, "helpers": []}
    try:
        session = record["session"]
        if not isinstance(session, str) or str(uuid.UUID(session)) != session:
            raise ValueError("An exact native parent UUID is required")
        if record["tool"] == "agy":
            raise ValueError("agy keeps no helper record flakelab can read")
        reader = {"claude": _claude, "codex": _codex}[record["tool"]]
        helpers = reader(session, Path.home() if home is None else Path(home))
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        return {**base, "reason": str(error)}
    return {**base, "available": True, "count": len(helpers), "helpers": helpers}
