"""Read-only Codex admission and instance-bound release of held agent launchers."""

import base64
import os
from pathlib import Path
import re
import secrets
import signal
import threading

import codex_threads as codex
from herdr_core import Refusal

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
GOAL_STATES = {"active", "paused", "blocked", "usageLimited", "budgetLimited", "complete"}


def command(session):
    if not isinstance(session, str) or not UUID.fullmatch(session):
        raise Refusal("An exact native conversation UUID is required to release a hold")
    return "flakelab sessions --resume-held " + session


def check(session):
    """These 0.172.0 APIs read persisted state without loading the runtime."""
    resume = command(session)
    server = None
    try:
        server = codex.Server(experimental=True)
        loaded = server.pages("thread/loaded/list", {})
        if any(not isinstance(sid, str) or not UUID.fullmatch(sid) for sid in loaded):
            raise Refusal("The loaded-thread list is malformed")
        goal = server.need(server.call("thread/goal/get", {"threadId": session}), "goal", "thread/goal/get")
        if goal is not None and (not isinstance(goal, dict) or goal.get("status") not in GOAL_STATES):
            raise Refusal("The saved goal status is unavailable or unknown")
        queued = server.pages("thread/queue/list", {"threadId": session})
        if any(not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"] for item in queued):
            raise Refusal("The queued-input list is malformed")
        reasons = []
        if goal is not None and goal["status"] == "active":
            reasons.append("an active goal")
        if queued:
            reasons.append(f"{len(queued)} queued message{'s' if len(queued) != 1 else ''}")
        reason = " and ".join(reasons)
        if reason and session in loaded:
            reason += "; its existing native runtime remains loaded and was not restarted or interrupted"
        return {"held": bool(reasons), "reason": reason, "command": resume, "native_loaded": session in loaded,
                "goal_status": goal.get("status") if goal else None, "queued_messages": len(queued),
                "codex_version": server.version}
    except (codex.Refusal, Refusal, OSError, ValueError, KeyError, TypeError) as error:
        return {"held": True, "reason": "quiet restore could not be verified: " + str(error),
                "command": resume, "codex_version": server.version if server else "unknown"}
    finally:
        if server:
            server.close()


def process(pid):
    if type(pid) is not int or pid <= 0:
        raise Refusal("The saved hold has no valid process identity")
    root = Path("/proc") / str(pid)
    fields = (root / "stat").read_text().rsplit(") ", 1)[1].split()
    if root.stat().st_uid != os.getuid() or fields[0] == "Z":
        raise Refusal("The saved hold process is not a live process owned by this user")
    return {"pid": pid, "start": fields[19], "exe": os.readlink(root / "exe")}


def report(hold=None):
    # Released herdr-core status.rs: title/msg are UTF-8 base64; this is a
    # process status report on stdout, never terminal input or a key command.
    text = "state=clear"
    if hold:
        encode = lambda value: base64.b64encode(value.encode()).decode()
        title = "Launch failed" if hold.get("kind") == "launch_failure" else "Restore held"
        text = ("state=blocked:kind=question:app=flakelab:title=" + encode(title)
                + ":msg=" + encode(hold["reason"] + ". " + hold["command"]))
    print("\x1b]7501;" + text + "\x1b\\", end="", flush=True)


def await_release(store, key, admission, announce=None):
    """Keep this managed terminal alive without opening the native conversation."""
    wake = threading.Event()
    previous = signal.signal(signal.SIGUSR1, lambda *_: wake.set())
    try:
        with store.edit() as rows:
            row = rows[key]
            if not row["open"]:
                raise Refusal("This saved conversation closed before the hold was installed")
            if row.get("tool") not in ("claude", "codex"):
                raise Refusal("Only native Claude or Codex conversations can be held")
            if row["tool"] == "claude" and admission.get("kind") != "launch_failure":
                raise Refusal("Only a failed native launch can hold a Claude conversation")
            resume = command(row.get("session"))
            if (admission.get("session", row["session"]) != row["session"]
                    or admission.get("tool", row["tool"]) != row["tool"]):
                raise Refusal("The native conversation changed before the hold was installed")
            hold = {**admission, **process(os.getpid()), "nonce": secrets.token_hex(32),
                    "session": row["session"], "tool": row["tool"], "command": resume}
            row.update(phase="held", restore_hold=hold, wake_allowed=False)
            row.pop("hold_release", None)
        print(f"\nHeld {hold['tool']} conversation {hold['session']}: {hold['reason']}.\n"
              f"Explicit resume may continue work:\n{hold['command']}\n", flush=True)
        if announce:
            announce(hold)
        report(hold)
        while True:
            wake.wait()
            wake.clear()
            with store.edit() as rows:
                row = rows[key]
                if not row["open"]:
                    raise Refusal("The held conversation was closed")
                if (row.get("restore_hold") != hold or row.get("session") != hold["session"]
                        or row.get("tool") != hold["tool"]):
                    raise Refusal("This hold no longer owns the saved conversation")
                expected = {field: hold[field] for field in ("nonce", "session", "pid", "start", "exe")}
                if row.get("hold_release") != expected:
                    continue
                # A release belongs to this one process instance and is consumed
                # before native exec. A later crash must pass admission again.
                row.pop("hold_release")
                row["phase"] = "restoring"
                break
        print(f"Explicitly resuming {hold['session']}; it may continue work.", flush=True)
    finally:
        signal.signal(signal.SIGUSR1, previous)


def release(store, session):
    command(session)
    row = store.find(session, open_only=True)
    hold = row.get("restore_hold") or {}
    if row["session"] != session or row["tool"] not in ("claude", "codex") or row.get("phase") != "held":
        raise Refusal("That exact native conversation has no active restore hold")
    if hold.get("tool", row["tool"]) != row["tool"]:
        raise Refusal("The saved hold's native tool changed; nothing was signaled")
    if row["tool"] == "claude" and hold.get("kind") != "launch_failure":
        raise Refusal("That Claude conversation has no failed-launch hold")
    if hold.get("session") != session or not re.fullmatch(r"[0-9a-f]{64}", hold.get("nonce", "")):
        raise Refusal("The held launcher has not published a valid instance identity")
    expected = {field: hold.get(field) for field in ("pid", "start", "exe")}
    if process(expected["pid"]) != expected:
        raise Refusal("The held launcher process changed; nothing was signaled")
    descriptor = os.pidfd_open(expected["pid"])
    try:
        if process(expected["pid"]) != expected:
            raise Refusal("The held launcher process changed; nothing was signaled")
        with store.edit() as rows:
            current = rows[row["key"]]
            if (not current["open"] or current.get("session") != session or current.get("phase") != "held"
                    or current.get("tool") != row["tool"] or current.get("restore_hold") != hold):
                raise Refusal("The saved hold changed; nothing was signaled")
            current["hold_release"] = {field: hold[field] for field in ("nonce", "session", "pid", "start", "exe")}
            current["phase"] = "release_requested"
        # The descriptor pins the verified process even if its PID is recycled.
        signal.pidfd_send_signal(descriptor, signal.SIGUSR1)
    finally:
        os.close(descriptor)
    return {"session": session, "state": "release_requested",
            "notice": "Explicit resume requested; this conversation may continue work."}
