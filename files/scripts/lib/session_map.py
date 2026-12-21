#!/usr/bin/env python3
"""Who started which agent session, and a read-only map of every running one.

caller() names the agent conversation a `flakelab sessions --start` or `--send` runs under:
the nearest Claude Code, Codex or agy process among its ancestors, with the conversation id
that tool gives its shell (CLAUDE_CODE_SESSION_ID, CODEX_THREAD_ID, ANTIGRAVITY_CONVERSATION_ID)
or, for Claude Code, its session registry. build() joins a tmux host's window marks and
delivery counts, the agent processes in /proc and, where Herdr hosts the sessions, the Herdr
save and the Herdr core's terminals into nodes and edges. It writes nothing: no save, no core
state, no tmux option.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# The variable each tool sets in the shell it runs commands in: the calling conversation's id.
SHELL_IDS = {"claude": "CLAUDE_CODE_SESSION_ID", "codex": "CODEX_THREAD_ID", "agy": "ANTIGRAVITY_CONVERSATION_ID"}
# agy's subcommands that are not a conversation (agy --help, 1.5.25).
AGY_TOOLS = {"acp", "agent", "agents", "changelog", "conversations", "help", "install", "mcp", "mic-serve",
             "models", "plugin", "plugins", "remote-control", "update", "usage"}
# Claude's registry status and agy_lane's Herdr state, as Herdr names an agent's state.
CLAUDE_STATUS = {"busy": "working", "waiting": "blocked", "idle": "idle", "shell": "idle"}
AGY_STATUS = {"working": "working", "idle": "idle", "waiting_for_approval": "blocked", "waiting_for_input": "blocked"}
AGY_HELD = re.compile(r"/antigravity-cli/presence/(" + UUID.pattern + r")\.lock$")
APPS = {"claude-code": "claude", "claude": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy"}
TMUX_FIELDS = ("#{pane_pid}\x1f#{session_name}\x1f#{window_name}\x1f#{@flakelab_session}\x1f#{@flakelab_caller}"
               "\x1f#{@flakelab_messages}")


def proc_root():
    return Path(os.environ.get("FLAKELAB_PROC_ROOT", "/proc"))


def home_dir():
    return Path(os.environ.get("HOME") or Path.home())


class Procs:
    """Reads of /proc, each at most once."""

    def __init__(self, root=None):
        self.root = root or proc_root()
        self.stats = {}
        # Claude's registry folders (claude_registry), listed once per map.
        self.registries = None

    def stat(self, pid):
        if pid not in self.stats:
            try:
                text = (self.root / str(pid) / "stat").read_text()
                # Fields after the ")" that closes the command name, which may hold spaces.
                self.stats[pid] = text.rsplit(")", 1)[1].split()
            except (OSError, IndexError):
                self.stats[pid] = None
        return self.stats[pid]

    def ppid(self, pid):
        fields = self.stat(pid)
        return int(fields[1]) if fields else None

    def start(self, pid):
        """The process's start in clock ticks since boot: with the pid, one process instance."""
        fields = self.stat(pid)
        return int(fields[19]) if fields and len(fields) > 19 else None

    def read(self, pid, name):
        try:
            return (self.root / str(pid) / name).read_text()
        except OSError:
            return None

    def link(self, pid, name):
        try:
            return os.readlink(self.root / str(pid) / name).removesuffix(" (deleted)")
        except OSError:
            return None

    def argv(self, pid):
        raw = self.read(pid, "cmdline")
        return raw.rstrip("\0").split("\0") if raw else []

    def fds(self, pid):
        try:
            names = os.listdir(self.root / str(pid) / "fd")
        except OSError:
            return []
        return [target for target in (self.link(pid, "fd/" + name) for name in names) if target]

    def ancestors(self, pid):
        """Parent, grandparent, ...; bounded, because a /proc that lies about ppid must not loop."""
        for _ in range(64):
            pid = self.ppid(pid)
            if not pid or pid <= 1:
                return
            yield pid

    def pids(self):
        try:
            return sorted(int(name) for name in os.listdir(self.root) if name.isdigit())
        except OSError:
            return []

    def tool(self, pid):
        """claude, codex or agy for that tool's own process, else None."""
        comm = (self.read(pid, "comm") or "").strip()
        exe = self.link(pid, "exe") or ""
        name = Path(exe).name
        if comm == "claude" or name == "claude" or "/claude/versions/" in exe:
            return "claude"
        if comm == "codex" or name == "codex":
            return "codex"
        if comm == "agy" or name == "agy":
            return "agy"
        return None


def claude_registry(pid, home, procs=None):
    """A Claude process's registry row (<config>/sessions/<pid>.json), in the default config folder or
    any other registry a Claude of this user writes to (lib/claude_inbox.py registry_dirs: a chosen
    profile, a live Claude's own profile, tycswap's stores), so a session claude-sessions sees the map
    sees too. Only a row of this user that names this pid and, with procs, this process's start where
    the row records one: a recycled pid's stale row names no one."""
    dirs = procs.registries if procs is not None else None
    if dirs is None:
        try:
            import claude_inbox
            dirs = list(dict.fromkeys(Path(d) for d in claude_inbox.registry_dirs(home)))
        except (ImportError, OSError):
            dirs = [home / ".claude/sessions"]
        if procs is not None:
            procs.registries = dirs
    for directory in dirs:
        path = directory / f"{pid}.json"
        try:
            if path.stat().st_uid != os.getuid():
                continue
            value = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(value, dict) or ("pid" in value and str(value["pid"]) != str(pid)):
            continue
        if procs is not None and "procStart" in value and str(value["procStart"]) != str(procs.start(int(pid))):
            continue
        return value
    return {}


def exact(value):
    return value if isinstance(value, str) and UUID.fullmatch(value) else None


def caller(environ=None, pid=None, procs=None, home=None):
    """The agent conversation this process runs under, or None for a person's own shell.

    {tool, session, pid, start, terminal}: tool and pid of the nearest agent ancestor, its
    conversation id when known, its process start (with the pid, one process instance), and
    the Herdr terminal the call ran in. agy and Codex run commands from a process that can host
    several conversations, so only the variable they set names the one that called.
    """
    environ = os.environ if environ is None else environ
    procs = procs or Procs()
    home = home or home_dir()
    found = next(((procs.tool(p), p) for p in procs.ancestors(os.getpid() if pid is None else pid)
                  if procs.tool(p)), None)
    if found:
        tool, agent = found
        session = exact(environ.get(SHELL_IDS[tool]))
        if not session and tool == "claude":
            session = exact(claude_registry(agent, home, procs).get("sessionId"))
    else:
        # No agent among the ancestors (a detached start): only an unambiguous variable counts.
        named = [(tool, exact(environ.get(name))) for tool, name in SHELL_IDS.items() if exact(environ.get(name))]
        if len(named) != 1:
            return None
        (tool, session), agent = named[0], None
    return {"tool": tool, "session": session, "pid": agent,
            "start": procs.start(agent) if agent else None,
            # A Herdr terminal only where Herdr hosts the sessions: a shell that outlived it keeps a stale one.
            "terminal": (environ.get("HC_TERMINAL_ID") or None)
            if environ.get("FLAKELAB_SESSIONS_BACKEND") == "herdr" else None}




# ---------------------------------------------------------------------------
# The map.

def read_store(path):
    """The Herdr save's rows, read without its lock: the map never writes or waits on it."""
    if not path:
        return {}, None
    try:
        value = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as error:
        return {}, f"Herdr save unreadable: {error}"
    rows = value.get("sessions") if isinstance(value, dict) else None
    return (rows, None) if isinstance(rows, dict) else ({}, "Herdr save has no sessions")


def herdr_terminals(core_factory):
    if core_factory is None:
        return [], "absent"
    try:
        with core_factory() as core:
            return core.call("terminal.list", {}).get("terminals", []), "ok"
    except Exception as error:  # A missing or stopped core: the map shows what it can.
        return [], f"unreachable: {error}"


def recorded(value):
    """A recorded caller or sender as the map reads it; None for a value that is no record."""
    if not isinstance(value, dict):
        return None

    fixed = {"tool": lambda item: item if isinstance(item, str) else None, "session": exact,
             "pid": lambda item: item if isinstance(item, int) and not isinstance(item, bool) else None}
    fixed["start"] = fixed["pid"]
    return {key: fixed[key](item) if key in fixed else item for key, item in value.items()}


def ledger(value):
    """A delivery ledger's senders; an entry that is no record is passed over."""
    if not isinstance(value, dict):
        return {}
    return {key: sender for key, item in value.items() if (sender := recorded(item))}


def marked(mark):
    """(tool, conversation) a tmux window's @flakelab_session names: claude:<id>, agy:<id>, a Codex
    lane's bare id; the conversation is None for one still unnamed (agy:, codex:) and the tool too for
    a window flakelab did not mark."""
    for tool in ("claude", "agy", "codex"):
        if mark.startswith(tool + ":"):
            return tool, exact(mark[len(tool) + 1:])
    return ("codex", mark) if exact(mark) else (None, None)


def tmux_panes(run=subprocess.run):
    """pane pid -> {session, window, mark, caller, messages} of every tmux pane; empty without a server.

    A view (`flakelab sessions --attach`/`--open`: a session grouped with the agents session) lists the
    same panes under its own name: the agents session's row is the one kept."""
    if not shutil.which("tmux"):
        return {}
    try:
        out = run(["tmux", "list-panes", "-a", "-F", TMUX_FIELDS], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    agents = os.environ.get("FLAKELAB_TMUX_SESSION", "agents")
    panes = {}
    for line in out.stdout.splitlines() if out.returncode == 0 else []:
        pid, session, window, mark, called, messages = (line.split("\x1f") + [""] * 6)[:6]
        if not pid.isdigit():
            continue
        if int(pid) in panes and (panes[int(pid)]["session"] == agents or session != agents):
            continue
        try:
            called = json.loads(called) if called else None
        except ValueError:
            called = None
        try:
            messages = json.loads(messages) if messages else {}
        except ValueError:
            messages = {}
        panes[int(pid)] = {"session": session, "window": window, "mark": mark, "caller": recorded(called),
                           "messages": ledger(messages)}
    return panes


def agy_titles(home):
    try:
        value = json.loads((home / ".gemini/antigravity-cli/cache/conversation_metadata.json").read_text())
        return {key: (item.get("summary") or {}).get("Title") for key, item in value.get("conversations", {}).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def agy_session(procs, pid):
    """The conversation a running agy holds: its presence lock.

    Not an open database: a starting agy reads up to ten other conversations' databases before
    it holds its own lock (agy 1.5.30: 0.65 to 0.9 s after its start, its lock at 3.1 s). Not its
    argv: `--conversation` with an id agy lacks starts a fresh conversation, and a new one gets
    its id at its first message. Its crash log names another uuid.
    """
    held = {match[1] for target in procs.fds(pid) if (match := AGY_HELD.search(target))}
    # Two presence locks name no one conversation.
    return next(iter(held)) if len(held) == 1 else None


def agy_status(session, pid, procs, term=None):
    """Turn state of a running agy process via agy_lane, mapped to Herdr's status names (None when unknown)."""
    import agy_lane
    observed = agy_lane.turn(session, pid, procs) if session else {"state": "starting"}
    state = agy_lane.herdr_state(observed, term) if term is not None else observed["state"]
    return AGY_STATUS.get(state)


def agent_processes(procs, home):
    """{tool, pid, session, cwd, start, name, status} of each running conversation's own process."""
    found = []
    titles = None
    for pid in procs.pids():
        tool = procs.tool(pid)
        if not tool:
            continue
        argv = procs.argv(pid)
        session, name, status = None, None, None
        if tool == "claude":
            if argv[1:2] == ["daemon"]:
                continue
            registry = claude_registry(pid, home, procs)
            session = exact(registry.get("sessionId"))
            name, status = registry.get("name"), CLAUDE_STATUS.get(registry.get("status"))
            if not session:
                held = {m for t in procs.fds(pid) if t.endswith(".jsonl") for m in UUID.findall(t)}
                session = held.pop() if len(held) == 1 else None
            if not session:
                continue  # A helper or a starting process: nothing to show or join yet.
        elif tool == "codex":
            if "app-server" in argv[1:3]:
                continue  # The shared server hosts many conversations; its clients name theirs.
            after = argv[argv.index("resume") + 1:argv.index("resume") + 2] if "resume" in argv else []
            session = exact(after[0]) if after else None
            if not session:
                held = [m for t in procs.fds(pid) if Path(t).name.startswith("rollout-") for m in UUID.findall(t)]
                session = held[0] if len(held) == 1 else None
        else:
            if argv[1:2] and argv[1] in AGY_TOOLS:
                continue
            session = agy_session(procs, pid)
            if session:
                titles = agy_titles(home) if titles is None else titles
                name = titles.get(session)
                status = agy_status(session, pid, procs)
        found.append({"tool": tool, "pid": pid, "session": session, "cwd": procs.link(pid, "cwd"),
                      "start": procs.start(pid), "name": name, "status": status})
    return found


def boot_time(procs):
    try:
        for line in (procs.root / "stat").read_text().splitlines():
            if line.startswith("btime "):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


class Graph:
    def __init__(self):
        self.nodes = {}
        self.by_session = {}
        self.by_terminal = {}
        self.by_pid = {}
        self.edges = []

    def add(self, node):
        self.nodes[node["id"]] = node
        self.index(node)
        return node

    def index(self, node):
        if node.get("tool") and node.get("session"):
            self.by_session.setdefault(f"{node['tool']}:{node['session']}", node["id"])
        if (node.get("host") or {}).get("terminal"):
            self.by_terminal.setdefault(node["host"]["terminal"], node["id"])
        if node.get("pid"):
            self.by_pid.setdefault(node["pid"], node["id"])

    def find(self, who):
        """The node of a recorded caller or sender: by conversation, else by process instance."""
        if not who:
            return None
        if who.get("session") and f"{who.get('tool')}:{who['session']}" in self.by_session:
            return self.by_session[f"{who['tool']}:{who['session']}"]
        node = self.by_pid.get(who.get("pid"))
        if node and (who.get("start") is None or self.nodes[node].get("start") in (None, who["start"])):
            return node
        return None

    def placeholder(self, who, name=None):
        """A starter or sender that no longer runs (or never ran where this box can see it)."""
        ident = (f"{who['tool']}:{who['session']}" if who.get("session")
                 else f"pid:{who.get('pid')}:{who.get('start')}")
        if ident not in self.nodes:
            short = (who.get("session") or str(who.get("pid") or "?"))[:8]
            self.add({"id": ident, "tool": who.get("tool"), "session": who.get("session"),
                      "name": name or f"{who.get('tool') or 'agent'} {short}", "status": "ended", "running": False,
                      "host": None, "pid": None})
        return ident


def terminal_status(term):
    status = term.get("status")
    if isinstance(status, dict):
        return status.get("state"), status.get("app"), status.get("msg")
    return (status if isinstance(status, str) else None), None, None


def helpers_of(term):
    records = term.get("records")
    if not isinstance(records, dict):
        return []
    return [{"id": key, "title": value.get("title"), "status": value.get("state")}
            for key, value in records.items() if isinstance(value, dict)]


def pane_agent(found, pane_pid, pane, procs):
    """found, with owns=True when the window's starter and delivery ledger are its own: the agent whose
    tool and conversation the window's mark names, or for a mark still unnamed (agy:, codex:, none) the
    pane's own agent, never one another agent in the pane ran. A Codex client of the shared server
    holds no rollout and can switch conversations: its window's mark names the one it shows
    (claude-sessions keeps it on that), so the pane's own Codex is that conversation."""
    tool, session = marked(pane.get("mark") or "")
    # The pane's own agent: the pane process itself, or one with no other agent from the pane down to it.
    above = []
    if found["pid"] != pane_pid:
        for pid in procs.ancestors(found["pid"]):
            above.append(pid)
            if pid == pane_pid:
                break
    own = not any(procs.tool(pid) for pid in above)
    if own and tool == "codex" == found["tool"] and session:
        found = {**found, "session": session}
    if session:
        return {**found, "owns": (found["tool"], found["session"]) == (tool, session)}
    return {**found, "owns": own and tool in (None, found["tool"])}


def build(store_rows, terminals, procs, home, panes=None, now=None):
    graph = Graph()
    panes = panes or {}
    btime = boot_time(procs)
    ticks = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100

    def started(start):
        return round(btime + start / ticks) if btime is not None and start is not None else None

    rows = {key: row for key, row in store_rows.items() if isinstance(row, dict)}
    live_terms = {term["address"]: term for term in terminals if term.get("state") == "live" and term.get("address")}
    term_by_record = {term.get("labels", {}).get("flakelab.record"): term for term in live_terms.values()
                      if term.get("labels", {}).get("flakelab.record")}
    # Herdr save: every open conversation.
    for key, row in rows.items():
        if not row.get("open"):
            continue
        term = term_by_record.get(key) or live_terms.get(row.get("terminal"))
        state, app, message = terminal_status(term) if term else (None, None, None)
        graph.add({"id": f"{row.get('tool')}:{row['session']}" if row.get("session") else f"record:{key}",
                   "tool": row.get("tool"), "session": row.get("session"), "name": row.get("name"),
                   "status": state or ("idle" if term else "saved"), "message": message, "running": bool(term),
                   "host": {"kind": "herdr", "terminal": term["address"],
                            "where": term.get("labels", {}).get("where")} if term else None,
                   "pid": None, "cwd": row.get("cwd"), "started": round(row["created"]) if row.get("created") else None,
                   "record": key, "model": row.get("model"), "effort": row.get("effort"),
                   "helpers": helpers_of(term) if term else [], "caller": recorded(row.get("caller")),
                   "parent_record": row.get("parent_key"), "messages": ledger(row.get("messages"))})
    # Herdr terminals whose program reports an agent status, flakelab's or not.
    for address, term in live_terms.items():
        if address in graph.by_terminal:
            continue
        state, app, message = terminal_status(term)
        if not app:
            continue
        labels = term.get("labels", {})
        session = exact(labels.get("flakelab.session")) or next(iter(UUID.findall(term.get("title") or "")), None)
        graph.add({"id": f"herdr:{address}", "tool": APPS.get(app, app), "session": session,
                   "name": term.get("name") or term.get("title") or address, "status": state, "message": message,
                   "running": True, "host": {"kind": "herdr", "terminal": address, "where": labels.get("where")},
                   "pid": None, "cwd": term.get("cwd"),
                   "started": round(term["created_ms"] / 1000) if term.get("created_ms") else None,
                   "helpers": helpers_of(term), "parent_terminal": term.get("parent")})
    # Processes: the agents outside Herdr, and the process behind each Herdr node.
    term_pids = {}
    for address, term in live_terms.items():
        for pid in (term.get("pid"), (term.get("foreground") or {}).get("pid")):
            if pid:
                term_pids[pid] = address
    for found in agent_processes(procs, home):
        host, tmux_caller, tmux_messages, parent_process = None, None, {}, None
        # The process itself first: a pane that execs its agent (a Claude window) has that agent as its pid.
        for ancestor in (found["pid"], *procs.ancestors(found["pid"])):
            if ancestor != found["pid"] and not parent_process and procs.tool(ancestor):
                # An agent another agent ran (`claude -p`, `codex exec`): its own node, under that one.
                parent_process = {"pid": ancestor, "start": procs.start(ancestor)}
            if ancestor in term_pids:
                host = {"kind": "herdr", "terminal": term_pids[ancestor],
                        "where": live_terms[term_pids[ancestor]].get("labels", {}).get("where")}
                break
            if ancestor in panes:
                pane = panes[ancestor]
                host = {"kind": "tmux", "session": pane["session"], "window": pane["window"]}
                found = pane_agent(found, ancestor, pane, procs)
                if found.pop("owns", False):
                    tmux_caller, tmux_messages = pane["caller"], pane.get("messages") or {}
                break
            comm = (procs.read(ancestor, "comm") or "").strip()
            if comm.startswith("Relay("):
                host = {"kind": "windows"}  # A WSL shell opened from Windows, e.g. Windows Terminal.
                break
        if (host or {}).get("kind") != "tmux":
            parent_process = None  # Herdr draws its own (parent_terminal); elsewhere none is recorded.
        key = f"{found['tool']}:{found['session']}" if found["session"] else None
        ident = graph.by_session.get(key) if key else None
        spawner = None
        if not ident and host and host.get("terminal") in graph.by_terminal:
            other = graph.nodes[graph.by_terminal[host["terminal"]]]
            if found["session"] and other.get("session") not in (None, found["session"]):
                # An agent the terminal's own agent ran (`claude -p`, `codex exec`): its own node, under it.
                spawner = host["terminal"]
            else:
                ident = other["id"]
        term = live_terms.get(host["terminal"]) if host and host.get("terminal") and not spawner else None
        status = (agy_status(found["session"], found["pid"], procs, term)
                  if found["tool"] == "agy" and term is not None else found["status"])
        if ident:
            node = graph.nodes[ident]
            if not node.get("pid"):  # The first process found is the conversation's own.
                node.update(pid=found["pid"], start=found["start"])
            for field in ("session", "cwd"):
                node[field] = node.get(field) or found[field]
            if (found["tool"] == "agy" and term is not None and status) or (node.get("status") in (None, "saved") and status):
                node["status"] = status
            node["name"] = node.get("name") or found["name"]
            graph.index(node)
            continue
        graph.add({"id": key or f"pid:{found['pid']}:{found['start']}", "tool": found["tool"],
                   "session": found["session"], "name": found["name"] or f"{found['tool']} {found['pid']}",
                   "status": status or "unknown", "running": True,
                   "host": host or {"kind": "terminal"}, "pid": found["pid"], "start": found["start"],
                   "cwd": found["cwd"], "started": started(found["start"]), "caller": tmux_caller,
                   "parent_terminal": spawner, "parent_process": parent_process, "messages": tmux_messages})
    # Edges: who started which (one starter per session), then who sent to whom.
    started_by = {}
    for ident, node in list(graph.nodes.items()):
        source = graph.find(node.get("caller"))
        if not source and node.get("parent_record"):
            parent = rows.get(node["parent_record"]) or {}
            source = graph.by_session.get(f"{parent.get('tool')}:{parent.get('session')}") or next(
                (other for other, item in graph.nodes.items() if item.get("record") == node["parent_record"]), None)
            if not source and parent:
                source = graph.placeholder({"tool": parent.get("tool"), "session": parent.get("session")},
                                           parent.get("name"))
        if not source and node.get("parent_terminal"):
            source = graph.by_terminal.get(node["parent_terminal"])
        if not source and node.get("parent_process"):
            source = graph.find(node["parent_process"])
        if not source and node.get("caller"):
            source = graph.placeholder(node["caller"])
        if source and source != ident:
            started_by[ident] = source
    kept = {}
    for ident, source in started_by.items():
        # An edge that would close a loop (two records naming each other) is left out.
        step, hops = source, 0
        while step in kept and step != ident and hops < len(kept):
            step, hops = kept[step], hops + 1
        if step == ident:
            continue
        kept[ident] = source
        graph.edges.append({"from": source, "to": ident, "kind": "started"})
    for ident, node in list(graph.nodes.items()):
        for sent in (node.get("messages") or {}).values():
            source = graph.find(sent) or graph.placeholder(sent)
            if source != ident:
                graph.edges.append({"from": source, "to": ident, "kind": "message", "count": sent.get("count", 0),
                                    "steer": sent.get("steer", 0), "last": sent.get("last")})
    drop = ("caller", "parent_record", "parent_terminal", "parent_process", "messages", "start")
    nodes = [{key: value for key, value in node.items() if key not in drop} for node in graph.nodes.values()]
    return {"version": 1, "generated": round(now if now is not None else time.time()), "nodes": nodes,
            "edges": graph.edges}


def store_file():
    """The Herdr save this box's sessions use; None where it cannot be named."""
    try:
        import herdr_sessions
        return herdr_sessions.state_path()
    except Exception:
        return None


def herdr_host():
    """Herdr's save and core, only on a box whose sessions Herdr hosts (FLAKELAB_SESSIONS_BACKEND=herdr):
    the tmux host never imports a Herdr module."""
    if os.environ.get("FLAKELAB_SESSIONS_BACKEND") != "herdr":
        return {}, None, [], "off"
    try:
        from herdr_core import Core
    except ImportError as error:
        return {}, f"Herdr modules unavailable: {error}", [], "absent"
    rows, note = read_store(store_file())
    terminals, herdr = herdr_terminals(Core)
    return rows, note, terminals, herdr


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["caller"]:
        print(json.dumps(caller()))
        return 0
    if any(word not in ("--json",) for word in argv):
        print("usage: flakelab sessions --map [--json]", file=sys.stderr)
        return 2
    rows, note, terminals, herdr = herdr_host()
    result = build(rows, terminals, Procs(), home_dir(), tmux_panes())
    result["herdr"] = herdr
    if note:
        result["notes"] = [note]
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
