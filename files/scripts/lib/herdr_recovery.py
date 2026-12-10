"""Reconcile interrupted Herdr creation without replaying native work."""

from contextlib import contextmanager
import fcntl
import re

import codex_threads as codex
from herdr_core import Refusal, RpcError

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ELIGIBLE = {"created", "restoring", "displaced"}
LOST = {"server_stop", "host_shutdown", "signaled", "holder_lost", "stopped_by_restart"}


@contextmanager
def creation_lock(store):
    """Serialize native terminal creation/adoption, never the client lifetime."""
    with store.path.with_suffix(".reconcile.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _order(rows):
    ordered, visiting, visited = [], set(), set()

    def visit(key):
        if key in visited:
            return
        if key in visiting:
            raise Refusal("Saved Herdr parent relationships contain a cycle")
        visiting.add(key)
        for parent in (rows[key].get("parent_key"), rows[key].get("binding_key")):
            if parent in rows:
                visit(parent)
        visiting.remove(key)
        visited.add(key)
        ordered.append(key)

    for key in rows:
        visit(key)
    return ordered


def _owned(core, row):
    records = core.call("terminal.list", {"all": True, "labels": {"flakelab.record": row["key"]}})["terminals"]
    if any(info.get("labels", {}).get("flakelab.record") != row["key"] for info in records):
        raise Refusal("Herdr returned a terminal belonging to another saved record")
    live = [info for info in records if info.get("state") == "live"]
    if len(live) > 1:
        raise Refusal("More than one live terminal holds this saved record; nothing created")
    return live[0] if live else next((info for info in records if info.get("address") == row.get("terminal")),
                                   records[0] if records else None)


def _bound(core, row):
    try:
        info = core.call("terminal.get", {"terminal": row["terminal"]})
    except RpcError as error:
        if error.kind == "not_found":
            return None
        raise
    if info.get("labels", {}).get("flakelab.record") != row["key"]:
        raise Refusal("Recorded terminal belongs to another conversation; nothing created")
    return info


def _bind(store, core, row, info):
    address = info.get("address")
    if not address or info.get("state") != "live" or info.get("labels", {}).get("flakelab.record") != row["key"]:
        raise Refusal("Recovery did not identify a live terminal with this exact record label")
    with store.edit() as rows:
        current = rows[row["key"]]
        if not current["open"] or current.get("session") != row["session"]:
            raise Refusal("Saved conversation changed during recovery; its intent was not overwritten")
        parent = rows.get(current.get("parent_key"))
        expected = parent.get("terminal") if parent else None
        if info.get("parent") != expected:
            raise Refusal("Existing terminal has a different parent; no saved relationship was changed")
        current.update(terminal=address, core=core.id, socket=core.socket)
        current.pop("binding_key", None)
    return address


def _parent(store, core, row):
    key = row.get("parent_key")
    if not key:
        if row.get("parent"):
            raise Refusal("The saved native parent has no durable parent record")
        return None
    parent = store.read()["sessions"].get(key)
    if not parent or not parent["open"] or parent.get("core") != core.id or not parent.get("terminal"):
        raise Refusal("The saved parent has no open terminal; recover the parent first")
    if row.get("parent") != parent.get("session"):
        raise Refusal("Saved parent key and native parent conversation disagree")
    info = _bound(core, parent)
    if not info or info.get("state") != "live":
        raise Refusal("The saved parent terminal is not live")
    return info["address"]


def _displaced_ready(store, core, row):
    owner = store.read()["sessions"].get(row["binding_key"])
    if not owner or not owner["open"] or owner.get("core") != core.id or not owner.get("terminal"):
        raise Refusal("The original lead has not resumed its saved conversation")
    info = _bound(core, owner)
    sid = owner.get("session") or ""
    title = info.get("title", "") if info else ""
    matches = title == sid or (len(title) == 32 and title.endswith("...") and sid.startswith(title[:-3]))
    if info and owner.get("tool") == "claude":
        import herdr_claude
        matches = herdr_claude.current(info).get("session") == sid
    elif info and owner.get("tool") == "agy":
        import agy_lane
        matches = agy_lane.observe(info.get("pid")).get("session") == sid
    if (not info or info.get("state") != "live" or owner.get("current_session")
            or info.get("labels", {}).get("flakelab.session") != sid or not matches):
        raise Refusal("The original lead still runs another conversation or has not confirmed its native identity")
    if row.get("terminal") and row["terminal"] != owner["terminal"]:
        raise Refusal("The original lead changed terminal; existing workers cannot be reparented here")


def _final(store, row, info):
    if row.get("phase") == "launch_failed":
        return {"state": "unavailable", "terminal": row.get("terminal"),
                "error": row.get("launch_error", "Native launch failed; saved conversation retained")}
    if info and info.get("keep") and info.get("reason") in LOST:
        return {"state": "pending", "terminal": info["address"], "error": "Herdr owns this lost terminal's recovery"}
    if row.get("current_session"):
        store.exited(row["key"])
        return {"state": "unavailable", "terminal": row.get("terminal"),
                "error": "The original conversation remains saved; its workers cannot follow a new lead terminal"}
    store.update(row["key"], open=False, phase="closed")
    return {"state": "closed", "terminal": row.get("terminal"), "error": "The recorded terminal finished or was removed"}


def _one(store, core, row, launch_callback):
    if not row["open"]:
        return {"state": "closed"}
    if row.get("core") != core.id or row.get("socket") != core.socket:
        raise Refusal("The saved record belongs to another Herdr core or socket")
    if not isinstance(row.get("session"), str) or not UUID.fullmatch(row["session"]):
        raise Refusal("The native conversation ID is unknown; recovery created nothing")

    # A shadow record points to its owner's terminal until it gets its own.
    if row.get("terminal") and not row.get("binding_key"):
        existing = _bound(core, row)
        if not existing or existing.get("state") != "live":
            return _final(store, row, existing)
        return {"state": "reused", "terminal": _bind(store, core, row, existing)}

    existing = _owned(core, row)
    if existing:
        if existing.get("state") != "live":
            return _final(store, row, existing)
        return {"state": "reused", "terminal": _bind(store, core, row, existing)}
    if row.get("phase") not in ELIGIBLE:
        raise Refusal("No interrupted creation intent permits a replacement terminal")
    if not isinstance(row.get("core_name") or row.get("name"), str) or not (row.get("core_name") or row.get("name")):
        raise Refusal("The saved record has no stable terminal name for duplicate exclusion")
    if row.get("binding_key"):
        _displaced_ready(store, core, row)
    parent = _parent(store, core, row)

    # This intent survives a lost terminal.run reply. The callback uses the
    # same immutable core_name as original creation, so in-flight calls also
    # collide on Herdr's native live-name uniqueness rather than duplicating.
    with store.edit() as rows:
        current = rows[row["key"]]
        if not current["open"] or current.get("session") != row["session"] or current.get("phase") not in ELIGIBLE:
            raise Refusal("Saved recovery intent changed before creation")
        current.update(phase="restoring", terminal=None, wake_allowed=False)
        current.pop("initial_prompt", None)
        row = dict(current)
    try:
        info = launch_callback(store, core, row, parent_terminal=parent)
    except (Refusal, codex.Refusal, OSError, ValueError, KeyError):
        # The request may have succeeded before its response was lost. Only a
        # read is retried; the label identifies that terminal without guessing.
        info = _owned(core, row)
        if info is None:
            raise
        if info.get("state") != "live":
            return _final(store, row, info)
    if info.get("parent") != parent:
        raise Refusal("Recovered terminal has a different parent; no saved relationship was changed")
    return {"state": "restored", "terminal": _bind(store, core, row, info)}


def reconcile(store, core, launch_callback):
    """Return per-record outcomes; only launch_callback may create a terminal.

    The callback resumes the known native ID, never replays a brief, and uses
    core_name (or the unchanged original name) for native duplicate exclusion.
    It returns terminal facts. Store supplies machine validation and atomic
    edits. This separate lock serializes reconcilers without holding a native
    launcher's lease or the Store write lock while a process starts.
    """
    with creation_lock(store):
        rows = store.read()["sessions"]
        order = _order(rows)
        result = []
        for key in order:
            row = store.read()["sessions"].get(key)
            if row is None:
                continue
            try:
                outcome = _one(store, core, row, launch_callback)
            except (Refusal, codex.Refusal, OSError, ValueError, KeyError) as error:
                outcome = {"state": "unavailable", "error": str(error)}
            result.append({"key": key, "session": row.get("session"), **outcome})
        return result
