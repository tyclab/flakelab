"""Native Claude identity, peer messages and guarded Herdr lifecycle commands."""

from collections import namedtuple
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import time
import sys
import uuid

from herdr_core import Core, Refusal


HOME = Path.home()
PROC = Path(os.environ.get("FLAKELAB_PROC_ROOT", "/proc"))
FRAME_LIMIT = 16 << 20  # The released core's wire::MAX_PAYLOAD.


def session_id(session):
    value = session["session"] if isinstance(session, dict) else session
    try:
        valid = isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        valid = False
    if not valid:
        raise Refusal("An exact native Claude UUID is required")
    return value


def _process(row):
    pid = row.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        process = PROC / str(pid)
        fields = (process / "stat").read_text().rsplit(") ", 1)[1].split()
        executable = Path(os.readlink(process / "exe").removesuffix(" (deleted)"))
        versioned = executable.parent == HOME / ".local/share/claude/versions"
        installed = executable == (HOME / ".local/bin/claude").resolve()
        return (process.stat().st_uid == os.getuid() and fields[0] != "Z"
                and fields[19] == str(row.get("procStart"))
                and (installed or (versioned and executable.name == row.get("version"))))
    except (OSError, IndexError, ValueError):
        return False


def registry_paths(terminal_pid=None):
    """Native registry directories for this terminal, including explicit profiles."""
    folders = {HOME / ".claude"}
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        folders.add(Path(os.environ["CLAUDE_CONFIG_DIR"]))
    pending = [terminal_pid] if terminal_pid else []
    seen = set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        process = PROC / str(pid)
        try:
            for entry in (process / "environ").read_bytes().split(b"\0"):
                if entry.startswith(b"CLAUDE_CONFIG_DIR="):
                    folders.add(Path(os.fsdecode(entry.split(b"=", 1)[1])))
            for children in process.glob("task/*/children"):
                pending.extend(int(value) for value in children.read_text().split())
        except (OSError, ValueError):
            continue
    return {path.resolve() for folder in folders for path in (folder / "sessions").glob("*.json")}


def registry(session):
    """Resolve one exact live native process; stale registry rows are not agents."""
    sid = session_id(session)
    found = []
    terminal_pid = session.get("terminal_pid") if isinstance(session, dict) else None
    for path in registry_paths(terminal_pid):
        try:
            if path.stat().st_uid != os.getuid():
                continue
            row = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(row, dict) and row.get("sessionId") == sid and _process(row):
            found.append(row)
    if len(found) != 1:
        raise Refusal(f"Expected one live native Claude for {sid}; found {len(found)}")
    return found[0]


def current(terminal_info):
    """The registry follows /resume and /clear in the same native process."""
    found = []
    for path in registry_paths(terminal_info.get("pid")):
        try:
            row = json.loads(path.read_text())
            if (path.stat().st_uid == os.getuid() and isinstance(row, dict)
                    and _process(row) and _descendant(row["pid"], terminal_info.get("pid"))):
                session_id(row.get("sessionId"))
                found.append(row)
        except (OSError, ValueError, TypeError):
            continue
    if terminal_info.get("state") != "live" or len(found) != 1:
        raise Refusal(f"Expected one live native Claude in the Herdr terminal; found {len(found)}")
    native = found[0]
    return {"session": native["sessionId"], "native": native}


def hook_emitter(terminal_info, callback_pid=None):
    """The owning native client above a synchronous SessionStart callback.

    Claude 2.1.334 emits the resume hook before updating registry.sessionId.
    A nested print-mode client must not rename its outer terminal.
    """
    callback_pid = os.getpid() if callback_pid is None else callback_pid
    found = []
    for path in registry_paths(terminal_info.get("pid")):
        try:
            row = json.loads(path.read_text())
            if (path.stat().st_uid == os.getuid() and isinstance(row, dict) and _process(row)
                    and _descendant(row["pid"], terminal_info.get("pid"))
                    and _descendant(callback_pid, row["pid"])):
                found.append(row)
        except (OSError, ValueError, TypeError):
            continue
    if terminal_info.get("state") != "live" or len(found) != 1:
        raise Refusal("SessionStart must come from the terminal's owning native Claude client")
    return found[0]


def _descendant(pid, ancestor):
    seen = set()
    while pid not in seen and pid > 1:
        if pid == ancestor:
            return True
        seen.add(pid)
        try:
            fields = (PROC / str(pid) / "stat").read_text().rsplit(") ", 1)[1].split()
            pid = int(fields[1])
        except (OSError, ValueError, IndexError):
            return False
    return False


def observe(session, terminal_info):
    sid = session_id(session)
    if terminal_info.get("labels", {}).get("flakelab.session") != sid:
        raise Refusal("Herdr terminal does not belong to this native Claude conversation")
    if terminal_info.get("state") != "live":
        return {"state": "exited"}
    native = registry(session)
    # A durable launcher may supervise native Claude. Its terminal process must
    # be our native process or an actual ancestor, never a name/cwd guess.
    if not _descendant(native["pid"], terminal_info.get("pid")):
        raise Refusal("Registered native Claude is not in this Herdr terminal's process tree")
    status = terminal_info.get("status") or {}
    state = {"idle": "idle", "busy": "working", "shell": "working"}.get(
        native.get("status"), "unavailable")
    if native.get("status") == "waiting" or status.get("state") == "blocked":
        state = "waiting_for_approval" if status.get("kind") == "permission" else "waiting_for_input"
    elif status.get("state") == "working":
        state = "working"
    return {"state": state, "native": {key: native.get(key) for key in (
        "sessionId", "pid", "procStart", "status", "statusUpdatedAt", "version",
        "messagingSocketPath")}}


def _messagable(row, idle_only=False):
    if row.get("status") not in (("idle",) if idle_only else ("idle", "busy", "shell")):
        raise Refusal("No message sent while native Claude is " + str(row.get("status")))


def message(session, text, priority="next", *, idle_only=False, expected_native=None):
    """Submit a peer message without auth impersonation or keyboard input."""
    sid = session_id(session)
    if not isinstance(text, str) or not text.strip() or priority not in ("next", "now"):
        raise Refusal("A nonempty message and priority next or now are required")
    native = registry(session)
    if expected_native and (native["pid"], native["procStart"]) != (
            expected_native["pid"], expected_native["procStart"]):
        raise Refusal("Native Claude changed after the wake guard; no message sent")
    _messagable(native, idle_only)
    endpoint = Path(native.get("messagingSocketPath") or "")
    try:
        info = endpoint.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise Refusal("Claude inbox is not a directly owned Unix socket")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5)
            connection.connect(str(endpoint))
            peer_pid, peer_uid, _ = struct.unpack("3i", connection.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
            if (peer_pid, peer_uid) != (native["pid"], os.getuid()):
                raise Refusal("Claude inbox peer identity changed; no message sent")
            current = registry(session)
            if (current["pid"], current["procStart"]) != (native["pid"], native["procStart"]):
                raise Refusal("Native Claude changed before delivery; no message sent")
            _messagable(current, idle_only)
            frame = {"type": "user", "session_id": sid, "message": {"content": text},
                     "from": "flakelab sessions", "priority": priority}
            connection.sendall(json.dumps(frame).encode() + b"\n")
            connection.shutdown(socket.SHUT_WR)
            # The official inbox has no same-connection generic delivery receipt.
            # Do not turn EOF, or an optional response, into an invented receipt.
            while connection.recv(4096):
                pass
    except OSError as error:
        raise Refusal(f"Claude inbox transport failed: {error}; outcome unknown, not retried") from None
    return {"session": sid, "submitted": True, "delivery_acknowledged": False, "priority": priority}


def _read_exact(stream, size):
    result = bytearray()
    while len(result) < size:
        chunk = stream.read(size - len(result))
        if not chunk:
            raise Refusal("Incomplete Herdr observation frame")
        result.extend(chunk)
    return bytes(result)


def _frame(connection, channel, kind, payload):
    connection.sendall(struct.pack("<IBI", channel, kind, len(payload)) + payload)


def snapshot(core, terminal):
    """A complete read-only first paint, ending at its title and keyboard mode.

    Released ghostty-vt::paint appends OSC 2 after the entire grid and cursor;
    viewers::paint_state then appends the Win32 keyboard mode. A primary-screen
    copy before an alternate screen has no keyboard-mode trailer of its own.
    This never sends terminal DATA, focus, resize, facts or automatic-input bytes.
    """
    title = terminal.get("title")
    if not title or any(ord(c) < 32 for c in title):
        raise Refusal("A complete titled Herdr paint is required for lifecycle input")
    trailer = b"\x1b]2;" + title.encode() + b"\x1b\\"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5)
        connection.connect(core.socket)
        with connection.makefile("rb") as stream:
            hello = {"jsonrpc": "2.0", "id": 0, "method": "hello", "params": {"framed": True}}
            connection.sendall(json.dumps(hello).encode() + b"\n")
            response = json.loads(stream.readline(FRAME_LIMIT))
            if response.get("result", {}).get("core", {}).get("id") != core.id:
                raise Refusal("Herdr core identity changed during observation")
            request = {"jsonrpc": "2.0", "id": 1, "method": "terminal.attach", "params": {
                "terminal": terminal["address"], "cols": terminal["cols"], "rows": terminal["rows"],
                "observe": True, "history": 0, "resize_notifications": True}}
            _frame(connection, 0, 0, json.dumps(request).encode())
            channel = None
            paint = bytearray()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                channel_id, kind, length = struct.unpack("<IBI", _read_exact(stream, 9))
                if length > FRAME_LIMIT:
                    raise Refusal("Herdr observation exceeds the protocol frame size")
                payload = _read_exact(stream, length)
                if channel_id == 0 and kind == 0:
                    reply = json.loads(payload)
                    if reply.get("id") == 1:
                        if "error" in reply:
                            raise Refusal("Herdr cannot observe this terminal")
                        result = reply["result"]
                        attached = result["terminal"]
                        if (attached.get("pid"), attached.get("rows"), attached.get("cols")) != (
                                terminal.get("pid"), terminal["rows"], terminal["cols"]):
                            raise Refusal("Herdr terminal changed during observation")
                        channel = result["channel"]
                    continue
                if channel_id != channel:
                    raise Refusal("Unexpected channel before complete Herdr paint")
                if kind == 3:
                    # A first size announcement is expected in the released core.
                    if paint or payload != struct.pack("<HH", terminal["cols"], terminal["rows"]):
                        raise Refusal("Herdr screen resized during lifecycle observation")
                    continue
                if kind != 0:
                    raise Refusal("Herdr observation ended before a complete paint")
                paint.extend(payload)
                _frame(connection, channel, 1, struct.pack("<I", length))
                if len(paint) > FRAME_LIMIT:
                    raise Refusal("Herdr paint exceeds the protocol frame size")
                complete = re.search(re.escape(trailer) + rb"\x1b\[\?9001[hl]", paint)
                if complete:
                    boundary = complete.end()
                    # viewers::paint_state appends keyboard mode and OSC 7501
                    # status reports after the complete grid. These do not paint
                    # cells. Any other trailing output makes this sample stale.
                    tail = bytes(paint[boundary:])
                    if not re.fullmatch(rb"(?:\x1b\[\?9001[hl]|\x1b\]7501;[^\x1b]*\x1b\\)*", tail):
                        raise Refusal("Screen changed after the initial Herdr paint")
                    return bytes(paint[:boundary - len(b"\x1b[?9001l")])
    raise Refusal("No complete Herdr paint arrived; no lifecycle input sent")


def _screen(paint, cols, rows):
    """Reconstruct native cells, preserving faint for both lifecycle and wake."""
    import pyte

    # pyte 0.8.2 supports screen/cursor reconstruction but drops SGR faint.
    # Extend its immutable cell attributes, retaining its normal VT semantics.
    cell = namedtuple("ClaudeCell", [*pyte.screens.Char._fields, "dim"],
                      defaults=(*pyte.screens.Char.__new__.__defaults__, False))

    class Screen(pyte.Screen):
        @property
        def default_char(self):
            return cell(*super().default_char, False)

        def reset(self):
            super().reset()
            self.cursor.attrs = cell(*self.cursor.attrs, False)

        def select_graphic_rendition(self, *attrs):
            dim = getattr(self.cursor.attrs, "dim", False)
            index = 0
            values = attrs or (0,)
            while index < len(values):
                value = values[index]
                if value in (0, 22):
                    dim = False
                elif value == 2:
                    dim = True
                elif value in (38, 48):
                    mode = values[index + 1:index + 2]
                    count = 4 if mode == (2,) else 2 if mode == (5,) else 0
                    colors = values[index + 2:index + count + 1]
                    if not count or len(colors) != count - 1 or any(not 0 <= c <= 255 for c in colors):
                        raise Refusal("Incomplete color attribute in lifecycle observation")
                    index += count
                elif value not in (1, 3, 4, 5, 7, 9, 23, 24, 25, 27, 29, 39, 49) and not (
                        30 <= value <= 37 or 40 <= value <= 47 or 90 <= value <= 97 or 100 <= value <= 107):
                    raise Refusal("Unsupported text attribute in lifecycle observation")
                index += 1
            super().select_graphic_rendition(*attrs)
            if not hasattr(self.cursor.attrs, "dim"):
                self.cursor.attrs = cell(*self.cursor.attrs, dim)
            else:
                self.cursor.attrs = self.cursor.attrs._replace(dim=dim)

        def debug(self, *args, **kwargs):
            raise Refusal("Unsupported terminal sequence in lifecycle observation")

    screen = Screen(cols, rows)
    stream = pyte.Stream(screen)
    # Herdr's reset and Kitty keyboard setup do not alter screen cells. pyte
    # reports these newer non-display controls through debug, so remove only
    # these exact released-serializer sequences, never arbitrary CSI input.
    # The serializer paints the hidden primary screen before the active alternate
    # screen. pyte has one grid; start it at that exact source-defined boundary.
    alternate = b"\x1b[?1049h\x1b[!p"
    if paint.count(alternate) > 1 or b"\x1b[?1047h" in paint or b"\x1b[?47h" in paint:
        raise Refusal("Ambiguous alternate screen in lifecycle observation")
    if alternate in paint:
        paint = b"\x1b[H\x1b[2J\x1b[0m" + paint.split(alternate, 1)[1]
    raw = paint.replace(b"\x1b[!p", b"\x1b[0m")
    raw = re.sub(rb"\x1b\[=[0-9]+;1u|\x1b\[>4;[0-2]m", b"", raw)
    stream.feed(raw.decode("utf-8", errors="strict"))
    return screen


def _input(screen):
    plain = screen.display
    borders = [i for i, line in enumerate(plain) if re.match(r"^\s*─{3}", line)]
    if len(borders) < 2 or borders[-1] - borders[-2] != 2:
        raise Refusal("Native Claude input box is not exactly one line")
    y = borders[-2] + 1
    if screen.cursor.y != y:
        raise Refusal("Native cursor is outside its input box")
    text = "".join(c.data for _, c in sorted(screen.buffer[y].items()) if not c.dim).strip()
    if not text.startswith("❯"):
        raise Refusal("Native Claude prompt is missing")
    value = text[1:].strip()
    if not value and screen.cursor.x != plain[y].index("❯") + 2:
        raise Refusal("Claude input cursor does not prove an empty draft")
    return value


def input_text(paint, cols, rows):
    """Return non-dim input only when one complete native input box is proven."""
    return _input(_screen(paint, cols, rows))


def _lines(screen):
    """The capture contract used by claude_input.zsh: lines and SGR faint."""
    lines = []
    for y in range(screen.lines):
        text, dim = [], False
        for x in range(screen.columns):
            cell = screen.buffer[y][x]
            if cell.dim != dim:
                text.append("\x1b[2m" if cell.dim else "\x1b[22m")
                dim = cell.dim
            text.append(cell.data)
        if dim:
            text.append("\x1b[22m")
        lines.append("".join(text).rstrip())
    return "\n".join(lines) + "\n"


def _wake_state(session, info):
    observed = observe(session, info)
    status = info.get("status") or {}
    if (observed.get("native", {}).get("status") != "idle"
            or observed["state"] not in ("idle", "waiting_for_input")
            or status.get("kind") in ("permission", "question", "input")):
        raise Refusal("A quota wake requires native idle without a question or approval")
    return observed


def _wake_capture(session, core):
    info = core.call("terminal.get", {"terminal": session["terminal"]})
    before = _wake_state(session, info)
    screen = _screen(snapshot(core, info), info["cols"], info["rows"])
    if _input(screen):
        raise Refusal("Claude has an unsent draft; no quota wake")
    after = _wake_state(session, core.call("terminal.get", {"terminal": session["terminal"]}))
    if (before["native"]["pid"], before["native"]["procStart"]) != (
            after["native"]["pid"], after["native"]["procStart"]):
        raise Refusal("Native Claude changed during the wake guard")
    return _lines(screen), after["native"]


def wake_screen(session, core):
    """Read an idle native screen for the existing waker's account/window policy."""
    return _wake_capture(session, core)[0]


def wake(session, core, text):
    """Recheck the same usage-banner guard, then deliver through native peer IPC."""
    screen, native = _wake_capture(session, core)
    # Reuse the waker's exact banner/dialog recognizer, not a Python copy of its
    # policy. The capture override reads data on stdin; it never executes it.
    script = 'setopt extendedglob; source "$1"; claude_capture() { cat; }; look wake && usage_limit'
    try:
        check = subprocess.run(["zsh", "-c", script, "wake-guard",
                                str(Path(__file__).with_name("claude_input.zsh"))],
                               input=screen, text=True, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("The shared usage-limit guard is unavailable; no quota wake") from None
    if check.returncode:
        raise Refusal("Native Claude no longer shows an idle usage-limit banner")
    return message(session, text, idle_only=True, expected_native=native)


def input_guard(session, core, expected=""):
    info = core.call("terminal.get", {"terminal": session["terminal"]})
    before = observe(session, info)
    if before["state"] != "idle":
        raise Refusal("Claude lifecycle requires idle; observed " + before["state"])
    paint = snapshot(core, info)
    if input_text(paint, info["cols"], info["rows"]) != expected:
        raise Refusal("Claude has an unsent draft; no lifecycle submission")
    after = observe(session, core.call("terminal.get", {"terminal": session["terminal"]}))
    identity = lambda row: (row["native"]["pid"], row["native"]["procStart"])
    if after["state"] != "idle" or identity(after) != identity(before):
        raise Refusal("Claude changed during the input guard; no lifecycle submission")
    return after


def lifecycle(session, core, command):
    if command not in ("/compact", "/exit"):
        raise Refusal("Only native compact or exit is a lifecycle command")
    before = input_guard(session, core)
    core.call("terminal.keys", {"terminal": session["terminal"], "keys": list(command)})
    after = input_guard(session, core, command)
    if (before["native"]["pid"], before["native"]["procStart"]) != (
            after["native"]["pid"], after["native"]["procStart"]):
        raise Refusal("Claude changed before submission; Enter was not sent")
    core.call("terminal.keys", {"terminal": session["terminal"], "keys": ["enter"]})
    return {"session": session_id(session), "submitted": command}


def terminal_session(core, address, sid=None):
    info = core.call("terminal.get", {"terminal": address})
    labels = info.get("labels") or {}
    if labels.get("flakelab.tool") != "claude":
        raise Refusal("This terminal is not a managed Claude session")
    sid = session_id(sid or labels.get("flakelab.session"))
    if labels.get("flakelab.session") != sid:
        raise Refusal("Herdr terminal belongs to a different Claude conversation")
    return {"session": sid, "terminal": address, "terminal_pid": info.get("pid")}, info


def state(session, info):
    if info.get("state") != "live":
        return {"state": "exited"}
    try:
        return observe(session, info)
    except Refusal:
        # Onboarding can precede the native registry. Reading or opening that
        # terminal remains possible, while lifecycle controls require identity.
        native_status = info.get("status") or {}
        if native_status.get("state") == "blocked":
            return {"state": "blocked"}
        return {"state": "starting"}


def run(args):
    with Core() as core:
        session, info = terminal_session(core, args.terminal, args.session)
        if args.action == "read":
            print(core.call("terminal.read", {"terminal": args.terminal, "lines": 100000})["text"], end="")
            return 0
        if args.action in ("state", "wait"):
            started = time.monotonic()
            observed = state(session, info)
            while args.action == "wait" and observed["state"] in ("starting", "working"):
                if args.timeout is not None and time.monotonic() - started >= args.timeout:
                    observed = {"state": "timeout"}
                    break
                time.sleep(0.1)
                session, info = terminal_session(core, args.terminal, args.session)
                observed = state(session, info)
            print(json.dumps({"session": session["session"], "tool": "claude", "window": args.terminal,
                              "state": observed["state"]}))
            return 0 if args.action == "state" or observed["state"] == "idle" else 1
        if args.action == "wake-screen":
            print(wake_screen(session, core), end="")
            return 0
        if args.action == "wake-send":
            print(json.dumps(wake(session, core, sys.stdin.read())))
            return 0
        if args.action in ("send", "steer"):
            observe(session, info)
            print(json.dumps(message(session, sys.stdin.read(), "now" if args.action == "steer" else "next")))
            return 0
        if args.action == "compact":
            print(json.dumps(lifecycle(session, core, "/compact")))
            return 0
        native = observe(session, info)["native"]
        from claude_lane import resume
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            resume(PROC / str(native["pid"]) / "environ", registry(session).get("cwd"), session["session"])
        lifecycle(session, core, "/exit")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if not _process(native):
                print(output.getvalue(), end="")
                return 0
            time.sleep(0.1)
        raise Refusal("Claude has not confirmed exit; inspect the session with --read")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("state", "wait", "read", "send", "steer", "compact", "close", "wake-screen", "wake-send"))
    parser.add_argument("session", nargs="?")
    parser.add_argument("--terminal", required=True)
    parser.add_argument("--timeout", type=float)
    args = parser.parse_args()
    if args.timeout is not None and args.timeout < 0:
        parser.error("--timeout must be nonnegative")
    return run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refusal, OSError, ValueError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
