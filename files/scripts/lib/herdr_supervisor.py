"""Keep a failed native launch in its terminal until explicitly released."""

import json
import os
import subprocess

import codex_threads as codex
import herdr_launch_hold as admission
from herdr_core import Core, Refusal


def owns_terminal(row):
    terminal = os.environ.get("HC_TERMINAL_ID")
    if (not terminal or os.environ.get("HC_TERMINAL_SOCKET") != row.get("socket")
            or row.get("terminal") not in (None, terminal) or not row.get("core")):
        raise Refusal("The launcher environment does not own this saved Herdr terminal")
    with Core(row["socket"], expected=row["core"]) as core:
        info = core.call("terminal.get", {"terminal": terminal})
    if (info.get("address") != terminal or info.get("state") != "live"
            or info.get("labels", {}).get("flakelab.record") != row["key"]):
        raise Refusal("The saved conversation does not own this live Herdr terminal")


def assert_no_live_claude(row):
    import herdr_claude as claude
    sid = claude.session_id(row)
    for path in (claude.HOME / ".claude/sessions").glob("*.json"):
        try:
            if path.stat().st_uid != os.getuid():
                continue
            native = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(native, dict) and native.get("sessionId") == sid and claude._process(native):
            raise Refusal("This Claude conversation already has a live native process; nothing was resumed or closed")


def retry_identity(row):
    if row.get("tool") not in ("claude", "codex", "agy"):
        raise Refusal("The saved conversation has no supported native tool")
    admission.command(row.get("session"))


def displaced(store, row):
    sid = row.get("current_session")
    if sid in (None, row["session"]):
        return None
    admission.command(sid)
    matches = [other for other in store.read()["sessions"].values()
               if other.get("binding_key") == row["key"] and other.get("session") == sid]
    if (len(matches) != 1 or not matches[0]["open"] or matches[0].get("tool") != row["tool"]
            or any(matches[0].get(field) != row.get(field) for field in ("core", "socket", "terminal"))):
        raise Refusal("The last displayed conversation has no exact open displaced record; no conversation was retargeted")
    return matches[0]


def failed(store, key, error):
    with store.edit() as rows:
        row = rows.get(key)
        if not row or not row["open"]:
            return None
        row.update(phase="launch_failed", launch_error=str(error), wake_allowed=False)
        row.pop("restore_hold", None)
        row.pop("hold_release", None)
        return dict(row)


def supervise(store, key, launch_once, initial=False):
    with store.lease(key):
        released_identity = None
        while True:
            row = store.find(key)
            if not row["open"]:
                raise Refusal("This conversation is closed; recovery will not reopen it")
            if row.get("tool") not in ("claude", "codex", "agy"):
                raise Refusal("The saved conversation has no supported native tool")
            if not initial or row.get("session") is not None:
                retry_identity(row)
            if released_identity is not None and (row.get("session"), row.get("tool")) != released_identity:
                raise Refusal("The released conversation changed; nothing was resumed")
            owns_terminal(row)
            saved_hold = row.get("restore_hold") or {}
            if row.get("phase") == "launch_failed" and saved_hold.get("kind") != "launch_failure":
                saved_hold = {"held": True, "kind": "launch_failure", "session": row.get("session"),
                              "tool": row["tool"], "reason": row.get("launch_error") or "The previous native launch failed"}
            if saved_hold.get("kind") == "launch_failure" and released_identity is None:
                admission.await_release(store, key, saved_hold)
                initial = False
                released_identity = (row["session"], row["tool"])
                continue
            failure = None
            try:
                other = displaced(store, row) if row.get("session") else None
                if not initial and row["tool"] == "claude":
                    assert_no_live_claude(row)
                    if other:
                        assert_no_live_claude(other)
                elif not initial and row["tool"] == "agy":
                    import agy_lane
                    for each in (row, other):
                        if each and agy_lane.holder(each["session"]):
                            raise Refusal("This agy conversation already runs in another agy; nothing was resumed")
                result = launch_once(initial=initial, leased=True)
            except (Refusal, codex.Refusal, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
                failure = error
                result = 1
            if result == 0:
                return result
            current = store.find(key)
            if current["open"]:
                owns_terminal(current)
            error = failure or current.get("launch_error") or f"Native {current['tool']} exited with status {result}"
            row = failed(store, key, error)
            if row is None:
                return result
            try:
                retry_identity(row)
            except Refusal as invalid:
                raise Refusal(f"{error}; cannot retry: {invalid}") from failure
            try:
                other = displaced(store, row)
            except Refusal as invalid:
                error = f"{error}; {invalid}"
            else:
                if other:
                    error = (f"{error}; conversation {other['session']} remains saved separately. "
                             f"Explicit retry resumes original conversation {row['session']} with its existing workers")
            admission.await_release(store, key, {"held": True, "kind": "launch_failure",
                                                "session": row["session"], "tool": row["tool"], "reason": str(error),
                                                "command": admission.command(row["session"])})
            # The original brief belongs only to the first launch attempt.
            initial = False
            released_identity = (row["session"], row["tool"])
