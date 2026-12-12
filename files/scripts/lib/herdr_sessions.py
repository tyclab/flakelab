#!/usr/bin/env python3
"""Native agent conversations in Herdr; recovery never submits a turn."""

import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid

import agy_lane
import codex_threads as codex
import herdr_launch_hold as admission
import herdr_recovery as recovery
from herdr_core import Core, Refusal, RpcError
import session_map

LIB = Path(__file__).resolve().parent
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
TITLE = re.compile(r"([0-9a-f-]{36}|[0-9a-f-]{29}\.\.\.)")
AGENTS = "flakelab-agents"
LEAD_SPACE = "flakelab-lead-"


def machine_id():
    path = Path(os.environ.get("FLAKELAB_MACHINE_ID_FILE", "/etc/machine-id"))
    value = path.read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{32}", value):
        raise Refusal("Cannot establish this machine's identity")
    return value


def state_path():
    if os.environ.get("FLAKELAB_HERDR_STATE"):
        return Path(os.environ["FLAKELAB_HERDR_STATE"]).absolute()
    root = os.environ.get("FLAKELAB_STATE_ROOT")
    base = Path(root) / "claude/sessions" if root else Path.home() / ".local/state/flakelab/sessions"
    return base / "herdr" / (machine_id() + ".json")


class Store:
    def __init__(self, path=None):
        self.path = path or state_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def read(self):
        if not self.path.exists():
            return {"version": 1, "machine": machine_id(), "sessions": {}}
        value = json.loads(self.path.read_text())
        if value.get("version") != 1 or value.get("machine") != machine_id():
            raise Refusal("The Herdr session save belongs to another machine or format")
        return value

    @contextmanager
    def edit(self):
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            value = self.read()
            yield value["sessions"]
            temporary = self.path.with_suffix(".new")
            with temporary.open("w") as stream:
                os.chmod(temporary, 0o600)
                json.dump(value, stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
            descriptor = os.open(self.path.parent, os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def put(self, record):
        with self.edit() as rows:
            rows[record["key"]] = record

    def update(self, key, **changes):
        with self.edit() as rows:
            rows[key].update(changes)
            return dict(rows[key])

    def identity(self, key, metadata):
        metadata = {k: v for k, v in metadata.items() if v is not None or k == "effort"}
        sid = metadata.get("session")
        if not UUID.fullmatch(sid or ""):
            raise Refusal("Native identity observation has no exact conversation ID")
        with self.edit() as rows:
            row = rows[key]
            if not row["open"]:
                raise Refusal("The conversation was closed while its title changed")
            row.pop("identity_error", None)
            old = row.get("session")
            for other in rows.values():
                if other.get("binding_key") == key and (sid == old or other.get("session") != sid):
                    other["terminal"] = None
            if old == sid or old is None:
                row.update(metadata)
                row.pop("current_session", None)
                row.pop("family_detached", None)
                return
            if open_descendants(rows, key) or row.get("current_session"):
                row["current_session"] = sid
                other_key = str(uuid.uuid5(uuid.NAMESPACE_URL, key + ":" + sid))
                existing = rows.get(other_key)
                if existing:
                    if existing["open"] and existing.get("binding_key") == key:
                        existing.update(metadata, terminal=row["terminal"])
                    elif not existing["open"]:
                        row["identity_error"] = f"Conversation {sid} was closed; observing its title does not reopen it"
                else:
                    rows[other_key] = {**row, **metadata, "key": other_key, "binding_key": key,
                                       "parent": None, "parent_key": None, "phase": "displaced",
                                       "name": row["name"] + "-" + sid[:8], "core_name": "displaced-" + other_key[:8]}
                    for field in ("current_session", "initial_prompt", "identity_error", "family_detached"):
                        rows[other_key].pop(field, None)
            else:
                old_key = str(uuid.uuid5(uuid.NAMESPACE_URL, key + ":" + old))
                rows[old_key] = {**row, "key": old_key, "open": False, "phase": "replaced", "terminal": None}
                row.update(metadata)

    def exited(self, key, exit_code=None):
        """Close the displayed conversation; preserve an old lead's ancestry."""
        with self.edit() as rows:
            row = rows[key]
            current = row.get("current_session")
            if current:
                for other in rows.values():
                    if other.get("binding_key") == key and other.get("session") == current:
                        other.update(open=False, phase="closed", terminal=None, exit_code=exit_code)
                row.update(phase="family_detached", family_detached=True)
            else:
                row.update(open=False, phase="closed", exit_code=exit_code)

    def family_notice(self, row):
        rows = self.read()["sessions"]
        owner = rows.get(row.get("parent_key")) if row.get("parent_key") else rows.get(row["key"])
        if owner and owner.get("current_session"):
            if owner.get("family_detached"):
                return (f"Terminal {owner['terminal']} finished while showing conversation {owner['current_session']}. "
                        f"Conversation {owner['session']} remains saved and owns these workers. "
                        "Herdr cannot attach them to a new lead terminal without reparenting.")
            return (f"Terminal {owner['terminal']} runs conversation {owner['current_session']}; "
                    f"these workers belong to conversation {owner['session']}. "
                    "Resume the original conversation in that terminal to reunite them.")
        return None

    def find(self, target, *, open_only=False):
        saved = self.read()["sessions"]
        if target in saved and (not open_only or saved[target]["open"]):
            return saved[target]
        rows = [row for row in saved.values()
                if (not open_only or row["open"]) and target in
                (row["key"], row.get("session"), row.get("terminal"), row.get("name"))]
        active = [row for row in rows if row["open"]]
        if active:
            rows = active
        if len(rows) != 1:
            raise Refusal(f"Expected one saved Herdr agent for {target}; found {len(rows)}")
        return rows[0]

    @contextmanager
    def lease(self, key):
        with self.path.with_name(self.path.stem + "." + key + ".lease").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refusal("This conversation already has a running launcher; not resumed twice") from None
            yield


def open_descendants(rows, key):
    found, pending, visited = [], [key], set()
    while pending:
        parent = pending.pop()
        if parent in visited:
            continue
        visited.add(parent)
        for row in rows.values():
            if row.get("parent_key") == parent:
                pending.append(row["key"])
                if row["open"]:
                    found.append(row)
    return found


def for_record(row):
    return Core(row["socket"], expected=row["core"])


def terminal(core, row):
    if not row.get("terminal"):
        raise Refusal("This saved conversation has no live terminal")
    value = core.call("terminal.get", {"terminal": row["terminal"]})
    if value.get("labels", {}).get("flakelab.record") != row.get("binding_key", row["key"]):
        raise Refusal("Terminal binding changed; refusing a different conversation")
    return value


def parent_record(store, explicit=None):
    target = (explicit or os.environ.get("CODEX_THREAD_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID")
              or os.environ.get("ANTIGRAVITY_CONVERSATION_ID"))
    if target:
        try:
            return store.find(target, open_only=True)
        except Refusal:
            if explicit:
                raise
            rows = [row for row in store.read()["sessions"].values() if target in (row.get("session"), row["key"])]
            # A conversation whose record is closed and that calls from outside Herdr was resumed in another
            # terminal: its record is history, and it starts workers as any session outside Herdr does.
            outside = not os.environ.get("HC_TERMINAL_ID") and not any(row["open"] for row in rows)
            if rows and not outside:
                raise Refusal(f"Saved parent conversation {target} is closed or ambiguous; no worker was started") from None
    tid = os.environ.get("HC_TERMINAL_ID")
    if tid:
        matches = [row for row in store.read()["sessions"].values()
                   if row["open"] and row.get("terminal") == tid
                   and row.get("socket") == os.environ.get("HC_TERMINAL_SOCKET")]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise Refusal("Ambiguous parent terminal")
    return None


def space_of(row):
    # A record saved before lanes went beside their lead has no space and stays in Agents.
    return row.get("space") or AGENTS


def lead_title(caller):
    """The calling conversation's own title, read by its id; None while it has none."""
    tool, session, home = caller.get("tool"), caller.get("session"), session_map.home_dir()
    title = None
    if session and tool == "claude":
        # One conversation can have several registry files; a derived name is a folder number, no title.
        named = [entry for entry in (session_map.claude_registry(path.stem, home)
                                     for path in (home / ".claude/sessions").glob("*.json"))
                 if entry.get("sessionId") == session and entry.get("nameSource") != "derived"]
        newest = max(named, default={}, key=lambda entry: entry.get("updatedAt") if isinstance(
            entry.get("updatedAt"), (int, float)) else 0)
        title = newest.get("name")
    elif session and tool == "codex":
        # Codex appends a line per rename; the last one for the id is its title.
        index = Path(os.environ.get("CODEX_HOME") or home / ".codex") / "session_index.jsonl"
        try:
            lines = index.read_text().splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("id") == session and entry.get("thread_name"):
                title = entry["thread_name"]
    elif session and tool == "agy":
        title = session_map.agy_titles(home).get(session)
    return (title.strip() or None) if isinstance(title, str) else None


def lead_space(caller):
    """The space of the calling conversation's lanes outside Herdr; None for a caller without an id."""
    if caller and caller.get("session"):
        return f"{LEAD_SPACE}{caller['tool']}-{caller['session'][:8]}"
    return None


def choose_space(core, caller):
    """A new lead's space: the caller's own Herdr space on this core, else one per calling conversation, else Agents."""
    if caller and caller.get("terminal") and os.environ.get("HC_TERMINAL_SOCKET") == core.socket:
        try:
            space = core.call("terminal.get", {"terminal": caller["terminal"]}).get("labels", {}).get("herdr.space")
        except RpcError:
            space = None
        value = (core.call("doc.get", {"name": "herdr-app"})["value"] or {}) if space else {}
        if any(item.get("id") == space for item in value.get("spaces", [])):
            return space
    return lead_space(caller) or AGENTS


def target_space(value, row):
    """The space a record's tab belongs in: its saved one while the doc has it or flakelab may add it, else
    its caller's lead space, else Agents. A space someone else made and closed is not brought back."""
    saved, own = space_of(row), lead_space(row.get("caller"))
    if saved in (own, AGENTS) or any(item.get("id") == saved for item in value.get("spaces", [])):
        return saved
    return own or AGENTS


def place(value, row, title):
    """The record's space in value. Only its caller's lead space and Agents are added or named."""
    space_id, own = target_space(value, row), lead_space(row.get("caller"))
    spaces = value.setdefault("spaces", [])
    space = next((item for item in spaces if item.get("id") == space_id), None)
    if space_id not in (own, AGENTS):
        return space
    caller = row.get("caller") or {}
    name = "Agents" if space_id == AGENTS else title or f"{caller['tool']} {caller['session'][:8]}"
    if space is None:
        space = {"id": space_id, "name": name, "tabs": []}
        spaces.append(space)
    elif not space.get("name") or (space_id == own and title):
        # A lead space follows its lead's title; once the lead is gone its last title stays.
        space["name"] = name
    return space


def keep_space(store, row, space):
    # A record without a space stays without one while it is in Agents.
    if not space or space == space_of(row):
        return row
    return store.update(row["key"], space=space)


def own_title(row):
    caller = row.get("caller") or {}
    return lead_title(caller) if lead_space(caller) else None


def edit_layout(core, change):
    """Write doc herdr-app as change leaves it, at the version read; a conflict reads and applies it again.

    change returns False to leave the doc unwritten.
    """
    while True:
        doc = core.call("doc.get", {"name": "herdr-app"})
        value = doc["value"] or {}
        if change(value) is False:
            return
        try:
            core.call("doc.set", {"name": "herdr-app", "version": doc["version"], "value": value})
            return
        except RpcError as error:
            if error.kind != "conflict":
                raise


def ensure_space(core, row):
    """Write the record's space to the doc; the space id it wrote."""
    # Written even when present, so a removal that read the doc before this record was saved
    # meets a newer version and reads the save again.
    title, placed = own_title(row), []

    def change(value):
        placed[:] = [place(value, row, title)["id"]]

    edit_layout(core, change)
    return placed[0]


def settle_space(store, core, row):
    """Before a terminal is labelled with it (the app adds an unknown space unnamed): the record's space,
    saved first and then written to the doc."""
    row = keep_space(store, row, target_space(core.call("doc.get", {"name": "herdr-app"})["value"] or {}, row))
    return keep_space(store, row, ensure_space(core, row))


def follow_space(store, core, row):
    """A lead whose saved space is gone moves as create() places one: record, doc, then its live terminal's
    label, since the app shows a terminal in its herdr.space and adds an unknown id unnamed."""
    if row.get("parent"):
        return row
    target = target_space(core.call("doc.get", {"name": "herdr-app"})["value"] or {}, row)
    info = core.call("terminal.get", {"terminal": row["terminal"]}) if row.get("terminal") else {}
    # Read from the terminal, not the record: a move whose doc write or label failed is finished later.
    relabel = info.get("state") == "live" and info.get("labels", {}).get("herdr.space") != target
    if target != space_of(row) or relabel:
        row = settle_space(store, core, row)
    if relabel:
        core.call("terminal.label", {"terminal": row["terminal"], "labels": {"herdr.space": space_of(row)}})
    return row


def settled(store, core, row):
    """settle_space(); a doc that cannot be written leaves a note, and the terminal starts all the same."""
    try:
        return settle_space(store, core, row)
    except Exception as error:
        print(f"note: space {space_of(row)} was not written before its terminal: {error}", file=sys.stderr)
        return store.find(row["key"])


def prune_lead_spaces(value, store):
    """Drop lead spaces with no tab that no open record names; False when none went.

    Called after the doc is read: a start saves its record before it writes its space.
    """
    named = {row.get("space") for row in store.read()["sessions"].values() if row["open"]}
    spaces = value.get("spaces", [])
    kept = [item for item in spaces if not (str(item.get("id")).startswith(LEAD_SPACE) and not item.get("tabs")
                                            and item.get("id") not in named)]
    value["spaces"] = kept
    return len(kept) != len(spaces)


def tidy_spaces(store):
    """Remove empty lead spaces on each core one was made on; an unreachable core is left as it is."""
    rows = store.read()["sessions"].values()
    for row in {(row["socket"], row["core"]): row for row in rows
                if (row.get("space") or "").startswith(LEAD_SPACE)}.values():
        try:
            with for_record(row) as core:
                edit_layout(core, lambda value: prune_lead_spaces(value, store))
        except Refusal:
            continue


def layout(core, row):
    """Add the lead's tab to its space; the space id, which the caller saves when it fell back."""
    if row.get("parent"):
        return None
    # Only the owned lead tab is merged. Workers stay in the native Agents tree.
    tab_id, title, placed = "lead-" + row["key"], own_title(row), []

    def change(value):
        space = place(value, row, title)
        placed[:] = [space["id"]]
        tabs = space.setdefault("tabs", [])
        if not any(tab["id"] == tab_id for tab in tabs):
            tabs.append({"id": tab_id, "name": row["name"], "root": {
                "id": "root-" + row["key"], "type": "row", "children": [{
                    "id": "pane-" + row["key"], "type": "block", "content": {"terminal": row["terminal"]}}]}})

    edit_layout(core, change)
    return placed[0]


def prompt_of(args):
    if args.prompt_file:
        return Path(args.prompt_file).read_text()
    return args.prompt or ""


def start(args, store, here=False):
    # Read once: a --prompt-file may be a stream, and the launcher may consume the record's brief
    # before create() returns.
    prompt = prompt_of(args)
    remote = args.tool == "agy" and agy_lane.remote_control()
    # agy-workaround, see agy_lane.REMOTE_FLAG: agy takes no first prompt beside --remote-control, so the
    # lane starts with the flag and gets its brief as its first message. Where that cannot be, the prompt
    # wins and the lane starts without Remote Control: --here becomes agy and types nothing, agy takes a
    # typed "/..." as a command, and the words after -- are agy's own.
    brief = prompt if remote and not here and prompt.strip() and not prompt.lstrip().startswith("/") else ""
    unremote = remote and not brief and (prompt.strip() or agy_lane.prompted(getattr(args, "extra", None) or []))
    if unremote:
        print("note: this agy lane starts with its first prompt on the command line, so without Remote Control; "
              "type /remote-control in it", file=sys.stderr)
    deadline = time.monotonic() + args.timeout if args.tool == "agy" and not here else None
    with recovery.creation_lock(store):
        # Under Remote Control a blank prompt is none: it would only keep the flag off.
        row = create(args, store, here, "" if brief or remote and not prompt.strip() else prompt)
    if here:
        return supervised_launch(store, row["key"], initial=True)
    if args.tool == "agy":
        # Outside the creation lock: other starts need not wait for this one's first turn.
        # With the flag agy holds a conversation from its start, with or without a brief.
        row = agy_identity(store, row, bool(prompt.strip()) or remote and not unremote, args.timeout)
        return agy_brief(store, row, brief, deadline) if brief else row
    return row


def create(args, store, here=False, prompt=None):
    if args.tool not in ("claude", "codex", "agy"):
        raise Refusal("Choose claude, codex or agy")
    if args.tool == "agy" and getattr(args, "trust", False):
        raise Refusal("--trust is for --start codex; flakelab adds agy's folder to its trustedWorkspaces")
    cwd = str(Path(args.directory or os.getcwd()).resolve())
    if not Path(cwd).is_dir():
        raise Refusal(f"No such directory: {cwd}")
    prompt = prompt_of(args) if prompt is None else prompt
    if args.tool == "codex":
        ensure_codex()
    parent = parent_record(store, args.parent)
    if parent and (parent.get("current_session") or parent.get("binding_key")):
        raise Refusal("The lead terminal changed conversation while workers live; start the new lead in its own terminal")
    with (for_record(parent) if parent else Core()) as core:
        if here:
            tid = os.environ.get("HC_TERMINAL_ID")
            if not tid or os.environ.get("HC_TERMINAL_SOCKET") != core.socket:
                raise Refusal("--here must run in this Herdr core's terminal")
            existing = core.call("terminal.get", {"terminal": tid})
            if existing.get("labels", {}).get("flakelab.record"):
                raise Refusal("This terminal already has a managed conversation")
            if not parent and existing.get("parent"):
                parent_info = core.call("terminal.get", {"terminal": existing["parent"]})
                parent_key = parent_info.get("labels", {}).get("flakelab.record")
                if not parent_key:
                    raise Refusal("This Herdr parent has no managed conversation identity")
                parent = store.find(parent_key, open_only=True)
                if (parent.get("core") != core.id or parent.get("socket") != core.socket
                        or parent.get("terminal") != existing["parent"] or parent.get("binding_key")
                        or parent.get("current_session") or not UUID.fullmatch(parent.get("session") or "")):
                    raise Refusal("The Herdr parent does not have one matching saved native conversation")
                inspect(parent, core)  # Verify the actual native ID, not just its saved label.
            if existing.get("parent") != (parent["terminal"] if parent else None):
                raise Refusal("This terminal already has a different Herdr parent; adoption cannot reparent it")
        if parent and terminal(core, parent)["state"] != "live":
            raise Refusal("The selected parent is no longer live")
        if parent:
            # Native /resume can precede the observer callback. Never bind a
            # new worker to a stale conversation during that interval.
            inspect(parent, core)
        key = str(uuid.uuid4())
        row = {"key": key, "session": str(uuid.uuid4()) if args.tool == "claude" else None,
               "tool": args.tool, "model": args.model, "effort": args.effort,
               "cwd": cwd, "name": args.name or args.tool + "-" + key[:8],
               "parent": parent["session"] if parent else None, "parent_key": parent["key"] if parent else None,
               "core": core.id, "socket": core.socket, "terminal": None, "open": True,
               "phase": "creating", "created": time.time(),
               # Who ran --start, also outside Herdr: the session map draws the lane under it.
               "caller": session_map.caller()}
        row["core_name"] = row["name"] if re.fullmatch(r"[a-z0-9_.-]{1,32}", row["name"]) else args.tool + "-" + key[:8]
        if not parent and not here:
            # Saved with the record, before the doc names the space: a removal skips a space an open record names.
            row["space"] = choose_space(core, row["caller"])
        if getattr(args, "extra", None):
            row["initial_args"] = list(args.extra)
        live = core.call("terminal.list", {})["terminals"]
        if any(item.get("name") == row["core_name"] for item in live):
            raise Refusal("A live Herdr terminal already has this name")
        if args.tool == "agy":
            # Before anything is saved or started: an invalid settings file refuses the start.
            agy_lane.trust(cwd)
        store.put(row)
        if args.tool == "codex" and prompt.strip():
            command = [sys.executable, str(LIB / "codex_threads.py"), "start", "--cwd", cwd,
                       "--name", row["name"]]
            for flag in ("model", "effort"):
                if getattr(args, flag):
                    command += ["--" + flag, getattr(args, flag)]
            if args.trust:
                command.append("--trust")
            result = subprocess.run(command, input=prompt, text=True, capture_output=True)
            if result.returncode:
                # No terminal exists yet and codex_threads prints no session id on failure, so
                # recovery could never adopt this record; keep it closed for its error trail.
                store.update(key, open=False, phase="uncertain", error=result.stderr.strip())
                raise Refusal(result.stderr.strip())
            row.update(json.loads(result.stdout))
            row["phase"] = "created"
            store.put(row)
        elif args.tool in ("claude", "agy"):
            # The brief is consumed once, before native exec, and never read by recovery.
            row["initial_prompt"] = prompt
            row["phase"] = "created"
            store.put(row)
        else:
            row["phase"] = "created"
            store.put(row)
        if row.get("space"):
            row = settled(store, core, row)
        labels = {"flakelab.record": key, "flakelab.session": row["session"] or "", "flakelab.tool": row["tool"]}
        if not parent:
            labels.update({"herdr.space": space_of(row), "herdr.tab": "lead-" + key})
        if here:
            core.call("terminal.label", {"terminal": tid, "labels": labels})
            core.call("terminal.keep", {"terminal": tid, "keep": True})
        else:
            result = core.call("terminal.run", {
                "argv": [sys.executable, str(LIB / "herdr_sessions.py"), "--launch", key],
                "cwd": cwd, "name": row["core_name"], "parent": parent["terminal"] if parent else None,
                "no_parent": not bool(parent), "no_notify": True, "outlive_parent": True, "keep": True,
                "labels": labels, "env": {"FLAKELAB_HERDR_STATE": str(store.path), "FLAKELAB_HERDR_RECORD": key},
            })
            tid = result["terminal"]["address"] if "terminal" in result else result["address"]
        row = store.update(key, terminal=tid)
        # The terminal runs from here on: a caller told the start failed would start a second lane.
        try:
            row = keep_space(store, row, layout(core, row))
        except Exception as error:
            print(f"note: terminal {tid} runs, but its tab in space {space_of(row)} was not added: {error}; "
                  "flakelab sessions --open adds it", file=sys.stderr)
    return row


def agy_identity(store, row, prompted, seconds):
    """Wait for the launcher to save the conversation agy holds; the lane runs on, unless agy ended."""
    deadline = time.monotonic() + seconds
    while (prompted and not row.get("session") and row["open"] and row.get("phase") != "launch_failed"
           and time.monotonic() < deadline):
        time.sleep(0.25)
        row = store.find(row["key"])
    if row.get("session"):
        return row
    if row.get("phase") == "launch_failed":
        raise Refusal(f"agy ended before it named a conversation: {row.get('launch_error')}; "
                      f"flakelab sessions --close {row['name']} removes its record")
    if not row["open"]:
        raise Refusal(f"agy ended before it named a conversation (exit status {row.get('exit_code')})")
    why = (f"agy named no conversation within {seconds:g} s" if prompted
           else "agy names its conversation at its first message")
    return {**row, "notice": f"{why}; the lane runs: flakelab sessions --state {row['name']}"}


def agy_brief(store, row, text, deadline):
    """Send a lane that started with Remote Control its brief, once its agy waits for input or deadline passed."""
    try:
        with for_record(row) as core:
            # agy holds its conversation and turns Remote Control on before it takes input.
            while time.monotonic() < deadline and row["open"] and (
                    not row.get("session") or inspect(row, core, store)["state"] in ("starting", "working")):
                time.sleep(0.25)
                row = store.find(row["key"])
            message(row, core, text)
    except (Refusal, RpcError, OSError) as error:
        # Not "not sent": Herdr may have typed it and lost the answer.
        raise Refusal(f"agy lane {row['name']} started with Remote Control, but its brief is not confirmed sent "
                      f"({error}); flakelab sessions --read {row['name']} shows whether it arrived, "
                      f"--send {row['name']} sends it")
    return store.find(row["key"])


def native_argv(row, prompt=None, new=False):
    if row["tool"] == "agy":
        return agy_lane.argv(row.get("model"), row.get("effort"), prompt, None if new else row.get("session"))
    if row["tool"] == "codex":
        import herdr_codex
        if not row.get("session") and not new:
            raise Refusal("Saved native conversation ID is missing; no fresh session is started")
        return herdr_codex.argv(row.get("session"), row.get("model"), row.get("effort"))
    if not UUID.fullmatch(row.get("session") or ""):
        raise Refusal("Saved native conversation ID is missing or invalid; no fresh session is started")
    args = ["claude", "--session-id" if prompt is not None else "--resume", row["session"]]
    if row.get("model"):
        args += ["--model", row["model"]]
    if row.get("effort"):
        args += ["--effort", row["effort"]]
    if prompt:
        args += ["--", prompt]
    return args


def clean_agent_env():
    from claude_lane import provider_key
    remove = {"CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_REMOTE_SESSION_ID",
              "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH",
              "CLAUDE_CODE_RESUME_INTERRUPTED_TURN", "CLAUDE_CODE_RESUME_INTERRUPTED_TURN_MAX_AGE_MS",
              "CLAUDE_CODE_RESUME_PROMPT", "CLAUDE_CODE_RESUME_REASON", "CLAUDE_CODE_RESUME_SHOWS_CUT_OFF_CALLS",
              "CLAUDE_CODE_RESUME_SOURCE_ALIVE", "CLAUDE_CODE_RESUME_FROM_SESSION", "CLAUDE_CODE_WORKER_EPOCH",
              "CLAUDE_CODE_SESSION_KIND", "CLAUDE_BG_POST_CLEAR_RESPAWN", "CLAUDE_BG_CARRIED_PROMPTS_SHA256",
              "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CODEX_THREAD_ID", "CODEX_SESSION_ID",
              "CODEX_TOOL_CALL_ID", "ANTIGRAVITY_CONVERSATION_ID", "TYCSWAP_START_HOLD", "TYCSWAP_START_FAMILY", "TMUX", "TMUX_PANE", "WT_SESSION", "WT_PROFILE_ID"}
    return {key: value for key, value in os.environ.items() if key not in remove and not provider_key(key)}


def ensure_codex():
    # Native start is idempotent. A fresh start discards stale daemon recovery
    # snapshots; restart has different semantics and is deliberately never used.
    env = clean_agent_env()
    for key in ("HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "HC_SCOPE", "HC_SOCKET", "HC_SESSION"):
        env.pop(key, None)
    result = subprocess.run(["codex", "app-server", "daemon", "start"], env=env,
                            text=True, capture_output=True, timeout=30)
    if result.returncode:
        raise Refusal("Codex's native shared daemon start failed: " + result.stderr.strip())


def launch_failed(store, key, error):
    with store.edit() as rows:
        owner = rows.get(key)
        if not owner or not owner["open"]:
            return
        owner.update(phase="launch_failed", launch_error=str(error))
        owner.pop("restore_hold", None)
        owner.pop("hold_release", None)
        # A displaced conversation never launched independently. Keep its
        # recovery intent so the original lead can reunite with its workers.


@contextmanager
def preserve_launch_failure(store, key):
    attempt = {}
    try:
        yield attempt
    except (Refusal, codex.Refusal, OSError, ValueError, KeyError) as error:
        if attempt.get("owned"):
            launch_failed(store, key, error)
        raise


def supervised_launch(store, key, initial=False):
    import herdr_supervisor
    return herdr_supervisor.supervise(store, key, lambda **options: launch(store, key, **options), initial=initial)


def launch(store, key, initial=False, leased=False):
    with (nullcontext() if leased else store.lease(key)), preserve_launch_failure(store, key) as attempt:
        row = store.find(key)
        if not row["open"]:
            raise Refusal("This conversation is closed; recovery will not reopen it")
        tid = os.environ.get("HC_TERMINAL_ID")
        with for_record(row) as core:
            if not tid or (row["terminal"] and row["terminal"] != tid):
                raise Refusal("Recovery terminal does not match its saved conversation")
            info = core.call("terminal.get", {"terminal": tid})
            if info.get("labels", {}).get("flakelab.record") != key:
                raise Refusal("Recovery record does not match the terminal label")
            if row["terminal"] is None:
                row = store.update(key, terminal=tid)
            attempt["owned"] = True
            if not initial and not UUID.fullmatch(row.get("session") or ""):
                raise Refusal("Saved native conversation ID is missing or invalid; recovery created nothing")
            if row["tool"] == "codex":
                ensure_codex()
            if not initial and row["tool"] == "agy":
                native_argv(row)  # The saved conversation exists; agy would start a fresh one.
            elif not initial:
                if row["tool"] == "codex":
                    import herdr_codex
                    observed = herdr_codex.metadata(row["session"], allow_missing=True)
                    if not all(observed.get(k) or row.get(k) for k in ("model", "effort")):
                        raise Refusal("Neither native history nor the save identifies the model and effort")
                else:
                    import herdr_claude
                    observed = herdr_claude.metadata(row)
                    if not observed.get("transcript"):
                        raise Refusal("Saved Claude transcript is missing; no fresh conversation is started")
                    if observed.get("selection_state") != "captured" and not all(
                            observed.get(k) or row.get(k) for k in ("model", "effort")):
                        raise Refusal("Neither native selection nor the save identifies Claude's model and effort")
                row = store.update(key, **selection_changes(observed),
                                   wake_allowed=False)
                if row["tool"] == "claude":
                    row = store.update(key, restore_input=herdr_claude.input_marker(row))
            prompt = None
            if initial and row["phase"] == "created" and row["tool"] in ("claude", "agy"):
                prompt = row.get("initial_prompt", "")
            # The words after --start's --, as tmux passes them: to the first start, not to a resume.
            extra = row.get("initial_args", []) if initial and row["phase"] == "created" else []
            with store.edit() as rows:
                if not rows[key]["open"]:
                    raise Refusal("The conversation closed before native launch; nothing started")
                rows[key].pop("initial_prompt", None)
                rows[key].pop("initial_args", None)
                rows[key]["phase"] = "running"
                if initial and row["phase"] == "created":
                    rows[key]["wake_allowed"] = True
            # A consumed first brief is never repeated, even if exec fails.
            args = native_argv(row, prompt, new=initial and row["phase"] == "created") + extra
            if row["tool"] == "agy":
                args = agy_lane.remote(args)  # on the whole command line: the words after -- may hold a prompt
            if row.get("restore_hold"):
                admission.report()
            # agy's lane environment: its workspace from PWD, the folder trust() listed, and agy.lanePath.
            env = agy_lane.clean_env(row["cwd"]) if row["tool"] == "agy" else clean_agent_env()
            child = subprocess.Popen(args, cwd=row["cwd"], env=env)
            with store.edit() as rows:
                rows[key].pop("restore_hold", None)
                rows[key].pop("launch_error", None)
            stopped = threading.Event()
            import herdr_codex
            import herdr_claude

            def on_identity(metadata):
                store.identity(key, {k: metadata[k] for k in ("session", "model", "effort", "cwd", "name")
                                     if k in metadata})
                saved = store.find(key)
                if not saved.get("current_session"):
                    with for_record(saved) as labels:
                        labels.call("terminal.label", {"terminal": tid, "labels": {"flakelab.session": metadata["session"]}})
                        if any(item["open"] and item.get("binding_key") == key
                               for item in store.read()["sessions"].values()):
                            recovery.reconcile(store, labels, restore_terminal)

            identity_error = lambda error: store.update(key, identity_error=str(error))
            if row["tool"] == "agy":
                watcher = agy_lane.follow(child.pid, on_identity, identity_error, stopped)
            else:
                watcher = herdr_codex.follow(row["socket"], row["core"], tid, on_identity, identity_error, stopped,
                                            identity_reader=herdr_claude.current if row["tool"] == "claude" else None)
            try:
                result = child.wait()
            except KeyboardInterrupt:
                result = child.wait()
            finally:
                stopped.set()
                if watcher:
                    watcher.join(timeout=2)
            if result == 0 or not store.find(key)["open"]:
                store.exited(key, result)
            else:
                launch_failed(store, key, f"Native {row['tool']} exited with status {result}; saved conversation retained")
            return result if result >= 0 else 128 - result


def restore_terminal(store, core, row, parent_terminal=None):
    """Create a native resume launcher, never the original task or a new turn."""
    native_argv(row)  # Validate exact identity before any terminal mutation.
    if row["tool"] == "codex":
        ensure_codex()
    labels = {"flakelab.record": row["key"], "flakelab.session": row["session"], "flakelab.tool": row["tool"]}
    if not parent_terminal:
        row = settled(store, core, row)
        labels.update({"herdr.space": space_of(row), "herdr.tab": "lead-" + row["key"]})
    result = core.call("terminal.run", {
        "argv": [sys.executable, str(LIB / "herdr_sessions.py"), "--restore", row["key"]],
        "cwd": row["cwd"], "name": row.get("core_name") or row["name"], "parent": parent_terminal,
        "no_parent": parent_terminal is None, "no_notify": True, "outlive_parent": True, "keep": True,
        "labels": labels, "env": {"FLAKELAB_HERDR_STATE": str(store.path), "FLAKELAB_HERDR_RECORD": row["key"]},
    })
    tid = result.get("terminal", result)["address"]
    return core.call("terminal.get", {"terminal": tid})


def reconcile(store, expected=None):
    # Only the configured core is considered. Other saved sockets are never
    # probed, and Herdr retains ownership of already-bound lost terminals.
    with Core(expected=expected) as core:
        results = recovery.reconcile(store, core, restore_terminal)
        for result in results:
            row = store.find(result["key"])
            if result["state"] in ("restored", "reused"):
                row = follow_space(store, core, row)
                row = keep_space(store, row, layout(core, row))
            if row["open"] and row.get("restore_hold"):
                result.update(state="held", **hold_summary(row))
            held = held_children(store, row)
            if held:
                result["held_workers"] = held
        return results


def recover(store):
    tid = os.environ.get("HC_TERMINAL_ID")
    key = os.environ.get("FLAKELAB_HERDR_RECORD")
    if not key and tid:
        with Core() as core:
            labels = core.call("terminal.get", {"terminal": tid}).get("labels", {})
            key = labels.get("flakelab.record")
    if key:
        return supervised_launch(store, key)
    shell = os.environ.get("SHELL") or "/bin/sh"
    os.execv(shell, [shell, "-l"])


def hold_summary(row):
    hold = row["restore_hold"]
    return {"reason": hold["reason"], "resume_command": admission.command(row["session"]),
            "notice": f"Held: {hold['reason']}. To open it explicitly (it may continue working): "
                      + admission.command(row["session"])}


def held_children(store, row):
    return [{"session": child["session"], "name": child["name"], **hold_summary(child)}
            for child in open_descendants(store.read()["sessions"], row["key"])
            if child.get("restore_hold")]


def selection_changes(observed):
    # Claude explicitly reports null effort for models without an effort level.
    # Missing/unobserved values must not replace previously verified settings.
    return {key: observed[key] for key in ("model", "effort")
            if observed.get(key) is not None
            or (key == "effort" and observed.get("selection_state") == "captured")}


def inspect(row, core, store=None):
    info = terminal(core, row)
    if info["state"] != "live":
        if row.get("phase") == "launch_failed":
            return {"session": row["session"], "tool": row["tool"], "name": row["name"], "state": "unavailable",
                    "herdr": info, "error": row["launch_error"], "notice": "Native launch failed; saved conversation retained."}
        return {"session": row["session"], "state": "exited", "herdr": info}
    if row.get("restore_hold"):
        result = {"state": "held", **hold_summary(row)}
    elif row["tool"] == "claude":
        import herdr_claude
        actual = herdr_claude.current(info)["session"]
        if actual != row["session"]:
            raise Refusal(f"Terminal {row['terminal']} runs conversation {actual}; saved conversation "
                          f"{row['session']} still owns its workers. No command was sent.")
        result = herdr_claude.observe(row, info)
    elif row["tool"] == "agy":
        result = observe_agy(row, info)
    else:
        server = codex.Server()
        try:
            thread = codex.read(server, row["session"])
            title = info.get("title", "")
            match = TITLE.fullmatch(title)
            if not match or not row["session"].startswith(match[1].removesuffix("...")):
                current = row.get("current_session") or title
                raise Refusal(f"Terminal {row['terminal']} runs conversation {current}; saved conversation "
                              f"{row['session']} still owns its workers. No command was sent.")
            result = {"state": codex.state_of(server, thread), "model": thread.get("model"),
                      "effort": thread.get("reasoningEffort"), "native": {
                          key: thread.get(key) for key in ("id", "model", "reasoningEffort", "status", "parentThreadId")}}
        finally:
            server.close()
    if store:
        changes = selection_changes(result)
        if changes:
            store.update(row["key"], **changes)
    notice = store.family_notice(row) if store else None
    if result.get("notice"):
        notice = result["notice"] + (" " + notice if notice else "")
    held = held_children(store, row) if store else []
    if held:
        worker_notice = "Held workers: " + "; ".join(f"{item['name']} ({item['session']}): {item['reason']}"
                                                     for item in held)
        notice = (notice + " " if notice else "") + worker_notice
    import herdr_helpers
    helpers = herdr_helpers.inventory(row)
    return {"session": row["session"], "tool": row["tool"], "name": row["name"], "parent": row["parent"],
            "caller": row.get("caller"), "terminal": row["terminal"], "herdr": info, "in_process_helpers": helpers,
            **({"held_workers": held} if held else {}),
            **result, **({"notice": notice} if notice else {})}


def observe_agy(row, info):
    observed = agy_lane.observe(info.get("pid"))
    if row.get("session") and observed.get("session") not in (None, row["session"]):
        raise Refusal(f"Terminal {row['terminal']} runs conversation {observed['session']}; saved conversation "
                      f"{row['session']} still owns its workers. No command was sent.")
    state = agy_lane.herdr_state(observed, info)
    if observed["state"] == "exited":
        # Its launcher, before agy starts or after it ended; a terminal Herdr gave a plain shell is no lane.
        if not any(word.endswith("/herdr_sessions.py") for word in session_map.Procs().argv(info.get("pid"))):
            raise Refusal(f"Terminal {row['terminal']} runs neither agy nor its flakelab launcher. No command was sent.")
        state = "starting"
    elif row.get("session") and not observed.get("session") and state == "idle":
        # agy holds no conversation (yet, or a new one): not the saved one, so nothing is typed into it.
        state = "starting"
    status = info.get("status") if isinstance(info.get("status"), dict) else {}
    return {"state": state, "native": {**{key: observed.get(key) for key in ("session", "pid", "start", "reason", "updated")},
                                       "status": status.get("state")}}


def message(row, core, text, steer=False):
    if not row["open"]:
        raise Refusal("This conversation is closed; no message was sent")
    state = inspect(row, core)
    if row["tool"] == "agy":
        # agy holds a message typed during a turn, or takes Enter as a dialog's answer.
        if steer:
            raise Refusal("agy takes a message only while idle; --steer is not supported. No message sent")
        if state["state"] != "idle":
            raise Refusal("No message sent while agy is " + state["state"])
        # agy runs most slash commands without a turn, so no hook would report the lane idle again.
        if text.lstrip().startswith("/"):
            raise Refusal("agy runs a slash command without a turn; use --compact or --close, or type it "
                          "in the terminal. No message sent")
        return agy_lane.herdr_type(core, row, text, state["native"])
    if state["state"] not in ("idle", "working"):
        raise Refusal("No message sent while the agent is " + state["state"])
    if row["tool"] == "claude":
        import herdr_claude
        return herdr_claude.message(row, text, "now" if steer else "next")
    server = codex.Server()
    try:
        params = {"threadId": row["session"], "input": [{"type": "text", "text": text}]}
        thread = server.call("thread/read", {"threadId": row["session"], "includeTurns": True})["thread"]
        native = codex.state_of(server, thread)
        if native == "working":
            turns = [turn for turn in thread["turns"] if turn["status"] == "inProgress"]
            if len(turns) != 1:
                raise Refusal("Cannot identify the one running turn; no message sent")
            return server.call("turn/steer", {**params, "expectedTurnId": turns[0]["id"]})
        if native != "idle":
            raise Refusal("The native conversation began waiting; no message sent")
        # The native thread owns its current selection. An observer may not yet
        # have saved a recent model/effort change; sending must not undo it.
        return server.call("turn/start", params)
    finally:
        server.close()


def sent(store, key, steer=False, sender=...):
    """Count a delivered message per sender, for the session map; allows the wake as before."""
    sender = session_map.caller() if sender is ... else sender
    with store.edit() as rows:
        row = rows[key]
        row["wake_allowed"] = True
        if sender:
            entry = row.setdefault("messages", {}).setdefault(session_map.caller_key(sender), {
                field: sender.get(field) for field in ("tool", "session", "pid", "start")})
            entry["count"] = entry.get("count", 0) + 1
            entry["steer"] = entry.get("steer", 0) + int(steer)
            entry["last"] = round(time.time())


def compact(row, core):
    if not row["open"]:
        raise Refusal("This conversation is closed; no compaction was submitted")
    state = inspect(row, core)
    if state["state"] != "idle":
        raise Refusal("Compaction requires idle; observed " + state["state"])
    if row["tool"] == "claude":
        import herdr_claude
        return herdr_claude.lifecycle(row, core, "/compact")
    if row["tool"] == "agy":
        return agy_lane.herdr_type(core, row, "/compact", state["native"])
    server = codex.Server()
    try:
        if codex.state_of(server, codex.read(server, row["session"])) != "idle":
            raise Refusal("Codex is no longer idle")
        return server.call("thread/compact/start", {"threadId": row["session"]})
    finally:
        server.close()


def close(row, core, store):
    requested = row
    row = store.find(row["key"])
    if not row["open"]:
        return {"session": row["session"], "state": row["phase"]}
    identity_fields = ("session", "tool", "core", "socket", "terminal", "parent", "parent_key",
                       "binding_key", "current_session", "phase", "restore_hold")

    def unchanged(current, expected=row):
        if not current["open"] or any(current.get(field) != expected.get(field) for field in identity_fields):
            raise Refusal(f"Close target changed from conversation {expected.get('session')} to "
                          f"{current.get('session')}; no close command was sent")

    def no_workers(rows):
        children = open_descendants(rows, row["key"])
        if children:
            raise Refusal("Close the saved workers first: " + ", ".join(item["name"] for item in children))

    def finished(observed):
        return observed["state"] == "exited" or (row.get("phase") == "launch_failed" and observed["herdr"]["state"] != "live")

    def intent(phase, pending_exit=False):
        # Native work checks and the first two Claude input guards run outside
        # this lock. Once committed, every cooperating worker start sees closed.
        with recovery.creation_lock(store):
            current = store.find(row["key"])
            unchanged(current)
            no_workers(store.read()["sessions"])
            if pending_exit:
                # Acquiring the lock may have waited: recheck the exact draft
                # and PID before Enter, not only the earlier idle observation.
                final = herdr_claude.input_guard(current, core, "/exit")
                if any(final["native"].get(field) != state["native"].get(field) for field in ("pid", "procStart")):
                    raise Refusal("Native Claude changed during close; Enter was not sent")
            else:
                final = inspect(current, core)
            if (phase == "closed" and not finished(final)) or (phase != "closed" and final["state"] != state["state"]):
                raise Refusal("Close state changed; no close command was sent")
            if row["tool"] == "agy" and state["state"] == "idle" and any(
                    final["native"].get(field) != state["native"].get(field) for field in ("session", "pid", "start")):
                raise Refusal("agy changed during close; /exit was not typed")
            if final["state"] == "held":
                hold = current["restore_hold"]
                expected = {field: hold.get(field) for field in ("pid", "start", "exe")}
                if (hold.get("session") != current["session"] or final["herdr"].get("pid") != expected["pid"]
                        or admission.process(expected["pid"]) != expected):
                    raise Refusal("The held launcher process changed; its terminal was not closed")
            if row["tool"] == "claude" and final["state"] == "held":
                import herdr_supervisor
                herdr_supervisor.assert_no_live_claude(current)
            elif row["tool"] == "agy" and final["state"] == "held" and agy_lane.holder(row["session"]):
                raise Refusal("Held agy's conversation runs in another agy; its terminal was not closed")
            elif row["tool"] == "codex" and final["state"] == "held":
                server = codex.Server()
                try:
                    if codex.state_of(server, codex.read(server, row["session"])) not in ("idle", "unloaded"):
                        raise Refusal("Held Codex began native work; its terminal was not closed")
                finally:
                    server.close()
            with store.edit() as rows:
                unchanged(rows[row["key"]])
                no_workers(rows)
                rows[row["key"]].update(open=False, phase=phase)
            return final

    unchanged(row, requested)
    no_workers(store.read()["sessions"])
    if not row.get("terminal"):
        with recovery.creation_lock(store):
            current = store.find(row["key"])
            unchanged(current)
            no_workers(store.read()["sessions"])
            if (core is not None and not current.get("binding_key")
                    and current.get("phase") not in ("creating", "uncertain")):
                existing = recovery._owned(core, current)
                if existing and existing.get("state") == "live":
                    raise Refusal(f"Terminal {existing['address']} is live for this saved conversation; "
                                  "run flakelab sessions --open first")
            with store.edit() as rows:
                unchanged(rows[row["key"]])
                no_workers(rows)
                rows[row["key"]].update(open=False, phase="closed")
        return {"session": row["session"], "state": "closed"}
    state = inspect(row, core)
    if finished(state):
        intent("closed")
        return {"session": row["session"], "state": "closed"}
    if state["state"] not in ("idle", "held"):
        raise Refusal("Close requires idle; observed " + state["state"])
    if row["tool"] == "claude" and state["state"] == "idle":
        import herdr_claude
        result = herdr_claude.lifecycle(row, core, "/exit", before_submit=lambda: intent("closing", pending_exit=True))
        # The launcher records closed only after wait() observes native exit.
        return {**result, "state": store.find(row["key"])["phase"]}
    if row["tool"] == "agy" and state["state"] == "idle":
        def reopen():
            # Only this close's own intent: a record the launcher closed on agy's exit stays closed.
            with store.edit() as rows:
                if rows[row["key"]].get("phase") == "closing":
                    rows[row["key"]].update(open=True, phase="running")

        final = intent("closing")
        try:
            # Herdr's idle precondition from what agy reported under the lock.
            result = agy_lane.herdr_type(core, row, "/exit", final["native"], turn=False)
        except RpcError:
            reopen()  # Herdr typed nothing (a dialog opened since).
            raise
        # The launcher records closed once agy has exited.
        deadline = time.monotonic() + 15
        while store.find(row["key"])["phase"] == "closing" and time.monotonic() < deadline:
            time.sleep(0.25)
        if store.find(row["key"])["phase"] == "closing":
            try:
                info = terminal(core, row)
            except Refusal:  # its terminal is gone, and agy with it
                info = {}
            running = info.get("state") == "live" and agy_lane.observe(info.get("pid"))["pid"]
            if running:
                reopen()
                raise Refusal(f"agy has not exited after /exit; the lane stays open: flakelab sessions --read {row['name']}")
        return {**result, "submitted": "/exit", "state": store.find(row["key"])["phase"]}
    if row["tool"] in ("claude", "agy"):
        if row["restore_hold"].get("kind") != "launch_failure":
            raise Refusal(f"This {row['tool']} conversation has no failed-launch hold")
    else:
        check = codex.close_check(SimpleNamespace(id=row["session"], after_stop=False))
        if not check["finished"]:
            raise Refusal("Cannot close: " + "; ".join(check["reasons"]))
    # Durable intent precedes the kill, so a crash between them cannot reopen it.
    intent("closing")
    result = core.call("terminal.kill", {"terminal": row["terminal"]})
    store.update(row["key"], phase="closed")
    return result


def wait(row, core, store, seconds):
    if seconds < 0:
        raise Refusal("--timeout must not be negative")
    deadline = time.monotonic() + seconds
    if row["tool"] == "agy":
        # agy's hooks write a file, which raises no Herdr event: poll.
        while True:
            result = inspect(row, core, store)
            if result["state"] not in ("working", "starting"):
                return result
            if time.monotonic() >= deadline:
                return {**result, "timeout": True}
            time.sleep(0.5)
    # Subscribe before checking native state; a completion between them is queued.
    with for_record(row) as events:
        events.call("events.subscribe", {"terminal": row["terminal"]})
        while True:
            result = inspect(row, core, store)
            if result["state"] not in ("working", "starting"):
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {**result, "timeout": True}
            events.sock.settimeout(remaining)
            try:
                events.event()
            except (TimeoutError, socket.timeout):
                return {**result, "timeout": True}


def snapshot(store, open_views=False):
    if open_views:
        reconcile(store)
    result = []
    for row in store.read()["sessions"].values():
        if not row["open"]:
            continue
        if not row.get("terminal"):
            result.append({"session": row["session"], "tool": row["tool"], "name": row["name"], "caller": row.get("caller"),
                           **({"state": "held", **hold_summary(row)} if row.get("restore_hold") else {
                               "state": "saved", "notice": "Saved conversation awaits a recovery terminal"})})
            continue
        try:
            with for_record(row) as core:
                observed = inspect(row, core, store)
                if open_views:
                    row = follow_space(store, core, row)
                    row = keep_space(store, row, layout(core, row))
                if observed["state"] == "exited":
                    info = observed["herdr"]
                    if not (info.get("keep") and info.get("reason") in recovery.LOST):
                        store.exited(row["key"])
                    observed["notice"] = store.family_notice(row)
                result.append(observed)
        except (Refusal, codex.Refusal) as error:
            result.append({"session": row["session"], "tool": row["tool"], "name": row["name"],
                           "state": "conversation_changed" if row.get("current_session") else "unavailable",
                           "error": str(error), "notice": store.family_notice(row)})
    tidy_spaces(store)
    return result


def wake_eligible(store, row):
    import herdr_claude
    if not row.get("wake_allowed", False):
        marker = herdr_claude.input_marker(row)
        if marker is None or marker == row.get("restore_input"):
            raise Refusal("Restored conversation awaits explicit input; no automatic wake message is allowed")
        row = store.update(row["key"], wake_allowed=True)
    return row


def tmux_lane(session):
    """Whether a window of the tmux host's agents session is marked with this conversation."""
    try:
        marks = subprocess.run(["tmux", "list-windows", "-t", os.environ.get("FLAKELAB_TMUX_SESSION", "agents"),
                                "-F", "#{@flakelab_session}"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return bool({session, "claude:" + session, "agy:" + session} & set(marks.splitlines()))


def legacy(argv, store, capture=False):
    # Only an open record holds a conversation in Herdr; one whose record is closed may run in tmux now.
    ids = [row["session"] for row in store.read()["sessions"].values() if row["open"] and row.get("session")]
    env = {**os.environ, "FLAKELAB_SESSIONS_BACKEND": "tmux", "FLAKELAB_SESSIONS_EXCLUDE_IDS": ":".join(ids)}
    return subprocess.run(["zsh", str(LIB.parent / "claude-sessions"), *argv], env=env,
                          text=True, stdout=subprocess.PIPE if capture else None)


FORWARDED = """\
--start <tool> [dir] -- <args>
                        hands <args> to the tool's first start, not to a resume
                        (not with --prompt, --prompt-file, --model, --effort,
                        --name or --trust)
--start agy [dir]       agy in a new lead tab, after its folder is added to
                        agy's trustedWorkspaces; --timeout bounds the wait for
                        its conversation id and, with agy.remoteControl, for
                        sending its brief. Its hooks (the flakelab plugin)
                        tell idle from working: --send, --compact and --close
                        type only while it is idle, and --steer is refused

These work here too; where no Herdr record is meant, the tmux host answers:
  --attach [id|window]  a Herdr conversation in its terminal (hc attach); any
                        other id or window, or none, in tmux
  --recent [hours]      sessions not running whose transcript changed in the
                        last <hours> (default 24), with the command to resume each
  --resume [file]       the resume commands: Herdr's open conversations, then
                        the saved or running tmux sessions
  --close [--force] [--archive] <window|session-id>...
                        a lane started in tmux; a Herdr conversation takes
                        exact targets only, without --force or --archive
  --map [--json]        every running Claude, Codex and agy session, Herdr's
                        and tmux's or not, and who started or messaged which,
                        as JSON for the Session Map mod; reads only"""


def dispatch(argv):
    store = Store()
    flag = argv[0] if argv else ""
    if flag in ("--start", "--here", "--state", "--send", "--steer", "--compact", "--reconcile", "--resume-held",
                "--import-plan", "--import", "--help", "-h"):
        return main(argv)
    if flag == "--close" and any(argument.startswith("-") for argument in argv[1:]):
        # Lanes the box started in tmux keep tmux's close flags; a Herdr record stays exact-only.
        saved = {row.get(field) for row in store.read()["sessions"].values() if row["open"]
                 for field in ("key", "session", "terminal", "name")}
        if any(argument in saved for argument in argv[1:] if not argument.startswith("-")):
            raise Refusal("Herdr close accepts exact targets only; --force and --archive are not supported. No session was changed.")
        return legacy(argv, store).returncode
    if flag == "--close" and len(argv) > 2:
        failed = 0
        for target in argv[1:]:
            failed = dispatch(["--close", target]) or failed
        return failed
    if flag in ("--close", "--read", "--wait", "--attach") and len(argv) > 1:
        try:
            row = store.find(argv[1])
        except Refusal:
            return legacy(argv, store).returncode
        # A closed record is history: a running lane the tmux host marks with this conversation is what is meant.
        if not row["open"] and tmux_lane(argv[1]):
            return legacy(argv, store).returncode
        if flag == "--attach":
            with for_record(row) as core:
                inspect(row, core)
                return subprocess.run(["hc", "attach", row["terminal"]],
                                      env={**os.environ, "HC_SOCKET": core.socket}).returncode
        return main(argv)
    if flag in ("", "--json", "--save", "--autosave", "--open", "--resume"):
        rows = snapshot(store, flag == "--open")
        if flag == "--json":
            previous = legacy(argv, store, True)
            if previous.returncode:
                return previous.returncode
            # Each row names its host, as the tmux rows do: the terminal it was read from, else null.
            rows = [{**row, "host": {"herdr": row.get("herdr", {}).get("address")}} for row in rows]
            print(json.dumps([*json.loads(previous.stdout), *rows]))
            return 0
        if flag == "--resume":
            for row in store.read()["sessions"].values():
                if row["open"]:
                    if row.get("restore_hold"):
                        print(hold_summary(row)["notice"])
                    elif row.get("session"):
                        print("flakelab sessions --attach " + row["session"])
                    else:
                        print(f"# {row['name']} ({row['key']}): native conversation ID is not yet known")
        elif flag != "--autosave":
            for row in rows:
                print(f"{row.get('tool', 'agent'):7} {row['session']} {row.get('name', ''):24} {row['state']} (Herdr)")
                if row.get("notice") or row.get("error"):
                    print("  " + (row.get("notice") or row["error"]))
                helpers = row.get("in_process_helpers", {})
                if helpers.get("count"):
                    print(f"  {helpers['count']} in-process helper histories retained with this conversation")
        result = legacy(argv, store)
        return 0 if rows and flag in ("--open", "--resume") and result.returncode == 1 else result.returncode
    return legacy(argv, store).returncode


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--dispatch"]:
        return dispatch(argv[1:])
    extra = []
    if "--" in argv:
        argv, extra = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    parser = argparse.ArgumentParser(prog="flakelab sessions", description=__doc__, epilog=FORWARDED,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--start", dest="tool", choices=("claude", "codex", "agy"))
    mode.add_argument("--here", dest="here", choices=("claude", "codex", "agy"))
    mode.add_argument("--import-plan", metavar="FILE", help="check an explicit migration manifest without saving or launching")
    mode.add_argument("--import", dest="import_file", metavar="FILE", help="save a validated migration manifest; --open launches it separately")
    # The launcher's, recovery's and claude-wake-parked's own entries: not for a person to type.
    internal = ("launch", "restore", "wake-screen", "wake-send", "wake-list", "recover-terminal")
    for flag in ("state", "read", "send", "steer", "compact", "close", "wait", "launch", "restore", "wake-screen", "wake-send", "resume-held"):
        mode.add_argument("--" + flag, help=argparse.SUPPRESS if flag in internal else None)
    for flag in ("open", "save", "autosave", "json", "recover-terminal", "wake-list", "reconcile"):
        mode.add_argument("--" + flag, action="store_true", help=argparse.SUPPRESS if flag in internal else None)
    parser.add_argument("directory", nargs="?")
    prompts = parser.add_mutually_exclusive_group()
    prompts.add_argument("--prompt")
    prompts.add_argument("--prompt-file")
    for flag in ("model", "effort", "name", "parent"):
        parser.add_argument("--" + flag)
    parser.add_argument("--expect-core", help="require this exact core ID (mandatory for import)")
    parser.add_argument("--trust", action="store_true")
    parser.add_argument("--detach", action="store_true")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--lines", type=int, default=0)
    args = parser.parse_args(argv)
    args.extra = extra
    if extra:
        lane = next((word.split("=")[0] for word in argv
                     if word.split("=")[0] in ("--prompt", "--prompt-file", "--model", "--effort", "--name", "--trust")), None)
        if not args.tool:
            raise Refusal("-- args belong to --start <tool> [dir]")
        if lane:
            raise Refusal(f"{lane} cannot be combined with -- args")
    if args.expect_core and not (args.import_plan or args.import_file or args.reconcile):
        raise Refusal("--expect-core applies to --import-plan, --import and --reconcile")
    store = Store()
    if args.import_plan or args.import_file:
        import herdr_import
        if not args.expect_core:
            raise Refusal("Migration requires --expect-core with the reviewed target core ID")
        manifest = json.loads(Path(args.import_plan or args.import_file).read_text())
        with Core(expected=args.expect_core) as core:
            result = herdr_import.import_manifest(store, core, manifest, apply=bool(args.import_file))
        print(json.dumps(result))
        return 0 if result["ready"] else 1
    if args.resume_held:
        row = store.find(args.resume_held, open_only=True)
        with for_record(row) as core:
            if terminal(core, row)["state"] != "live":
                raise Refusal("The held terminal is no longer live; no launcher was signaled")
            print(json.dumps(admission.release(store, args.resume_held)))
        return 0
    if args.reconcile:
        print(json.dumps(reconcile(store, args.expect_core)))
        return 0
    if args.launch:
        return supervised_launch(store, args.launch, initial=True)
    if args.restore:
        return supervised_launch(store, args.restore)
    if args.recover_terminal:
        return recover(store)
    if args.wake_list:
        import herdr_claude
        for row in store.read()["sessions"].values():
            if row["open"] and row["tool"] == "claude" and row.get("terminal"):
                try:
                    row = wake_eligible(store, row)
                    with for_record(row) as core:
                        state = herdr_claude.observe(row, terminal(core, row))
                    print(f"h{row['key']} 0 claude {state['native']['pid']}")
                except (Refusal, OSError, KeyError):
                    continue
        return 0
    if args.wake_screen or args.wake_send:
        import herdr_claude
        row = store.find(args.wake_screen or args.wake_send, open_only=True)
        row = wake_eligible(store, row)
        with for_record(row) as core:
            terminal(core, row)
            if args.wake_screen:
                print(herdr_claude.wake_screen(row, core))
                return 0
            result = herdr_claude.wake(row, core, prompt_of(args))
        print(json.dumps(result))
        return 0
    if args.here:
        args.tool, args.prompt, args.directory = args.here, args.directory, None
    if args.tool:
        result = start(args, store, bool(args.here))
    elif target := next((getattr(args, name) for name in ("state", "read", "send", "steer", "compact", "close", "wait")
                         if getattr(args, name)), None):
        row = store.find(target)
        if args.close and not row.get("terminal") and (not row["open"] or row.get("phase") in ("creating", "uncertain")):
            result = close(row, None, store)
        else:
            with for_record(row) as core:
                if args.read:
                    inspect(row, core)
                    result = core.call("terminal.read", {"terminal": row["terminal"], "lines": args.lines})
                elif args.send or args.steer:
                    text = prompt_of(args)
                    if not text.strip():
                        raise Refusal("A message needs --prompt or --prompt-file")
                    result = message(row, core, text, bool(args.steer))
                    sent(store, row["key"], bool(args.steer))
                elif args.compact:
                    result = compact(row, core)
                elif args.close:
                    result = close(row, core, store)
                else:
                    if args.wait:
                        result = wait(row, core, store, args.timeout)
                    else:
                        result = inspect(row, core, store)
    else:
        result = snapshot(store, args.open)
    print(json.dumps(result))
    return 1 if args.wait and result["state"] != "idle" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refusal, codex.Refusal, OSError, ValueError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
