"""Instance-bound retry of failed native agent launches."""

import base64
import os
from pathlib import Path
import queue
import re
import secrets
import signal

from herdr_core import Refusal

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def command(session):
    if not isinstance(session, str) or not UUID.fullmatch(session):
        raise Refusal("An exact native conversation UUID is required to release a hold")
    return "flakelab sessions --resume-held " + session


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
        title = "Launch failed"
        text = ("state=blocked:kind=question:app=flakelab:title=" + encode(title)
                + ":msg=" + encode(hold["reason"] + ". " + hold["command"]))
    print("\x1b]7501;" + text + "\x1b\\", end="", flush=True)


def await_release(store, key, admission, announce=None):
    """Keep this managed terminal alive without opening the native conversation."""
    # The handler runs in this thread, possibly while it is inside the wait.
    # Event.set() would then block on a lock this thread already holds; a
    # SimpleQueue's put() is reentrant.
    wake = queue.SimpleQueue()
    previous = signal.signal(signal.SIGUSR1, lambda *_: wake.put(None))
    try:
        with store.edit() as rows:
            row = rows[key]
            if not row["open"]:
                raise Refusal("This saved conversation closed before the hold was installed")
            if row.get("tool") not in ("claude", "codex", "agy"):
                raise Refusal("Only native Claude, Codex or agy conversations can be held")
            if admission.get("kind") != "launch_failure":
                raise Refusal("Only a failed native launch can hold a conversation")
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
            wake.get()
            while not wake.empty():  # A burst of signals costs one check.
                wake.get_nowait()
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
    if row["session"] != session or row["tool"] not in ("claude", "codex", "agy") or row.get("phase") != "held":
        raise Refusal("That exact native conversation has no active restore hold")
    if hold.get("tool", row["tool"]) != row["tool"]:
        raise Refusal("The saved hold's native tool changed; nothing was signaled")
    if hold.get("kind") != "launch_failure":
        raise Refusal("That conversation has no failed-launch hold")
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
            # Signal before the commit: the holder cannot read the release until this
            # transaction ends, so the signal never lands after it stopped handling
            # SIGUSR1, and a failed signal saves nothing. The descriptor pins the
            # verified process even if its PID is recycled.
            signal.pidfd_send_signal(descriptor, signal.SIGUSR1)
    finally:
        os.close(descriptor)
    return {"session": session, "state": "release_requested",
            "notice": "Explicit resume requested; this conversation may continue work."}
