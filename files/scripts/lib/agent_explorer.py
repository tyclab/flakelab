#!/usr/bin/env python3
"""Build the agent dependency explorer payload and optional standalone HTML file.

Reads the session map, Claude Code session files, and Antigravity (agy)
transcripts read-only. Stdlib only, byte-deterministic for fixed input and --now.
"""

import argparse
import calendar
import contextvars
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

LANE_DIR = Path(__file__).resolve().parent.parent
# The page `flakelab web` serves (files/config/web, FLAKELAB_WEB_STATIC as web.py reads it): its empty
# data element, which the page fills from the API, and its script tag take the snapshot and the app.
WEB_DIR = Path(os.environ.get("FLAKELAB_WEB_STATIC") or LANE_DIR.parent / "config" / "web")
DATA_TAG = '<script id="agents-data" type="application/json" data-api="/api/agents"></script>'
APP_TAG = '<script src="/agents.js"></script>'
_CACHE = contextvars.ContextVar("_agent_explorer_cache", default=None)
AGY_EDIT_TOOLS = {
    "write_file": "Path",
    "edit_file": "Path",
    "write_to_file": "TargetFile",
    "replace_file_content": "TargetFile",
    "multi_replace_file_content": "TargetFile",
}
AGY_SUBAGENT_RE = re.compile(r'"conversationId"\s*:\s*"([0-9a-fA-F-]{8,})"')


class ExplorerCache:
    """In-memory file parse cache keyed by (kind, path, mtime_ns, size)."""

    def __init__(self):
        self.entries = {}

    def get_or_load(self, kind, path, loader):
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = (kind, str(path), st.st_mtime_ns, st.st_size)
        ctx = _CACHE.get()
        if ctx is not None:
            ctx.add(key)
        if key in self.entries:
            return self.entries[key]
        value = loader(st.st_size)
        self.entries[key] = value
        return value

    def prune(self, touched):
        stale = [k for k in self.entries if k not in touched]
        for k in stale:
            del self.entries[k]

RUNNING, DONE, ATTN, KILLED, FAILED = "running", "done", "attention", "killed", "failed"
ROLLUP = (RUNNING, FAILED, KILLED, ATTN)  # first present wins, else done
FAULTS = (KILLED, FAILED)

WT_PREFIXES = {"feat", "fix", "docs", "chore", "refactor", "test", "ci", "perf", "build"}
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
VERDICT_RE = re.compile(r"^[A-Z][A-Z_]{2,19}$")
ROLE_RE = re.compile(r"^[a-z][a-z-]{1,15}$")
EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
SCRUB_RE = re.compile(
    r"glpat-[\w-]*|github_pat_\w*|ghp_\w*|sk-ant-[\w-]*|hvs\.[\w-]*|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*KEY.*"
    r"|(?i:password|passwd|token|secret)\s*[:=]\s*\S{8,}",
    re.S,
)
NOTE_RE = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
TAG_RES = {t: re.compile(r"<%s>([^<]*)</%s>" % (t, t)) for t in ("task-id", "tool-use-id", "status")}
BODY_RE = re.compile(r"<(?:summary|event|result|note|usage|diagnostics)>")

EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
CALL_TOOLS = {"Workflow", "TaskStop", "SendMessage"}
NOTE_STATUS = {"completed": DONE, "failed": FAILED, "killed": KILLED, "stopped": KILLED}


# ---------------------------------------------------------------- helpers

def scrub(text):
    return SCRUB_RE.sub("[redacted]", text)


def scrub_all(obj):
    """Scrub every string (keys included) of the output structure."""
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, list):
        return [scrub_all(v) for v in obj]
    if isinstance(obj, dict):
        return {scrub(k): scrub_all(v) for k, v in obj.items()}
    return obj


def nkey(value):
    """None-safe sort key: None sorts last."""
    return (value is None, value if value is not None else 0)


def iso_ms(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return calendar.timegm(dt.timetuple()) * 1000 + dt.microsecond // 1000


def as_int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def as_str(value):
    return value if isinstance(value, str) and value else None


def loads(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def file_size(path):
    try:
        return os.stat(path).st_size
    except OSError:
        return None


def load_json_file(path):
    """Read a JSON file up to its size at discovery; None when unreadable or partial."""
    def _load(size):
        try:
            with open(path, "rb") as fh:
                raw = fh.read(size)
        except OSError:
            return None
        return loads(raw)

    cache = _ACTIVE_CACHE.get()
    if cache is not None:
        return cache.get_or_load("json", path, _load)
    size = file_size(path)
    return _load(size) if size is not None else None


_ACTIVE_CACHE = contextvars.ContextVar("_agent_explorer_active_cache", default=None)


def read_lines(path, size):
    """Yield complete lines up to the file size seen at discovery; drop a partial last line."""
    try:
        fh = open(path, "rb")
    except OSError:
        return
    with fh:
        pos = 0
        for line in fh:
            pos += len(line)
            if pos > size or not line.endswith(b"\n"):
                return
            yield line


def note_header(block):
    """The id/status part of a task-notification, before free text (summary, event, result) can start."""
    m = BODY_RE.search(block)
    return block[:m.start()] if m else block


def first_tag(header, tag):
    m = TAG_RES[tag].search(header)
    return m.group(1).strip() if m else None


def norm_desc(text):
    return " ".join(text.lower().split()) if isinstance(text, str) and text.strip() else None


def strip_origin(branch):
    if not isinstance(branch, str):
        return None
    branch = branch.strip()
    return branch[len("origin/"):] if branch.startswith("origin/") else branch or None


def is_branch_ref(branch):
    return bool(branch) and branch not in ("main", "master") and not SHA_RE.match(branch)


def rollup(statuses):
    present = set(statuses)
    for st in ROLLUP:
        if st in present:
            return st
    return DONE


# ---------------------------------------------------------------- paths

def tilde(path, home):
    if path == home or path.startswith(home + "/"):
        return "~" + path[len(home):]
    return path


AGENT_WT_RE = re.compile(r"^(.*)/\.claude/worktrees/agent-[^/]+$")


class PathRules:
    """File identity (repo, relpath) from known worktree roots, repos and groups; never probes the filesystem.

    Roots are every run args.worktree and meta worktreePath of the build (longest prefix wins).
    Known repos come from roots shaped ~/git/worktrees/<repo>/<prefix>/<name> and from pr-link
    prRepository values; known groups from the group part of prRepository.
    """

    def __init__(self, home, roots=(), pr_repos=()):
        self.home = os.path.normpath(str(home))
        self.groups = {r.split("/")[0] for r in pr_repos if "/" in r}
        self.repos = {r.rsplit("/", 1)[-1] for r in pr_repos}
        clean = {os.path.normpath(r) for r in roots if isinstance(r, str) and r.startswith("/")}
        base = self.home + "/git/worktrees/"
        for r in clean:
            segs = r[len(base):].split("/") if r.startswith(base) else []
            if len(segs) == 3 and segs[1] in WT_PREFIXES and segs[0] != "_lanes":
                self.repos.add(segs[0])
        self.roots = sorted(((r, self._root_repo(r)) for r in clean), key=lambda t: (-len(t[0]), t[0]))
        self.root_repo = dict(self.roots)

    def _root_repo(self, root):
        m = AGENT_WT_RE.match(root)
        if m:
            return os.path.basename(m.group(1))
        k = self._pattern(root + "/x")
        return k[0] if k else tilde(root, self.home)

    def _pattern(self, p):
        base = self.home + "/git/worktrees/"
        if p.startswith(base):
            segs = p[len(base):].split("/")
            if segs[0] == "_lanes" and len(segs) >= 3:
                return ("_lanes/" + segs[1], "/".join(segs[2:]))
            if segs[0] in self.repos and len(segs) >= 4 and segs[1] in WT_PREFIXES:
                return (segs[0], "/".join(segs[3:]))
            if segs[0] in self.repos and len(segs) >= 3:
                return (segs[0], "/".join(segs[2:]))
            if len(segs) >= 2 and segs[0]:
                return (segs[0], "/".join(segs[1:]))  # flat worktree
            return None
        base = self.home + "/git/"
        if p.startswith(base):
            segs = p[len(base):].split("/")
            if segs[0] in self.groups and len(segs) >= 3:
                return (segs[1], "/".join(segs[2:]))
            if len(segs) >= 2 and segs[0]:
                return (segs[0], "/".join(segs[1:]))
        return None

    def repo_of_root(self, root):
        if not isinstance(root, str) or not root.startswith("/"):
            return None
        root = os.path.normpath(root)
        return self.root_repo.get(root) or self._root_repo(root)

    def key(self, path):
        """(repo, relpath), (None, ~-path), or None when skipped (/tmp, scratchpads)."""
        if not isinstance(path, str) or not path:
            return None
        p = os.path.normpath(path) if path.startswith("/") else path
        if p == "/tmp" or p.startswith("/tmp/") or "/scratchpad/" in p or p.endswith("/scratchpad"):
            return None
        for root, repo in self.roots:
            if p.startswith(root + "/"):
                return (repo, p[len(root) + 1:])
        return self._pattern(p) or (None, tilde(p, self.home))


# ---------------------------------------------------------------- transcript scan

class Scan:
    """What one transcript tells: counts, edits, calls, results, notifications."""

    def __init__(self):
        self.first_ts = None
        self.last_ts = None
        self.tool_ids = set()     # distinct tool_use ids (assistant records only)
        self.errors = set()       # tool_use ids whose tool_result has is_error true
        self.result_ids = set()   # tool_use ids answered by a tool_result (user records only)
        self.edits = []           # (tool_use_id, path) in file order
        self.calls = {}           # tool_use id -> (name, input, seq, ts)
        self.results = {}         # tool_use id -> (toolUseResult or None, seq, ts)
        self.notes = []           # (seq, task_id, tool_use_id, status)
        self.prs = {}             # (repo, n) -> url
        self.forks = {}           # agent id -> skill name, from a forked Skill's tool_result

    @property
    def start_ms(self):
        return iso_ms(self.first_ts)

    @property
    def end_ms(self):
        return iso_ms(self.last_ts)


def scan_transcript(path, parent):
    def _load(size):
        s = Scan()
        _scan_transcript_into(s, path, size, parent)
        return s

    cache = _ACTIVE_CACHE.get()
    if cache is not None:
        hit = cache.get_or_load("parent" if parent else "agent", path, _load)
        return hit if hit is not None else Scan()
    size = file_size(path)
    if size is None:
        return Scan()
    return _load(size)


def _scan_transcript_into(s, path, size, parent):
    for seq, line in enumerate(read_lines(path, size)):
        if line.startswith(b'{"type":"'):
            # metadata records; api-request(-blob) carry copies of tool blocks and are skipped
            if not parent:
                continue
            if line.startswith(b'{"type":"queue-operation"'):
                if b"<task-notification>" not in line:
                    continue
                d = loads(line)
                if not isinstance(d, dict) or d.get("operation") != "enqueue":
                    continue
                content = d.get("content")
                if not isinstance(content, str):
                    continue
                for block in NOTE_RE.findall(content):
                    head = note_header(block)
                    s.notes.append((seq, first_tag(head, "task-id"), first_tag(head, "tool-use-id"),
                                    first_tag(head, "status")))
            elif line.startswith(b'{"type":"pr-link"'):
                d = loads(line)
                if isinstance(d, dict):
                    repo, n, url = as_str(d.get("prRepository")), as_int(d.get("prNumber")), as_str(d.get("prUrl"))
                    if repo and n is not None:
                        s.prs.setdefault((repo, n), url)
            continue
        d = loads(line)
        if not isinstance(d, dict):
            continue
        typ = d.get("type")
        if typ not in ("assistant", "user"):
            continue
        ts = d.get("timestamp")
        if isinstance(ts, str):
            if s.first_ts is None or ts < s.first_ts:
                s.first_ts = ts
            if s.last_ts is None or ts > s.last_ts:
                s.last_ts = ts
        msg = d.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if typ == "assistant" and btype == "tool_use":
                tid = block.get("id")
                if not isinstance(tid, str) or tid in s.tool_ids:
                    continue
                s.tool_ids.add(tid)
                name = block.get("name")
                inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                if name in EDIT_TOOLS and isinstance(inp.get(EDIT_TOOLS[name]), str):
                    s.edits.append((tid, inp[EDIT_TOOLS[name]]))
                if name in CALL_TOOLS:
                    s.calls[tid] = (name, inp, seq, ts)
            elif typ == "user" and btype == "tool_result":
                tid = block.get("tool_use_id")
                if not isinstance(tid, str) or tid in s.result_ids:
                    continue
                s.result_ids.add(tid)
                if block.get("is_error") is True:
                    s.errors.add(tid)
                tur = d.get("toolUseResult")
                if tid in s.calls:
                    s.results[tid] = (tur if isinstance(tur, dict) else None, seq, ts)
                if isinstance(tur, dict) and tur.get("status") == "forked" and as_str(tur.get("agentId")):
                    s.forks[tur["agentId"]] = as_str(tur.get("commandName"))
    return s


# ---------------------------------------------------------------- session extraction

class Agent:
    def __init__(self, agent_id):
        self.id = agent_id
        self.meta = {}
        self.run_id = None
        self.wf = None            # workflowProgress entry
        self.j_label = None
        self.j_phase = None
        self.j_result = False
        self.scan = None
        self.skill = None         # Skill name when this agent ran a forked Skill
        self.status = None
        self.node = None

    @property
    def parent_id(self):
        return as_str(self.meta.get("parentAgentId"))

    @property
    def description(self):
        return as_str(self.meta.get("description"))

    @property
    def agent_type(self):
        return as_str(self.meta.get("agentType")) or ("workflow-subagent" if self.run_id else None)

    @property
    def label(self):
        return as_str((self.wf or {}).get("label")) or self.j_label or self.description

    @property
    def phase(self):
        return as_str((self.wf or {}).get("phaseTitle")) or self.j_phase or as_str(self.meta.get("workflowPhase"))

    @property
    def model(self):
        return as_str((self.wf or {}).get("model")) or as_str(self.meta.get("model"))

    @property
    def start_ms(self):
        v = as_int((self.wf or {}).get("startedAt"))
        if v is None and self.scan:
            v = self.scan.start_ms
        return v

    @property
    def end_ms(self):
        wf = self.wf or {}
        v = as_int(wf.get("lastProgressAt"))
        if v is None and as_int(wf.get("startedAt")) is not None and as_int(wf.get("durationMs")) is not None:
            v = wf["startedAt"] + wf["durationMs"]
        if v is None and self.scan:
            v = self.scan.end_ms
        return v

    @property
    def tools(self):
        v = as_int((self.wf or {}).get("toolCalls"))
        if v is None and self.scan:
            v = len(self.scan.tool_ids)
        return v

    @property
    def errors(self):
        return len(self.scan.errors) if self.scan else 0

    @property
    def tokens(self):
        return as_int((self.wf or {}).get("tokens"))

    @property
    def verdict(self):
        v = as_str((self.wf or {}).get("lastToolSummary"))
        return v if v and VERDICT_RE.match(v) else None

    def sort_key(self):
        return (nkey(self.start_ms), self.id)


class Run:
    def __init__(self, run_id):
        self.id = run_id
        self.json = None
        self.args = {}
        self.task_id = None
        self.workflow = None
        self.start_ms = None
        self.end_ms = None
        self.phases = []          # declared phase titles in order
        self.journal = []         # (agentId, label, phase) in append order
        self.j_results = set()
        self.agents = []          # depth-1 workflow agents
        self.status = None
        self.round = None
        self.node = None

    @property
    def lane_key(self):
        lane = self.args.get("lane")
        if isinstance(lane, str) and lane:
            return lane
        return self.workflow or self.id

    @property
    def branch(self):
        return as_str(self.args.get("branch"))

    @property
    def worktree(self):
        return as_str(self.args.get("worktree"))

    @property
    def base(self):
        return as_str(self.args.get("base"))

    def sort_key(self):
        return (nkey(self.start_ms), self.id)


def agent_id_of(path):
    name = path.name
    for suffix in (".meta.json", ".jsonl"):
        if name.endswith(suffix):
            return name[len("agent-"):-len(suffix)]
    return None


def extract_session(sid, transcript, map_node, home):
    """Collect runs, agents and parent-transcript facts of one Claude session."""
    sdir = transcript.with_suffix("")
    running = map_node.get("running") is True
    helper_ids = {h["id"] for h in (map_node.get("helpers") or [])
                  if isinstance(h, dict) and isinstance(h.get("id"), str)}
    helpers_known = "helpers" in map_node  # absent: the map does not say which tasks run

    def live(task_id):
        """Running session and the task is alive per the map, or the map cannot say."""
        return running and (not helpers_known or task_id in helper_ids)
    parent = scan_transcript(transcript, parent=True)

    # --- runs
    runs = {}
    for p in sorted(sdir.glob("workflows/wf_*.json")):
        d = load_json_file(p)
        if not isinstance(d, dict) or not as_str(d.get("runId")):
            continue
        r = runs.setdefault(d["runId"], Run(d["runId"]))
        r.json = d
        r.args = d.get("args") if isinstance(d.get("args"), dict) else {}
        r.task_id = as_str(d.get("taskId"))
        r.workflow = as_str(d.get("workflowName"))
        r.start_ms = as_int(d.get("startTime"))
        if r.start_ms is not None and as_int(d.get("durationMs")) is not None:
            r.end_ms = r.start_ms + d["durationMs"]
        r.phases = [ph["title"] for ph in (d.get("phases") or [])
                    if isinstance(ph, dict) and isinstance(ph.get("title"), str)]
    for tid, (name, inp, _seq, _ts) in sorted(parent.calls.items(), key=lambda kv: kv[1][2]):
        if name != "Workflow":
            continue
        tur, _rseq, rts = parent.results.get(tid, (None, None, None))
        if not tur or tur.get("status") != "async_launched" or tur.get("taskType") != "local_workflow":
            continue
        run_id = as_str(tur.get("runId"))
        if not run_id:
            continue
        r = runs.setdefault(run_id, Run(run_id))
        if r.json is None:
            r.args = inp.get("args") if isinstance(inp.get("args"), dict) else {}
            r.task_id = as_str(tur.get("taskId"))
            r.workflow = as_str(tur.get("workflowName"))
            r.start_ms = iso_ms(rts)
    for p in sorted(sdir.glob("subagents/workflows/*/")):
        if p.is_dir():
            r = runs.setdefault(p.name, Run(p.name))
            jpath = p / "journal.jsonl"
            size = file_size(jpath)
            if size is None:
                continue
            for line in read_lines(jpath, size):
                d = loads(line)
                if not isinstance(d, dict) or not as_str(d.get("agentId")):
                    continue
                if d.get("type") == "started":
                    r.journal.append((d["agentId"], as_str(d.get("label")), as_str(d.get("phase"))))
                elif d.get("type") == "result":
                    r.j_results.add(d["agentId"])

    # --- agents
    agents = {}

    def agent(aid):
        return agents.setdefault(aid, Agent(aid))

    files = sorted(sdir.glob("subagents/agent-*.meta.json")) + sorted(sdir.glob("subagents/agent-*.jsonl"))
    wf_files = sorted(sdir.glob("subagents/workflows/*/agent-*.meta.json")) + \
        sorted(sdir.glob("subagents/workflows/*/agent-*.jsonl"))
    for p in files + wf_files:
        aid = agent_id_of(p)
        if not aid:
            continue
        a = agent(aid)
        if p.parent.parent.name == "workflows":
            a.run_id = p.parent.name
        if p.name.endswith(".meta.json"):
            d = load_json_file(p)
            a.meta = d if isinstance(d, dict) else {}
        else:
            a.scan = scan_transcript(p, parent=False)
    for r in sorted(runs.values(), key=lambda x: x.id):
        for entry in ((r.json or {}).get("workflowProgress") or []):
            if isinstance(entry, dict) and entry.get("type") == "workflow_agent" and as_str(entry.get("agentId")):
                a = agent(entry["agentId"])
                a.run_id = a.run_id or r.id
                a.wf = entry
        for aid, label, phase in r.journal:
            a = agent(aid)
            a.run_id = a.run_id or r.id
            a.j_label = a.j_label or label
            a.j_phase = a.j_phase or phase
            if aid in r.j_results:
                a.j_result = True
    for a in agents.values():
        if a.run_id and a.run_id in runs:
            runs[a.run_id].agents.append(a)
    for r in runs.values():
        r.agents.sort(key=Agent.sort_key)
        if not r.phases:
            for _aid, _label, phase in r.journal:
                if phase and phase not in r.phases:
                    r.phases.append(phase)
        for a in r.agents:
            if a.phase and a.phase not in r.phases:
                r.phases.append(a.phase)
        if r.start_ms is None:
            starts = [a.start_ms for a in r.agents if a.start_ms is not None]
            r.start_ms = min(starts) if starts else None

    # --- parent-transcript events
    stops = {}       # task id -> (seq, ts) for local_agent / local_workflow
    events = {}      # agent id -> [(seq, kind, status)]
    messages = []    # (seq, sender agent id or None, target agent id or "main", resumed)
    by_tool_use = {}
    for a in agents.values():
        tu = as_str(a.meta.get("toolUseId"))
        if tu:
            by_tool_use[tu] = a.id
    by_name = {}
    for aid in sorted(agents):
        nm = as_str(agents[aid].meta.get("name"))
        if nm:
            by_name.setdefault(nm, aid)

    for tid, (name, inp, seq, ts) in parent.calls.items():
        tur, rseq, rts = parent.results.get(tid, (None, None, None))
        if name == "TaskStop" and tur and tur.get("task_type") in ("local_agent", "local_workflow"):
            task = as_str(tur.get("task_id")) or as_str(inp.get("task_id"))
            if task:
                stops[task] = (rseq, iso_ms(rts) or iso_ms(ts))
                if tur.get("task_type") == "local_agent" and task in agents:
                    events.setdefault(task, []).append((rseq, "stop", None))
    for seq, task_id, tool_use_id, status in parent.notes:
        aid = by_tool_use.get(tool_use_id) if tool_use_id else None
        if aid is None and task_id in agents:
            aid = task_id
        if aid is None or not status:
            continue  # Bash / Monitor / workflow notification, or no completion
        events.setdefault(aid, []).append((seq, "note", status))

    def collect_messages(scan, sender):
        for tid, (name, inp, seq, _ts) in scan.calls.items():
            if name != "SendMessage":
                continue
            tur, rseq, _rts = scan.results.get(tid, (None, None, None))
            if not tur or tur.get("success") is not True:
                continue
            resumed = as_str(tur.get("resumedAgentId")) or as_str(tur.get("revivedAgentId"))
            to = as_str(inp.get("to")) or as_str(inp.get("recipient"))
            target = None
            if resumed and resumed in agents:
                target = resumed
            elif to in agents:
                target = to
            elif to == "main":
                target = "main"
            elif to in by_name:
                target = by_name[to]
            if target is None:
                continue  # another session or unknown recipient: the fleet graph shows sessions
            messages.append((seq, sender, target, bool(resumed)))
            if resumed and sender is None and target in agents:
                events.setdefault(target, []).append((rseq, "resume", None))

    collect_messages(parent, None)
    for aid in sorted(agents):
        if agents[aid].scan:
            collect_messages(agents[aid].scan, aid)

    # --- statuses
    for r in runs.values():
        if r.json is not None:
            st = r.json.get("status")
            r.status = {"completed": DONE, "killed": KILLED, "failed": FAILED}.get(st, ATTN)
        elif r.task_id and r.task_id in stops:
            r.status = KILLED
        elif helpers_known and r.task_id and live(r.task_id):
            r.status = RUNNING
        elif r.journal and all(aid in r.j_results for aid, _l, _p in r.journal):
            r.status = DONE
        elif not helpers_known and live(r.task_id):
            r.status = RUNNING
        else:
            r.status = ATTN
        if r.status == RUNNING and not running:
            r.status = ATTN
        if r.end_ms is None and r.status != RUNNING:
            ends = [a.end_ms for a in r.agents if a.end_ms is not None]
            r.end_ms = max(ends) if ends else None

    result_ids = set(parent.result_ids)
    forks = dict(parent.forks)
    for aid in sorted(agents):
        if agents[aid].scan:
            result_ids |= agents[aid].scan.result_ids
            forks.update(agents[aid].scan.forks)
    for aid, skill in sorted(forks.items()):
        if aid in agents:
            agents[aid].skill = skill

    def status_of(a, stack=()):
        if a.status is not None:
            return a.status
        if a.id in stack:
            return ATTN
        st = agent_status(a, stack + (a.id,))
        if st == RUNNING and not running:
            st = ATTN
        a.status = st
        return st

    def agent_status(a, stack):
        if a.run_id and a.run_id in runs:
            r = runs[a.run_id]
            if (a.wf or {}).get("state") == "done":
                return DONE
            if r.status == KILLED:
                return KILLED
            if a.j_result:
                return DONE
            if r.status == RUNNING:
                return RUNNING
            return ATTN
        if a.meta.get("stoppedByUser") is True:
            return KILLED
        evs = sorted(events.get(a.id, []), key=lambda e: nkey(e[0]))
        if evs:
            _seq, kind, status = evs[-1]
            if kind == "resume":
                return RUNNING if live(a.id) else ATTN
            if kind == "stop":
                return KILLED
            if status in NOTE_STATUS:
                return NOTE_STATUS[status]
        if a.meta.get("finished") is True:
            return DONE
        foreground = a.meta.get("requestShape") != "background"
        tu = as_str(a.meta.get("toolUseId"))
        if foreground and ((tu and tu in result_ids) or a.id in forks):
            return DONE
        pa = agents.get(a.parent_id) if a.parent_id else None
        if foreground and pa is not None:
            pst = status_of(pa, stack)
            if pst in (DONE, KILLED, FAILED):
                return pst
        if not foreground and live(a.id):
            return RUNNING
        if foreground and running:
            return RUNNING
        return ATTN

    for aid in sorted(agents):
        status_of(agents[aid])

    return {
        "sid": sid, "map": map_node, "running": running, "parent": parent,
        "runs": runs, "agents": agents, "stops": stops, "messages": messages,
    }


# ---------------------------------------------------------------- graph

class Builder:
    """Assigns opaque ids and aliases in canonical order and emits nodes/edges."""

    PREFIX = {"session": "S", "lane": "L", "run": "R", "phase": "P", "agent": "A", "file": "F",
              "branch": "B", "main": "M", "cluster": "G", "fleet": "X"}

    def __init__(self):
        self.counters = {}
        self.aliases = {}
        self.alias_counts = {}

    def new_id(self, kind):
        n = self.counters.get(kind, 0) + 1
        self.counters[kind] = n
        return "%s%d" % (self.PREFIX[kind], n)

    def alias(self, category, value, width=2):
        if value is None:
            return None
        key = (category, value)
        if key not in self.aliases:
            n = self.alias_counts.get(category, 0) + 1
            self.alias_counts[category] = n
            self.aliases[key] = "%s-%0*d" % (category, width, n)
        return self.aliases[key]

    def branch_alias(self, branch):
        b = strip_origin(branch)
        if b is None:
            return None
        if b in ("main", "master"):
            return b
        if SHA_RE.match(b):
            return "sha"
        return self.alias("branch", b)


def node(nid, ntype, parent, label, alias, status, order, **extra):
    n = {
        "id": nid, "type": ntype, "parent": parent, "label": label, "alias": alias, "alias_label": alias,
        "sub": None, "sub_alias": None, "status": status, "start_ms": None, "end_ms": None, "order": order,
        "round": None, "run_id": None, "workflow": None, "workflow_alias": None, "branch": None,
        "branch_alias": None, "base": None, "base_alias": None, "repo": None, "repo_alias": None,
        "worktree": None, "phase": None, "agent_id": None, "agent_type": None, "model": None,
        "tools": None, "errors": None, "tokens": None, "verdict": None, "verdicts": None,
        "runs": None, "members": None,
    }
    n.update(extra)
    return n


def histogram(agents):
    hist = {}
    for a in agents:
        if a.verdict:
            hist[a.verdict] = hist.get(a.verdict, 0) + 1
    return hist or None


def join_sub(*parts):
    parts = [p for p in parts if p]
    return " · ".join(parts) if parts else None


def build_session_graph(x, b, rules):
    """Nodes, edges, files and counts of one session (x = extract_session result)."""
    runs, agents = x["runs"], x["agents"]
    nodes, edges = [], []
    is_wf = bool(runs)

    def add(n):
        n["order"] = len(nodes)
        nodes.append(n)
        return n

    def edge(src, dst, kind, count=1, resumes=None):
        edges.append({"from": src, "to": dst, "kind": kind, "count": count, "resumes": resumes})

    children = {}
    for a in agents.values():
        if a.parent_id and a.parent_id in agents and a.parent_id != a.id:
            children.setdefault(a.parent_id, []).append(a)
    for lst in children.values():
        lst.sort(key=Agent.sort_key)

    def add_agent(a, parent_id, run=None):
        aid = b.new_id("agent")
        alias = b.alias("agent", a.id, width=3)
        phase = a.phase if (run is not None and a.run_id) else None
        if run is not None and a.run_id:
            label = a.label or a.agent_type or a.id
            role = label.split(":", 1)[0] if ":" in label else None
            if not (role and ROLE_RE.match(role)):
                role = (phase or "agent").lower()
            alias_label = "%s:%s" % (role, b.alias("lane", run.lane_key))
            sub_alias = phase
        else:
            label = a.description or a.skill or a.agent_type or a.id
            alias_label = "%s · %s" % (a.agent_type or "agent", alias)
            sub_alias = a.agent_type
        desc = a.description if a.description and a.description != label else None
        n = add(node(aid, "agent", parent_id, label, alias, a.status, 0,
                     sub=desc or phase or a.agent_type, sub_alias=sub_alias,
                     start_ms=a.start_ms, end_ms=a.end_ms, phase=phase, agent_id=a.id,
                     run_id=a.run_id, agent_type=a.agent_type, model=a.model, tools=a.tools,
                     errors=a.errors, tokens=a.tokens, verdict=a.verdict))
        n["alias_label"] = alias_label
        a.node = aid
        for c in children.get(a.id, []):
            add_agent(c, aid, run)
            edge(aid, c.node, "spawn")
        return n

    state = x["map"].get("status")
    main_status = ATTN if state == "blocked" else (RUNNING if x["running"] and state == "working" else DONE)
    main = add(node(b.new_id("main"), "main", None, "main", "main", main_status, 0,
                    start_ms=x["parent"].start_ms, end_ms=None if x["running"] else x["parent"].end_ms,
                    model=as_str(x["map"].get("model"))))

    # --- lanes, runs, phases (workflow session)
    lanes = {}
    for r in runs.values():
        lanes.setdefault(r.lane_key, []).append(r)
    lane_list = []
    for key, lruns in lanes.items():
        lruns.sort(key=Run.sort_key)
        for i, r in enumerate(lruns):
            r.round = i + 1
        status = lruns[-1].status  # the lane is where its latest run is; killed earlier runs stay as run nodes
        first = lruns[0].start_ms
        lane_list.append((0 if status == RUNNING else 1, nkey(first), key, lruns, status))
    lane_list.sort(key=lambda t: t[:3])

    branch_names = {}  # stripped base -> list of runs needing an external node
    run_by_branch = {}
    for r in runs.values():
        br = strip_origin(r.branch)
        if br:
            run_by_branch.setdefault(br, []).append(r)
    stacked = []
    for _o, _f, key, lruns, _st in lane_list:
        for r in lruns:
            base = strip_origin(r.base)
            if not is_branch_ref(base):
                continue
            owners = run_by_branch.get(base, [])
            cands = sorted((c for c in owners if c.lane_key != key), key=Run.sort_key)
            if cands:
                before = [c for c in cands if c.start_ms is not None and r.start_ms is not None
                          and c.start_ms <= r.start_ms]
                stacked.append((before[-1] if before else cands[0], r))
            elif not owners:
                branch_names.setdefault(base, []).append(r)
                stacked.append((base, r))
            # a base that is only this lane's own branch is already its round chain

    branch_nodes = {}
    lane_node_of = {}
    for name in sorted(branch_names):
        n = add(node(b.new_id("branch"), "branch", None, name, b.branch_alias(name), DONE, 0,
                     branch=name, branch_alias=b.branch_alias(name)))
        branch_nodes[name] = n["id"]

    for _o, _f, key, lruns, status in lane_list:
        last = lruns[-1]
        repo = rules.repo_of_root(last.worktree)
        lane_alias = b.alias("lane", key)
        repo_alias = b.alias("repo", repo)
        br_alias = b.branch_alias(last.branch)
        ln = add(node(b.new_id("lane"), "lane", None, key, lane_alias, status, 0,
                      sub=join_sub(repo, last.branch), sub_alias=join_sub(repo_alias, br_alias),
                      start_ms=lruns[0].start_ms,
                      end_ms=None if status == RUNNING else max((r.end_ms for r in lruns if r.end_ms is not None),
                                                                default=None),
                      branch=last.branch, branch_alias=br_alias, repo=repo, repo_alias=repo_alias,
                      worktree=last.worktree, runs=[], members=len(lruns)))
        lane_node_of[key] = ln["id"]
        for r in lruns:
            wf_alias = b.alias("workflow", r.workflow)
            rn = add(node(b.new_id("run"), "run", ln["id"], "r%d" % r.round, b.alias("wf", r.id), r.status, 0,
                          sub=r.workflow, sub_alias=wf_alias, start_ms=r.start_ms, end_ms=r.end_ms,
                          round=r.round, run_id=r.id, workflow=r.workflow, workflow_alias=wf_alias,
                          branch=r.branch, branch_alias=b.branch_alias(r.branch), base=r.base,
                          base_alias=b.branch_alias(r.base), repo=rules.repo_of_root(r.worktree),
                          repo_alias=b.alias("repo", rules.repo_of_root(r.worktree)),
                          worktree=r.worktree, verdicts=histogram(r.agents), members=len(r.agents)))
            rn["alias_label"] = rn["label"]
            r.node = rn["id"]
            ln["runs"].append(rn["id"])
            by_phase = {}
            for a in r.agents:
                by_phase.setdefault(a.phase, []).append(a)
            reps = []
            for ph in r.phases + ([None] if None in by_phase else []):
                members = by_phase.get(ph, [])
                if not members:
                    continue
                if ph is None:
                    for a in members:
                        add_agent(a, rn["id"], r)
                    continue
                if len(members) == 1:
                    reps.append(add_agent(members[0], rn["id"], r)["id"])
                    continue
                pst = rollup([a.status for a in members])
                starts = [a.start_ms for a in members if a.start_ms is not None]
                ends = [a.end_ms for a in members if a.end_ms is not None]
                pn = add(node(b.new_id("phase"), "phase", rn["id"], ph, ph, pst, 0,
                              start_ms=min(starts) if starts else None,
                              end_ms=None if pst == RUNNING else (max(ends) if ends else None),
                              phase=ph, verdicts=histogram(members), members=len(members)))
                reps.append(pn["id"])
                for a in members:
                    add_agent(a, pn["id"], r)
            for i in range(len(reps) - 1):
                edge(reps[i], reps[i + 1], "phase")
        for i in range(len(lruns) - 1):
            edge(lruns[i].node, lruns[i + 1].node, "replaced" if lruns[i].status == KILLED else "round")

    for src, r in stacked:
        edge(branch_nodes[src] if isinstance(src, str) else src.node, r.node, "stacked")

    # --- non-workflow agents
    def tree(a):
        yield a
        for c in children.get(a.id, []):
            yield from tree(c)

    top = sorted((a for a in agents.values() if not a.run_id and not (a.parent_id and a.parent_id in agents)),
                 key=Agent.sort_key)
    holder = None
    if is_wf and top:
        members = [t for a in top for t in tree(a)]
        label = "Other agents (%d)" % len(members)
        holder = add(node(b.new_id("cluster"), "cluster", None, label, label, rollup([t.status for t in members]), 0,
                          start_ms=min((t.start_ms for t in members if t.start_ms is not None), default=None),
                          members=len(members)))["id"]
    for a in top:
        add_agent(a, holder, None)
        edge(main["id"], a.node, "spawn")

    # --- replaced: TaskStop'd agent -> next agent of the same parent with the same description
    for task in sorted(x["stops"]):
        a = agents.get(task)
        if a is None or a.run_id or a.status != KILLED:
            continue
        _seq, stop_ms = x["stops"][task]
        want = norm_desc(a.description)
        if want is None or stop_ms is None:
            continue
        succ = sorted((c for c in agents.values()
                       if c.id != a.id and not c.run_id and c.parent_id == a.parent_id
                       and norm_desc(c.description) == want and c.start_ms is not None and c.start_ms >= stop_ms),
                      key=Agent.sort_key)
        if succ and a.node and succ[0].node:
            edge(a.node, succ[0].node, "replaced")

    # --- messages
    msg = {}
    for _seq, sender, target, resumed in sorted(x["messages"], key=lambda m: (nkey(m[0]), m[1] or "", m[2])):
        src = main["id"] if sender is None else agents[sender].node
        dst = main["id"] if target == "main" else agents[target].node
        if not src or not dst or src == dst:
            continue
        cnt = msg.setdefault((src, dst), [0, 0])
        cnt[0] += 1
        cnt[1] += 1 if resumed else 0
    for (src, dst), (count, resumes) in msg.items():
        edge(src, dst, "message", count, resumes)

    order = {n["id"]: n["order"] for n in nodes}
    edges = _dedupe_edges(edges, order)

    # --- files: units are lanes in a workflow session (main and other agents count alone), else agents
    file_units = {}

    def add_edits(scan, unit):
        for _tid, path in scan.edits:
            key = rules.key(path)
            if key is not None:
                per = file_units.setdefault(key, {})
                per[unit] = per.get(unit, 0) + 1

    add_edits(x["parent"], main["id"])
    for aid in sorted(agents):
        a = agents[aid]
        if not (a.scan and a.node):
            continue
        run = _run_of(a, agents, runs)
        unit = lane_node_of[run.lane_key] if run is not None else a.node
        add_edits(a.scan, unit)
    files = make_files(file_units, order)

    # --- counts
    all_agents = list(agents.values())
    pairs = set()
    running_pairs = set()
    for a in all_agents:
        if a.run_id and a.run_id in runs and a.phase:
            pairs.add((a.run_id, a.phase))
            if a.status == RUNNING:
                running_pairs.add((a.run_id, a.phase))
    n_running = sum(1 for a in all_agents if a.status == RUNNING)
    counts = {
        "agents": len(all_agents),
        "running": n_running,
        "faults": sum(1 for a in all_agents if a.status in FAULTS),
        "runs": len(runs),
        "lanes": len(lanes),
        "inspect_nodes": 1 + len(all_agents) + len(runs) + len(pairs),
        "inspect_running": n_running + sum(1 for r in runs.values() if r.status == RUNNING) + len(running_pairs),
    }
    return nodes, edges, files, file_units, counts, ("workflow" if is_wf else "agents")


def _run_of(a, agents, runs):
    seen = set()
    while a is not None and a.id not in seen:
        if a.run_id:
            return runs.get(a.run_id)
        seen.add(a.id)
        a = agents.get(a.parent_id) if a.parent_id else None
    return None


def _dedupe_edges(edges, order):
    merged = {}
    for e in edges:
        if e["from"] == e["to"] or e["from"] not in order or e["to"] not in order:
            continue
        key = (e["from"], e["to"], e["kind"])
        if key in merged:
            m = merged[key]
            m["count"] += e["count"]
            if e["resumes"] is not None:
                m["resumes"] = (m["resumes"] or 0) + e["resumes"]
        else:
            merged[key] = dict(e)
    return sorted(merged.values(), key=lambda e: (order[e["from"]], order[e["to"]], e["kind"]))


def make_files(file_units, order):
    """Files touched by >= 2 units, sorted and capped; ids/aliases assigned later."""
    rows = []
    for (repo, path), per in file_units.items():
        if len(per) < 2:
            continue
        units = sorted(per, key=lambda u: order[u])
        rows.append({"repo": repo, "path": path, "units": units, "edits": sum(per.values())})
    rows.sort(key=lambda f: (-len(f["units"]), -f["edits"], f["repo"] or "", f["path"]))
    total = len(rows)
    rows = rows[:200]
    unit_set = {u for f in rows for u in f["units"]}
    units = sorted(unit_set, key=lambda u: order[u])
    return {"units": units, "files": rows, "total": total}


# ---------------------------------------------------------------- whole build

def _decode_agy_arg(value):
    if isinstance(value, str) and len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        decoded = loads(value)
        if isinstance(decoded, str):
            return decoded
    return value if isinstance(value, str) else None


def find_agy_transcript(agy_dir, sid):
    if not agy_dir or "/" in sid or "\\" in sid or sid in (".", ".."):
        return None
    candidate = agy_dir / sid / ".system_generated" / "logs" / "transcript.jsonl"
    return candidate if candidate.is_file() else None


def scan_agy_transcript(path):
    """Scan an agy transcript.jsonl; tokens sum input + output (excluding cache_read to match Claude wf tokens)."""
    def _load(size):
        first_ts = None
        last_ts = None
        model = None
        tools = 0
        errors = 0
        tok_in = 0
        tok_out = 0
        saw_tokens = False
        edits = []
        subagents = []
        pending_roles = []
        for line in read_lines(path, size):
            d = loads(line)
            if not isinstance(d, dict):
                continue
            ts = as_str(d.get("created_at"))
            if ts:
                if first_ts is None or ts < first_ts:
                    first_ts = ts
                if last_ts is None or ts > last_ts:
                    last_ts = ts
            typ = d.get("type")
            if typ == "PLANNER_RESPONSE":
                m = as_str(d.get("model"))
                if m:
                    model = m
                iv = as_int(d.get("input_tokens"))
                ov = as_int(d.get("output_tokens"))
                if iv is not None or ov is not None:
                    saw_tokens = True
                    tok_in += iv or 0
                    tok_out += ov or 0
                for tc in d.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    tname = as_str(tc.get("name"))
                    if not tname:
                        continue
                    tools += 1
                    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                    ekey = AGY_EDIT_TOOLS.get(tname)
                    if ekey:
                        fp = _decode_agy_arg(args.get(ekey))
                        if fp:
                            edits.append(fp)
                    elif tname == "invoke_subagent":
                        role = _decode_agy_arg(args.get("Role")) or _decode_agy_arg(args.get("TypeName")) or "subagent"
                        atype = _decode_agy_arg(args.get("TypeName")) or "subagent"
                        pending_roles.append((role, atype))
            elif typ == "GENERIC":
                if d.get("status") == "ERROR":
                    errors += 1
                if pending_roles:
                    content = d.get("content")
                    if isinstance(content, str) and "conversationId" in content:
                        found = AGY_SUBAGENT_RE.findall(content)
                        for cid in found:
                            role, atype = pending_roles.pop(0) if pending_roles else ("subagent", "subagent")
                            subagents.append((cid, role, atype))
        return {
            "start_ms": iso_ms(first_ts),
            "end_ms": iso_ms(last_ts),
            "model": model,
            "tools": tools,
            "errors": errors,
            "tokens": (tok_in + tok_out) if saw_tokens else None,
            "edits": tuple(edits),
            "subagents": tuple(subagents),
        }

    cache = _ACTIVE_CACHE.get()
    if cache is not None:
        return cache.get_or_load("agy", path, _load)
    size = file_size(path)
    return _load(size) if size is not None else None


def extract_agy_session(sid, transcript, map_node, agy_dir):
    root_scan = scan_agy_transcript(transcript) or {
        "start_ms": None, "end_ms": None, "model": None,
        "tools": 0, "errors": 0, "tokens": None, "edits": (), "subagents": (),
    }
    children = {}
    order_list = []
    visited = {sid}

    def walk(parent_sid, sub_list, depth):
        if depth > 8:
            return
        for cid, role, atype in sub_list:
            if cid in visited:
                continue
            visited.add(cid)
            cp = find_agy_transcript(agy_dir, cid)
            cscan = scan_agy_transcript(cp) if cp is not None else None
            children[cid] = {
                "id": cid, "parent": parent_sid, "role": norm_desc(role) or cid[:8],
                "agent_type": atype, "scan": cscan, "order": len(order_list),
            }
            order_list.append(cid)
            if cscan and cscan["subagents"]:
                walk(cid, cscan["subagents"], depth + 1)

    walk(sid, root_scan["subagents"], 1)
    return {
        "tool": "agy",
        "sid": sid,
        "map": map_node,
        "running": map_node.get("running") is True,
        "root": root_scan,
        "children": children,
        "order": order_list,
        "agents": children,
        "runs": {},
    }


def build_agy_session_graph(x, b, rules):
    mn = x["map"]
    root = x["root"]
    s_nodes = []
    s_edges = []
    file_units = {}
    main_id = b.new_id("main")
    main_status = session_state(mn)
    model = root["model"] or as_str(mn.get("model"))
    main_sub = join_sub(model, "agy")
    s_nodes.append(node(
        main_id, "main", None, "main", "main", main_status, 0,
        sub=main_sub, sub_alias=main_sub, start_ms=root["start_ms"], end_ms=root["end_ms"],
        model=model, tools=root["tools"], errors=root["errors"], tokens=root["tokens"],
    ))
    for fp in root["edits"]:
        fk = rules.key(fp)
        if fk:
            per = file_units.setdefault(fk, {})
            per[main_id] = per.get(main_id, 0) + 1
    id_map = {x["sid"]: main_id}
    order_map = {main_id: 0}
    total_tokens = root["tokens"] or 0
    saw_tokens = root["tokens"] is not None
    faults = 0
    running_kids = 0
    for idx, cid in enumerate(x["order"], 1):
        ch = x["children"][cid]
        nid = b.new_id("agent")
        id_map[cid] = nid
        order_map[nid] = idx
        sc = ch["scan"]
        status = RUNNING if (x["running"] and sc is None) else (FAILED if (sc and sc["errors"] > 0 and not x["running"] and sc["tokens"] is None) else DONE)
        if status == RUNNING:
            running_kids += 1
        elif status in FAULTS:
            faults += 1
        c_model = (sc["model"] if sc else None) or model
        c_tok = sc["tokens"] if sc else None
        if c_tok is not None:
            saw_tokens = True
            total_tokens += c_tok
        parent_nid = id_map.get(ch["parent"], main_id)
        alias = b.alias("agent", (x["sid"], cid))
        s_nodes.append(node(
            nid, "agent", parent_nid, ch["role"], alias, status, idx,
            sub=join_sub(ch["agent_type"], c_model), sub_alias=join_sub(ch["agent_type"], c_model),
            start_ms=sc["start_ms"] if sc else None, end_ms=sc["end_ms"] if sc else None,
            agent_id=cid, agent_type=ch["agent_type"], model=c_model,
            tools=sc["tools"] if sc else None, errors=sc["errors"] if sc else None, tokens=c_tok,
        ))
        s_edges.append({"from": parent_nid, "to": nid, "kind": "spawn", "count": 1, "resumes": 0})
        if sc:
            for fp in sc["edits"]:
                fk = rules.key(fp)
                if fk:
                    per = file_units.setdefault(fk, {})
                    per[nid] = per.get(nid, 0) + 1
    s_files = make_files(file_units, order_map)
    counts = {
        "agents": len(x["order"]),
        "running": running_kids,
        "faults": faults,
        "runs": 0,
        "lanes": 0,
        "tokens": total_tokens if saw_tokens else None,
        "inspect_nodes": 1 + len(x["order"]),
        "inspect_running": running_kids,
    }
    return s_nodes, _dedupe_edges(s_edges, order_map), s_files, file_units, counts, "agent"


def find_transcript(claude_dir, sid):
    found = sorted(claude_dir.glob("*/%s.jsonl" % sid))
    return found[0] if found else None


def session_state(map_node):
    running = map_node.get("running") is True
    st = map_node.get("status")
    if st == "blocked":
        return ATTN
    if st == "error":
        return FAILED
    return RUNNING if running else DONE


def build_data(map_data, claude_dir, home, session_filter=(), now_ms=None, agy_dir=None, cache=None):
    touched = set()
    tok_cache = _ACTIVE_CACHE.set(cache)
    tok_ctx = _CACHE.set(touched if cache is not None else None)
    try:
        result = _build_data_inner(map_data, claude_dir, home, session_filter, now_ms, agy_dir)
        if cache is not None:
            cache.prune(touched)
        return result
    finally:
        _ACTIVE_CACHE.reset(tok_cache)
        _CACHE.reset(tok_ctx)


def _build_data_inner(map_data, claude_dir, home, session_filter, now_ms, agy_dir):
    home = os.path.normpath(str(home))
    claude_dir = Path(claude_dir)
    agy_path = Path(agy_dir) if agy_dir is not None else Path(home) / ".gemini" / "antigravity-cli" / "brain"
    nodes = [n for n in (map_data.get("nodes") or []) if isinstance(n, dict) and isinstance(n.get("id"), str)]
    nodes.sort(key=lambda n: n["id"])
    if now_ms is None:
        gen = map_data.get("generated")
        now_ms = int(gen * 1000) if isinstance(gen, (int, float)) and not isinstance(gen, bool) else 0

    # --- extract sessions
    extracted = []
    seen = set()
    for mn in nodes:
        tool = as_str(mn.get("tool"))
        sid = as_str(mn.get("session"))
        if tool not in ("claude", "agy") or not sid or (tool, sid) in seen:
            continue
        if session_filter and not any(sid.startswith(f) for f in session_filter):
            continue
        if tool == "claude":
            transcript = find_transcript(claude_dir, sid)
            if transcript is None:
                continue
            seen.add((tool, sid))
            rec = extract_session(sid, transcript, mn, home)
            rec["tool"] = "claude"
            extracted.append(rec)
        else:
            transcript = find_agy_transcript(agy_path, sid)
            if transcript is None:
                continue
            seen.add((tool, sid))
            extracted.append(extract_agy_session(sid, transcript, mn, agy_path))

    def canon(x):
        return (0 if x["running"] else 1, -len(x["agents"]), x["tool"], x["sid"])
    extracted.sort(key=canon)

    roots, pr_repos = set(), set()
    for x in extracted:
        if x["tool"] == "claude":
            roots.update(r.worktree for r in x["runs"].values() if r.worktree)
            roots.update(as_str(a.meta.get("worktreePath")) for a in x["agents"].values()
                         if as_str(a.meta.get("worktreePath")))
            pr_repos.update(repo for repo, _n in x["parent"].prs)
        else:
            cwd = as_str(x["map"].get("cwd"))
            if cwd:
                roots.add(cwd)
    rules = PathRules(home, roots, pr_repos)

    b = Builder()
    sessions = []
    sid_to_node = {}
    for x in extracted:
        key = (x["tool"], x["sid"])
        s_id = b.new_id("session")
        sid_to_node[key] = s_id
        b.alias("session", x["sid"])
    session_files = []
    for x in extracted:
        mn = x["map"]
        if x["tool"] == "agy":
            s_nodes, s_edges, s_files, file_units, counts, kind = build_agy_session_graph(x, b, rules)
            fallback_start = x["root"]["start_ms"]
            model = x["root"]["model"] or as_str(mn.get("model"))
            mrs = []
        else:
            s_nodes, s_edges, s_files, file_units, counts, kind = build_session_graph(x, b, rules)
            toks = [n["tokens"] for n in s_nodes if n.get("tokens") is not None]
            counts["tokens"] = sum(toks) if toks else None
            fallback_start = x["parent"].start_ms
            model = as_str(mn.get("model"))
            mrs = [{"repo": repo, "n": n, "url": url} for (repo, n), url in sorted(x["parent"].prs.items())]
        started = mn.get("started")
        started_ms = int(started * 1000) if isinstance(started, (int, float)) and not isinstance(started, bool) \
            else fallback_start
        s_id = sid_to_node[(x["tool"], x["sid"])]
        sessions.append({
            "id": s_id, "sid": x["sid"], "tool": x["tool"], "name": as_str(mn.get("name")) or x["sid"][:8],
            "alias": b.alias("session", x["sid"]), "status": session_state(mn), "state": as_str(mn.get("status")),
            "running": x["running"], "cwd": as_str(mn.get("cwd")), "model": model,
            "started_ms": started_ms, "kind": kind,
            "mrs": mrs,
            "counts": counts, "nodes": s_nodes, "edges": s_edges, "files": s_files,
        })
        session_files.append((s_id,
                              {key: sum(per.values()) for key, per in file_units.items()}))

    # --- fleet
    fleet_nodes = []
    fleet_ids = {}
    for mn in nodes:
        tool = as_str(mn.get("tool")) or "terminal"
        sid = as_str(mn.get("session"))
        if tool in ("claude", "agy") and sid and (tool, sid) in sid_to_node:
            alias = b.alias("session", sid)
        else:
            cat = tool if tool in ("codex", "agy") else ("session" if tool == "claude" else "terminal")
            alias = b.alias(cat, mn["id"])
        fid = b.new_id("fleet")
        fleet_ids[mn["id"]] = fid
        started = mn.get("started")
        helpers = mn.get("helpers")
        fleet_nodes.append({
            "id": fid, "session": sid_to_node.get((tool, sid)) if tool in ("claude", "agy") else None, "tool": tool,
            "name": as_str(mn.get("name")) or mn["id"], "alias": alias, "status": session_state(mn),
            "state": as_str(mn.get("status")), "running": mn.get("running") is True, "cwd": as_str(mn.get("cwd")),
            "model": as_str(mn.get("model")),
            "started_ms": int(started * 1000) if isinstance(started, (int, float)) and not isinstance(started, bool)
            else None,
            "helpers": len(helpers) if isinstance(helpers, list) else 0,
        })
    fleet_edges = []
    for e in map_data.get("edges") or []:
        if not isinstance(e, dict) or e.get("from") not in fleet_ids or e.get("to") not in fleet_ids:
            continue
        last = e.get("last")
        fleet_edges.append({
            "from": fleet_ids[e["from"]], "to": fleet_ids[e["to"]], "kind": as_str(e.get("kind")),
            "count": as_int(e.get("count")), "steer": as_int(e.get("steer")),
            "last_ms": int(last * 1000) if isinstance(last, (int, float)) and not isinstance(last, bool) else None,
        })
    forder = {n["id"]: i for i, n in enumerate(fleet_nodes)}
    fleet_edges.sort(key=lambda e: (forder[e["from"]], forder[e["to"]], e["kind"] or "",
                                    nkey(e["last_ms"]), nkey(e["count"])))

    # --- files across sessions
    sorder = {s["id"]: i for i, s in enumerate(sessions)}
    cross = {}
    for s_id, per_file in session_files:
        for key, n in per_file.items():
            cross.setdefault(key, {})[s_id] = n
    files_all = make_files(cross, sorder)

    # --- file ids and aliases (one table for every Files block)
    blocks = [s["files"] for s in sessions] + [files_all]
    keys = sorted({(f["repo"] or "", f["path"], f["repo"]) for blk in blocks for f in blk["files"]})
    fid = {}
    for _r, path, repo in keys:
        base = path.rsplit("/", 1)[-1]
        ext = os.path.splitext(base)[1]
        fid[(repo, path)] = (b.new_id("file"), b.alias("file", (repo, path)) + (ext if EXT_RE.match(ext) else ""),
                             b.alias("repo", repo))
    for blk in blocks:
        for f in blk["files"]:
            f["id"], f["alias"], f["repo_alias"] = fid[(f["repo"], f["path"])]

    running_sessions = sum(1 for s in sessions if s["running"])
    session_toks = [s["counts"]["tokens"] for s in sessions if s["counts"].get("tokens") is not None]
    data = {
        "v": 2,
        "generated_ms": now_ms,
        "counts": {
            "sessions": len(sessions),
            "running_sessions": running_sessions,
            "agents": sum(s["counts"]["agents"] for s in sessions),
            "running_agents": sum(s["counts"]["running"] for s in sessions),
            "tokens": sum(session_toks) if session_toks else None,
        },
        "default_session": next((s["id"] for s in sessions if s["running"]), None),
        "sessions": sessions,
        "fleet": {"nodes": fleet_nodes, "edges": fleet_edges},
        "files_all": files_all,
    }
    return scrub_all(data)


# ---------------------------------------------------------------- output

def dump_data(data):
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return (text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


class BuildError(Exception):
    pass


def render_html(data, template, app_js):
    """The served page as a snapshot: the data element holds the data (and asks no API), the app is inline."""
    for tag in (DATA_TAG, APP_TAG):
        n = template.count(tag)
        if n != 1:
            raise BuildError("template must contain %s exactly once (found %d)" % (tag, n))
    if "</script" in app_js.lower():
        raise BuildError("app.js must not contain '</script'")
    payload = '<script id="agents-data" type="application/json">%s</script>' % dump_data(data)
    # The data first: the app's text may end in what reads as the data element once its tag closes it,
    # and the escaped data holds no "<" to read as the script tag.
    return template.replace(DATA_TAG, payload).replace(APP_TAG, "<script>%s</script>" % app_js)


def write_private(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
        os.fchmod(fh.fileno(), 0o600)
        fh.write(text)


def load_map(map_file):
    if map_file:
        with open(map_file, encoding="utf-8") as fh:
            return json.load(fh)
    exe = shutil.which("flakelab")
    if not exe:
        raise BuildError("flakelab not found; pass --map-file")
    out = subprocess.run([exe, "sessions", "--map", "--json"], capture_output=True, check=True, timeout=120)
    return json.loads(out.stdout)


def parse_now(value):
    if value is None:
        return None
    if re.fullmatch(r"\d+", value):
        return int(value)
    ms = iso_ms(value)
    if ms is None:
        raise BuildError("--now must be ISO-8601 or epoch milliseconds")
    return ms


def summary(data):
    cols = ("sid8", "name", "agents", "running", "runs", "lanes", "inspect_nodes", "inspect_running", "faults")
    rows = [cols]
    for s in data["sessions"]:
        c = s["counts"]
        rows.append((s["sid"][:8], s["name"][:32], c["agents"], c["running"], c["runs"], c["lanes"],
                     c["inspect_nodes"], c["inspect_running"], c["faults"]))
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(cols))]
    return "\n".join("  ".join(str(v).ljust(w) for v, w in zip(r, widths)).rstrip() for r in rows) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--map-file", help="session map JSON (default: flakelab sessions --map --json)")
    ap.add_argument("--claude-dir", help="Claude projects dir (default: ~/.claude/projects)")
    ap.add_argument("--agy-dir", help="Antigravity brain dir (default: ~/.gemini/antigravity-cli/brain)")
    ap.add_argument("--session", action="append", default=[], help="only this session id (prefix ok); repeatable")
    ap.add_argument("--now", help="snapshot time, ISO-8601 or epoch ms (default: map generated)")
    ap.add_argument("--out", default=str(LANE_DIR / "page" / "agent-explorer.html"))
    ap.add_argument("--template", default=str(WEB_DIR / "agents.html"))
    ap.add_argument("--app-js", default=str(WEB_DIR / "agents.js"))
    args = ap.parse_args(argv)
    try:
        map_data = load_map(args.map_file)
        claude_dir = Path(args.claude_dir) if args.claude_dir else Path.home() / ".claude" / "projects"
        agy_dir = Path(args.agy_dir) if args.agy_dir else Path.home() / ".gemini" / "antigravity-cli" / "brain"
        data = build_data(map_data, claude_dir, Path.home(), tuple(args.session), parse_now(args.now), agy_dir=agy_dir)
        with open(args.template, encoding="utf-8") as fh:
            template = fh.read()
        with open(args.app_js, encoding="utf-8") as fh:
            app_js = fh.read()
        html = render_html(data, template, app_js)
        write_private(args.out, html)
    except (BuildError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print("build_explorer: %s" % exc, file=sys.stderr)
        return 2
    sys.stderr.write(summary(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
