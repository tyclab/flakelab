#!/usr/bin/env python3
"""agy's own tool-approval prompts in Herdr terminals, as question-inbox records (agy.approvals).

agy reports an open approval to Herdr as status `blocked`, kind `permission`, msg `Approve <Kind>: …`,
and runs no hook beside it. Every few seconds this lists the core's terminals: each such prompt of
an agy process gets one inbox record with the options "Allow once" and "Deny". A prompt that leaves
the terminal (answered there, or its agy gone) cancels its record, which takes the push down. A
phone answer is typed, as agy's own key for that choice, only after a fresh look finds the same
prompt: the same agy process and Herdr turn and status, and on screen the same menu, in a layout
this file knows for the running agy version. Otherwise nothing is typed, the record is cancelled and
a reminder says to answer in the terminal. A prompt whose record ended (expired after the inbox's
25 minutes, cancelled or answered) is not pushed again. Measured: docs/agents/cli-development.md.
"""

import os
import re
import secrets
import signal
import socket
import subprocess
import sys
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
SUBJECT = 2000    # characters of a command or a tool call in the question


class Layout:
    """One approval menu as agy draws it: the header over the prompt, the question, each option's
    text, the key line under them and the keys that choose "Allow once" and "Deny"."""

    def __init__(self, header, question, options, footer, keys):
        self.header, self.question, self.footer, self.keys = header, question, footer, keys
        self.options = [re.compile(option) for option in options]


ALWAYS = r" \(Persist to settings\.json\)"
# agy 1.5.28, measured 2026-12-11 in a Herdr terminal: a digit chooses its option and submits it.
SHELL = Layout("Command", "Run this command?",
               [r"Yes, run command",
                r"Yes, and always allow in this conversation for commands that start with '.+'",
                r"Yes, and always allow for commands that start with '.+'" + ALWAYS,
                r"No, cancel"],
               "↑/↓ Navigate · tab Amend · ctrl+g edit/expand command", {ALLOW: "1", DENY: "4"})
MCP = Layout("MCP", "Allow calling this tool?",
             [r"Yes, allow tool call",
              r"Yes, and always allow tool '.+' in this conversation",
              r"Yes, and always allow tool '.+'" + ALWAYS,
              r"No, deny tool call",
              r"No, and always deny tool '.+' in this conversation",
              r"No, and always deny tool '.+'" + ALWAYS],
             "↑/↓ Navigate · tab Amend", {ALLOW: "1", DENY: "4"})
# By agy version, then by the kind its status names ("Approve Bash: …", "Approve McpTool: …").
LAYOUTS = {"1.5.28": {"Bash": SHELL, "McpTool": MCP}}
DECISION = {"Bash": "allow this command?", "McpTool": "allow this MCP tool?"}

OPTION = re.compile(r"([> ]) (\d)\. (.+)")
RULE = re.compile(r"─+")
CALL = re.compile(r"● (.+?)(?: \(ctrl\+o to expand\))?")


def log(text):
    print(text, file=sys.stderr, flush=True)


def menu(text, layout):
    """The prompt of layout at the foot of a terminal's text: {block, subject, reason}, else None.

    block is the prompt from its header down, with the choice marker and the status bar beside
    `esc to cancel` taken out: what a fresh look compares. A line agy wrapped at the terminal's
    width goes on in column 0 (measured), so such a line joins the one before it with a space.
    Anything else, the amend input under option 4 among it, is not this layout.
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
    if (marked != 1 or [number for number, _ in options] != list(range(1, len(layout.options) + 1))
            or not all(pattern.fullmatch(option) for pattern, (_, option) in zip(layout.options, options))):
        return None
    found = (shell if layout is SHELL else tool)(lines, question)
    if not found:
        return None
    top, subject, reason = found
    block = [re.sub(r"^> (\d)\. ", r"  \1. ", line) for line in lines[top:-1]] + ["esc to cancel"]
    return {"block": "\n".join(block), "subject": subject[:SUBJECT], "reason": reason}


def framed(lines, index, header):
    """Whether lines[index] is the blank line under agy's header and its rule."""
    return index >= 2 and not lines[index] and RULE.fullmatch(lines[index - 1]) and lines[index - 2] == header


def shell(lines, question):
    """(top, command, reason) of the shell prompt above its question line."""
    end = question - 1
    if end < 1 or lines[end]:
        return None
    ask = next((index for index in range(end - 1, -1, -1) if lines[index] == "Requesting permission for:"), None)
    if ask is None:
        return None
    command = lines[ask + 1:end]
    if not command or not command[0].startswith("   ") or any(not line or line[0].isspace() for line in command[1:]):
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
    return top - 2, " ".join(line.strip() for line in command), reason


def tool(lines, question):
    """(top, server/tool with the arguments agy shows on its call line, None) above the MCP question."""
    name = lines[question - 2] if question >= 2 else ""
    if lines[question - 1] or not name or name[0].isspace() or not framed(lines, question - 3, MCP.header):
        return None
    top = question - 5
    calls = (CALL.fullmatch(line) for line in reversed(lines[:top]) if line.startswith(f"● {name}("))
    call = next((match[1] for match in calls if match), name)
    return top, call, None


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


class Watcher:
    """One look every INTERVAL; records by prompt, keyed (terminal, agy pid, its start, Herdr turn, msg)."""

    def __init__(self, box, core=None, transport=questions.Transport, version=agy_version, clock=time.monotonic):
        self.box, self.version, self.clock = box, version, clock
        self.connect = core or (lambda: Core(socket_path()))
        self.inbox = transport()
        self.core = None
        self.records, self.ended, self.seen, self.versions = {}, set(), {}, {}
        self.unread = None  # why the last look at the core failed, logged once

    # -- the core -------------------------------------------------------------------------------

    def terminals(self):
        if self.core is None:
            self.core = self.connect()
        return self.core.call("terminal.list", {})["terminals"]

    def drop(self):
        if self.core is not None:
            try:
                self.core.close()
            except OSError:
                pass
        self.core = None

    @staticmethod
    def agy(terminal, procs):
        """(pid, start) of the agy conversation process at or below the terminal's process."""
        root = terminal.get("pid")
        pid = agy_lane.process(root, procs) if isinstance(root, int) else None
        return (pid, procs.start(pid)) if pid else None

    def shown(self):
        """{key: (terminal, agy)} for every approval the core shows now."""
        procs = session_map.Procs()
        found = {}
        for terminal in self.terminals():
            agy = self.agy(terminal, procs) if approval(terminal) else None
            if agy and agy[1] is not None:
                key = (terminal["address"], *agy, terminal.get("turn"), terminal["status"]["msg"])
                found[key] = terminal, agy
        return found

    # -- one look -------------------------------------------------------------------------------

    def cycle(self):
        try:
            shown = self.shown()
        except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
            # No look at the terminals: open records stay, and a phone answer finds no prompt to type into.
            if self.unread is None:
                log(f"agy-approvals: Herdr core not read: {error}")
            self.unread = str(error)
            self.drop()
            shown = None
        if shown is not None:
            if self.unread is not None:
                log("agy-approvals: Herdr core read again")
                self.unread = None
            for key in list(self.records):
                if key not in shown:
                    self.withdraw(self.records.pop(key))
            self.ended &= set(shown)
            self.seen = {key: since for key, since in self.seen.items() if key in shown}
            self.versions = {agy: known for agy, known in self.versions.items() if any(key[1:3] == agy for key in shown)}
            for key, (terminal, agy) in shown.items():
                if key not in self.records and key not in self.ended:
                    self.open(self.core, key, terminal, agy)
        for key in list(self.records):
            self.follow(key)

    def open(self, core, key, terminal, agy):
        """The record for a newly shown prompt; none yet while its menu may still be drawing."""
        address, msg = terminal["address"], terminal["status"]["msg"]
        kind = msg.removeprefix("Approve ").partition(":")[0]
        since = self.seen.setdefault(key, self.clock())
        if agy not in self.versions:
            self.versions[agy] = self.version(agy[0])
        version = self.versions[agy]
        layout = LAYOUTS.get(version, {}).get(kind)
        found = None
        if layout:
            try:
                found = menu(core.call("terminal.read", {"terminal": address, "lines": HISTORY})["text"], layout)
            except (Refusal, OSError, ValueError, KeyError, TypeError):
                found = None
            if not found and self.clock() - since < SETTLE:
                return
        why = (None if found else f"agy {version} has no prompt layout flakelab knows" if not layout
               else "flakelab does not recognise the menu on screen")
        folder = (terminal.get("foreground") or {}).get("cwd") or terminal.get("cwd") or ""
        name = terminal.get("name") or f"terminal {address}" + (f" ({os.path.basename(folder)})" if folder else "")
        where = f"{name} on {self.box}"
        lines = [f"{where}: {DECISION.get(kind, 'allow this action?')}",
                 found["subject"] if found else msg.removeprefix("Approve ")]
        if found and found["reason"]:
            lines.append("Reason: " + found["reason"])
        if why:
            lines.append(f"A phone answer cannot be typed ({why}): answer in the terminal.")
        self.records[key] = {
            "id": str(uuid.uuid4()), "token": secrets.token_hex(32), "created": False, "terminal": address,
            "agy": agy, "turn": key[3], "msg": msg, "layout": layout if found else None,
            "block": found["block"] if found else None, "why": why, "where": where,
            "create": {"question": "\n".join(lines)[:12000], "options": [ALLOW, DENY], "agent": "agy",
                       "context": f"Herdr terminal {address}, folder {folder}, agy {version or 'of unknown version'}.",
                       "project": folder[:1000], "host": self.box[:200]}}
        log(f"agy-approvals: {address} {kind} prompt at turn {key[3]}"
            + (f"; not answerable from the phone: {why}" if why else ""))

    def post(self, record, op, **extra):
        return self.inbox.post({"id": record["id"], "token": record["token"], "op": op, **extra})

    def follow(self, key):
        """Create the record or poll it; act on a phone answer or on its end in the inbox."""
        record = self.records[key]
        try:
            reply = self.post(record, "poll") if record["created"] else self.post(record, "create", **record["create"])
        except questions.ProtocolError:
            # The inbox refuses this record (it never saw it, or will not take it): it ends here.
            log(f"agy-approvals: the inbox refused the record for {record['terminal']}")
            self.finish(key)
            return
        except ConnectionError:
            return  # created or not, the same id and body go again at the next look
        record["created"] = True
        status = reply.get("status")
        if status == "answered":
            self.answered(key, str(reply.get("answer", "")))
        elif status != "pending":
            self.finish(key)  # expired, cancelled, or delivered: never pushed again

    def finish(self, key):
        self.records.pop(key, None)
        self.ended.add(key)

    def withdraw(self, record):
        """The prompt left the terminal: take its record and push down."""
        try:
            self.post(record, "cancel")  # also when a create's reply was lost
        except (ConnectionError, ValueError):
            pass  # never created, or unpolled: the inbox expires it within 90 s
        log(f"agy-approvals: {record['terminal']} prompt at turn {record['turn']} left the terminal")

    def answered(self, key, answer):
        record = self.records[key]
        why = self.typed(record, answer)
        try:
            self.post(record, "cancel" if why else "delivered")
        except (ConnectionError, ValueError):
            pass
        self.finish(key)
        if why is None:
            log(f"agy-approvals: typed {answer} into {record['terminal']}")
            return
        log(f"agy-approvals: {answer[:40]!r} not typed into {record['terminal']}: {why}")
        note = {"id": str(uuid.uuid4()), "token": secrets.token_hex(32), "op": "remind",
                "question": f"{record['where']}: “{answer[:200]}” "
                            f"{'may not have reached' if record.get('unsure') else 'was not typed into'} agy: {why}. "
                            "Answer in the terminal.",
                "options": [], **{name: record["create"][name] for name in ("context", "agent", "project", "host")}}
        try:
            self.inbox.post(note)
        except (ConnectionError, ValueError):
            log("agy-approvals: the reminder could not reach the inbox")

    def same(self, record, terminal):
        procs = session_map.Procs()
        return (approval(terminal) and terminal.get("address") == record["terminal"]
                and terminal.get("turn") == record["turn"] and terminal["status"]["msg"] == record["msg"]
                and self.agy(terminal, procs) == record["agy"])

    def typed(self, record, answer):
        """Type the answer's key into the record's prompt: None, else why nothing was typed."""
        if answer not in (ALLOW, DENY):
            return "the reply was neither Allow once nor Deny"
        if record["why"]:
            return record["why"]
        address = record["terminal"]
        try:
            core = self.core or self.connect()
            self.core = core
            if not self.same(record, core.call("terminal.get", {"terminal": address})):
                return "the prompt is no longer showing"
            found = menu(core.call("terminal.read", {"terminal": address, "lines": HISTORY})["text"], record["layout"])
            if not found or found["block"] != record["block"]:
                return "the terminal shows another prompt or a changed menu"
            # Last, nearest the key: still the same prompt.
            if not self.same(record, core.call("terminal.get", {"terminal": address})):
                return "the prompt is no longer showing"
        except RpcError as error:
            return f"Herdr refused: {error}"
        except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
            self.drop()
            return f"Herdr could not be read: {error}"
        try:
            pressed = core.call("terminal.keys", {"terminal": address, "keys": [record["layout"].keys[answer]]})
        except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
            self.drop()
            record["unsure"] = True
            return f"Herdr did not confirm the key ({error})"
        if pressed.get("turn") != record["turn"]:
            log(f"agy-approvals: {address} was at turn {pressed.get('turn')} when the key went in, not {record['turn']}")
        return None

    def close(self):
        """On stop: every record this run made comes down; the prompts stay in their terminals."""
        for record in self.records.values():
            if record["created"]:
                try:
                    self.post(record, "cancel")
                except (ConnectionError, ValueError):
                    pass
        self.records.clear()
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
        return 2  # RestartPreventExitStatus: a restart would find none either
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
