"""Herdr terminals as the host of flakelab sessions: the tmux window's counterpart.

claude-sessions calls this for each host operation when FLAKELAB_SESSIONS_BACKEND
is herdr. The binding lives in the core as terminal labels, so it survives a core
restart and needs no store of its own: flakelab.tool and flakelab.session (the
names #479 used), and flakelab.model, flakelab.effort and flakelab.name when
flakelab started the program with them. Codex runs with its thread-id title, so
the title follows the conversation the client shows now.

A lead gets a tab in the Agents space; a worker is started with its caller's
terminal as parent, which Herdr shows under that lead. no_notify keeps Herdr
from typing anything into the lead. Nothing here starts a core.
"""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
import uuid

from herdr_core import Core, Refusal, RpcError

US = "\x1f"
SPACE = "flakelab-agents"
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# Codex 0.171+ shortens its 36-character title to 29 characters and "...".
TITLE = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-(?:[0-9a-f]{12}|[0-9a-f]{5}\.\.\.))", re.I)
NAME = re.compile(r"[a-z0-9_-]{1,32}")


def live_terminals(core):
    return [item for item in core.call("terminal.list", {})["terminals"] if item.get("state") == "live"]


def title_id(info):
    match = TITLE.fullmatch(info.get("title") or "")
    return match[1].lower() if match else ""


def codex_rollout(prefix):
    """The one rollout whose id starts with prefix, or None."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    found = {path: UUID.findall(path.name) for path in home.glob(f"sessions/*/*/*/rollout-*-{prefix}*.jsonl")}
    ids = {names[-1] for names in found.values() if names}
    return (max(found, key=lambda path: path.stat().st_mtime), ids.pop()) if len(ids) == 1 else (None, None)


def binding(info):
    """(tool, session) a terminal hosts now. A Codex title wins over its launch label."""
    labels = info.get("labels") or {}
    tool = labels.get("flakelab.tool", "")
    sid = labels.get("flakelab.session", "")
    pending = labels.get("flakelab.session-prefix", "")
    if tool == "codex" and pending:
        sid = codex_rollout(pending)[1] or ""
    if codex_like(info):
        title = title_id(info)
        if title.endswith("..."):
            if not sid.startswith(title[:-3]):
                sid = codex_rollout(title[:-3])[1] or ""
        elif title:
            sid = title
        tool = "codex" if sid or tool == "codex" else tool
    return tool, sid


def codex_like(info):
    return (info.get("labels") or {}).get("flakelab.tool") == "codex" or (info.get("status") or {}).get("app") == "codex"


def hosts(info, sid):
    """Whether the terminal shows conversation sid now (no rollout lookup)."""
    if not sid:
        return False
    title = title_id(info) if codex_like(info) else ""
    if title:
        return sid == title or (title.endswith("...") and sid.startswith(title[:-3]))
    return (info.get("labels") or {}).get("flakelab.session") == sid


def caller(core, explicit=None):
    """The terminal a new worker belongs under, or None for a lead."""
    lives = live_terminals(core)

    def by_session(sid):
        hits = [item["address"] for item in lives if hosts(item, sid)]
        if hits:
            return hits[0] if len(hits) == 1 else None
        # A shared-server conversation can keep working after its viewer switches.
        addresses = {item["address"] for item in lives}
        parents = {item["parent"] for item in lives
                   if (item.get("labels") or {}).get("flakelab.parent-session") == sid
                   and item.get("parent") in addresses}
        return parents.pop() if len(parents) == 1 else None

    if explicit:
        if UUID.fullmatch(explicit):
            return by_session(explicit)
        hit = by_session(explicit) or next((item["address"] for item in lives if explicit in (item["address"], item.get("name"))), None)
        if not hit:
            raise Refusal(f"no live Herdr terminal hosts parent {explicit}; nothing was started")
        return hit
    # Codex runs tool calls in its shared server's environment, so a terminal
    # variable there names wherever that server once started, never the lead.
    if os.environ.get("CODEX_THREAD_ID"):
        return by_session(os.environ["CODEX_THREAD_ID"])
    if os.environ.get("CLAUDE_CODE_SESSION_ID"):
        hit = by_session(os.environ["CLAUDE_CODE_SESSION_ID"])
        if hit:
            return hit
    tid = os.environ.get("HC_TERMINAL_ID")
    if tid and os.environ.get("HC_TERMINAL_SOCKET") == core.socket and any(item["address"] == tid for item in lives):
        return tid
    return None


def name_tab(core, tab, name, address):
    """Name the lead's tab in the app's document; labels alone give an unnamed tab."""
    for _ in range(5):
        doc = core.call("doc.get", {"name": "herdr-app"})
        value = doc.get("value") or {}
        spaces = value.setdefault("spaces", [])
        space = next((item for item in spaces if item.get("id") == SPACE), None)
        if space is None:
            space = {"id": SPACE, "name": "Agents", "tabs": []}
            spaces.append(space)
        tabs = space.setdefault("tabs", [])
        entry = next((item for item in tabs if item.get("id") == tab), None)
        if entry is None:
            tabs.append({"id": tab, "name": name, "root": {"id": "root-" + tab, "type": "row", "children": [
                {"id": "pane-" + tab, "type": "block", "content": {"terminal": address}}]}})
        elif entry.get("name"):
            return
        else:
            entry["name"] = name
        try:
            core.call("doc.set", {"name": "herdr-app", "version": doc["version"], "value": value})
            return
        except RpcError as error:
            if error.kind != "conflict":
                raise


@contextmanager
def conversation_lock(core, tool, session):
    """Keep a restore's binding check and creation together across callers."""
    if not session:
        yield
        return
    # Callers can have different XDG homes while addressing the same core.
    directory = Path(core.socket).resolve().parent / "flakelab-open"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = hashlib.sha256((core.id + "\0" + tool + "\0" + session).encode()).hexdigest()
    with (directory / (key + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def run(args):
    labels = {"flakelab.tool": args.tool, "flakelab.session": args.session or "", "flakelab.name": args.title}
    for key in ("model", "effort"):
        if getattr(args, key):
            labels["flakelab." + key] = getattr(args, key)
    env = {"PATH": os.environ.get("PATH", "")}
    for pair in args.set:
        key, _, value = pair.partition("=")
        env[key] = value
    for key in args.env:
        if key in os.environ:
            env[key] = os.environ[key]
    with Core() as core, conversation_lock(core, args.tool, args.session if args.reuse else None):
        if args.reuse:
            if not args.session or not UUID.fullmatch(args.session):
                raise Refusal("reusing a conversation needs its native id")
            existing = [info for info in live_terminals(core) if binding(info) == (args.tool, args.session)]
            if len(existing) > 1:
                raise Refusal(f"more than one live terminal hosts {args.session}; no terminal was started")
            if existing:
                print(existing[0]["address"])
                return
        parent = None if args.lead else caller(core, args.parent)
        owner = None if args.lead else (args.parent or os.environ.get("CODEX_THREAD_ID")
                                       or os.environ.get("CLAUDE_CODE_SESSION_ID"))
        if owner and UUID.fullmatch(owner):
            labels["flakelab.parent-session"] = owner
        params = {"argv": args.argv, "cwd": args.cwd, "keep": True, "no_notify": True, "env": env}
        taken = {item.get("name") for item in live_terminals(core)}
        if args.name and NAME.fullmatch(args.name) and args.name not in taken:
            params["name"] = args.name
        if parent:
            params.update(parent=parent, outlive_parent=True)
            parent_info = core.call("terminal.get", {"terminal": parent})
            parent_session = binding(parent_info)[1]
            if parent_session and "flakelab.parent-session" not in labels:
                labels["flakelab.parent-session"] = parent_session
        else:
            tab = "tab-" + uuid.uuid4().hex
            labels.update({"herdr.space": SPACE, "herdr.tab": tab})
            params["no_parent"] = True
        params["labels"] = labels
        try:
            result = core.call("terminal.run", params)
        except RpcError:
            # Herdr refuses some names our rules allow (an address's shape); a
            # name only helps addressing, so the terminal starts without one.
            if "name" not in params:
                raise
            del params["name"]
            result = core.call("terminal.run", params)
        address = result.get("address") or result["terminal"]["address"]
        if not parent:
            # The terminal runs from here on: a caller told it failed would start it again.
            try:
                name_tab(core, tab, args.title, address)
            except Exception as error:
                print(f"note: the tab of {address} keeps Herdr's own name: {error}", file=sys.stderr)
        print(address)


def mark(info):
    tool, sid = binding(info)
    if not sid:
        return ""
    return sid if tool == "codex" else f"{tool}:{sid}"


def display_name(info):
    labels = info.get("labels") or {}
    return labels.get("flakelab.name") or info.get("name") or info["address"]


def start_command(info):
    """What started the terminal, for --close: flakelab's labels, since the core
    replaces argv with its recovery shell after a loss (measured, hc 0.1.22)."""
    labels = info.get("labels") or {}
    if labels.get("flakelab.tool") and labels.get("flakelab.session"):
        return f"flakelab:{labels['flakelab.tool']}:{labels['flakelab.session']}"
    argv = info.get("argv") or []
    return argv[2] if len(argv) == 3 and argv[1] == "-c" else " ".join(argv)


def panes(_args):
    """pid US address US name US mark US parent US status US start command US session label
    (flakelab's terminals only): list-panes' counterpart."""
    with Core() as core:
        for info in live_terminals(core):
            status = (info.get("status") or {}).get("state", "")
            labels = info.get("labels") or {}
            owned = labels.get("flakelab.session", "") if labels.get("flakelab.tool") else "-"
            fields = [str(info.get("pid") or ""), info["address"], display_name(info), mark(info),
                      info.get("parent") or "", status, start_command(info), owned]
            print(US.join(field.replace(US, " ").replace("\n", " ") for field in fields))


def claude_panes(_args):
    """h<address> 0 claude <pid> <restore time> per terminal Herdr sees running Claude Code
    (claude-wake-parked); the restore time is flakelab.restored, empty when it has none."""
    with Core() as core:
        for info in live_terminals(core):
            if (info.get("status") or {}).get("app") == "claude-code" and info.get("pid"):
                restored = (info.get("labels") or {}).get("flakelab.restored", "")
                print(f"h{info['address']} 0 claude {info['pid']} {restored if restored.isdigit() else ''}".rstrip())


def windows(_args):
    """address US name US mark US 1 US start command: list-windows' counterpart for lanes."""
    with Core() as core:
        for info in live_terminals(core):
            fields = [info["address"], display_name(info), mark(info), "1", start_command(info)]
            print(US.join(field.replace(US, " ").replace("\n", " ") for field in fields))


def get(args):
    with Core() as core:
        print(json.dumps(core.call("terminal.get", {"terminal": args.terminal})))


def held(_args):
    """Saved Codex conversations awaiting deliberate release in this core."""
    with Core() as core:
        for info in live_terminals(core):
            if info.get("title") != "flakelab: restore held":
                continue
            tool, session = binding(info)
            if tool != "codex" or not session:
                continue
            labels = info.get("labels") or {}
            print(US.join((session, labels.get("flakelab.model", ""), labels.get("flakelab.effort", ""),
                           str(info.get("pid") or ""), info["address"], info.get("cwd") or "")))


def state(args):
    """The terminal's state, or "absent" once the core no longer knows it. An
    unreachable core is an error: it proves neither."""
    with Core() as core:
        try:
            info = core.call("terminal.get", {"terminal": args.terminal})
        except RpcError as error:
            if error.kind != "not_found":
                raise
            info = {"state": "absent"}
    print(info.get("state") or "unknown")


def read(args):
    with Core() as core:
        sys.stdout.write(core.call("terminal.read", {"terminal": args.terminal, "lines": args.lines})["text"])


def keys(args):
    with Core() as core:
        core.call("terminal.keys", {"terminal": args.terminal, "keys": args.keys})


def send(args):
    """Herdr's own send: it pastes the text, then presses Enter. Text only: an escape
    could end a bracketed paste early and the rest would arrive as keys."""
    text = sys.stdin.read().replace("\r\n", "\n")
    if any(unicodedata.category(char) == "Cc" and char not in "\n\t" for char in text):
        raise Refusal("a message may hold no control characters but newline and tab; nothing was sent")
    with Core() as core:
        params = {"terminal": args.terminal, "text": text}
        if args.only_if:
            params["if"] = args.only_if
        print(json.dumps(core.call("terminal.send", params)))


def label(args):
    """Set labels; with --owned TOOL only on a terminal flakelab started for that tool."""
    labels = dict(pair.split("=", 1) for pair in args.pairs)
    with Core() as core:
        if args.owned:
            info = core.call("terminal.get", {"terminal": args.terminal})
            previous = info.get("labels") or {}
            if info.get("state") != "live" or previous.get("flakelab.tool") != args.owned:
                return 1
            if ("flakelab.session" in labels and previous.get("flakelab.identity-source") == "native"
                    and labels["flakelab.session"] != previous.get("flakelab.session")):
                return 1  # Native resume hooks can precede the registry read by autosave.
        core.call("terminal.label", {"terminal": args.terminal, "labels": labels})


def record_identity(core, terminal, tool, session, *, prefix="", model=None, effort=None, expected_pid=None):
    """Record native identity on the terminal before a new title is displayed."""
    if session and not UUID.fullmatch(session):
        raise Refusal("invalid native conversation id")
    if prefix and not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{5,12}", prefix):
        raise Refusal("invalid native conversation prefix")
    info = core.call("terminal.get", {"terminal": terminal})
    previous = info.get("labels") or {}
    if (info.get("state") != "live" or previous.get("flakelab.tool") != tool
            or (expected_pid is not None and info.get("pid") != expected_pid)):
        raise Refusal("native terminal changed while recording its conversation")
    labels = {"flakelab.session": session, "flakelab.session-prefix": prefix,
              "flakelab.identity-pending": "true" if not session else "", "flakelab.identity-source": "native"}
    if previous.get("flakelab.session") != session:
        labels.update({"flakelab.model": "", "flakelab.effort": ""})
    if model is not None:
        labels["flakelab.model"] = model
    if effort is not None:
        labels["flakelab.effort"] = effort
    if any(previous.get(key, "") != value for key, value in labels.items()):
        core.call("terminal.label", {"terminal": terminal, "labels": labels})


def capture(_args):
    capture_payload(json.load(sys.stdin))


def capture_payload(payload):
    """Record verified native SessionStart/statusline metadata; preserve callback order."""
    terminal, socket = os.environ.get("HC_TERMINAL_ID"), os.environ.get("HC_TERMINAL_SOCKET")
    if not terminal or not socket:
        return False
    if not isinstance(payload, dict):
        raise Refusal("Claude supplied no native conversation metadata")
    session = payload.get("session_id")
    if not isinstance(session, str) or not UUID.fullmatch(session):
        raise Refusal("Claude supplied no native conversation id")
    from claude_control import current, hook_emitter
    from claude_selection import read as saved_selection
    with Core(socket, timeout=2) as core:
        directory = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "flakelab/herdr-identity"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = hashlib.sha256((core.id + "\0" + terminal).encode()).hexdigest()
        with (directory / (key + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            info = core.call("terminal.get", {"terminal": terminal})
            previous = info.get("labels") or {}
            session_start = (payload.get("hook_event_name") == "SessionStart"
                             and payload.get("source") in ("startup", "resume", "clear", "compact"))
            if session_start:
                hook_emitter(info)
            elif current(info)["session"] != session:
                raise Refusal("Claude changed conversation before its identity was recorded")
            elif previous.get("flakelab.session") not in (None, "", session):
                raise Refusal("Claude statusline belongs to a previous conversation")
            model, effort = payload.get("model"), payload.get("effort")
            if isinstance(model, dict):
                model = model.get("id")
            if isinstance(effort, dict):
                effort = effort.get("level")
            if "effort" in payload and effort is None and not session_start:
                effort = ""
            if session_start:
                if payload.get("source") == "clear" or previous.get("flakelab.session") == session:
                    # Native /clear keeps the current selection and omits it here.
                    known_model, known_effort = previous.get("flakelab.model"), previous.get("flakelab.effort")
                else:
                    known_model, known_effort = saved_selection(session)
                model = model if isinstance(model, str) else known_model
                effort = effort if isinstance(effort, str) else known_effort
            record_identity(core, terminal, "claude", session,
                            model=model if isinstance(model, str) else None,
                            effort=effort if isinstance(effort, str) else None,
                            expected_pid=info.get("pid"))
    return True


def kill(args):
    """End the terminal only while it still hosts that mark; 0 once it is gone."""
    with Core() as core:
        info = core.call("terminal.get", {"terminal": args.terminal})
        if info.get("state") == "live":
            if mark(info) != args.mark or (args.command and start_command(info) != args.command):
                raise Refusal(f"terminal {args.terminal} changed since it was judged; it stays")
            info = core.call("terminal.kill", {"terminal": args.terminal})
        try:
            core.call("terminal.rm", {"terminal": args.terminal})
        except Refusal:
            pass
        return 0 if info.get("state") != "live" else 1


def attach(args):
    with Core() as core:
        info = core.call("terminal.get", {"terminal": args.terminal})
        if info.get("state") != "live":
            raise Refusal(f"terminal {args.terminal} is not live")
        socket = core.socket
    os.execvpe("hc", ["hc", "attach", args.terminal], {**os.environ, "HC_SOCKET": socket})


def where(args):
    """The terminal a new worker would go under (empty: a lead)."""
    with Core() as core:
        print(caller(core, args.parent) or "")


def codex_current_selection(sid):
    """Read configured settings without loading or resuming the conversation."""
    from codex_threads import Deadline, Refusal as CodexRefusal, Server, read
    server = None
    try:
        server = Server(deadline=Deadline(2))
        thread = read(server, sid)
        if isinstance(thread.get("model"), str) and thread["model"]:
            return thread["model"], thread.get("reasoningEffort") or ""
    except (OSError, ValueError, CodexRefusal):
        pass
    finally:
        if server:
            server.close()
    return None


def codex_selection(sid, saved=None):
    """Current native settings, then observed settings, then the last saved turn."""
    current = codex_current_selection(sid)
    if current is not None:
        return current
    if saved is not None and saved[0]:
        return saved
    path, found = codex_rollout(sid)
    if not path or found != sid:
        return "", ""
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 4 * 1024 * 1024))
        lines = stream.read().splitlines()
    for line in reversed(lines):
        if b'"turn_context"' not in line:
            continue
        try:
            payload = json.loads(line).get("payload") or {}
        except ValueError:
            continue
        return payload.get("model") or "", payload.get("effort") or ""
    return "", ""


def selection(args):
    print(US.join(codex_selection(args.session)))


NO_BINDING = 3


def recover(_args):
    """tool US session US model US effort for this terminal's binding. Exit 3 when it
    holds none (a plain shell); 1 with the error when Herdr cannot tell."""
    tid, socket = os.environ.get("HC_TERMINAL_ID"), os.environ.get("HC_TERMINAL_SOCKET")
    if not tid or not socket:
        return NO_BINDING
    with Core(socket) as core:
        info = core.call("terminal.get", {"terminal": tid})
    tool, sid = binding(info)
    labels = info.get("labels") or {}
    if tool == "codex" and (labels.get("flakelab.session-prefix") or labels.get("flakelab.identity-pending")) and not sid:
        raise Refusal("the last Codex title does not resolve to one saved conversation")
    if tool not in ("claude", "codex") or not UUID.fullmatch(sid):
        return NO_BINDING
    model, effort = labels.get("flakelab.model", ""), labels.get("flakelab.effort", "")
    if tool == "codex":
        saved = (model, effort) if labels.get("flakelab.identity-source") == "native" else None
        native = codex_selection(sid, saved)
        if native[0]:
            model, effort = native
    if labels.get("flakelab.session-prefix"):
        # A restore can hold before the native client publishes another title.
        with Core(socket) as core:
            record_identity(core, tid, tool, sid, model=model, effort=effort, expected_pid=info.get("pid"))
    print(US.join([tool, sid, model, effort]))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("run")
    p.add_argument("--tool", required=True)
    p.add_argument("--cwd", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--name")
    p.add_argument("--session")
    p.add_argument("--model")
    p.add_argument("--effort")
    p.add_argument("--parent")
    p.add_argument("--lead", action="store_true")
    p.add_argument("--reuse", action="store_true")
    p.add_argument("--set", action="append", default=[])
    p.add_argument("--env", action="append", default=[])
    p.add_argument("argv", nargs="+")
    sub.add_parser("panes")
    sub.add_parser("claude-panes")
    sub.add_parser("windows")
    sub.add_parser("held")
    for name in ("get", "state", "attach"):
        sub.add_parser(name).add_argument("terminal")
    p = sub.add_parser("read")
    p.add_argument("terminal")
    p.add_argument("--lines", type=int, default=0)
    p = sub.add_parser("keys")
    p.add_argument("terminal")
    p.add_argument("keys", nargs="+")
    p = sub.add_parser("send")
    p.add_argument("terminal")
    p.add_argument("--if", dest="only_if", choices=("idle", "working"))
    p = sub.add_parser("label")
    p.add_argument("terminal")
    p.add_argument("pairs", nargs="+")
    p.add_argument("--owned")
    p = sub.add_parser("kill")
    p.add_argument("terminal")
    p.add_argument("mark")
    p.add_argument("--command")
    p = sub.add_parser("where")
    p.add_argument("--parent")
    sub.add_parser("recover")
    sub.add_parser("capture")
    sub.add_parser("selection").add_argument("session")
    args = parser.parse_args(argv)
    return globals()[args.action.replace("-", "_")](args) or 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refusal, OSError, ValueError, KeyError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
