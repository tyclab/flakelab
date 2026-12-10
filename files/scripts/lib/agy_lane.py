#!/usr/bin/env python3
"""agy (the Antigravity CLI) as a `flakelab sessions` lane, for the Herdr and the tmux host.

Before a start, the folder's trust in agy's settings.json; the lane's command line; the
conversation a running agy holds; and its turn state, which the flakelab plugin's hooks
record (`hook`, wired in nix/home/tooling.nix). Measured behaviour:
docs/agents/cli-development.md.
"""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from herdr_core import Refusal
import session_map

UUID = session_map.UUID


def cli_dir(home=None):
    return (home or session_map.home_dir()) / ".gemini/antigravity-cli"


def git_store(folder):
    """read_file(<git common dir>) for a linked git worktree, else None.

    The worktree's .git file points into the main clone's git directory, which agy's terminal
    sandbox does not mount: every sandboxed git command fails until a read_file rule names it.
    """
    try:
        found = subprocess.run(["git", "-C", folder, "rev-parse", "--path-format=absolute", "--git-dir",
                                "--git-common-dir"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = found.stdout.splitlines()
    if found.returncode != 0 or len(lines) != 2 or lines[0] == lines[1]:
        return None
    return f"read_file({lines[1]})"


def trust(folder, home=None):
    """List folder in agy's trustedWorkspaces and, for a linked worktree, its git store in
    permissions.allow; False when both are there already.

    agy trusts each folder exactly, and an untrusted one opens a dialog nobody answers in a
    detached lane. Not `--settings`: its permissions replace the user's for the session.
    Every other key and entry stays; an unreadable file starts nothing.
    """
    path = cli_dir(home) / "settings.json"
    grant = git_store(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # One flakelab writer at a time; a running agy re-reads the file before each of its saves.
        fcntl.flock(directory, fcntl.LOCK_EX)
        try:
            text = path.read_text()
        except FileNotFoundError:
            text = ""
        try:
            value = json.loads(text) if text.strip() else {}
        except ValueError as error:
            raise Refusal(f"{path} is not valid JSON ({error}); nothing was started") from None
        listed = value.get("trustedWorkspaces", []) if isinstance(value, dict) else None
        permissions = value.get("permissions", {}) if isinstance(value, dict) else None
        allowed = permissions.get("allow", []) if isinstance(permissions, dict) else None
        if not isinstance(listed, list) or not isinstance(allowed, list):
            raise Refusal(f"{path} has no trustedWorkspaces or permissions.allow list agy could read; "
                          "nothing was started")
        if folder in listed and (not grant or grant in allowed):
            return False
        if folder not in listed:
            value["trustedWorkspaces"] = [*listed, folder]
        if grant and grant not in allowed:
            value["permissions"] = {**permissions, "allow": [*allowed, grant]}
        stream = tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".settings.json.", delete=False)
        try:
            with stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump(value, stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(stream.name, path)
        except BaseException:
            Path(stream.name).unlink(missing_ok=True)
            raise
        return True
    finally:
        os.close(directory)


def saved(conversation, home=None):
    return (cli_dir(home) / "conversations" / f"{conversation}.db").is_file()


def argv(model=None, effort=None, prompt=None, conversation=None):
    """A new conversation with its first prompt, or the saved one by its id."""
    command = ["agy"]
    if conversation is not None:
        if not isinstance(conversation, str) or not UUID.fullmatch(conversation):
            raise Refusal("Saved agy conversation ID is missing or invalid; no fresh conversation is started")
        # agy warns and starts a fresh conversation for an id it does not have.
        if not saved(conversation):
            raise Refusal(f"agy has no saved conversation {conversation}; no fresh conversation is started")
        command += ["--conversation", conversation]
    for flag, value in (("--model", model), ("--effort", effort)):
        if value:
            command += [flag, value]
    if prompt:
        command += ["-i", prompt]
    return command


def clean_env(cwd, keep_tmux=False):
    """The caller's environment without its agent identity, as Herdr's launcher passes it on.

    PWD is the resolved folder that trust() listed: agy may take its workspace from PWD.
    """
    from herdr_sessions import clean_agent_env
    env = clean_agent_env()
    if keep_tmux:
        # In a tmux pane these name the pane agy really runs in.
        env.update({key: os.environ[key] for key in ("TMUX", "TMUX_PANE") if key in os.environ})
    env["PWD"] = cwd
    return env


# ---------------------------------------------------------------------------
# The running agy.

def conversation_process(procs, pid):
    words = procs.argv(pid)
    return procs.tool(pid) == "agy" and not (words[1:2] and words[1] in session_map.AGY_TOOLS)


def process(root, procs=None):
    """The agy conversation process at or nearest below pid root (Herdr's launcher runs it as a child)."""
    procs = procs or session_map.Procs()
    if not root:
        return None
    if conversation_process(procs, root):
        return root
    best = None
    for pid in procs.pids():
        if pid == root or not conversation_process(procs, pid):
            continue
        depth = next((hops for hops, ancestor in enumerate(procs.ancestors(pid)) if ancestor == root), None)
        if depth is not None and (best is None or depth < best[0]):
            best = (depth, pid)
    return best[1] if best else None


def holder(conversation, procs=None):
    """The live agy process that holds this conversation, else None."""
    procs = procs or session_map.Procs()
    return next((pid for pid in procs.pids() if conversation_process(procs, pid)
                 and session_map.agy_session(procs, pid) == conversation), None)


def state_dir():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    return (runtime if runtime.is_dir() else session_map.home_dir() / ".local/state") / "flakelab-agy"


def hook(stream=None):
    """The plugin's PreInvocation and Stop handler: the conversation's turn state, by its id.

    Fails open. agy waits for its Stop handlers before it ends a turn, so this only writes a
    small file; `{}` neither injects a step nor keeps the turn going.
    """
    try:
        event = json.load(stream or sys.stdin)
        session, name = event.get("conversationId"), event.get("hookEventName")
        if isinstance(session, str) and UUID.fullmatch(session) and name in ("PreInvocation", "Stop"):
            procs = session_map.Procs()
            agy = next((pid for pid in procs.ancestors(os.getpid()) if procs.tool(pid) == "agy"), None)
            directory = state_dir()
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = directory / f".{session}.{os.getpid()}"
            temporary.write_text(json.dumps({
                "state": "idle" if name == "Stop" and event.get("fullyIdle") is True else "working",
                "event": name, "reason": event.get("terminationReason"), "pid": agy,
                "start": procs.start(agy) if agy else None, "time": time.time()}))
            os.replace(temporary, directory / f"{session}.json")
    except Exception:  # A hook never breaks agy's turn.
        pass
    print("{}")
    return 0


def turn(session, pid, procs):
    """What this agy process's own hooks last said; starting before its first turn."""
    try:
        value = json.loads((state_dir() / f"{session}.json").read_text())
    except (OSError, ValueError):
        value = None
    if not isinstance(value, dict) or value.get("pid") != pid or value.get("start") != procs.start(pid):
        return {"state": "starting"}
    if value.get("state") not in ("idle", "working"):
        return {"state": "unknown"}
    return {"state": value["state"], "reason": value.get("reason"), "updated": value.get("time")}


def observe(root, procs=None):
    """{state, session, pid, start} of the agy at or below pid root; exited without one."""
    procs = procs or session_map.Procs()
    pid = process(root, procs)
    if not pid:
        return {"state": "exited", "session": None, "pid": None}
    session = session_map.agy_session(procs, pid)
    result = {"session": session, "pid": pid, "start": procs.start(pid)}
    # Without a conversation, agy has had no first message yet.
    return {**result, **(turn(session, pid, procs) if session else {"state": "starting"})}


def named(root, seconds):
    """Poll observe() until agy holds a conversation or is gone; the last observation."""
    deadline = time.monotonic() + seconds
    while True:
        observed = observe(root)
        if observed["state"] == "exited" or observed.get("session") or time.monotonic() >= deadline:
            return observed
        time.sleep(0.25)


def follow(pid, on_identity, on_error, stopped):
    """For Herdr's launcher: on_identity({session}) whenever its agy child holds a new conversation."""
    def run():
        previous = None
        # A new conversation gets its id within 0.25 s of its first message; a switch is rarer.
        while not stopped.wait(0.5 if previous is None else 2):
            try:
                observed = observe(pid)
                if observed["state"] == "exited":
                    return
                if observed.get("session") and observed["session"] != previous:
                    on_identity({"session": observed["session"]})
                    previous = observed["session"]
            except Exception as error:  # The lane runs on; the record keeps the error.
                on_error(error)

    thread = threading.Thread(target=run, name="agy-identity", daemon=True)
    thread.start()
    return thread


def herdr_state(observed, terminal):
    """The hooks' state, with what agy itself reports to Herdr: a dialog, and readiness before its first turn."""
    status = terminal.get("status") if isinstance(terminal.get("status"), dict) else {}
    if status.get("state") == "blocked":
        return "waiting_for_approval" if status.get("kind") == "permission" else "waiting_for_input"
    # No hook has run in this agy yet: a new or resumed agy waits for input once it reports idle.
    if observed["state"] == "starting" and status.get("state") in ("idle", "done"):
        return "idle"
    return observed["state"]


def herdr_type(core, row, text):
    """Paste text and press Enter in an idle agy's Herdr terminal; Herdr refuses one that shows a dialog."""
    result = core.call("terminal.send", {"terminal": row["terminal"], "text": text})
    return {"session": row.get("session"), "submitted": True, "started": result.get("started")}


# ---------------------------------------------------------------------------
# The tmux host: a window of the agents session that `flakelab sessions --start agy` marked.

EXEC = "/lib/agy_lane.py exec -- agy"


def tmux(*words):
    return subprocess.run(["tmux", *words], capture_output=True, text=True, timeout=10, check=True).stdout


def tmux_lane(target):
    """The agy lane whose window id or conversation is target: observe() with window, pane and folder."""
    rows = tmux("list-panes", "-s", "-t", os.environ.get("FLAKELAB_TMUX_SESSION", "agents"), "-F",
                "\x1f".join(("#{window_id}", "#{window_panes}", "#{pane_id}", "#{pane_pid}", "#{pane_in_mode}",
                             "#{@flakelab_session}", "#{pane_start_command}")))
    procs = session_map.Procs()
    for line in rows.splitlines():
        window, panes, pane, pid, mode, mark, command = (line.split("\x1f", 6) + [""] * 7)[:7]
        if not mark.startswith("agy:") or EXEC not in command or not pid.isdigit():
            continue
        observed, marked = observe(int(pid), procs), mark.removeprefix("agy:")
        if target not in (window, marked, observed.get("session")):
            continue
        if marked and observed.get("session") not in (None, marked):
            raise Refusal(f"window {window} runs agy conversation {observed['session']}, not {marked}; nothing was typed")
        if panes != "1":
            raise Refusal(f"window {window} has {panes} panes; nothing was typed")
        try:
            folder = os.readlink(procs.root / str(observed["pid"]) / "cwd")
        except (OSError, TypeError):
            folder = ""
        return {**observed, "session": observed.get("session") or marked or None,
                "window": window, "pane": pane, "in_mode": mode == "1", "cwd": folder}
    return None


def tmux_state(lane):
    """The hooks' state; idle only while agy shows its prompt footer, which a dialog or picker replaces."""
    if lane["state"] not in ("idle", "starting"):
        return lane["state"]
    screen = tmux("capture-pane", "-p", "-t", lane["pane"]).rstrip().splitlines()
    # Measured on agy 1.5.28: the input box's last line. No hook has run in a new or resumed agy yet.
    if not lane["in_mode"] and screen and screen[-1].lstrip().startswith("? for shortcuts"):
        return "idle"
    return "blocked" if lane["state"] == "idle" else "starting"


def tmux_wait(target, seconds):
    deadline, seen = time.monotonic() + seconds, None
    while True:
        lane = tmux_lane(target)
        state = tmux_state(lane) if lane else ("exited" if seen else "absent")
        seen = seen or lane
        if state not in ("working", "starting"):
            break
        if time.monotonic() >= deadline:
            state = "timeout"
            break
        time.sleep(0.5)
    print(json.dumps({"session": (seen or {}).get("session") or target, "state": state}, separators=(",", ":")))
    return 0 if state == "idle" else 1


def tmux_close(target):
    """Type /exit into an idle agy lane, wait for agy to end; print its folder and conversation."""
    lane = tmux_lane(target)
    if not lane:
        raise Refusal(f"not closed: no agy lane of flakelab holds {target}")
    state = tmux_state(lane)
    if state != "idle":
        raise Refusal(f"not closed: {target} is {state}")
    subprocess.run(["tmux", "send-keys", "-t", lane["pane"], "-l", "/exit"], check=True, timeout=10)
    time.sleep(1)
    # The same agy, still idle by its hooks, or no Enter: a turn that began since keeps the input.
    again = observe(lane["pid"])
    if (again.get("pid"), again.get("start"), again["state"]) != (lane["pid"], lane["start"], lane["state"]):
        raise Refusal(f"not closed: agy changed while /exit was typed; Enter was not sent to {lane['window']}")
    subprocess.run(["tmux", "send-keys", "-t", lane["pane"], "Enter"], check=True, timeout=10)
    deadline = time.monotonic() + 15
    while session_map.Procs().start(lane["pid"]) == lane["start"]:
        if time.monotonic() >= deadline:
            raise Refusal(f"not closed: agy has not exited after /exit; see flakelab sessions --read {target}")
        time.sleep(0.2)
    print(f"{lane['cwd']}\x1f{lane.get('session') or ''}")
    return 0


def main(argv_=None):
    words = sys.argv[1:] if argv_ is None else argv_
    command, rest = (words[0], words[1:]) if words else ("", [])
    if command == "hook":
        return hook()
    if command == "trust" and len(rest) == 1:
        trust(rest[0])
        return 0
    if command == "sessions" and all(word.isdigit() for word in rest):
        procs = session_map.Procs()
        for pid in map(int, rest):
            if conversation_process(procs, pid):
                print(f"{pid}\x1f{session_map.agy_session(procs, pid) or ''}")
        return 0
    if command == "state":
        procs = session_map.Procs()
        for pair in rest:
            pid, _, session = pair.partition(":")
            # No hook record yet: agy before its first turn, or one started without the plugin.
            state = turn(session, int(pid), procs)["state"] if pid.isdigit() and UUID.fullmatch(session) else ""
            if state != "starting" and state:
                print(session + "\x1f" + state)
        return 0
    if command == "wait" and len(rest) == 2 and rest[0].isdigit():
        observed = named(int(rest[0]), float(rest[1]))
        print(json.dumps(observed))
        return 0 if observed.get("session") else 1
    if command == "tmux" and rest[:1] in (["read"], ["close"]) and len(rest) == 2:
        if rest[0] == "close":
            return tmux_close(rest[1])
        lane = tmux_lane(rest[1])
        if not lane:
            raise Refusal(f"no agy lane of flakelab holds {rest[1]}")
        print(tmux("capture-pane", "-p", "-J", "-S", "-", "-t", lane["pane"]), end="")
        return 0
    if command == "tmux" and rest[:1] == ["wait"] and len(rest) in (2, 3):
        return tmux_wait(rest[1], float(rest[2]) if len(rest) == 3 else float("inf"))
    if command == "tmux" and rest[:1] == ["has"] and len(rest) == 2:
        return 0 if tmux_lane(rest[1]) else 1
    if command == "exec" and rest[:1] == ["--"] and len(rest) > 1:
        return os.execvpe(rest[1], rest[1:], clean_env(os.getcwd(), keep_tmux=True))
    print("usage: agy_lane.py hook | trust DIR | sessions PID... | state PID:ID... | wait PID SECONDS"
          " | tmux has|read|close TARGET | tmux wait TARGET [SECONDS] | exec -- agy ARGS...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refusal, OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
