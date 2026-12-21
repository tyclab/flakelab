#!/usr/bin/env python3
"""Keep the native statusline's current selection, without its other input.

Claude 2.1.332 h9r/fys: statusLine runs at startup and on model/effort changes
(300 ms debounce). Its effort.level is the session level, not a turn override.
https://code.claude.com/docs/en/statusline#available-data

    claude_selection.py                  capture: the statusline's JSON on stdin
    claude_selection.py read ID...       one line per id with a selection: id, model, effort
                                         (unit-separated), what `flakelab sessions` saves
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import uuid


HOME = Path.home()
PROC = Path("/proc")
# FLAKELAB_MACHINE_ID_FILE is the seam claude-sessions has too.
MACHINE = Path(os.environ.get("FLAKELAB_MACHINE_ID_FILE") or "/etc/machine-id")
EFFORTS = {"low", "medium", "high", "xhigh", "max"}


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _machine():
    value = MACHINE.read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("Machine identity is unavailable")
    return value


def _boot():
    return (PROC / "sys/kernel/random/boot_id").read_text().strip()


def _path(session):
    if not _uuid(session):
        raise ValueError("Native session identity is invalid")
    return HOME / ".local/state/flakelab/claude-selection" / _machine() / f"{session}.json"


def _native_ancestor(session):
    """A statusline shell may intervene; only our own native ancestor can attest."""
    pid, seen = os.getppid(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        process = PROC / str(pid)
        fields = (process / "stat").read_text().rsplit(") ", 1)[1].split()
        executable = Path(os.readlink(process / "exe").removesuffix(" (deleted)"))
        if (process.stat().st_uid == os.getuid() and fields[0] != "Z"
                and executable.parent == HOME / ".local/share/claude/versions"):
            path = HOME / ".claude/sessions" / f"{pid}.json"
            row = json.loads(path.read_text())
            if (path.stat().st_uid == os.getuid() and row.get("sessionId") == session
                    and row.get("pid") == pid and str(row.get("procStart")) == fields[19]
                    and row.get("version") == executable.name):
                return {"pid": pid, "procStart": fields[19], "boot": _boot()}
            return None
        pid = int(fields[1])
    return None


def capture(payload):
    """Called only by the native statusline. No settings, keys or core commands."""
    if not isinstance(payload, dict):
        return False
    session = payload.get("session_id")
    if not _uuid(session):
        return False
    model = (payload.get("model") or {}).get("id")
    effort = (payload.get("effort") or {}).get("level")
    version = payload.get("version")
    if (not isinstance(model, str) or not model or not model.isprintable()
            or effort not in EFFORTS | {None} or not isinstance(version, str)):
        return False
    native = _native_ancestor(session)
    if native is None:
        return False
    snapshot = {"session": session, "model": model, "effort": effort,
                "version": version, "native": native,
                "observed_at": datetime.now(timezone.utc).isoformat()}
    path = _path(session)
    path.parent.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.mkdir(exist_ok=True, mode=0o700)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return False
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
            name = stream.name
            json.dump(snapshot, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Recheck identity after preparing the write: /resume can change its UUID.
        if _native_ancestor(session) != native:
            return False
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return True
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)


def read(session, native=None):
    """Recovery reads the saved process; a live reader must name its exact one."""
    try:
        path = _path(session)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return {}
        data = json.loads(path.read_text())
        identity = data["native"]
        if (data["session"] != session or not isinstance(data["model"], str)
                or not data["model"] or data["effort"] not in EFFORTS | {None}
                or not _uuid(identity["boot"]) or not isinstance(identity["pid"], int)
                or isinstance(identity["pid"], bool) or identity["pid"] <= 0
                or not str(identity["procStart"]).isdigit()):
            return {}
        datetime.fromisoformat(data["observed_at"])
        if native and (native.get("sessionId", session) != session or identity["pid"] != native["pid"]
                       or identity["procStart"] != str(native["procStart"])
                       or identity["boot"] != _boot() or data["version"] != native["version"]):
            return {}
        return {key: data[key] for key in ("model", "effort", "version", "observed_at", "native")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def main(argv):
    if argv[:1] == ["read"]:
        for session in argv[1:]:
            selection = read(session)
            if selection and all("\x1f" not in str(selection[key] or "") for key in ("model", "effort")):
                print("\x1f".join([session, selection["model"], selection["effort"] or ""]))
        return 0
    # A failed capture cannot replace or contaminate the operator's statusline.
    try:
        capture(json.load(sys.stdin))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
