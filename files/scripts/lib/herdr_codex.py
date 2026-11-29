"""Observe native Codex identity through Herdr without sending a turn or keys."""

import json
import os
from pathlib import Path
import re
import select
import socket
import threading

import codex_threads as codex
from herdr_core import Core, Refusal

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# Native Codex shortens its UUID title to 29 characters plus three dots.
TITLE = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-(?:[0-9a-f]{12}|[0-9a-f]{5}\.\.\.))", re.I)


def argv(session=None, model=None, effort=None):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    command = ["codex", "--remote", "unix://" + str(home / "app-server-control/app-server-control.sock"),
               "-c", 'tui.terminal_title=["thread-id"]']
    if session is not None:
        if not isinstance(session, str) or not UUID.fullmatch(session):
            raise Refusal("Saved Codex conversation ID is invalid; no fresh conversation is started")
        command += ["resume", session]
    if model is not None:
        command += ["--model", model]
    if effort is not None:
        command += ["-c", "model_reasoning_effort=" + json.dumps(effort)]
    return command


def _metadata(server, session, allow_missing=False):
    thread = codex.read(server, session)
    if thread.get("id") != session:
        raise Refusal("Codex answered for a different native conversation")
    values = {"model": thread.get("model"), "effort": thread.get("reasoningEffort"), "cwd": thread.get("cwd")}
    required = {key: value for key, value in values.items()
                if not (allow_missing and key in ("model", "effort") and value is None)}
    if any(not isinstance(value, str) or not value for value in required.values()):
        raise Refusal("Codex has not published this conversation's model, effort and directory")
    return {"session": session, **values, "name": thread.get("name")}


def metadata(session, allow_missing=False):
    """Read native settings; optional nulls need previously verified saved values."""
    if not isinstance(session, str) or not UUID.fullmatch(session):
        raise Refusal("Cannot read an invalid native Codex conversation ID")
    server = codex.Server(deadline=codex.Deadline(2))
    try:
        return _metadata(server, session, allow_missing)
    finally:
        server.close()


def resolve(title):
    """Resolve a native title only when exactly one loaded conversation matches."""
    match = TITLE.fullmatch(title) if isinstance(title, str) else None
    if not match:
        raise Refusal("Waiting for Codex's native conversation title")
    prefix = match[1].lower().removesuffix("...")
    server = codex.Server(deadline=codex.Deadline(2))
    try:
        matches = {sid for sid in codex.loaded_ids(server)
                   if UUID.fullmatch(sid) and sid.startswith(prefix)}
        if len(matches) != 1:
            raise Refusal(f"Codex title matches {len(matches)} loaded conversations; identity is unavailable")
        return _metadata(server, matches.pop())
    finally:
        server.close()


def _messages(sock, stop_event):
    pending = bytearray()
    while not stop_event.is_set():
        if not select.select([sock], [], [], 1)[0]:
            yield None
            continue
        data = sock.recv(65536)
        if not data:
            raise Refusal("Herdr identity subscription disconnected")
        pending.extend(data)
        while b"\n" in pending:
            line, _, pending = pending.partition(b"\n")
            value = json.loads(line)
            if not isinstance(value, dict):
                raise Refusal("Invalid Herdr identity notification")
            yield value


def _events(path, expected, terminal, stop_event):
    # A plain events.subscribe connection carries only notifications after its
    # reply. It must be separate from the ordinary request/response connection.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(path)
        sock.settimeout(None)
        messages = _messages(sock, stop_event)

        def call(ident, method, params):
            sock.sendall(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params}).encode() + b"\n")
            for message in messages:
                if message is None:
                    continue
                if message.get("id") == ident:
                    if "error" in message:
                        raise Refusal(message["error"].get("message", "Herdr identity subscription refused"))
                    result = message["result"]
                    if not isinstance(result, dict):
                        raise Refusal("Invalid Herdr identity subscription response")
                    return result
            return None

        hello = call(1, "hello", {})
        if stop_event.is_set():
            return
        if hello.get("core", {}).get("id") != expected:
            raise Refusal("Herdr core identity changed; refusing the terminal subscription")
        snapshot = call(2, "events.subscribe", {"terminal": terminal})
        if stop_event.is_set():
            return
        sequence = snapshot["seq"]
        if not isinstance(sequence, int):
            raise Refusal("Invalid Herdr identity snapshot sequence")
        yield "snapshot", snapshot
        for message in messages:
            if message is None:
                yield "retry", {}
                continue
            method, params = message.get("method"), message.get("params", {})
            if not isinstance(params, dict):
                raise Refusal("Invalid Herdr identity notification parameters")
            if method == "heartbeat":
                yield method, params
            elif method in ("missed", "event"):
                newer = params["seq"]
                if not isinstance(newer, int):
                    raise Refusal("Invalid Herdr identity event sequence")
                if newer <= sequence:
                    continue
                sequence = newer
                if method == "missed" or params.get("terminal") == terminal:
                    yield method, params


def follow(core_socket, core_id, terminal, on_identity, on_error, stop_event, identity_reader=None):
    """Start a read-only observer. Callbacks run in its daemon thread.

    on_identity receives confirmed native metadata and owns durable binding.
    A callback refusal is reported through on_error, never treated as a bind.
    Set stop_event and join the returned thread when its native client exits.
    """
    def run():
        previous = None
        last_error = None

        def error(message):
            nonlocal last_error
            if not stop_event.is_set() and message != last_error:
                on_error(message)
                last_error = message

        while not stop_event.is_set():
            try:
                with Core(core_socket, expected=core_id) as control:
                    control.sock.settimeout(2)
                    for kind, event in _events(core_socket, core_id, terminal, stop_event):
                        if stop_event.is_set():
                            return
                        if kind == "retry" and last_error is None:
                            continue
                        if kind == "event" and event.get("type") in ("finished", "removed", "lost"):
                            error("The observed native terminal ended or was lost")
                            return
                        if kind == "event" and event.get("type") not in ("title", "status", "turn", "restarted", "labels"):
                            continue
                        try:
                            current = control.call("terminal.get", {"terminal": terminal})
                            if current.get("address") != terminal or current.get("state") != "live":
                                raise Refusal("The observed native terminal is not live")
                            title = current.get("title", "")
                            identity = identity_reader(current) if identity_reader else resolve(title)
                            # Resolution can race a native /new or /resume.
                            latest = control.call("terminal.get", {"terminal": terminal})
                            if (latest.get("state") != "live" or latest.get("pid") != current.get("pid")
                                    or (identity_reader is None and latest.get("title") != title)
                                    or (identity_reader is not None and identity_reader(latest) != identity)):
                                raise Refusal("Native client changed conversation while its identity was being resolved")
                            if stop_event.is_set():
                                return
                            if identity != previous or last_error is not None:
                                on_identity(identity)
                                previous, last_error = identity, None
                        except (Refusal, codex.Refusal, OSError, ValueError, KeyError) as exc:
                            error(str(exc))
            except (Refusal, codex.Refusal, OSError, ValueError, KeyError) as exc:
                error(str(exc))
            # Subscription reconnects are read-only; each starts with a snapshot.
            stop_event.wait(1)

    thread = threading.Thread(target=run, name="herdr-native-identity", daemon=True)
    thread.start()
    return thread
