"""Shared stdio MCP question tool for Claude, Codex and agy, the hook that sends Claude Code's own question
dialog to the same inbox, and the hook that asks there before agy prompts for an MCP tool; no background
observer."""

import itertools
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import signal
import socket
import sys
import textwrap
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

INSTRUCTIONS = (
    "Use ask_question for a necessary clarification or decision, not routine progress "
    "or permission already given. The user answers from what each surface shows: the "
    "terminal dialog shows three lines (the question, then the numbered options); the "
    "phone and watch push shows the question from its start and, for one or two options, one "
    "button each; context is shown in full only in the Home Assistant inbox record. So the "
    "question's first line names the target and decision and its second line the recommendation "
    "with its reason; then, brief and on point, each option's pros and cons and the decision's "
    "impact including downstream effects elsewhere. Keep only nonessential validation "
    "details in context. Prefer "
    "two action labels of 1-3 words, aiming for 20 characters or fewer; keep the target "
    "in the question, not repeated in each label. The first terminal or phone answer wins. "
    "Wait for it before dependent work, even if the call moves to the background. If unavailable, "
    "cancelled or expired, ask in the conversation; never infer an answer. For two to four "
    "decisions at once, pass questions instead of question: one entry per decision, each "
    "written as above and answerable alone. Each gets its own phone push and inbox record, "
    "the terminal dialogs open one after another, and the call returns once every decision "
    "is answered or failed, naming each one's answer or error; ask the unanswered ones "
    "again. Tool permissions use native approval flows."
)
# What a client does with the tool's dialog, said first: Claude Code has a dialog of its own that shows a whole
# decision and that the hook below carries to the phone; agy answers the dialog request with a cancel at once.
# agy-workaround https://github.com/google-antigravity/antigravity-cli/issues/2191: that cancel (since agy
# 1.5.23) leaves this tool without a terminal dialog in agy, so an interactive agy is sent to its own. Change
# back when agy shows an MCP dialog again: drop the agy entry, and agy asks here for terminal, phone and watch.
BY_AGENT = {
    "claude": "In an interactive Claude Code session ask with the native AskUserQuestion dialog, not with this "
              "tool: it shows every decision whole, up to four as tabs, and flakelab sends it to the phone and "
              "watch as well. ask_question is for a session without a terminal dialog, such as claude -p. ",
    "agy": "In an interactive agy session ask with your built-in ask_question dialog, not with this tool: agy "
           "shows no terminal dialog for this tool, so its question would reach the phone only. This tool is "
           "for a session without a terminal dialog, such as agy -p. ",
}


def instructions(agent):
    return BY_AGENT.get(agent, "") + INSTRUCTIONS


QUESTION = {"type": "string", "minLength": 1, "maxLength": 12000,
            "description": "One decision, answerable alone, without context or earlier messages. "
                           "Its first line names the target and decision, e.g. 'Deploy the tested "
                           "release now?'; a collapsed phone push shows only that line. Its second "
                           "line is the recommendation with its reason: the terminal dialog and the "
                           "push show the start of the question. Then, brief and on point, each "
                           "option's pros and cons and the decision's impact including downstream "
                           "effects elsewhere. Only nonessential validation details belong in context."}
CONTEXT = {"type": "string", "maxLength": 24000,
           "description": "Optional background. The phone and watch never show it, the terminal at "
                          "most its first line; only the inbox record shows it in full, so nothing "
                          "the answer needs may live only here. No secrets or raw logs."}
OPTIONS = {"type": "array", "maxItems": 8, "uniqueItems": True,
           "description": "Short action labels: 1-3 words, aim for 20 characters or fewer, e.g. "
                          "'Merge and deploy' / 'Keep open'. Put the target in the question instead "
                          "of repeating it in each label. Keep each answer unambiguous; never use "
                          "numbers or references to hidden context. Recommended first. Prefer two: "
                          "only one or two options become phone and watch buttons; with more the "
                          "phone offers none.",
           "items": {"type": "string", "minLength": 1, "maxLength": 300}}
# A decision of a questions call is asked as "[k/N] " and its question; the inbox takes 12000 characters.
LABELLED = 12000 - len("[4/4] ")
TOOL = {
    "name": "ask_question",
    "description": "Ask one question the user can answer from the question and options alone: the terminal "
                   "shows three lines, the phone and watch show the question and up to two option buttons, "
                   "and context appears in full only in the inbox record. For two to four decisions at once, "
                   "pass questions instead of question: each gets its own push, inbox record and dialog, and "
                   "the result names each one's answer or error. Wait for the returned answer.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "question": QUESTION,
            "context": CONTEXT,
            "options": OPTIONS,
            "questions": {"type": "array", "minItems": 2, "maxItems": 4,
                          "description": "Instead of question, context and options: two to four separate "
                                         "decisions, each with its own question, options and context, shown "
                                         "and answered on its own and labelled k/N.",
                          "items": {"type": "object",
                                    "properties": {"question": {**QUESTION, "maxLength": LABELLED},
                                                   "context": CONTEXT, "options": OPTIONS},
                                    "required": ["question"], "additionalProperties": False}},
        },
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": False, "destructiveHint": False,
                    "idempotentHint": False, "openWorldHint": True},
}


def endpoint():
    value = os.environ.get("NOTIFY_WEBHOOK_URL", "")
    if not value:
        for name in (os.environ.get("FLAKELAB_SECRETS_ENV", ""),
                     os.environ.get("FLAKELAB_SECRETS_RENDER", "/run/secrets/flakelab-env"),
                     str(Path.home() / ".config/flakelab/secrets.env")):
            if not name:
                continue
            try:
                lines = Path(name).read_text().splitlines()
            except OSError:
                continue
            for line in lines:
                if line.startswith("export "):
                    line = line[7:]
                key, sep, raw = line.partition("=")
                if sep and key.strip() == "NOTIFY_WEBHOOK_URL":
                    parts = shlex.split(raw, comments=True)
                    value = parts[0] if len(parts) == 1 else ""
            break
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.netloc
            or not parsed.path.startswith("/api/webhook/") or parsed.query or parsed.fragment):
        raise ValueError("Question inbox is not configured: set NOTIFY_WEBHOOK_URL.")
    return value + "-questions"


def project():
    """The directory the server was started in, by its last known path once it is gone (a removed worktree)."""
    try:
        return os.getcwd()
    except OSError:
        return os.environ.get("PWD", "")


class ProtocolError(ValueError):
    """The inbox answered HTTP 400: it does not accept this request (old hatyc or bad input)."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Transport:
    def __init__(self):
        self.url = endpoint()
        self.opener = urllib.request.build_opener(NoRedirect)

    def post(self, payload, timeout=10):
        request = urllib.request.Request(self.url, json.dumps(payload, ensure_ascii=False).encode(),
                                         {"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=timeout) as response:
                body = json.load(response)
            if not isinstance(body, dict) or "status" not in body:
                raise ValueError("Question inbox returned an invalid response.")
            return body
        except urllib.error.HTTPError as exc:
            # urllib exceptions can contain the secret webhook URL.
            if exc.code == 400:
                raise ProtocolError("Question inbox rejected the request.") from None
            raise ConnectionError("Question inbox is unreachable or incompatible.") from None
        except (urllib.error.URLError, OSError, ValueError):
            raise ConnectionError("Question inbox is unreachable or incompatible.") from None


def validate(arguments):
    """The decisions of one call: one for the question form, two to four for the questions form."""
    if isinstance(arguments, dict) and "questions" in arguments:
        decisions = arguments["questions"]
        if set(arguments) != {"questions"} or not isinstance(decisions, list) or not 2 <= len(decisions) <= 4:
            raise ValueError("Expected questions with 2 to 4 decisions, without question, context or options.")
        return [validate_one(decision, LABELLED) for decision in decisions]
    return [validate_one(arguments)]


def validate_one(arguments, question_limit=12000):
    if not isinstance(arguments, dict) or set(arguments) - {"question", "context", "options"}:
        raise ValueError("Expected question, optional context and options.")
    for key, limit, required in (("question", question_limit, True), ("context", 24000, False)):
        value = arguments.get(key, "")
        if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
            raise ValueError(f"Invalid {key}.")
    options = arguments.get("options", [])
    if (not isinstance(options, list) or len(options) > 8
            or any(not isinstance(x, str) or not x.strip() or len(x) > 300 for x in options)
            or len(set(options)) != len(options)):
        raise ValueError("Invalid options.")
    return arguments


LINE = 100          # Claude Code cuts each message line at the terminal width instead of wrapping it
MESSAGE_LINES = 3   # and shows this many message lines before "(+N more lines)"


def wrapped(text):
    """The text in lines the dialog shows whole; explicit breaks stay."""
    lines = []
    for raw in text.split("\n"):
        lines.extend(textwrap.wrap(raw, LINE, break_long_words=False, break_on_hyphens=False) or [""])
    return lines


def numbered_options(options):
    """Pack "1) A  2) B" lines for the dialog; None when they need more than the lines left beside a question."""
    lines, line = [], ""
    for number, option in enumerate(options, 1):
        item = f"{number}) {option}"
        if line and len(line) + 2 + len(item) > LINE:
            lines.append(line)
            line = item
        else:
            line = f"{line}  {item}" if line else item
    lines.append(line)
    return None if len(lines) >= MESSAGE_LINES or any(len(x) > LINE for x in lines) else lines


def dialog_form(question):
    """Message and elicitation schema of one dialog, and the options a typed answer may name.

    Short options ride numbered in the message beside one typed field, because Claude Code shows three
    message lines and its collapsed picker costs five key presses where a number costs three. When the
    wrapped question leaves no message line, one line of options moves to the field's description,
    which the dialog shows whole. Options that need more room keep the picker: enum "choice" beside
    free "text" (Codex lays fields out by property name, so "text" sorts after "choice"). The context
    follows wrapped and without a blank line, which would take the third line a one-line question
    with one line of options leaves.
    """
    options = question.get("options") or []
    context = question.get("context", "")
    lines = wrapped(question["question"])
    numbered = numbered_options(options) if options else None
    answer = {"type": "string", "title": "Answer", "maxLength": 12000}
    if numbered is not None and len(numbered) <= MESSAGE_LINES - len(lines):
        lines += numbered
        answer["description"] = "Type a number or your own words."
    elif numbered is not None and len(numbered) == 1:
        answer["description"] = numbered[0] + ", or your own words"
    message = "\n".join(lines + (wrapped(context) if context else []))
    if options and "description" not in answer:
        return message, {"type": "object", "properties": {
            "choice": {"type": "string", "title": "Choice", "enum": options, "enumNames": options},
            "text": {"type": "string", "title": "Or answer in your own words", "maxLength": 12000}}}, []
    return message, {"type": "object", "properties": {"answer": answer}, "required": ["answer"]}, options


def resolve_option(text, options):
    """The option a typed answer names by number, text or unique prefix; the text itself otherwise."""
    match = re.fullmatch(r"(\d{1,2})\s*[).:]?", text)
    if match:
        number = int(match.group(1))
        return options[number - 1] if 1 <= number <= len(options) else text
    lowered = text.lower()
    named = [x for x in options if x.lower() == lowered] or [x for x in options if x.lower().startswith(lowered)]
    return named[0] if len(named) == 1 else text


class Dialog:
    """One terminal dialog: a server-sent elicitation and the slot its reply lands in."""

    def __init__(self, ident, options=()):
        self.id, self.event, self.response, self.done = ident, threading.Event(), None, False
        self.options = list(options)


class Server:
    def __init__(self, agent, output=sys.stdout, transport=Transport, interval=3, timeout=1500, answer_retry=30):
        self.agent, self.output, self.transport = agent, output, transport
        self.interval, self.timeout, self.answer_retry = interval, timeout, answer_retry
        self.lock = threading.Lock()
        self.active = {}
        self.elicitation = False
        self.dialogs = {}
        self.dialog_lock = threading.Lock()
        self.ids = itertools.count(1)

    def emit(self, message):
        with self.lock:
            self.output.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            self.output.flush()

    def send(self, ident, result=None, error=None):
        self.emit({"id": ident, **({"error": error} if error else {"result": result})})

    def question_result(self, ident, answer=None, error=None):
        text = error if error is not None else json.dumps(answer)
        result = {"content": [{"type": "text", "text": text}]}
        if error is not None:
            result["isError"] = True
        self.send(ident, result)

    def open_dialog(self, question):
        message, schema, options = dialog_form(question)
        dialog = Dialog(f"q-{next(self.ids)}", options)
        with self.lock:
            self.dialogs[dialog.id] = dialog
        try:
            self.emit({"id": dialog.id, "method": "elicitation/create",
                       "params": {"message": message, "requestedSchema": schema}})
        except (OSError, ValueError):
            with self.lock:
                self.dialogs.pop(dialog.id, None)
            self.dialog_lock.release()
            raise
        return dialog

    def close_dialog(self, dialog, cancel, reason="answered from the inbox"):
        with self.lock:
            dialog.done = True
            self.dialogs.pop(dialog.id, None)
        try:
            if cancel and dialog.response is None:
                self.emit({"method": "notifications/cancelled",
                           "params": {"requestId": dialog.id, "reason": reason}})
        except (OSError, ValueError):
            pass  # stdout is gone with the client; the inbox clean-up below still matters
        finally:
            self.dialog_lock.release()

    @staticmethod
    def terminal_answer(dialog):
        """Text the operator gave in the dialog: typed text first (a number names an option), then the choice;
        "" for an empty accept."""
        response = dialog.response
        if not isinstance(response, dict) or response.get("action") != "accept":
            return None
        content = response.get("content")
        if not isinstance(content, dict):
            return ""
        choice = content.get("choice")
        answer = content.get("text") if "text" in content else content.get("answer")
        if isinstance(answer, str) and answer.strip():
            return resolve_option(answer.strip(), dialog.options) if dialog.options else answer.strip()
        if isinstance(choice, str) and choice.strip():
            return choice
        return ""

    def wait(self, dialog, cancel):
        (dialog.event if dialog and not dialog.done else cancel).wait(self.interval)

    def record_terminal_answer(self, transport, auth, create, text, created, cancel, failures=0):
        """Store a dialog answer in the inbox; the inbox's status decides whose answer stands.

        `failures` continues the create attempts already made by the caller.
        """
        payload = {"status": "answered", "answer": text, "question_id": auth["id"], "source": "terminal"}
        while not created and not cancel.is_set():
            try:
                transport.post(create)
                created = True
            except ConnectionError:
                failures += 1
                if failures >= 3:
                    return {**payload, "inbox": "unavailable"}
                cancel.wait(self.interval)
        deadline = time.monotonic() + self.answer_retry
        while True:
            try:
                reply = transport.post({**auth, "op": "answer", "answer": text})
                break
            except ProtocolError:
                # An inbox without the answer op (older hatyc): at least take the push down.
                try:
                    transport.post({**auth, "op": "cancel"})
                except (ConnectionError, ValueError):
                    pass
                return {**payload, "inbox": "unsupported"}
            except ConnectionError:
                if cancel.is_set() or time.monotonic() >= deadline:
                    return {**payload, "inbox": "unavailable"}
                cancel.wait(self.interval)
        status = reply["status"]
        if status == "delivered":
            return payload
        if status == "answered":
            return {**payload, "answer": reply["answer"], "source": "inbox", "discarded_terminal_answer": text}
        raise ValueError(f"Question is {status}; no answer was returned. Ask in the conversation.")

    def ask(self, ident, arguments, cancel):
        try:
            try:
                decisions = validate(arguments)
            except ValueError as exc:
                if not cancel.is_set():
                    self.question_result(ident, error=str(exc))
                return
            if len(decisions) == 1:
                self.decide(decisions[0], cancel,
                            lambda answer=None, error=None: self.question_result(ident, answer, error))
            else:
                self.decide_all(ident, decisions, cancel)
        finally:
            with self.lock:
                self.active.pop(ident, None)

    def decide_all(self, ident, decisions, cancel):
        """Each decision is its own inbox record and push; its dialog opens once every earlier one is settled
        or declined. One result names each decision's answer or error, an error only when none was answered."""
        count, results = len(decisions), [None] * len(decisions)
        released = [threading.Event() for _ in decisions]

        def run(index):
            def reply(answer=None, error=None):
                results[index] = {"decision": index + 1,
                                  **(answer if error is None else {"status": "unanswered", "error": error})}
            labelled = {**decisions[index], "question": f"[{index + 1}/{count}] {decisions[index]['question']}"}
            try:
                self.decide(labelled, cancel, reply, turn=lambda: all(e.is_set() for e in released[:index]),
                            release=released[index].set)
            finally:
                released[index].set()

        threads = [threading.Thread(target=run, args=(index,), daemon=True) for index in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if not cancel.is_set():
            combined = {"decisions": results}
            if any(result["status"] == "answered" for result in results):
                self.question_result(ident, combined)
            else:
                self.question_result(ident, error=json.dumps(combined))

    def decide(self, question, cancel, reply, turn=lambda: True, release=lambda: None):
        """One decision in the inbox and, at its turn, a terminal dialog; reply(answer) or reply(error=...)."""
        transport = dialog = None
        auth = {"id": str(uuid.uuid4()), "token": secrets.token_hex(32)}
        finished = False
        try:
            declined = False
            transport = self.transport()
            create = {**auth, "op": "create", **question, "agent": self.agent,
                      "project": project(), "host": socket.gethostname()}
            deadline = time.monotonic() + self.timeout
            created, failures, unavailable_since = False, 0, None
            inbox_unavailable = False
            while not cancel.is_set() and time.monotonic() < deadline:
                # One dialog per server at a time: open ours at its turn, as soon as the lock is free.
                if (dialog is None and not declined and self.elicitation and turn()
                        and self.dialog_lock.acquire(blocking=False)):
                    dialog = self.open_dialog(question)
                if dialog and not dialog.done and dialog.event.is_set():
                    text = self.terminal_answer(dialog)
                    self.close_dialog(dialog, cancel=False)
                    dialog = None
                    if text == "":
                        continue  # Accept without a choice or text: show the dialog again.
                    if text is None:
                        declined = True
                        release()
                    else:
                        if inbox_unavailable:
                            payload = {"status": "answered", "answer": text, "question_id": auth["id"],
                                       "source": "terminal", "inbox": "unavailable"}
                        else:
                            payload = self.record_terminal_answer(transport, auth, create, text, created, cancel,
                                                                  failures)
                        if cancel.is_set():
                            break  # the client gave up meanwhile; the finally posts the inbox cancel
                        reply(payload)
                        finished = True
                        if payload["source"] == "inbox":
                            transport.post({**auth, "op": "delivered"})
                        return
                try:
                    result = transport.post({**auth, "op": "poll"} if created else create,
                                            timeout=1 if inbox_unavailable else 10)
                    created, failures, unavailable_since = True, 0, None
                    inbox_unavailable = False
                except ConnectionError:
                    failures += 1
                    unavailable_since = unavailable_since or time.monotonic()
                    if (not created and failures >= 3) or time.monotonic() - unavailable_since > 60:
                        inbox_unavailable = True
                        if not self.elicitation or declined:
                            raise
                    # Keep the same inbox question recoverable while it is pending.
                    # Subsequent retries use a short socket timeout for terminal replies.
                    self.wait(dialog, cancel)
                    continue
                status = result["status"]
                if status == "answered":
                    if cancel.is_set():
                        break
                    if dialog and not dialog.done:
                        self.close_dialog(dialog, cancel=True)
                    reply({"status": "answered", "answer": result["answer"], "question_id": auth["id"],
                           "source": "inbox"})
                    finished = True
                    transport.post({**auth, "op": "delivered"})
                    return
                if status != "pending":
                    raise ValueError(f"Question is {status}; no answer was returned. Ask in the conversation.")
                self.wait(dialog, cancel)
            if not cancel.is_set():
                raise ValueError("Question expired without an answer. Ask in the conversation.")
        except (ValueError, ConnectionError, KeyError, TypeError, AttributeError, OSError) as exc:
            if dialog and not dialog.done:
                self.close_dialog(dialog, cancel=True, reason="question expired or closed"
                                  if isinstance(exc, ValueError) else "inbox unavailable")
            if not finished and not cancel.is_set():
                reply(error=str(exc))
        finally:
            if dialog and not dialog.done:
                self.close_dialog(dialog, cancel=True, reason="call cancelled")
            if transport and not finished:
                try:
                    transport.post({**auth, "op": "cancel"})
                except (ConnectionError, ValueError):
                    pass

    def handle(self, message):
        ident, method = message.get("id"), message.get("method")
        params = message.get("params") or {}
        if method == "notifications/cancelled":
            with self.lock:
                active = self.active.get(params.get("requestId"))
            if active:
                active[0].set()
        elif method is None:
            # A reply to one of our dialog requests; anything else is silently dropped.
            with self.lock:
                dialog = self.dialogs.get(ident)
            if dialog:
                dialog.response = message.get("result") or {"error": message.get("error")}
                dialog.event.set()
        elif ident is None:
            return
        elif method == "initialize":
            self.elicitation = "elicitation" in (params.get("capabilities") or {})
            self.send(ident, {"protocolVersion": "2025-06-18",
                              "capabilities": {"tools": {}},
                              "serverInfo": {"name": "flakelab-questions", "version": "1.0.0"},
                              "instructions": instructions(self.agent)})
        elif method == "tools/list":
            self.send(ident, {"tools": [TOOL]})
        elif method == "ping":
            self.send(ident, {})
        elif method == "tools/call" and params.get("name") == TOOL["name"]:
            with self.lock:
                busy = ident in self.active or len(self.active) >= 8
                if not busy:
                    cancel = threading.Event()
                    thread = threading.Thread(target=self.ask,
                                              args=(ident, params.get("arguments"), cancel), daemon=True)
                    self.active[ident] = (cancel, thread)
            if busy:
                self.send(ident, error={"code": -32600, "message": "Too many pending questions or duplicate id."})
            else:
                thread.start()
        else:
            self.send(ident, error={"code": -32601, "message": "Unknown method or tool."})

    def run(self, source=sys.stdin):
        try:
            for line in source:
                try:
                    message = json.loads(line)
                    if not isinstance(message, dict):
                        raise ValueError()
                    self.handle(message)
                except (ValueError, TypeError, AttributeError):
                    self.send(None, error={"code": -32600, "message": "Invalid JSON-RPC request."})
        finally:
            self.close()

    def close(self):
        with self.lock:
            active = list(self.active.values())
        for cancel, _ in active:
            cancel.set()
        for _, thread in active:
            thread.join(timeout=12)


class OneQuestion(Server):
    """One JSON question and one JSON reply. Keep the input pipe open until answered; EOF cancels."""

    def question_result(self, ident, answer=None, error=None):
        print(json.dumps(answer if error is None else {"status": "unanswered"}), file=self.output, flush=True)

    def run(self, source=sys.stdin):
        try:
            arguments = json.loads(source.readline())
        except ValueError:
            self.question_result(None, error="Invalid question.")
            return
        self.handle({"id": 1, "method": "tools/call", "params": {"name": "ask_question", "arguments": arguments}})
        try:
            for _ in source:
                pass
        finally:
            self.close()


def dialog_record(question, index, count):
    """One question of Claude Code's dialog as its inbox record: the text, a line for each option that needs
    one, and the options that become phone buttons.

    An option's description is its pros and cons, so it gets a line. With more than two options, or when
    several may apply, the phone offers no buttons and every option gets a line; several picks are a typed reply.
    """
    options = [o for o in question.get("options") or [] if isinstance(o, dict) and str(o.get("label", "")).strip()]
    several = bool(question.get("multiSelect"))
    listed = several or len(options) > 2
    lines = [str(question["question"]).strip()]
    lines += [f"{o['label']}: {o['description']}" if o.get("description") else str(o["label"])
              for o in options if listed or o.get("description")]
    if several:
        lines.append("Several may apply: reply with the ones you pick.")
    label = f"[{index + 1}/{count}] " if count > 1 else ""
    return {"question": (label + "\n".join(lines))[:12000],
            "options": [] if several else [str(o["label"])[:300] for o in options[:8]]}


class Transcript:
    """Does the session's transcript hold this dialog's result?

    Claude Code writes the AskUserQuestion call while the dialog is open or when it closes, and the call's
    result once it is closed, answered or rejected. It does not stop a hook when the terminal answers, so
    these rows are how the hook learns of it. The call can be on disk before the hook looks: the first look
    reads the end of the file as it stands for a call with these questions that has no result yet, and every
    later look what was appended. Only assistant and user rows count: other rows repeat message content.
    """

    TAIL = 4 * 1024 * 1024

    def __init__(self, path, texts):
        self.path, self.texts, self.rest, self.calls, self.offset = path, texts, b"", set(), None
        self.closed()

    def closed(self):
        try:
            size = os.path.getsize(self.path)
        except (OSError, TypeError):
            return False
        # The first look, or a file written anew: an earlier dialog with the same questions and its result
        # are history, not this dialog's end.
        history = self.offset is None or size < self.offset
        if history:
            self.offset, self.rest, self.calls = max(0, size - self.TAIL), b"", set()
        try:
            with open(self.path, "rb") as handle:
                handle.seek(self.offset)
                data = handle.read()
        except OSError:
            return False
        self.offset += len(data)
        *rows, self.rest = (self.rest + data).split(b"\n")
        for raw in rows:
            try:
                row = json.loads(raw)
                content = row["message"]["content"] if row.get("type") in ("assistant", "user") else None
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                asked = block.get("input")
                asked = asked.get("questions") if isinstance(asked, dict) else None
                if block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
                    if isinstance(asked, list) and [q.get("question") for q in asked
                                                    if isinstance(q, dict)] == self.texts:
                        self.calls.add(block.get("id"))
                elif block.get("type") == "tool_result" and block.get("tool_use_id") in self.calls:
                    if not history:
                        return True
                    self.calls.discard(block.get("tool_use_id"))
        return False


class DialogHook:
    """Claude Code's PermissionRequest hook on its own AskUserQuestion dialog; the hook's JSON on stdin.

    Each question of the dialog also goes to the inbox, so to phone and watch. Once the inbox holds an answer
    to every one, the hook answers the dialog with them: Claude Code runs the hook beside the open dialog and
    takes the first of the two. Every other end prints nothing, which leaves the dialog to the terminal, and
    takes the pushes down: the terminal closed the dialog, Claude Code stopped the hook, the session is gone,
    the inbox stayed unreachable or ended a record, or the inbox lifetime is over.

    Every record is polled until the end, answered ones too: the inbox expires a record nobody polls. While
    the pushes wait the hook keeps a marker fresh under the runtime directory, named by the session id, so
    `flakelab notify` does not add its own push for the same dialog.
    """

    def __init__(self, agent, output=sys.stdout, transport=Transport, interval=3, timeout=1500, outage=60,
                 runtime=None, signals=()):
        self.agent, self.output, self.transport, self.signals = agent, output, transport, signals
        self.interval, self.timeout, self.outage = interval, timeout, outage
        # The directory `notify` looks in: both read the same two variables.
        self.runtime = Path(runtime or os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("TMPDIR") or "/tmp")

    def marker(self, event):
        session = event.get("session_id")
        if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", session):
            return None
        return self.runtime / "flakelab-questions" / session

    @staticmethod
    def mark(marker, waiting):
        """Refresh or remove the marker; a runtime directory that cannot be written costs only notify's hint."""
        try:
            if marker and waiting:
                marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                marker.touch()
            elif marker:
                marker.unlink(missing_ok=True)
        except OSError:
            pass

    def run(self, source=sys.stdin):
        try:
            event = json.load(source)
            asked = event["tool_input"]["questions"] if event.get("tool_name") == "AskUserQuestion" else []
            records = [{"id": str(uuid.uuid4()), "token": secrets.token_hex(32), "text": question["question"],
                        **dialog_record(question, index, len(asked))} for index, question in enumerate(asked)]
            marker = self.marker(event)
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        if not records:
            return
        transcript = Transcript(event.get("transcript_path"), [record["text"] for record in records])
        where = {"agent": self.agent, "project": event.get("cwd") or project(), "host": socket.gethostname()}
        parent, deadline = os.getppid(), time.monotonic() + self.timeout
        transport, created, answers, down_since, answered = None, set(), {}, None, False
        try:
            transport = self.transport()
            while time.monotonic() < deadline and os.getppid() == parent and not transcript.closed():
                try:
                    for record in records:
                        auth = {"id": record["id"], "token": record["token"]}
                        reply = transport.post({**auth, "op": "poll"} if record["id"] in created else {
                            **auth, "op": "create", "question": record["question"], "options": record["options"],
                            "context": "", **where})
                        created.add(record["id"])
                        if reply["status"] == "answered":
                            answers[record["id"]] = reply["answer"]
                        elif reply["status"] != "pending":
                            return
                    down_since = None
                except ConnectionError:
                    down_since = down_since or time.monotonic()
                    if not created or time.monotonic() - down_since > self.outage:
                        return
                if len(answers) == len(records):
                    self.output.write(json.dumps({"hookSpecificOutput": {
                        "hookEventName": "PermissionRequest", "decision": {"behavior": "allow", "updatedInput": {
                            **event["tool_input"],
                            "answers": {record["text"]: answers[record["id"]] for record in records}}}}}) + "\n")
                    self.output.flush()
                    answered = True
                    return
                if created:
                    self.mark(marker, True)
                time.sleep(self.interval)
        except (ValueError, ConnectionError, KeyError, TypeError, AttributeError, OSError):
            pass  # an inbox that rejects a record or is not configured: the dialog stays the terminal's
        finally:
            # A second stop signal must not cut this short and leave a push on the phone.
            for number in self.signals:
                signal.signal(number, signal.SIG_IGN)
            # Every record, created as far as the hook knows or not: a create whose reply was lost, or that a
            # stop interrupted, is in the inbox all the same. The inbox refuses an id it never saw.
            for record in records if transport else []:
                try:
                    transport.post({"id": record["id"], "token": record["token"],
                                    "op": "delivered" if answered else "cancel"}, timeout=5)
                except (ConnectionError, ValueError):
                    pass
            self.mark(marker, False)


class ToolHook:
    """agy's PreToolUse hook on MCP tool calls; the hook's JSON on stdin, its decision on stdout.

    agy asks in its terminal before an MCP tool no allow rule covers, and nothing outside that terminal can
    answer the prompt. The hook runs before it: such a call goes to the inbox with its whole arguments and the
    options Allow once and Deny, and the answer is the decision, `auto_approve` or `deny`. A reply that is
    neither option denies the call and reaches the agent as the reason.

    Every other end answers `allow`, which leaves the call to agy and so to its own rules and prompt: a call
    that is no MCP call or that a rule in agy's settings allows, an agy that cannot prompt (print mode refuses
    such a call itself) or never does (always-proceed), a call too long for a record, an inbox that is
    unreachable or ended the record, and the inbox lifetime. While the hook waits agy shows no prompt.
    """

    ALLOW = {"decision": "allow"}
    APPROVE = ("allow once", "allow", "yes")
    OPTIONS = ["Allow once", "Deny"]
    # Print mode refuses such a call itself, the next never prompts, the last replaces the rules read here.
    NO_PROMPT = {"-p", "--print", "--prompt", "--dangerously-skip-permissions", "--settings"}

    def __init__(self, agent, output=sys.stdout, transport=Transport, interval=3, timeout=1500, outage=60,
                 settings=None, argv=None, signals=()):
        self.agent, self.output, self.transport, self.signals = agent, output, transport, signals
        self.interval, self.timeout, self.outage = interval, timeout, outage
        self.settings = Path(settings or Path.home() / ".gemini/antigravity-cli/settings.json")
        self.argv = argv or self.parent_argv

    @staticmethod
    def parent_argv():
        """The command line of the agy that started the hook (measured on 1.5.29: its direct parent)."""
        try:
            return [part.decode(errors="replace")
                    for part in Path(f"/proc/{os.getppid()}/cmdline").read_bytes().split(b"\0") if part]
        except OSError:
            return []

    @staticmethod
    def call(event):
        """(server, tool, arguments, eager name) of an MCP call, None for any other tool."""
        call = event.get("toolCall")
        name, args = (call.get("name"), call.get("args")) if isinstance(call, dict) else (None, None)
        args = args if isinstance(args, dict) else {}
        if name == "call_mcp_tool":
            server, tool = args.get("ServerName"), args.get("ToolName")
            if isinstance(server, str) and isinstance(tool, str) and server and tool:
                return server, tool, args.get("Arguments"), None
        elif isinstance(name, str) and name.startswith("mcp_"):
            return None, None, args, name  # eager: mcp_<server>_<tool>, and either may hold an underscore
        return None

    def asks(self, server, tool, eager):
        """Would agy prompt for this call? No where a rule of its settings decides it, where it never prompts,
        or where that cannot be read."""
        argv = self.argv()
        if not argv or Path(argv[0]).name != "agy" or {a.split("=", 1)[0] for a in argv[1:]} & self.NO_PROMPT:
            return False
        try:
            settings = json.loads(self.settings.read_text())
            rules = settings["permissions"]["allow"] + settings["permissions"].get("deny", [])
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if settings.get("toolPermission") == "always-proceed":
            return False
        for rule in rules:
            if not isinstance(rule, str) or not rule.startswith("mcp(") or not rule.endswith(")"):
                continue
            target = rule[4:-1]
            if target == "*":
                return False
            rule_server, _, rule_tool = target.partition("/")
            if eager is None and rule_server == server and rule_tool in ("*", tool):
                return False
            if eager is not None and (eager == f"mcp_{rule_server}_{rule_tool}"
                                      or (rule_tool == "*" and eager.startswith(f"mcp_{rule_server}_"))):
                return False
        return True

    def decide(self, event):
        found = self.call(event)
        if found is None or not self.asks(found[0], found[1], found[3]):
            return self.ALLOW
        server, tool, arguments, eager = found
        cwd, conversation = event.get("cwd"), event.get("conversationId")
        where = cwd if isinstance(cwd, str) and cwd else project()
        question = (f"agy {Path(where).name or where}: allow {eager or f'{server}/{tool}'}?\n"
                    + json.dumps(arguments, ensure_ascii=False))
        if len(question) > 12000:
            return self.ALLOW
        auth = {"id": str(uuid.uuid4()), "token": secrets.token_hex(32)}
        create = {**auth, "op": "create", "question": question, "options": self.OPTIONS,
                  "context": f"flakelab sessions --attach {conversation}" if isinstance(conversation, str) else "",
                  "agent": self.agent, "project": where, "host": socket.gethostname()}
        parent, deadline = os.getppid(), time.monotonic() + self.timeout
        transport, created, down_since, answer = None, False, None, None
        try:
            transport = self.transport()
            while time.monotonic() < deadline and os.getppid() == parent:
                try:
                    reply = transport.post({**auth, "op": "poll"} if created else create)
                    created, down_since = True, None
                    if reply["status"] == "answered":
                        answer = str(reply["answer"]).strip()
                        break
                    if reply["status"] != "pending":
                        return self.ALLOW
                except ConnectionError:
                    down_since = down_since or time.monotonic()
                    if not created or time.monotonic() - down_since > self.outage:
                        return self.ALLOW
                time.sleep(self.interval)
            if answer is None:
                return self.ALLOW
            if answer.lower() in self.APPROVE:
                return {"decision": "auto_approve", "reason": "Allowed once from the question inbox."}
            return {"decision": "deny", "reason": "Denied from the question inbox." if answer.lower() == "deny"
                    else f"Not run. The operator answered from the question inbox: {answer}"}
        finally:
            # A second stop signal must not cut this short and leave a push on the phone.
            for number in self.signals:
                signal.signal(number, signal.SIG_IGN)
            if transport:
                try:
                    transport.post({**auth, "op": "cancel" if answer is None else "delivered"}, timeout=5)
                except (ConnectionError, ValueError):
                    pass

    def run(self, source=sys.stdin):
        decision = self.ALLOW
        try:
            decision = self.decide(json.load(source))
        except (ValueError, ConnectionError, KeyError, TypeError, AttributeError, OSError):
            pass  # an event that is not one, an inbox that rejects the record or is not configured
        self.output.write(json.dumps(decision) + "\n")
        self.output.flush()


SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


def stop(*_):
    sys.exit(0)


if __name__ == "__main__":
    if sys.argv[1:] == ["--ask"]:
        OneQuestion(os.environ.get("FLAKELAB_QUESTIONS_AGENT", "tycswap")).run()
    elif sys.argv[1:] == ["--hook"]:
        # Claude Code stops a hook whose dialog was cancelled with SIGTERM: leave through the clean-up.
        for number in SIGNALS:
            signal.signal(number, stop)
        DialogHook(os.environ.get("FLAKELAB_QUESTIONS_AGENT", "claude"), signals=SIGNALS).run()
    elif sys.argv[1:] == ["--agy-tool"]:
        # agy stops a hook whose turn was cancelled: leave through the clean-up, which takes the push down.
        for number in SIGNALS:
            signal.signal(number, stop)
        ToolHook(os.environ.get("FLAKELAB_QUESTIONS_AGENT", "agy"), signals=SIGNALS).run()
    elif sys.argv[1:]:
        sys.exit("usage: flakelab-questions [--ask | --hook | --agy-tool]")
    else:
        Server(os.environ.get("FLAKELAB_QUESTIONS_AGENT", "agent")).run()
