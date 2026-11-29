"""Import an explicitly reviewed external-agent graph without moving any process."""

import json
import os
from pathlib import Path
import time
import uuid

import codex_threads as codex
from herdr_core import Refusal
from herdr_recovery import creation_lock

FIELDS = {"session", "tool", "cwd", "name", "model", "effort", "parent"}


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _manifest(value):
    if (not isinstance(value, dict) or set(value) != {"version", "sessions"}
            or type(value["version"]) is not int or value["version"] != 1
            or not isinstance(value["sessions"], list) or not value["sessions"]):
        raise Refusal("Use a version 1 manifest with a nonempty sessions list")
    rows = {}
    for row in value["sessions"]:
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise Refusal("Each manifest row must contain exactly session/tool/cwd/name/model/effort/parent")
        if not _uuid(row["session"]) or (row["parent"] is not None and not _uuid(row["parent"])):
            raise Refusal("Session and parent must be exact native UUIDs; only an explicit root uses parent:null")
        if row["session"] in rows:
            raise Refusal("Duplicate native UUID in the manifest: " + row["session"])
        if row["tool"] not in ("claude", "codex"):
            raise Refusal("Only external Claude and Codex conversations can be imported")
        for field in ("cwd", "name", "model", "effort"):
            text = row[field]
            if field == "effort" and text is None and row["tool"] == "claude":
                continue  # Accepted only after native capture confirms no effort.
            if not isinstance(text, str) or not text.strip() or any(ord(char) < 32 for char in text):
                raise Refusal(f"{field} must be an explicit nonempty value without control characters")
        if not Path(row["cwd"]).is_absolute() or not Path(row["cwd"]).is_dir():
            raise Refusal("The manifest working directory must be an existing absolute directory")
        rows[row["session"]] = dict(row)
    ordered, visiting, visited = [], set(), set()

    def visit(sid):
        if sid in visited:
            return
        if sid in visiting:
            raise Refusal("The manifest parent graph contains a cycle")
        visiting.add(sid)
        parent = rows[sid]["parent"]
        if parent is not None:
            if parent not in rows:
                raise Refusal("Every external parent must be explicitly listed in this manifest: " + parent)
            visit(parent)
        visiting.remove(sid)
        visited.add(sid)
        ordered.append(rows[sid])

    for sid in rows:
        visit(sid)
    return ordered


def native(row, terminal=None):
    """Read native identity/settings, not input, model output, or helper custody."""
    sid = row["session"]
    if row["tool"] == "codex":
        server = codex.Server()
        try:
            thread = codex.read(server, sid)
            if thread.get("id") != sid or thread.get("ephemeral") is not False:
                raise Refusal("The exact persistent native Codex conversation was not found")
            if "parentThreadId" not in thread or thread["parentThreadId"] is not None or isinstance(thread.get("source"), dict) or thread.get("source") == "subAgent":
                raise Refusal("Native Codex internal helpers cannot be imported as external agents")
            state = codex.state_of(server, thread)
            return {"model": thread.get("model"), "effort": thread.get("reasoningEffort"), "cwd": thread.get("cwd"),
                    "native_state": state, "loaded": state != "unloaded", "live_elsewhere": []}
        finally:
            server.close()
    import herdr_claude as claude
    path = claude._transcript(row)
    if path is None or not path.is_file():
        raise Refusal("No exact root Claude transcript exists; internal helper transcripts cannot be imported")
    observed = claude.metadata(row)
    for event in claude._events(path):
        if not isinstance(event, dict) or event.get("type") not in ("user", "assistant"):
            continue
        if event.get("sessionId") != sid or event.get("isSidechain") or event.get("agentId"):
            raise Refusal("Claude transcript identity is different or belongs to an internal helper")
        observed["cwd"] = event.get("cwd")
        break
    else:
        raise Refusal("The Claude transcript has no native root conversation record")
    live, elsewhere = [], []
    for registry in (claude.HOME / ".claude/sessions").glob("*.json"):
        try:
            if registry.stat().st_uid != os.getuid():
                continue
            entry = json.loads(registry.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(entry, dict) and entry.get("sessionId") == sid and claude._process(entry):
            live.append(entry["pid"])
            if not terminal or not claude._descendant(entry["pid"], terminal.get("pid")):
                elsewhere.append(entry["pid"])
    if len(live) > 1:
        raise Refusal("More than one live native Claude process has this conversation ID")
    # Only the verified native statusline selection is current. Older helpers'
    # last-assistant aliases must not become migration settings by inference.
    settings = {key: observed[key] for key in ("model", "effort")
                if observed.get("selection_state") == "captured" and key in observed}
    return {**settings, "known_fields": list(settings), "cwd": observed.get("cwd"),
            "selection_state": observed.get("selection_state", "unobserved"),
            "transcript": str(path), "live_pids": live, "live_elsewhere": elsewhere}


def _plan(saved, core, manifest):
    entries = _manifest(manifest)
    if core.call("hello", {})["core"]["id"] != core.id:
        raise Refusal("The verified target core identity changed")
    terminals = core.call("terminal.list", {"all": True})["terminals"]
    if not isinstance(terminals, list) or any(not isinstance(info, dict) for info in terminals):
        raise Refusal("The target core terminal inventory is unavailable")
    rows, plans, records = saved["sessions"], [], {}
    keys = {}
    for entry in entries:
        sid = entry["session"]
        matches = [row for row in rows.values() if row.get("session") == sid]
        key = (matches[0]["key"] if len(matches) == 1 else
               str(uuid.uuid5(uuid.NAMESPACE_URL, f"flakelab-herdr-import:{saved['machine']}:{core.id}:{sid}")))
        keys[sid] = key
        plan = {**entry, "key": key, "core": core.id, "socket": core.socket, "action": "import", "blockers": []}
        plans.append(plan)
        errors = plan["blockers"]
        existing = matches[0] if len(matches) == 1 else None
        if len(matches) > 1:
            errors.append("More than one saved record has this native UUID")
        if any(not row["open"] or row.get("phase") in ("closed", "closing", "replaced") for row in matches):
            errors.append("A closed saved tombstone must not be reopened by import")
        if key in rows and rows[key].get("session") != sid:
            errors.append("The deterministic import key belongs to another native conversation")
        parent_key = keys.get(entry["parent"])
        if existing:
            plan["action"] = "keep"
            for field in ("tool", "cwd", "name", "model", "effort", "parent"):
                if existing.get(field) != entry[field]:
                    errors.append("Existing saved " + field + " conflicts with the manifest")
            if existing.get("parent_key") != parent_key:
                errors.append("Existing saved parent key conflicts with the explicit graph")
            if existing.get("core") != core.id or existing.get("socket") != core.socket:
                errors.append("Existing saved binding belongs to another core or socket")
            if any(existing.get(field) for field in ("binding_key", "current_session", "family_detached", "launch_error")):
                errors.append("Existing conversation binding requires reconciliation; import cannot replace it")
            if existing.get("phase") not in ("created", "restoring", "running", "held", "release_requested"):
                errors.append("Existing saved lifecycle state cannot be replaced by import")
        core_name = existing.get("core_name") or existing.get("name") if existing else uuid.UUID(key).hex
        matches_in_core = [info for info in terminals if info.get("labels", {}).get("flakelab.record") == key]
        live = [info for info in matches_in_core if info.get("state") == "live"]
        bound = live[0] if len(live) == 1 else None
        if len(live) > 1 or (matches_in_core and not existing):
            errors.append("The target core already has a conflicting record binding")
        if existing and existing.get("terminal") and (not bound or bound.get("address") != existing["terminal"]):
            errors.append("Existing saved terminal is missing, finished, or bound differently")
        if existing and matches_in_core and not live:
            errors.append("A finished existing binding cannot be reopened by import")
        if existing and not existing.get("terminal") and not bound and existing.get("phase") not in ("created", "restoring"):
            errors.append("Existing live-conversation intent has no matching terminal binding")
        for info in terminals:
            labels = info.get("labels", {})
            if labels.get("flakelab.session") == sid and labels.get("flakelab.record") != key:
                errors.append("Another target-core terminal already labels this native UUID")
            if info.get("state") == "live" and info.get("name") == core_name and labels.get("flakelab.record") != key:
                errors.append("The stable terminal name is already in use")
        if bound:
            parent_terminals = [info["address"] for info in terminals
                                if parent_key and info.get("state") == "live"
                                and info.get("labels", {}).get("flakelab.record") == parent_key]
            expected_parent = parent_terminals[0] if len(parent_terminals) == 1 else None
            if (entry["parent"] is not None and len(parent_terminals) != 1) or bound.get("parent") != expected_parent:
                errors.append("The existing Herdr parent conflicts with the explicit graph")
            if bound.get("labels", {}).get("flakelab.session") != sid:
                errors.append("The existing terminal labels a different native conversation")
            plan["terminal"] = bound["address"]
        try:
            observed = native(entry, bound if existing and not errors else None)
            plan["native"] = observed
            if entry["effort"] is None and ("effort" not in observed.get("known_fields", [])
                                            or observed.get("effort") is not None):
                errors.append("A null Claude effort requires a captured native selection with no effort")
            for field in ("model", "effort"):
                if (observed.get(field) is not None or field in observed.get("known_fields", [])) and observed[field] != entry[field]:
                    errors.append("Known current native " + field + " conflicts with the explicit manifest")
            if observed.get("cwd") is not None and Path(observed["cwd"]).resolve() != Path(entry["cwd"]).resolve():
                errors.append("Known native working directory conflicts with the manifest")
            if observed.get("live_elsewhere"):
                errors.append("Claude is still live outside this managed binding; a separately approved stop is required")
        except (Refusal, codex.Refusal, OSError, ValueError, KeyError, TypeError) as error:
            errors.append(str(error))
        if not existing:
            records[key] = {**entry, "key": key, "parent_key": parent_key, "core": core.id, "socket": core.socket,
                            "core_name": core_name, "terminal": None, "open": True, "phase": "created", "wake_allowed": False}
    return {"ready": all(not item["blockers"] for item in plans), "applied": False, "plan": plans}, records


def import_manifest(store, core, manifest, *, apply=False):
    """Check without writes, or atomically add safe records; never launch/stop."""
    if not apply:
        return _plan(store.read(), core, manifest)[0]
    with creation_lock(store):
        before = store.read()
        result, records = _plan(before, core, manifest)
        if not result["ready"]:
            return result
        if records:
            with store.edit() as rows:
                if rows != before["sessions"]:
                    raise Refusal("Saved bindings changed during import validation; nothing imported")
                now = time.time()
                rows.update({key: {**row, "created": now} for key, row in records.items()})
        result["applied"] = True
        return result
