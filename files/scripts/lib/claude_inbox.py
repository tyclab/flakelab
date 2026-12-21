#!/usr/bin/env python3
"""A message into a running native Claude through its own inbox socket, without keystrokes.

Claude Code lists every running process in a registry file (<config>/sessions/<pid>.json) with
its conversation, its process start and the Unix socket it reads peer messages from. A message
goes only to the one live process whose row names the conversation, over a socket this user
owns whose peer is that process, and only while it is idle or working. The inbox sends no
receipt: a transport error after connecting leaves the outcome unknown, and nothing is retried,
by socket or by keyboard.

    claude_inbox.py send <session-id> next|now      # the message on stdin

Stdout is one JSON document; a refusal is one "Error: ..." line on stderr and exit 1.
"""

import json
import os
from pathlib import Path
import socket
import stat
import struct
import sys
import uuid

from session_common import Refusal


def home():
    return Path(os.environ.get("HOME") or Path.home())


def proc_root():
    return Path(os.environ.get("FLAKELAB_PROC_ROOT", "/proc"))


def session_id(session):
    value = session["session"] if isinstance(session, dict) else session
    try:
        if isinstance(value, str) and str(uuid.UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise Refusal("An exact native Claude UUID is required")


def claude_executable(executable, base=None):
    """Whether a /proc exe link names this user's installed or versioned Claude."""
    base = base or home()
    executable = Path(str(executable).removesuffix(" (deleted)"))
    return (executable == (base / ".local/bin/claude").resolve()
            or executable.parent == base / ".local/share/claude/versions")


def process_profiles(base=None, proc=None):
    """The CLAUDE_CONFIG_DIR of every running Claude of this user: a custom profile that the
    table finds by its process is reachable by its registry too."""
    base, proc = base or home(), proc or proc_root()
    found = []
    try:
        pids = [entry for entry in os.listdir(proc) if entry.isdigit()]
    except OSError:
        return found
    for pid in pids:
        process = proc / pid
        try:
            if process.stat().st_uid != os.getuid() or not claude_executable(os.readlink(process / "exe"), base):
                continue
            environ = (process / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        for item in environ:
            if item.startswith(b"CLAUDE_CONFIG_DIR=") and len(item) > len(b"CLAUDE_CONFIG_DIR="):
                found.append(Path(os.fsdecode(item.split(b"=", 1)[1])))
    return found


def registry_dirs(base=None, proc=None):
    """Every registry a Claude of this user writes to: the default one, the caller's chosen
    profile, every running Claude's profile, and tycswap's profile and group stores (as
    claude-sessions lists them)."""
    from claude_lane import tycswap_root

    base = base or home()
    root = tycswap_root(base)
    dirs = [base / ".claude/sessions"]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        dirs.append(Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions")
    dirs += [profile / "sessions" for profile in process_profiles(base, proc)]
    dirs += sorted(root.glob("sessions/*/sessions")) + [root / f"groups/{group}/profile/sessions" for group in ("fable", "opus")]
    unique = []
    for path in dirs:
        if path not in unique:
            unique.append(path)
    return unique


def live(row, base=None, proc=None):
    """Whether a registry row is a running native Claude of this user: same process start,
    not a zombie, and the installed Claude executable (a recycled pid is not)."""
    base, proc = base or home(), proc or proc_root()
    pid = row.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        process = proc / str(pid)
        fields = (process / "stat").read_text().rsplit(") ", 1)[1].split()
        executable = Path(os.readlink(process / "exe").removesuffix(" (deleted)"))
        versioned = executable.parent == base / ".local/share/claude/versions"
        installed = executable == (base / ".local/bin/claude").resolve()
        return (process.stat().st_uid == os.getuid() and fields[0] != "Z"
                and fields[19] == str(row.get("procStart"))
                and (installed or (versioned and executable.name == row.get("version"))))
    except (OSError, IndexError, ValueError):
        return False


def registry(session, dirs=None, base=None, proc=None):
    """The one live native process of an exact conversation; stale or duplicate rows refuse."""
    sid = session_id(session)
    found = {}
    for directory in (dirs if dirs is not None else registry_dirs(base)):
        for path in Path(directory).glob("*.json"):
            try:
                if path.stat().st_uid != os.getuid():
                    continue
                row = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(row, dict) and row.get("sessionId") == sid and live(row, base, proc):
                # A profile directory linked to another lists the same file twice; two files are two rows.
                found.setdefault(path.resolve(), row)
    if len(found) != 1:
        raise Refusal(f"Expected one live native Claude for {sid}; found {len(found)}")
    return next(iter(found.values()))


def messagable(row, idle_only=False):
    if row.get("status") not in (("idle",) if idle_only else ("idle", "busy", "shell")):
        raise Refusal("No message sent while native Claude is " + str(row.get("status")))


def message(session, text, priority="next", *, idle_only=False, expected_native=None, lookup=None):
    """Submit a peer message without auth impersonation or keyboard input.

    lookup(session) finds the registry row (registry by default); expected_native pins the
    process a caller checked before."""
    lookup = lookup or registry
    sid = session_id(session)
    if not isinstance(text, str) or not text.strip() or priority not in ("next", "now"):
        raise Refusal("A nonempty message and priority next or now are required")
    native = lookup(session)
    if expected_native and (native["pid"], str(native["procStart"])) != (
            expected_native["pid"], str(expected_native["procStart"])):
        raise Refusal("Native Claude changed after the wake guard; no message sent")
    messagable(native, idle_only)
    if not native.get("messagingSocketPath"):
        raise Refusal("This native Claude publishes no inbox socket; no message sent")
    endpoint = Path(native["messagingSocketPath"])
    # Until the first byte is written nothing can have reached Claude: a missing socket or a
    # refused connection is a refusal. From the write on, a failure leaves the outcome unknown.
    try:
        info = endpoint.lstat()
    except OSError as error:
        raise Refusal(f"Claude inbox socket is unavailable: {error}; no message sent") from None
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise Refusal("Claude inbox is not a directly owned Unix socket; no message sent")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5)
        try:
            connection.connect(str(endpoint))
            peer_pid, peer_uid, _ = struct.unpack("3i", connection.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        except OSError as error:
            raise Refusal(f"Claude inbox did not take the connection: {error}; no message sent") from None
        if (peer_pid, peer_uid) != (native["pid"], os.getuid()):
            raise Refusal("Claude inbox peer identity changed; no message sent")
        current = lookup(session)
        if (current["pid"], current["procStart"]) != (native["pid"], native["procStart"]):
            raise Refusal("Native Claude changed before delivery; no message sent")
        messagable(current, idle_only)
        frame = {"type": "user", "session_id": sid, "message": {"content": text},
                 "from": "flakelab sessions", "priority": priority}
        try:
            connection.sendall(json.dumps(frame).encode() + b"\n")
            connection.shutdown(socket.SHUT_WR)
            # The official inbox has no same-connection generic delivery receipt.
            # Do not turn EOF, or an optional response, into an invented receipt.
            while connection.recv(4096):
                pass
        except OSError as error:
            raise Refusal(f"Claude inbox transport failed: {error}; outcome unknown, not retried") from None
    return {"session": sid, "submitted": True, "delivery_acknowledged": False, "priority": priority}


def events(path):
    """A transcript's records, newest first, read backwards without loading a long conversation."""
    with Path(path).open("rb") as stream:
        offset = stream.seek(0, 2)
        partial = b""
        while offset:
            size = min(offset, 65536)
            offset -= size
            stream.seek(offset)
            lines = (stream.read(size) + partial).split(b"\n")
            partial = lines.pop(0) if offset else b""
            for line in reversed(lines):
                if line.strip():
                    try:
                        yield json.loads(line)
                    except (UnicodeDecodeError, ValueError):
                        # A native append can still be in flight or interrupted.
                        continue


def last_input(path):
    """The uuid of a transcript's last explicit human or peer input; restoration bookkeeping,
    compaction summaries and replays are no input. None without one."""
    for event in events(path):
        if (not isinstance(event, dict) or event.get("type") != "user"
                or event.get("rowSource") not in (None, "user")
                or any(event.get(flag) for flag in (
                    "isSidechain", "isCompactSummary", "isVisibleInTranscriptOnly", "isReplay"))):
            continue
        origin = event.get("origin") or {}
        kind = origin.get("kind") if isinstance(origin, dict) else None
        if kind not in (None, "human", "peer") or event.get("turnOrigin") not in (None, "human", "peer"):
            continue
        if kind != "peer" and (event.get("isMeta") or event.get("promptSource") not in (None, "typed")):
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            if not any(isinstance(block, dict) and block.get("type") in ("text", "image", "document") for block in content):
                continue
        elif not isinstance(content, str) or not content.strip():
            continue
        marker = event.get("uuid")
        try:
            if isinstance(marker, str) and str(uuid.UUID(marker)) == marker:
                return marker
        except ValueError:
            pass
    return None


def row_of(pid, base=None, proc=None):
    """The live registry row of a native Claude process, with the config folder it lists under
    and the marker of its transcript's last input; None for anything else."""
    for directory in registry_dirs(base):
        path = Path(directory) / f"{pid}.json"
        try:
            if path.stat().st_uid != os.getuid():
                continue
            row = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(row, dict) and row.get("pid") == pid and live(row, base, proc):
            try:
                sid = session_id(row.get("sessionId"))
            except Refusal:
                return None
            return {"session": sid, "pid": pid, "procStart": str(row.get("procStart")), "status": row.get("status"),
                    "inbox": bool(row.get("messagingSocketPath")), "input": input_of(Path(directory).parent, sid)}
    return None


def input_of(config, sid):
    """The last explicit input of conversation sid in a Claude config folder: its uuid, "none"
    when its one transcript has none, None when there is no one transcript to read (unknown)."""
    logs = {log.resolve() for log in Path(config).glob(f"projects/*/{sid}.jsonl")}
    if len(logs) != 1:
        return None
    return last_input(logs.pop()) or "none"


USAGE = """usage: claude_inbox.py send [--idle-only] [--expect PID:START] <session-id> next|now   (message on stdin)
       claude_inbox.py row <pid>             the live registry row of that native Claude, as JSON
       claude_inbox.py input <config> <id>   the uuid of its last explicit input, none, or unknown"""


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if command == "row" and len(rest) == 1 and rest[0].isdigit():
            row = row_of(int(rest[0]))
            if row is None:
                return 1
            print(json.dumps(row))
            return 0
        if command == "input" and len(rest) == 2:
            print(input_of(rest[0], session_id(rest[1])) or "unknown")
            return 0
        idle_only, expected = False, None
        while rest[:1] in (["--idle-only"], ["--expect"]):
            if rest[0] == "--idle-only":
                idle_only, rest = True, rest[1:]
            else:
                pid, _, start = (rest[1:2] or [""])[0].partition(":")
                if not pid.isdigit() or not start:
                    break
                expected, rest = {"pid": int(pid), "procStart": start}, rest[2:]
        if command == "send" and len(rest) == 2 and rest[1] in ("next", "now"):
            text = sys.stdin.buffer.read().decode("utf-8")
            print(json.dumps(message(rest[0], text, rest[1], idle_only=idle_only, expected_native=expected)))
            return 0
    except (Refusal, UnicodeDecodeError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
