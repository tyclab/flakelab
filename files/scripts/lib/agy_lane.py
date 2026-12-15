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
import re
import subprocess
import sys
import tempfile
import threading
import time

from herdr_core import Refusal
import session_map

UUID = session_map.UUID
LIB = Path(__file__).resolve().parent


def cli_dir(home=None):
    return (home or session_map.home_dir()) / ".gemini/antigravity-cli"


_TRANSIENT = object()


def _probe_git_store(folder):
    """Return write_file(<git common dir>), None if not a linked worktree, or _TRANSIENT on probe error/timeout."""
    try:
        found = subprocess.run(["git", "-C", folder, "rev-parse", "--path-format=absolute", "--git-dir",
                                "--git-common-dir"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return _TRANSIENT
    lines = found.stdout.splitlines()
    if found.returncode != 0 or len(lines) != 2 or lines[0] == lines[1]:
        return None
    return f"write_file({lines[1]})"


def git_store(folder):
    """write_file(<git common dir>) for a linked git worktree, else None.

    The worktree's .git file points into the main clone's git directory, which agy's terminal
    sandbox does not mount: every sandboxed git command fails until a rule names it. write_file
    mounts it read-write; under read_file a commit fails on index.lock with a read-only file system.
    """
    result = _probe_git_store(folder)
    return None if result is _TRANSIENT else result


def identity(path):
    """What changes when anyone writes or replaces path; None while it is missing."""
    try:
        found = os.stat(path)
    except FileNotFoundError:
        return None
    return found.st_dev, found.st_ino, found.st_mtime_ns, found.st_size


def absent(value, empty):
    return empty if value is None else value


def grants_file(home=None):
    return (home or session_map.home_dir()) / ".local/state/flakelab/agy-lane-grants.json"


def rendered_allow_file(home=None):
    return (home or session_map.home_dir()) / ".local/state/flakelab/activation-rendered/agy-permissions-allow.json"


def grant_worktree_git_dir(home=None):
    """flakelab.agy.grantWorktreeGitDir (default True)."""
    return lane_options(home).get("grantWorktreeGitDir", True) is not False


def load_grants(home=None):
    """{write_file(<git-common-dir>): [worktree, ...]} tracked by lane starts."""
    try:
        value = json.loads(grants_file(home).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {
        rule: [folder for folder in folders if isinstance(folder, str) and folder]
        for rule, folders in value.items()
        if isinstance(rule, str) and isinstance(folders, list)
    }


def save_grants(grants, home=None):
    """Atomically save tracked lane grants at 0600, or delete the file when empty."""
    path = grants_file(home)
    if not grants:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".agy-lane-grants.", delete=False)
    try:
        with stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(grants, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)


def declared_allows(home=None):
    """Rules currently declared in agy.permissions.allow, so lane pruning never removes them."""
    try:
        value = json.loads(rendered_allow_file(home).read_text())
    except (OSError, ValueError):
        return set()
    return {item for item in value if isinstance(item, str)} if isinstance(value, list) else set()


def prune_grants(grants, allow_new):
    """Drop tracked grants whose worktrees are gone, or all of them when disabled.

    A transient git probe failure (timeout or OSError) keeps the grant rather than dropping a live lane.
    """
    if not allow_new:
        return {}, set(grants)
    kept, removed = {}, set()
    for rule, folders in grants.items():
        live = []
        for folder in folders:
            if not Path(folder).is_dir():
                continue
            probed = _probe_git_store(folder)
            if probed is _TRANSIENT or probed == rule:
                live.append(folder)
        if live:
            kept[rule] = live
        else:
            removed.add(rule)
    return kept, removed


_GIT_DIR_RULE = re.compile(r"^write_file\((/.+/\.git)\)$")


def stale_untracked_git_rules(allowed, allow_new, declared, kept_grants):
    """Legacy untracked write_file(.../.git) rules whose target is gone (or all non-declared ones when disabled)."""
    stale = set()
    for entry in allowed:
        if entry in declared or entry in kept_grants:
            continue
        match = _GIT_DIR_RULE.match(entry)
        if not match:
            continue
        if not allow_new or not Path(match.group(1)).exists():
            stale.add(entry)
    return stale


def trust(folder, home=None):
    """List folder in agy's trustedWorkspaces and, for a linked worktree when
    grantWorktreeGitDir is enabled, track its git store in permissions.allow and prune
    stale lane grants; False when settings.json needed no change.

    agy trusts each folder exactly, and an untrusted one opens a dialog nobody answers in a
    detached lane. Not `--settings`: its permissions replace the user's for the session.
    A trusted folder that no longer exists is dropped: nothing else removes a closed lane's
    entry, and agy would trust whatever is created at that path later. Every other key and
    entry stays; an unreadable file starts nothing.
    """
    path = cli_dir(home) / "settings.json"
    allow_git_grant = grant_worktree_git_dir(home)
    grant = git_store(folder) if allow_git_grant else None
    path.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # The lock flakelab's activation (agySettings) takes too. agy takes none: a save of its own
        # between the read and the replace changes the file's identity, and the merge starts over.
        fcntl.flock(directory, fcntl.LOCK_EX)
        grants = load_grants(home)
        declared = declared_allows(home)
        kept_grants, stale_rules = prune_grants(grants, allow_git_grant)
        drop = stale_rules - declared
        for _ in range(5):
            seen = identity(path)
            try:
                text = path.read_bytes().decode()
            except FileNotFoundError:
                text = ""
            except UnicodeDecodeError:
                raise Refusal(f"{path} is not UTF-8 text; nothing was started") from None
            try:
                value = json.loads(text) if text.strip() else {}
            except ValueError as error:
                raise Refusal(f"{path} is not valid JSON ({error}); nothing was started") from None
            # null counts as absent, as the activation reads it.
            listed = absent(value.get("trustedWorkspaces"), []) if isinstance(value, dict) else None
            permissions = absent(value.get("permissions"), {}) if isinstance(value, dict) else None
            allowed = absent(permissions.get("allow"), []) if isinstance(permissions, dict) else None
            if not isinstance(listed, list) or not isinstance(allowed, list):
                raise Refusal(f"{path} has no trustedWorkspaces or permissions.allow list agy could read; "
                              "nothing was started")
            drop_now = drop | stale_untracked_git_rules(allowed, allow_git_grant, declared, kept_grants)
            new_allowed = [entry for entry in allowed if entry not in drop_now]
            next_grants = {rule: list(folders) for rule, folders in kept_grants.items()}
            if grant:
                if grant not in new_allowed:
                    new_allowed.append(grant)
                    next_grants[grant] = [folder]
                elif grant in next_grants and folder not in next_grants[grant]:
                    next_grants[grant].append(folder)
            trusted = [entry for entry in listed
                       if entry == folder or not isinstance(entry, str) or Path(entry).exists()]
            if folder not in trusted:
                trusted.append(folder)
            settings_changed = trusted != listed or new_allowed != allowed
            if not settings_changed:
                if next_grants != grants:
                    save_grants(next_grants, home)
                return False
            if trusted != listed:
                value["trustedWorkspaces"] = trusted
            if new_allowed != allowed:
                value["permissions"] = {**permissions, "allow": new_allowed}
            stream = tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".settings.json.", delete=False)
            try:
                with stream:
                    os.fchmod(stream.fileno(), 0o600)
                    json.dump(value, stream, indent=2)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                if identity(path) != seen:
                    continue
                os.replace(stream.name, path)
                os.fsync(directory)
                if next_grants != grants:
                    save_grants(next_grants, home)
                return True
            finally:
                Path(stream.name).unlink(missing_ok=True)
        raise Refusal(f"{path} changed under every one of five merges; nothing was started")
    finally:
        os.close(directory)


def saved(conversation, home=None):
    return (cli_dir(home) / "conversations" / f"{conversation}.db").is_file()


# agy-workaround https://github.com/google-antigravity/antigravity-cli/issues/2001 and .../issues/2464:
# agy has no hook for a waiting approval prompt or question, so nothing but its terminal and its Remote
# Control can answer one; flakelab.agy.remoteControl turns Remote Control on in every lane. Change back
# when agy has such a hook: answer prompts from the question inbox, and Remote Control is a choice again.
REMOTE_FLAG = "--remote-control"
# agy-workaround https://github.com/google-antigravity/antigravity-cli/issues/2337: agy runs the flag as
# its first input and drops a first prompt given beside it (the issue: flag before -i, 1.5.25; measured
# on 1.5.30: in every order). So the flag never goes beside a first prompt. On Herdr `flakelab sessions
# --start` sends the brief as the lane's first message (herdr_sessions.agy_brief); where no brief can be
# sent (tmux, --here, a prompt among the words after --) the prompt wins and the lane starts without
# Remote Control. Change back when the flag keeps -i's prompt: the flag on every start, the brief with -i.
PROMPT_FLAGS = ("-i", "--prompt-interactive")


def lane_options(home=None):
    """flakelab.agy's options for a lane, as nix/home/tooling.nix writes them.

    A file, not exported variables: Herdr starts a lane's launcher in its server's environment,
    which no wrapper of flakelab sets.
    """
    try:
        options = json.loads(((home or session_map.home_dir()) / ".config/flakelab/agy-lane.json").read_text())
    except (OSError, ValueError):
        return {}
    return options if isinstance(options, dict) else {}


def remote_control(home=None):
    """flakelab.agy.remoteControl."""
    return lane_options(home).get("remoteControl") is True


def lane_path(path, home=None):
    """PATH with the managed agy launcher first and flakelab.agy.lanePath's folders last.

    After it, as Claude Code adds its plugins' bin folders: a lane's own commands come first.
    """
    folders = lane_options(home).get("path")
    folders = [folder for folder in folders if isinstance(folder, str) and folder] if isinstance(folders, list) else []
    # A running session host can have ~/.local/bin ahead of the managed nix-ld launcher.
    launcher = (home or session_map.home_dir()) / ".local/share/flakelab/agy/bin"
    managed = os.access(launcher / "agy", os.X_OK)
    if path is None:
        # Preserve the default search path when adding folders. PATH="" would search only the cwd.
        if not folders and not managed:
            return None
        path = os.defpath
    have = path.split(os.pathsep) if path else []
    if managed:
        have = [str(launcher)] + [folder for folder in have if folder != str(launcher)]
    for folder in folders:
        if folder not in have:
            have.append(folder)
    return os.pathsep.join(have)


def prompted(words):
    """Whether these words of an agy command line carry a first prompt."""
    return any(word.split("=", 1)[0] in PROMPT_FLAGS for word in words)


def remote(command):
    """command, a whole agy command line, with Remote Control on at its start where agy takes the flag."""
    if not remote_control() or REMOTE_FLAG in command[1:] or prompted(command[1:]):
        return command
    return [command[0], REMOTE_FLAG, *command[1:]]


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

    PWD is the resolved folder that trust() listed: agy may take its workspace from PWD. PATH ends
    with flakelab.agy.lanePath's folders.
    """
    from herdr_sessions import clean_agent_env
    env = clean_agent_env()
    if keep_tmux:
        # In a tmux pane these name the pane agy really runs in.
        env.update({key: os.environ[key] for key in ("TMUX", "TMUX_PANE") if key in os.environ})
    env["PWD"] = cwd
    path = lane_path(env.get("PATH"))
    if path is not None:
        env["PATH"] = path
    return env


# ---------------------------------------------------------------------------
# The running agy.

def conversation_process(procs, pid):
    fields = procs.stat(pid)
    if not fields or fields[0] in ("Z", "X"):  # a zombie holds nothing and runs no turn
        return False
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


def state_file(session, pid, start):
    """One agy process's turn state for one conversation: another process's hooks never write it."""
    return state_dir() / f"{session}.{pid}.{start}.json"


def record(session, pid, start, state, event, reason=None):
    """Write one turn state; the bytes written."""
    directory = state_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = directory / f".{session}.{os.getpid()}.{threading.get_ident()}"
    payload = json.dumps({"state": state, "event": event, "reason": reason, "pid": pid, "start": start,
                          "time": time.time()}).encode()
    temporary.write_bytes(payload)
    os.replace(temporary, state_file(session, pid, start))
    return payload


def hook(stream=None):
    """The plugin's PreInvocation and Stop handler: the turn state of the agy process that runs it.

    Fails open, and writes only for agy's own conversation process with a known start. agy waits
    for its Stop handlers before it ends a turn, so this only writes a small file.
    """
    name = None
    try:
        event = json.load(stream or sys.stdin)
        session, name = event.get("conversationId"), event.get("hookEventName")
        if isinstance(session, str) and UUID.fullmatch(session) and name in ("PreInvocation", "Stop"):
            procs = session_map.Procs()
            agy = next((pid for pid in procs.ancestors(os.getpid()) if procs.tool(pid) == "agy"), None)
            start = procs.start(agy) if agy and conversation_process(procs, agy) else None
            if start is not None:
                record(session, agy, start, "idle" if name == "Stop" and event.get("fullyIdle") is True else "working",
                       name, event.get("terminationReason"))
                # Earlier processes' files of this conversation; the folder is cleared at boot anyway.
                for path in state_dir().glob(f"{session}.*.json"):
                    pid, _, began = path.name.removeprefix(session + ".").removesuffix(".json").partition(".")
                    if not pid.isdigit() or str(procs.start(int(pid))) != began:
                        path.unlink(missing_ok=True)
    except Exception:  # A hook never breaks agy's turn.
        pass
    # hooks.md: a Stop handler's decision is required, and any value but "continue" lets the turn end.
    print('{"decision": "stop"}' if name == "Stop" else "{}")
    return 0


def turn(session, pid, procs):
    """What this agy process's own hooks last said; starting before its first turn."""
    start = procs.start(pid)
    if start is None:
        return {"state": "unknown"}
    try:
        value = json.loads(state_file(session, pid, start).read_text())
    except (OSError, ValueError):
        return {"state": "starting"}
    if not isinstance(value, dict) or value.get("pid") != pid or value.get("start") != start:
        return {"state": "starting"}
    if value.get("state") not in ("idle", "working"):
        return {"state": "unknown"}
    return {"state": value["state"], "reason": value.get("reason"), "updated": value.get("time")}


def sending(observed):
    """Mark the lane working before text goes in, so no reader takes the last turn's idle for the
    next; the undo for a send Herdr refused. A hook that wrote since wins over both."""
    session, pid, start = observed.get("session"), observed.get("pid"), observed.get("start")
    if not (session and pid and start is not None):
        return lambda: None
    path = state_file(session, pid, start)
    try:
        previous = path.read_bytes()
    except OSError:
        previous = None
    marked = record(session, pid, start, "working", "send")

    def undo():
        try:
            if path.read_bytes() != marked:
                return
        except OSError:
            return
        if previous is None:
            path.unlink(missing_ok=True)
            return
        temporary = path.with_name(f".{path.name}.{os.getpid()}")
        temporary.write_bytes(previous)
        os.replace(temporary, path)

    return undo


def launching(procs, root):
    """A tmux lane's pane process before it execs agy: its shell running flakelab's window command,
    or this script's exec."""
    fields = procs.stat(root)
    if not fields or fields[0] in ("Z", "X"):
        return False
    words = procs.argv(root)
    if len(words) == 3 and words[1] == "-c":
        return lane_command(words[2])
    script = Path(words[1]) if len(words) > 4 else None
    return (bool(script) and script.name == "agy_lane.py" and words[2:5] == ["exec", "--", "agy"]
            and (script.parent == LIB or bool(STORE_LIB.fullmatch(str(script.parent)))))


def observe(root, procs=None, pane=False):
    """{state, session, pid, start} of the agy at or below pid root; exited without one.

    pane: root is a tmux lane's pane process, which becomes agy by exec: starting until then.
    """
    procs = procs or session_map.Procs()
    pid = process(root, procs)
    if not pid:
        state = "starting" if pane and root and launching(procs, root) else "exited"
        return {"state": state, "session": None, "pid": None}
    session = session_map.agy_session(procs, pid)
    result = {"session": session, "pid": pid, "start": procs.start(pid)}
    # Without a conversation, agy has had no first message yet.
    return {**result, **(turn(session, pid, procs) if session else {"state": "starting"})}


def named(root, seconds):
    """Poll a tmux pane's observe() until agy holds a conversation or is gone; the last observation."""
    deadline, began = time.monotonic() + seconds, session_map.Procs().start(root)
    while True:
        procs = session_map.Procs()
        observed = observe(root, procs, pane=True)
        if procs.start(root) != began:  # the pane's process ended, and its pid went to another
            observed = {"state": "exited", "session": None, "pid": None}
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


def herdr_type(core, row, text, native, turn=True):
    """Paste text and press Enter in an idle agy's Herdr terminal; Herdr refuses one that shows a dialog.

    Herdr's precondition takes idle or working only, and agy reports done after each turn
    (measured, agy 1.5.28, herdr-core 0.1.22): idle is required only where agy reports it.
    turn: the text starts a turn whose hooks replace the working mark; /exit runs none.
    """
    params = {"terminal": row["terminal"], "text": text}
    if native.get("status") == "idle":
        params["if"] = "idle"
    undo = sending(native) if turn else (lambda: None)
    try:
        result = core.call("terminal.send", params)
    except BaseException:
        undo()
        raise
    return {"session": row.get("session"), "submitted": True, "started": result.get("started")}


# ---------------------------------------------------------------------------
# The tmux host: a window of the agents session that `flakelab sessions --start agy` marked.

# The window command flakelab writes, from this generation's scripts or an earlier one's.
COMMAND = re.compile(r'"?exec python3 ((?:\\.|\S)+)/agy_lane\.py exec -- agy(?: |"?$)')
STORE_LIB = re.compile(r"/nix/store/[0-9a-z]{32}-scripts/lib")
# The bottom rule may carry agy's context indicator: `──── ctx 15.9k/1M ──`.
RULE = re.compile(r"\u2500{10,}(?:.*\u2500)?")


def running(pid, start):
    """Whether this agy process still runs: a zombie has exited."""
    procs = session_map.Procs()
    fields = procs.stat(pid)
    return bool(fields) and start is not None and procs.start(pid) == start and fields[0] not in ("Z", "X")


def tmux(*words):
    return subprocess.run(["tmux", *words], capture_output=True, text=True, timeout=10, check=True).stdout


def keys(pane, *words):
    subprocess.run(["tmux", "send-keys", "-t", pane, *words], check=True, timeout=10)


def lane_command(command):
    """flakelab's own window command: this script's folder as zsh quotes it, or a store generation's."""
    match = COMMAND.match(command)
    quoted = re.sub(r"([^A-Za-z0-9_./+-])", r"\\\1", str(LIB))
    return bool(match) and (match[1] == quoted or bool(STORE_LIB.fullmatch(match[1])))


def tmux_lane(target):
    """The agy lane whose window id or conversation is target: observe() with window, pane and folder."""
    try:
        rows = tmux("list-panes", "-s", "-t", os.environ.get("FLAKELAB_TMUX_SESSION", "agents"), "-F",
                    "\x1f".join(("#{window_id}", "#{window_panes}", "#{pane_id}", "#{pane_pid}", "#{pane_in_mode}",
                                 "#{pane_dead}", "#{@flakelab_session}", "#{pane_start_command}")))
    except subprocess.CalledProcessError:  # no agents session, so no lane
        return None
    procs = session_map.Procs()
    for line in rows.splitlines():
        window, panes, pane, pid, mode, dead, mark, command = (line.split("\x1f", 7) + [""] * 8)[:8]
        if not mark.startswith("agy:") or dead == "1" or not lane_command(command) or not pid.isdigit():
            continue
        observed, marked = observe(int(pid), procs, pane=True), mark.removeprefix("agy:")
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
        # A named lane whose agy holds no conversation (yet, or a new one) is not that lane: never idle.
        return {**observed, "session": observed.get("session") or marked or None,
                "unnamed": bool(marked) and not observed.get("session"),
                "window": window, "pane": pane, "in_mode": mode == "1", "cwd": folder}
    return None


def screen(pane):
    """agy's input box, the lines under it, and where agy's cursor stands in the box.

    Measured on agy 1.5.28: the input box is the text between the last two rules, after its `>`
    prompt. The first line under it is the footer `? for shortcuts` only while the box is empty (a
    draft removes it; the placeholder's colour follows the colour scheme), and the completion list
    `> /exit` once /exit is typed. While agy takes input its cursor shows in the box, after `> ` and
    what is typed; a dialog or a viewer hides it.
    """
    lines = [line.rstrip() for line in tmux("capture-pane", "-p", "-t", pane).split("\n")]
    shown, x, y = (tmux("display-message", "-p", "-t", pane, "#{cursor_flag} #{cursor_x} #{cursor_y}").split()
                   + ["", "", ""])[:3]
    rules = [index for index, line in enumerate(lines) if RULE.fullmatch(line.strip())]
    box = cursor = None
    end = False
    if len(rules) >= 2 and rules[-1] - rules[-2] > 1 and lines[rules[-2] + 1].lstrip().startswith(">"):
        first, last = rules[-2] + 1, rules[-1] - 1
        box = "\n".join(line.strip() for line in lines[first:last + 1]).removeprefix(">").strip()
        prompt = lines[first].index(">") + 2
        if shown == "1" and x.isdigit() and y.isdigit() and first <= int(y) <= last:
            cursor = (int(x) - prompt, int(y) - first)
            # Right after the box's last character; tmux counts cells, so only where each character is one.
            end = int(y) == last and lines[last].strip() != "" and lines[last].isascii() and int(x) == len(lines[last])
    after = [line.strip() for line in lines[rules[-1] + 1:]] if rules else []
    return {"box": box, "cursor": cursor, "end": end, "after": after}


def tmux_state(lane):
    """The hooks' state; idle only while agy's cursor waits in its empty input box above the footer
    `? for shortcuts`, which a dialog, a viewer or a draft changes."""
    if lane["state"] not in ("idle", "starting"):
        return lane["state"]
    try:
        seen = screen(lane["pane"])
    except subprocess.CalledProcessError:  # the pane is gone
        return "exited"
    # No hook has run in a new or resumed agy yet, so the screen alone says it waits for input.
    if (lane.get("pid") and not lane.get("unnamed") and not lane["in_mode"] and seen["cursor"] == (0, 0)
            and seen["after"][:1] and seen["after"][0].startswith("? for shortcuts")):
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
    """Type /exit into an idle agy lane's empty input box, wait for agy to end; print its folder and conversation."""
    lane = tmux_lane(target)
    if not lane:
        raise Refusal(f"not closed: no agy lane of flakelab holds {target}")
    state = tmux_state(lane)
    if state != "idle":
        raise Refusal(f"not closed: {target} is {state}")
    keys(lane["pane"], "-l", "/exit")
    time.sleep(1)
    # Enter only into the same agy, still idle by its hooks, out of copy mode, whose box holds
    # just /exit under its completion list: a dialog, a turn or a draft since would take it.
    try:
        seen = screen(lane["pane"])
    except subprocess.CalledProcessError:
        seen = {"box": None, "cursor": None, "end": False, "after": []}
    try:
        again = tmux_lane(lane["window"])  # last, nearest the Enter
    except Refusal:  # another conversation or a second pane
        again = None
    same = (bool(again) and lane.get("pid") is not None
            and all(again.get(key) == lane.get(key) for key in ("pid", "start", "session")))
    if (not same or again["state"] != lane["state"] or again["in_mode"] or seen["box"] != "/exit"
            or seen["cursor"] != (len("/exit"), 0)
            or not (seen["after"][:1] and seen["after"][0].startswith("> /exit"))
            or not any(line.startswith("esc to cancel") for line in seen["after"])):
        # Erased only in the same agy, out of copy mode, whose cursor stands right after what was typed.
        if same and not again["in_mode"] and seen["end"] and (seen["box"] or "").endswith("/exit"):
            try:
                keys(lane["pane"], *["BSpace"] * len("/exit"))
            except subprocess.CalledProcessError:  # the pane is gone
                pass
        raise Refusal(f"not closed: {lane['window']} changed while /exit was typed; Enter was not sent")
    keys(lane["pane"], "Enter")
    deadline = time.monotonic() + 15
    while running(lane["pid"], lane["start"]):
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
    if command == "remote-control" and not rest:  # for the tmux start's note: whether the option is on
        return 0 if remote_control() else 1
    if command == "exec" and rest[:1] == ["--"] and len(rest) > 1:
        words = remote(rest[1:]) if rest[1] == "agy" else rest[1:]
        return os.execvpe(words[0], words, clean_env(os.getcwd(), keep_tmux=True))
    print("usage: agy_lane.py hook | trust DIR | sessions PID... | state PID:ID... | wait PID SECONDS"
          " | tmux has|read|close TARGET | tmux wait TARGET [SECONDS] | remote-control | exec -- agy ARGS...",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refusal, OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
