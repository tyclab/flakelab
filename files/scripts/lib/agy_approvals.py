#!/usr/bin/env python3
"""agy's own tool-approval prompts in Herdr terminals, as question-inbox records (agy.approvals).

agy reports an open approval to Herdr as status `blocked`, kind `permission`, msg `Approve <Kind>: …`,
and runs no hook beside it. Every few seconds this lists the core's terminals and reads the screen
of each such prompt of an agy process: each prompt gets one inbox record with the options "Allow
once" and "Deny". A prompt that leaves the terminal (answered there, or its agy gone), or that
another prompt replaces, cancels its record, which takes the push down. A phone answer is typed, as
agy's own key for that choice, only after a fresh look finds the same prompt: the same core, agy
process, Herdr turn and status, and on screen the same menu, in a layout this file knows for the
running agy version. Otherwise nothing is typed, the record is cancelled and a reminder says why. A
prompt whose record ended (expired after the inbox's 25 minutes, cancelled or answered) is not
pushed again; the records and the ended prompts outlive a restart of the service, so a restart
pushes nothing twice. Measured: docs/agents/cli-development.md.
"""

import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid

import agy_lane
from herdr_core import Core, Refusal, RpcError, socket_path
import questions
import session_map

ALLOW, DENY = "Allow once", "Deny"
INTERVAL = 3      # seconds between looks; the inbox expires a record nobody polls for 90 s
HISTORY = 100     # lines above the screen a long prompt may start in
SETTLE = 6        # seconds a prompt's menu may take to show before its record goes out without it
OUTAGE = 60       # seconds without a look at the core before the open records come down
SUBJECT = 2000    # characters of a command or a tool call in the question
TRANSCRIPT_TAIL = 4 * 1024 * 1024  # bytes read from the tail of transcript_full.jsonl


class Layout:
    """One approval menu as agy draws it: the header over the prompt, the question, each option's
    text ({tool}: the MCP tool its status names), the key line under them and the keys that choose
    "Allow once" and "Deny"."""

    def __init__(self, header, question, options, footer, keys):
        self.header, self.question, self.options, self.footer, self.keys = header, question, options, footer, keys


ALWAYS = r" \(Persist to settings\.json\)"
# agy 1.5.28 and 1.5.29, measured 2026-12-11: a digit chooses its option and submits it.
SHELL = Layout("Command", "Run this command?",
               [r"Yes, run command",
                r"Yes, and always allow in this conversation for commands that start with '.+'",
                r"Yes, and always allow for commands that start with '.+'" + ALWAYS,
                r"No, cancel"],
               "↑/↓ Navigate · tab Amend · ctrl+g edit/expand command", {ALLOW: "1", DENY: "4"})
MCP = Layout("MCP", "Allow calling this tool?",
             [r"Yes, allow tool call",
              r"Yes, and always allow tool '{tool}' in this conversation",
              r"Yes, and always allow tool '{tool}'" + ALWAYS,
              r"No, deny tool call",
              r"No, and always deny tool '{tool}' in this conversation",
              r"No, and always deny tool '{tool}'" + ALWAYS],
             "↑/↓ Navigate · tab Amend", {ALLOW: "1", DENY: "4"})
# By agy version, then by the kind its status names ("Approve Bash: …", "Approve McpTool: …", …).
LAYOUTS = {
    "1.5.28": {"Bash": SHELL, "McpTool": MCP},
    "1.5.29": {"Bash": SHELL, "McpTool": MCP, "RunWorkflow": SHELL},
}
DECISION = {"Bash": "allow this command?", "McpTool": "allow this MCP tool?", "RunWorkflow": "allow this workflow?"}

OPTION = re.compile(r"([> ]) (\d)\. (.+)")
RULE = re.compile(r"─+")
# agy cuts a call line that does not fit with "..." and never wraps it (measured).
CALL = re.compile(r"● ([^\s(]+)\((.*)\)")
EXPAND = " (ctrl+o to expand)"
GONE = "the prompt is no longer showing"


def log(text):
    print(text, file=sys.stderr, flush=True)


def squash(text):
    return re.sub(r"\s+", "", text)


def menu(text, layout, msg):
    """The prompt of layout at the foot of a terminal's text, for the status msg Herdr shows:
    {block, subject, reason, cut}, else None.

    block is the prompt from its header down (an MCP prompt's from its call line), with the choice
    marker and the status bar beside `esc to cancel` taken out: what a fresh look compares. agy
    wraps a long line at the terminal's width and goes on in column 0 (measured); the subject keeps
    those line breaks, as the terminal shows them. Anything else, the amend input under option 4
    among it, and a menu that does not match msg, is not this layout.
    """
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    if len(lines) < 4 or not lines[-1].startswith("esc to cancel") or lines[-2].strip() != layout.footer or lines[-3]:
        return None
    asked = [index for index, line in enumerate(lines[:-3]) if line == layout.question]
    if not asked:
        return None
    question = asked[-1]
    named = msg.partition(": ")[2]
    patterns = [re.compile(option.replace("{tool}", re.escape(named))) for option in layout.options]
    options, marked = [], 0
    for line in lines[question + 1:-3]:
        match = OPTION.fullmatch(line)
        if match:
            marked += match[1] == ">"
            options.append([int(match[2]), match[3]])
        elif options and line and not line[0].isspace():
            options[-1][1] += " " + line
        else:
            return None
    if (marked != 1 or [number for number, _ in options] != list(range(1, len(patterns) + 1))
            or not all(pattern.fullmatch(option) for pattern, (_, option) in zip(patterns, options))):
        return None
    found = (shell if layout is SHELL else tool)(lines, question, named)
    if not found:
        return None
    top, subject, reason, cut = found
    block = [re.sub(r"^> (\d)\. ", r"  \1. ", line) for line in lines[top:-1]] + ["esc to cancel"]
    return {"block": "\n".join(block), "subject": subject[:SUBJECT], "reason": reason, "cut": cut}


def framed(lines, index, header):
    """Whether lines[index] is the blank line under agy's header and its rule."""
    return index >= 2 and not lines[index] and RULE.fullmatch(lines[index - 1]) and lines[index - 2] == header


def shell(lines, question, named):
    """(top, command, reason, False) of the shell prompt above its question line.

    Each line of the command is indented three spaces, its own indentation after them; a blank
    line of it shows blank, and a wrapped line goes on in column 0 (measured). The status msg
    carries the command with its whitespace collapsed, cut after 74 characters with "…".
    """
    end = question - 1
    if end < 1 or lines[end]:
        return None
    ask = next((index for index in range(end - 1, -1, -1) if lines[index] == "Requesting permission for:"), None)
    if ask is None:
        return None
    command = lines[ask + 1:end]
    if (not command or not command[0].startswith("   ") or not command[-1]
            or any(line and line[0].isspace() and not line.startswith("   ") for line in command)):
        return None
    text = "\n".join(line[3:] if line.startswith("   ") else line for line in command)
    want = named.removesuffix("…")
    if not (squash(text).startswith(squash(want)) if named.endswith("…") else squash(text) == squash(want)):
        return None
    reason, top = None, ask - 1
    if top >= 0 and lines[top]:
        start = next((index for index in range(top, -1, -1) if lines[index].startswith("Reason: ")), None)
        if start is None or any(not line for line in lines[start:ask]):
            return None
        reason = " ".join(lines[start:ask]).removeprefix("Reason: ")
        top = start - 1
    if not framed(lines, top, SHELL.header):
        return None
    return top - 2, text, reason, False


def tool(lines, question, named):
    """(top, server/tool(arguments), None, cut) of the MCP prompt above its question line.

    The tool's call line stands in the contiguous block of `● ` call lines right above the prompt,
    a blank line between (measured for single calls and parallel tool-call batches), and is part
    of the prompt: two calls of one tool differ there. Zero matches or more than one call line for
    named in that block (ambiguous arguments) return None. Arguments agy cut with "..." do not show
    what the call does, so a phone answer to them is not typed (cut).
    """
    header = question - 5
    if (header < 2 or lines[question - 1] or lines[question - 2] != named
            or not framed(lines, question - 3, MCP.header) or lines[header - 1]):
        return None
    prefix = f"● {named}("
    matches, index = [], header - 2
    while index >= 0 and lines[index].startswith("● "):
        if lines[index].startswith(prefix):
            matches.append((index, CALL.fullmatch(lines[index].removesuffix(EXPAND))))
        index -= 1
    if len(matches) != 1 or matches[0][1] is None:
        return None
    top, call = matches[0]
    arguments, cut = call[2], call[2].endswith("...")
    if not cut and arguments:
        try:
            complete = isinstance(json.loads(arguments), dict)
        except ValueError:
            complete = False
        if not complete:
            return None
    return top, f"{named}({arguments})", None, cut


def mcp_call_args(entry, named):
    """Arguments dict if transcript tool_call entry invokes MCP tool named (server/tool), else None."""
    if not isinstance(entry, dict) or not isinstance(entry.get("args"), dict):
        return None
    args = entry["args"]
    if entry.get("name") == "call_mcp_tool":
        server, tool_name, inner = args.get("ServerName"), args.get("ToolName"), args.get("Arguments")
        if (isinstance(server, str) and isinstance(tool_name, str)
                and f"{server}/{tool_name}" == named and isinstance(inner, dict)):
            return inner
        return None
    server, sep, tool_name = named.partition("/")
    return args if sep and entry.get("name") == f"mcp_{server}_{tool_name}" else None


def transcript_args(pid, procs, named, prefix):
    """Full compact JSON arguments for a cut MCP call line from agy's live transcript, else None."""
    session = session_map.agy_session(procs, pid)
    if not session or not agy_lane.UUID.fullmatch(session):
        return None
    base = agy_lane.cli_dir() / "brain" / session
    logs = base / ".system_generated" / "logs"
    path = logs / "transcript_full.jsonl"
    if any(folder.is_symlink() for folder in (base, base / ".system_generated", logs)):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            offset = max(0, os.fstat(fd).st_size - TRANSCRIPT_TAIL)
            stream.seek(offset)
            data = stream.read()
    except OSError:
        return None
    raw_lines = data.splitlines()[1:] if offset > 0 else data.splitlines()
    for raw_line in reversed(raw_lines):
        if not raw_line:
            continue
        try:
            step = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(step, dict):
            continue
        if step.get("type") == "USER_INPUT":
            return None
        if step.get("type") != "PLANNER_RESPONSE":
            continue
        calls = step.get("tool_calls")
        if not isinstance(calls, list):
            return None
        matches = []
        for entry in calls:
            inner = mcp_call_args(entry, named)
            if inner is None:
                continue
            compact = json.dumps(inner, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            escaped = compact.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            if compact.startswith(prefix) or escaped.startswith(prefix):
                matches.append(compact)
        return matches[0] if len(matches) == 1 else None
    return None


def agy_version(pid):
    """The version of the binary a running agy was started from; None when it cannot be read."""
    try:
        found = subprocess.run([str(session_map.proc_root() / str(pid) / "exe"), "--version"], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=15,
                               env={**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
    except (OSError, subprocess.SubprocessError):
        return None
    words = found.stdout.split()
    return words[0] if found.returncode == 0 and len(words) == 1 and re.fullmatch(r"\d+(?:\.\d+)+", words[0]) else None


def approval(terminal):
    """Whether a terminal of the core shows one of agy's tool approvals."""
    status = terminal.get("status") if isinstance(terminal.get("status"), dict) else {}
    return (terminal.get("state") == "live" and "/" not in str(terminal.get("address", ""))
            and status.get("app") == "antigravity" and status.get("state") == "blocked"
            and status.get("kind") == "permission" and str(status.get("msg", "")).startswith("Approve "))


def state_path():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    return runtime / "flakelab-agy-approvals" / "state.json"


class Watcher:
    """One look every INTERVAL. A prompt's base is (terminal, agy pid, its start, Herdr turn, msg),
    its identity the base and its menu block; one record per base at a time."""

    def __init__(self, box, core=None, transport=questions.Transport, version=agy_version, clock=time.monotonic,
                 state=None):
        self.box, self.version, self.clock = box, version, clock
        self.connect = core or (lambda: Core(socket_path()))
        self.inbox = transport()
        self.core = None
        self.state = Path(state) if state else state_path()
        self.records, self.ended, self.seen, self.versions = {}, set(), {}, {}
        self.unread, self.unread_since, self.saved = None, None, None
        self.load()

    # -- state that outlives a restart -------------------------------------------------------------

    def load(self):
        try:
            data = json.loads(self.state.read_text())
            self.records = {tuple(record["base"]): record for record in data["records"]}
            self.ended = {tuple(identity) for identity in data["ended"]}
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError) as error:
            log(f"agy-approvals: {self.state} not read, starting without it: {error}")
            self.records, self.ended = {}, set()

    def save(self):
        text = json.dumps({"records": list(self.records.values()), "ended": sorted(self.ended, key=repr)})
        if text == self.saved:
            return
        try:
            self.state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=self.state.parent, delete=False) as out:
                out.write(text)
            os.replace(out.name, self.state)  # NamedTemporaryFile creates it 0600
            self.saved = text
        except OSError as error:
            log(f"agy-approvals: {self.state} not written: {error}")

    # -- the core -------------------------------------------------------------------------------

    def ensure(self):
        if self.core is None:
            self.core = self.connect()
        return self.core

    def drop(self):
        if self.core is not None:
            try:
                self.core.close()
            except OSError:
                pass
        self.core = None

    @staticmethod
    def agy(terminal, procs):
        """(pid, start) of the agy conversation process at or below the terminal's foreground
        process (a lane's launcher, or a shell's foreground agy); a stopped one shows no prompt."""
        root = (terminal.get("foreground") or {}).get("pid") or terminal.get("pid")
        pid = agy_lane.process(root, procs) if isinstance(root, int) else None
        fields = procs.stat(pid) if pid else None
        return (pid, procs.start(pid)) if fields and fields[0] not in ("T", "t") else None

    def version_of(self, agy, procs):
        self.versions = {known: value for known, value in self.versions.items() if procs.start(known[0]) == known[1]}
        if agy not in self.versions:
            self.versions[agy] = self.version(agy[0])
        return self.versions[agy]

    def read(self, core, address, layout, msg, pid=None, procs=None):
        try:
            text = core.call("terminal.read", {"terminal": address, "lines": HISTORY})["text"]
        except RpcError:
            return None  # the terminal went between the list and the read
        found = menu(text, layout, msg)
        if found and found["cut"] and layout is MCP and pid is not None and procs is not None:
            named = msg.partition(": ")[2]
            if found["subject"].startswith(named + "(") and found["subject"].endswith("...)"):
                prefix = found["subject"].removeprefix(named + "(").removesuffix("...)")
                full = transcript_args(pid, procs, named, prefix)
                if full is not None:
                    subject = f"{named}({full})"
                    if len(subject) <= SUBJECT:
                        found.update(subject=subject, block=found["block"] + "\n" + full, cut=False)
                    else:
                        found.update(subject=subject[:SUBJECT], oversize=True)
        return found

    def look(self):
        """{base: prompt} for every approval the core shows now, with its menu read from the screen."""
        core = self.ensure()
        procs = session_map.Procs()
        shown = {}
        for terminal in core.call("terminal.list", {})["terminals"]:
            agy = self.agy(terminal, procs) if approval(terminal) else None
            if not agy or agy[1] is None:
                continue
            msg = terminal["status"]["msg"]
            kind = msg.removeprefix("Approve ").partition(":")[0]
            version = self.version_of(agy, procs)
            layout = LAYOUTS.get(version, {}).get(kind)
            found = self.read(core, terminal["address"], layout, msg, agy[0], procs) if layout else None
            shown[(terminal["address"], *agy, terminal.get("turn"), msg)] = {
                "terminal": terminal, "kind": kind, "version": version, "layout": layout, "found": found}
        return shown

    # -- one look -------------------------------------------------------------------------------

    def cycle(self):
        try:
            shown = self.look()
        except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
            self.blind(error)
        else:
            if self.unread is not None:
                log("agy-approvals: Herdr core read again")
            self.unread = self.unread_since = None
            self.reconcile(shown)
        for base in list(self.records):
            self.follow(base)
        self.save()

    def blind(self, error):
        """No look at the terminals: a phone answer finds no prompt to type into, and after OUTAGE
        the open records come down, so a gone core's prompts do not stay on the phone."""
        if self.unread is None:
            log(f"agy-approvals: Herdr core not read: {error}")
            self.unread, self.unread_since = str(error), self.clock()
        self.drop()
        if self.clock() - self.unread_since >= OUTAGE:
            for base in list(self.records):
                self.withdraw(self.records[base])
                self.finish(base)

    def reconcile(self, shown):
        for base, record in list(self.records.items()):
            now = shown.get(base)
            found = now and now["found"]
            if now is None or (found and record["block"] is not None and found["block"] != record["block"]):
                # Answered in the terminal, its agy gone, or another prompt at the same turn and msg.
                self.withdraw(self.records.pop(base))
        self.ended = {identity for identity in self.ended if identity[:5] in shown}
        self.seen = {base: since for base, since in self.seen.items() if base in shown}
        for base, now in shown.items():
            if base in self.records:
                continue
            found = now["found"]
            if found:
                if base + (found["block"],) not in self.ended:
                    self.open(base, now)
                continue
            # No menu read (yet): one that ended may be flickering, a new one may still be drawing.
            since = self.seen.setdefault(base, self.clock())
            settled = not now["layout"] or self.clock() - since >= SETTLE
            if settled and not any(identity[:5] == base for identity in self.ended):
                self.open(base, now)

    def open(self, base, now):
        terminal, kind, version, layout, found = now["terminal"], now["kind"], now["version"], now["layout"], now["found"]
        address, msg = base[0], base[4]
        if found and found.get("oversize"):
            why = f"the tool call exceeds {SUBJECT} characters, so the phone does not see all of it"
        elif found and found["cut"]:
            why = "agy shows the call's arguments cut, so the phone does not see them"
        elif found:
            why = None
        elif version is None:
            why = "flakelab cannot read the version of this agy"
        elif not layout:
            why = (f"flakelab knows no {kind} prompt of agy {version}" if version in LAYOUTS
                   else f"flakelab knows no prompt layout of agy {version}")
        else:
            why = "flakelab does not recognise the menu on screen"
        folder = (terminal.get("foreground") or {}).get("cwd") or terminal.get("cwd") or ""
        place = os.path.basename(folder.rstrip("/")) or folder
        name = terminal.get("name") or f"terminal {address}" + (f" ({place})" if place else "")
        where = f"{name} on {self.box}"
        headline = (f"{where}: approve in terminal (cannot answer from phone)"
                    if why else f"{where}: {DECISION.get(kind, 'allow this action?')}")
        lines = [headline, found["subject"] if found else msg.removeprefix("Approve ")]
        if found and found["reason"]:
            lines.append("Reason: " + found["reason"])
        if why:
            lines.append(f"Answer in the terminal: {why}.")
        self.records[base] = {
            "id": str(uuid.uuid4()), "token": secrets.token_hex(32), "created": False, "base": list(base),
            "core": self.core.id if self.core else None, "kind": kind, "version": version,
            "block": found["block"] if found else None, "why": why, "where": where,
            "create": {"question": "\n".join(lines)[:12000], "options": [] if why else [ALLOW, DENY], "agent": "agy",
                       "context": f"Herdr terminal {address}, folder {folder}, agy {version or 'of unknown version'}.",
                       "project": folder[:1000], "host": self.box[:200]}}
        log(f"agy-approvals: {address} {kind} prompt at turn {base[3]}"
            + (f"; not answerable from the phone: {why}" if why else ""))

    def post(self, record, op, **extra):
        return self.inbox.post({"id": record["id"], "token": record["token"], "op": op, **extra})

    def follow(self, base):
        """Create the record or poll it; act on a phone answer or on its end in the inbox."""
        record = self.records[base]
        op = "remind" if record["why"] else "create"
        try:
            reply = (self.post(record, "poll") if record["created"] and not record["why"]
                     else self.post(record, op, **record["create"]))
        except questions.ProtocolError:
            # The inbox refuses this record (it never saw it, or will not take it): it ends here.
            log(f"agy-approvals: the inbox refused the record for {record['base'][0]}")
            self.finish(base)
            return
        except ConnectionError:
            return  # created or not, the same id and body go again at the next look
        record["created"] = True
        status = reply.get("status")
        if status == "answered":
            self.answered(base, str(reply.get("answer", "")))
        elif status not in ("pending", "reminder_pending"):
            self.finish(base)  # reminded, expired, cancelled, or delivered: never pushed again

    def finish(self, base):
        record = self.records.pop(base, None)
        if record is not None:
            self.ended.add(base + (record["block"],))

    def withdraw(self, record):
        """The prompt left the terminal: take its record and push down."""
        try:
            self.post(record, "cancel")  # also when a create's reply was lost
        except (ConnectionError, ValueError):
            pass  # never created, or unpolled: the inbox expires it within 90 s
        log(f"agy-approvals: {record['base'][0]} prompt at turn {record['base'][3]} came down")

    def answered(self, base, answer):
        record = self.records[base]
        why = self.typed(record, answer)
        try:
            self.post(record, "cancel" if why else "delivered")
        except (ConnectionError, ValueError):
            pass
        self.finish(base)
        if why is None:
            log(f"agy-approvals: typed {answer} into {record['base'][0]}")
            return
        log(f"agy-approvals: {answer[:40]!r} not typed into {record['base'][0]}: {why}")
        verb = "may not have reached" if record.get("unsure") else "was not typed into"
        note = {"id": str(uuid.uuid4()), "token": secrets.token_hex(32), "op": "remind",
                "question": f"{record['where']}: “{answer[:200]}” {verb} agy: {why}."
                            + ("" if why == GONE else " Answer in the terminal."),
                "options": [], **{name: record["create"][name] for name in ("context", "agent", "project", "host")}}
        try:
            self.inbox.post(note)
        except (ConnectionError, ValueError):
            log("agy-approvals: the reminder could not reach the inbox")

    def same(self, record, terminal):
        address, pid, start, turn, msg = record["base"]
        return (approval(terminal) and terminal.get("address") == address and terminal.get("turn") == turn
                and terminal["status"]["msg"] == msg and self.agy(terminal, session_map.Procs()) == (pid, start))

    def typed(self, record, answer):
        """Type the answer's key into the record's prompt: None, else why nothing was typed."""
        if answer not in (ALLOW, DENY):
            return "the reply was neither Allow once nor Deny"
        if record["why"]:
            return record["why"]
        address, msg = record["base"][0], record["base"][4]
        layout = LAYOUTS[record["version"]][record["kind"]]
        try:
            core = self.ensure()
            if core.id != record["core"]:
                return "the Herdr core is another one"
            if not self.same(record, core.call("terminal.get", {"terminal": address})):
                return GONE
            found = self.read(core, address, layout, msg, record["base"][1], session_map.Procs())
            if not found or found["block"] != record["block"] or found["cut"]:
                return "the terminal shows another prompt or a changed menu"
            # Last, nearest the key: still the same prompt.
            if not self.same(record, core.call("terminal.get", {"terminal": address})):
                return GONE
        except RpcError as error:
            return f"Herdr refused: {error}"
        except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
            self.drop()
            return f"Herdr could not be read: {error}"
        try:
            pressed = core.call("terminal.keys", {"terminal": address, "keys": [layout.keys[answer]]})
        except RpcError as error:
            return f"Herdr refused the key: {error}"
        except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
            self.drop()
            record["unsure"] = True
            return f"Herdr did not confirm the key ({error})"
        if pressed.get("turn") != record["base"][3]:
            log(f"agy-approvals: {address} was at turn {pressed.get('turn')} when the key went in, "
                f"not {record['base'][3]}")
        return None

    def close(self):
        """On stop the records stay in the inbox and in the state file: a restart within the inbox's
        90 s lease takes them over, and without one the inbox expires them and clears their push."""
        self.save()
        self.drop()

    def run(self):
        while True:
            self.cycle()
            time.sleep(INTERVAL)


def stop(*_):
    sys.exit(0)


def main():
    box = os.environ.get("FLAKELAB_BOX_NAME") or socket.gethostname()
    try:
        watcher = Watcher(box)
    except ValueError as error:  # no NOTIFY_WEBHOOK_URL: the message names the variable, never a value
        log(f"agy-approvals: {error}")
        return 2  # the unit starts it again: the secrets may not be readable yet at boot
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(number, stop)
    log(f"agy-approvals: watching the Herdr core at {socket_path()} for agy approvals on {box}")
    try:
        watcher.run()
    finally:
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(number, signal.SIG_IGN)
        watcher.close()


if __name__ == "__main__":
    sys.exit(main())
