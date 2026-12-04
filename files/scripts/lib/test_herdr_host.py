#!/usr/bin/env python3
"""Offline suite for lib/herdr_host.py and the herdr host of claude-sessions.

A fake herdr-core (newline-delimited JSON-RPC 2.0 on a unix socket in a temp
directory) keeps terminals and the herdr-app document and records every call.
Stubs stand in for hc, tmux, codex, claude, pgrep, ps and Codex's thread
helper, and every child gets an environment built from scratch: nothing here
can reach the live core, the Codex server, tmux or the real process list.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

LIB = Path(__file__).resolve().parent
HOST = LIB / "herdr_host.py"
SESSIONS = LIB.parent / "claude-sessions"
US = "\x1f"
SID_A = "11111111-2222-3333-4444-555555555555"
SID_B = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
SID_C = "cccccccc-0000-4000-8000-000000000001"
SID_D = "dddddddd-0000-4000-8000-000000000002"
SID_LANE = "eeeeeeee-1111-4222-8333-444444444444"
MACHINE = "9d2cb36e27df4a8b9c0d1e2f3a4b5c6d"

# The suite may run inside an agent's Herdr terminal: none of its variables
# may reach a function under test, and an accidental Core() finds no socket.
for _key in ("HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "HC_SCOPE", "HC_SESSION", "CODEX_THREAD_ID",
             "CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "TMUX", "WT_SESSION"):
    os.environ.pop(_key, None)
os.environ["HC_SOCKET"] = "/nonexistent/herdr-host-test.sock"
sys.dont_write_bytecode = True
sys.path.insert(0, str(LIB))
import herdr_host  # noqa: E402
from herdr_core import Core, Refusal  # noqa: E402

# The suite's PATH without Windows interop (wt.exe); stubs go in front of it.
SYSTEM_PATH = os.pathsep.join(
    entry for entry in os.environ.get("PATH", "").split(os.pathsep)
    if entry and not entry.startswith("/mnt/") and not os.path.exists(os.path.join(entry, "wt.exe")))
ZSH = shutil.which("zsh", path=SYSTEM_PATH)

STUBS = {
    "hc": 'print -r -- "hc $*" >> "$STUB_LOG"',
    "tmux": 'print -r -- "tmux $*" >> "$STUB_LOG"; exit 1',
    "codex": 'print -r -- "codex $*" >> "$STUB_LOG"; exit 1',
    "claude": 'print -r -- "claude $*" >> "$STUB_LOG"; exit 1',
    "pgrep": "exit 1",
    "ps": "print 5",
    "login-shell": 'print -r -- "argv=$*"; print -r -- "PATH=$PATH"; print -r -- "HERDR_PATH=${FLAKELAB_HERDR_PATH-unset}"',
    "codex-threads": r"""print -r -- "codex-threads $*" >> "$STUB_LOG"
case $1 in
  start) cat >/dev/null; printf '{"session":"%s","model":"m1","effort":"high"}\n' "$HELPER_SID" ;;
  state) shift; [[ $1 == --deadline ]] && shift 2
    jq -cn '[$ARGS.positional[] | {session: ., state: "idle", model: "m1", effort: "high"}]' --args "$@" ;;
  close-check) printf '{"session":"%s","finished":true,"state":"idle","reasons":[],"cwd":"%s"}\n' "${@[-1]}" "$PWD" ;;
  stop) printf '{"session":"%s","interrupted":[],"cleaned":[],"until":%s}\n' "${@[-1]}" "$(python3 -c 'import time; print(time.monotonic() + 600)')" ;;
  archive) print '{}' ;;
  *) exit 2 ;;
esac""",
}


class Fault(Exception):
    def __init__(self, message, kind, code=-32000):
        super().__init__(message)
        self.error = {"code": code, "message": message, "data": {"kind": kind}}


class FakeCore:
    """herdr-core's JSON-RPC surface as herdr_host uses it; every call is recorded."""

    def __init__(self, path):
        self.path = path
        self.terminals = {}
        self.doc = {"value": None, "version": 0}
        self.calls = []
        self.conflicts = 0  # doc.set calls refused as if another writer came first
        self.hook = None  # called with each method before it is answered
        self.count = 0
        self.lock = threading.Lock()
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(16)
        threading.Thread(target=self.accept, daemon=True).start()

    def add(self, **fields):
        self.count += 1
        address = f"t{self.count}"
        self.terminals[address] = {
            "address": address, "argv": ["zsh"], "cwd": "/", "name": None, "labels": {}, "parent": None,
            "pid": 4000 + self.count, "state": "live", "title": "", "status": {}, "env": {}, **fields}
        return address

    def close(self):
        with contextlib.suppress(OSError):
            self.server.shutdown(socket.SHUT_RDWR)
        self.server.close()
        with contextlib.suppress(OSError):
            os.unlink(self.path)

    def accept(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        with conn, conn.makefile("rwb") as stream:
            for line in stream:
                request = json.loads(line)
                params = request.get("params") or {}
                with self.lock:
                    self.calls.append((request["method"], copy.deepcopy(params)))
                    try:
                        reply = {"result": self.dispatch(request["method"], params)}
                    except Fault as fault:
                        reply = {"error": fault.error}
                reply.update(jsonrpc="2.0", id=request["id"])
                stream.write(json.dumps(reply).encode() + b"\n")
                stream.flush()
                if request["method"] == "hello" and params.get("framed"):
                    self.first_paint(stream)
                    return

    def first_paint(self, stream):
        """The released observer handshake with a recorded native first paint."""
        channel, kind, size = struct.unpack("<IBI", stream.read(9))
        request = json.loads(stream.read(size))
        assert (channel, kind, request["method"]) == (0, 0, "terminal.attach")
        info = copy.deepcopy(self.terminal(request["params"]))
        self.calls.append((request["method"], request["params"]))

        def frame(channel, kind, data):
            stream.write(struct.pack("<IBI", channel, kind, len(data)) + data)

        frame(0, 0, json.dumps({"id": request["id"], "result": {"channel": 7, "terminal": info}}).encode())
        frame(7, 3, struct.pack("<HH", info["cols"], info["rows"]))
        frame(7, 0, info["paint"].encode())
        stream.flush()
        header = stream.read(9)
        if header:
            channel, kind, size = struct.unpack("<IBI", header)
            assert (channel, kind) == (7, 1)
            stream.read(size)

    def terminal(self, params):
        if params.get("terminal") not in self.terminals:
            raise Fault("no such terminal", "not_found")
        return self.terminals[params["terminal"]]

    def dispatch(self, method, params):
        if self.hook:
            self.hook(method, params)
        if method == "hello":
            return {"core": {"id": "fakecore"}}
        if method == "terminal.list":
            return {"terminals": copy.deepcopy(list(self.terminals.values()))}
        if method == "terminal.get":
            return copy.deepcopy(self.terminal(params))
        if method == "terminal.run":
            name = params.get("name")
            if name and any(t["name"] == name and t["state"] == "live" for t in self.terminals.values()):
                raise Fault("name taken", "conflict")
            if name and re.fullmatch(r"t[0-9]+", name):
                raise Fault("a name cannot look like an address", "invalid")
            address = self.add(argv=params["argv"], cwd=params.get("cwd"), name=name, parent=params.get("parent"),
                               labels=dict(params.get("labels") or {}), env=dict(params.get("env") or {}))
            return copy.deepcopy(self.terminals[address])
        if method == "terminal.label":
            info = self.terminal(params)
            info["labels"].update(params["labels"])
            return copy.deepcopy(info)
        if method == "terminal.kill":
            info = self.terminal(params)
            info["state"] = "finished"
            return copy.deepcopy(info)
        if method == "terminal.rm":
            self.terminal(params)
            del self.terminals[params["terminal"]]
            return {"removed": True}
        if method == "terminal.read":
            return {"text": self.terminal(params).get("screen", "")}
        if method in ("terminal.keys", "terminal.send"):
            self.terminal(params)
            return {}
        if method == "doc.get":
            return {"value": copy.deepcopy(self.doc["value"]), "version": self.doc["version"]}
        if method == "doc.set":
            if self.conflicts:
                self.conflicts -= 1
                self.doc["version"] += 1
            if params.get("version") != self.doc["version"]:
                raise Fault("version conflict", "conflict")
            self.doc = {"value": copy.deepcopy(params["value"]), "version": self.doc["version"] + 1}
            return {"version": self.doc["version"]}
        raise Fault(f"unknown method {method}", "unknown", -32601)


def codex(sid):
    return {"flakelab.tool": "codex", "flakelab.session": sid}


def claude(sid):
    return {"flakelab.tool": "claude", "flakelab.session": sid}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="herdr-host-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # A unix socket path holds at most 107 bytes.
        sockets = Path(tempfile.mkdtemp(prefix="hh-", dir=None if len(str(self.tmp)) < 70 else "/tmp"))
        self.addCleanup(shutil.rmtree, sockets, True)
        self.core = FakeCore(str(sockets / "core.sock"))
        self.addCleanup(self.core.close)
        self.home, self.bin, self.work = self.tmp / "home", self.tmp / "bin", self.tmp / "work"
        self.codex_home = self.home / ".codex"
        for path in (self.home, self.bin, self.work, self.codex_home, self.tmp / "proc", self.tmp / "state", self.tmp / "run"):
            path.mkdir(parents=True, exist_ok=True)
        for name, body in STUBS.items():
            stub = self.bin / name
            stub.write_text("#!/usr/bin/env zsh\n" + body + "\n")
            stub.chmod(0o755)
        (self.tmp / "boot_id").write_text("aaaaaaaa-1111-2222-3333-444444444444\n")
        (self.tmp / "machine-id").write_text(MACHINE + "\n")
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{SYSTEM_PATH}", "HOME": str(self.home), "CODEX_HOME": str(self.codex_home),
            "XDG_CONFIG_HOME": str(self.tmp / "config"), "XDG_STATE_HOME": str(self.tmp / "xstate"),
            "XDG_DATA_HOME": str(self.tmp / "data"), "XDG_CACHE_HOME": str(self.tmp / "cache"),
            "XDG_RUNTIME_DIR": str(self.tmp / "run"), "HC_SOCKET": self.core.path, "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1", "__NIXOS_SET_ENVIRONMENT_DONE": "1", "__ETC_ZSHENV_SOURCED": "1",
            "FLAKELAB_SESSIONS_BACKEND": "herdr", "FLAKELAB_PROC_ROOT": str(self.tmp / "proc"),
            "FLAKELAB_BOOT_ID_FILE": str(self.tmp / "boot_id"), "FLAKELAB_MACHINE_ID_FILE": str(self.tmp / "machine-id"),
            "FLAKELAB_STATE_ROOT": str(self.tmp / "state"), "FLAKELAB_TYCSWAP_ROOT": str(self.tmp / "tycswap"),
            "FLAKELAB_SESSIONS_SETTLE": "0", "FLAKELAB_CODEX_THREADS": str(self.bin / "codex-threads"),
            "SHELL": str(self.bin / "login-shell"), "STUB_LOG": str(self.tmp / "stub.log"), "HELPER_SID": SID_LANE,
        }

    def host(self, *args, stdin="", **env):
        return subprocess.run([sys.executable, str(HOST), *args], env={**self.env, **env}, input=stdin,
                              text=True, capture_output=True, timeout=60)

    def sessions(self, *args, **env):
        return subprocess.run([ZSH, str(SESSIONS), *args], env={**self.env, **env}, stdin=subprocess.DEVNULL,
                              text=True, capture_output=True, timeout=120)

    @contextlib.contextmanager
    def environ(self, **env):
        with mock.patch.dict(os.environ, {**self.env, **env}, clear=True):
            yield

    def calls(self, method):
        return [params for name, params in self.core.calls if name == method]

    def rollout(self, sid, *turns):
        path = self.codex_home / "sessions/2026/11/29" / f"rollout-2026-11-29T10-00-00-{sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [{"type": "session_meta", "payload": {"id": sid, "cwd": str(self.work)}}]
        lines += [{"type": "turn_context", "payload": {"model": model, "effort": effort}} for model, effort in turns]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        return path


class BindingTest(Case):
    def test_labels_alone_bind(self):
        self.assertEqual(herdr_host.binding({"labels": claude(SID_A)}), ("claude", SID_A))

    def test_codex_full_title_wins_over_a_stale_label(self):
        self.assertEqual(herdr_host.binding({"labels": codex(SID_A), "title": SID_B}), ("codex", SID_B))

    def test_codex_short_title_matching_the_label_keeps_its_full_id(self):
        with self.environ():
            self.assertEqual(herdr_host.binding({"labels": codex(SID_A), "title": SID_A[:29] + "..."}), ("codex", SID_A))

    def test_codex_short_title_of_another_thread_resolves_through_its_rollout(self):
        self.rollout(SID_B)
        with self.environ():
            self.assertEqual(herdr_host.binding({"labels": codex(SID_A), "title": SID_B[:29] + "..."}), ("codex", SID_B))

    def test_claude_terminal_title_is_no_session(self):
        info = {"labels": claude(SID_A), "title": SID_B, "status": {"app": "claude-code"}}
        self.assertEqual(herdr_host.binding(info), ("claude", SID_A))

    def test_hosts_follows_the_codex_title_not_the_stale_label(self):
        info = {"labels": codex(SID_A), "title": SID_B[:29] + "..."}
        self.assertEqual((herdr_host.hosts(info, SID_A), herdr_host.hosts(info, SID_B)), (False, True))


class IdentityTest(Case):
    def relay(self):
        spec = importlib.util.spec_from_file_location("herdr_codex_relay", LIB / "tycsnap-codex.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_title_capture_recovers_the_new_conversation_before_autosave(self):
        relay = self.relay()
        lane = self.core.add(labels=codex(SID_A))
        self.rollout(SID_B, ("model-b", "high"))
        with self.environ():
            capture = relay.HerdrIdentity(self.core.path, lane)
            capture.pending(SID_B[:29])
        # A holder loss removes the title. Only the durable prefix remains.
        self.core.terminals[lane]["title"] = ""
        result = self.host("recover", HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().split(US), ["codex", SID_B, "model-b", "high"])
        self.assertEqual(self.core.terminals[lane]["labels"]["flakelab.session"], SID_B)
        self.assertEqual(self.core.terminals[lane]["labels"]["flakelab.session-prefix"], "")

    def test_native_title_is_saved_before_it_reaches_the_terminal_view(self):
        lane = self.core.add(labels=codex(SID_A))
        self.rollout(SID_B, ("model-b", "high"))
        client = self.bin / "codex"
        client.write_text(f"#!{sys.executable}\nimport sys\n"
                          "if sys.argv[1:3] != ['features', 'list']:\n"
                          f"    print('\\x1b]2;{SID_B}\\x07', end='', flush=True)\n")
        master, slave = pty.openpty()
        try:
            process = subprocess.Popen([sys.executable, str(LIB / "tycsnap-codex.py"), "--herdr", "--worktree"],
                                       env={**self.env, "HC_TERMINAL_ID": lane, "HC_TERMINAL_SOCKET": self.core.path},
                                       stdin=subprocess.DEVNULL, stdout=slave, stderr=subprocess.PIPE)
            os.close(slave)
            slave = None
            data = b""
            while b"\x07" not in data:
                self.assertTrue(select.select([master], [], [], 5)[0], "native title did not reach the view")
                data += os.read(master, 4096)
            labels = self.core.terminals[lane]["labels"]
            self.assertEqual(labels["flakelab.session"], SID_B)
            self.assertIn(SID_B.encode(), data)
            self.assertEqual(process.wait(timeout=5), 0)
            process.stderr.close()
        finally:
            os.close(master)
            if slave is not None:
                os.close(slave)

    def test_first_native_title_persists_identity_and_selection(self):
        relay = self.relay()
        lane = self.core.add(labels=codex(""))
        self.rollout(SID_A, ("model-a", "ultra"))
        with self.environ():
            capture = relay.HerdrIdentity(self.core.path, lane)
            capture.pending(SID_A)
            capture.record(capture.resolve(SID_A))
        result = self.host("recover", HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path)
        self.assertEqual(result.stdout.strip().split(US), ["codex", SID_A, "model-a", "ultra"])
        self.assertEqual(self.core.terminals[lane]["labels"]["flakelab.session-prefix"], "")

    def test_ambiguous_pending_title_never_recovers_the_previous_conversation(self):
        lane = self.core.add(labels={**codex(SID_A), "flakelab.session-prefix": SID_B[:29]})
        self.rollout(SID_B)
        self.rollout(SID_B[:-1] + "f")
        result = self.host("recover", HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("does not resolve to one", result.stderr)

    def test_an_unknown_replacement_title_reports_identity_loss(self):
        relay = self.relay()
        lane = self.core.add(labels=codex(SID_A))
        with self.environ():
            capture = relay.HerdrIdentity(self.core.path, lane)
            capture.pending("")
        result = self.host("recover", HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("does not resolve to one", result.stderr)

    def test_a_replaced_terminal_process_cannot_receive_an_old_observers_update(self):
        relay = self.relay()
        lane = self.core.add(labels=codex(SID_A))
        with self.environ():
            capture = relay.HerdrIdentity(self.core.path, lane)
            self.core.terminals[lane]["pid"] += 1
            with self.assertRaisesRegex(Refusal, "terminal changed"):
                capture.record({"session": SID_B})
        self.assertEqual(self.core.terminals[lane]["labels"]["flakelab.session"], SID_A)

    def test_claude_hook_records_a_native_switch_before_autosave(self):
        lane = self.core.add(labels=claude(SID_A))
        # Claude 2.1.334 emits SessionStart:resume before registry.sessionId changes.
        payload = {"session_id": SID_B, "hook_event_name": "SessionStart", "source": "resume",
                   "model": {"id": "claude-fable"}, "effort": {"level": "xhigh"}}
        with (self.environ(HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path),
              mock.patch("claude_control.hook_emitter", return_value={"sessionId": SID_A}),
              mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload)))):
            herdr_host.capture(None)
        result = self.host("recover", HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path)
        self.assertEqual(result.stdout.strip().split(US), ["claude", SID_B, "claude-fable", "xhigh"])

    def test_claude_clear_keeps_the_native_selection_omitted_from_its_hook(self):
        lane = self.core.add(labels={**claude(SID_A), "flakelab.model": "claude-opus-5-5", "flakelab.effort": "xhigh"})
        payload = {"session_id": SID_B, "hook_event_name": "SessionStart", "source": "clear"}
        with (self.environ(HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path),
              mock.patch("claude_control.hook_emitter", return_value={"sessionId": SID_B}),
              mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload)))):
            herdr_host.capture(None)
        labels = self.core.terminals[lane]["labels"]
        self.assertEqual((labels["flakelab.session"], labels["flakelab.model"], labels["flakelab.effort"]),
                         (SID_B, "claude-opus-5-5", "xhigh"))

    def test_stale_statusline_cannot_undo_a_resume_hook_while_registry_catches_up(self):
        lane = self.core.add(labels=claude(SID_B))
        with (self.environ(HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path),
              mock.patch("claude_control.current", return_value={"session": SID_A}),
              mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"session_id": SID_A})))):
            with self.assertRaisesRegex(Refusal, "previous conversation"):
                herdr_host.capture(None)
        self.assertEqual(self.core.terminals[lane]["labels"]["flakelab.session"], SID_B)

    def test_autosave_cannot_replace_the_native_hook_with_the_previous_registry_id(self):
        lane = self.core.add(labels={**claude(SID_B), "flakelab.identity-source": "native"})
        result = self.host("label", lane, "flakelab.session=" + SID_A, "--owned", "claude")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.core.terminals[lane]["labels"]["flakelab.session"], SID_B)
        self.assertEqual(self.host("label", lane, "flakelab.restored=123", "--owned", "claude").returncode, 0)

    def test_a_nested_claude_hook_cannot_replace_the_foreground_conversation(self):
        lane = self.core.add(labels=claude(SID_A))
        with (self.environ(HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path),
              mock.patch("claude_control.current", return_value={"session": SID_A}),
              mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"session_id": SID_B})))):
            with self.assertRaisesRegex(Refusal, "changed conversation"):
                herdr_host.capture(None)
        self.assertEqual(self.core.terminals[lane]["labels"]["flakelab.session"], SID_A)


class CallerTest(Case):
    def caller(self, explicit=None, **env):
        with self.environ(**env), Core() as core:
            return herdr_host.caller(core, explicit)

    def test_explicit_parent_by_session(self):
        self.core.add()
        lead = self.core.add(labels=claude(SID_A))
        self.assertEqual(self.caller(SID_A), lead)

    def test_explicit_parent_by_address(self):
        self.core.add()
        lead = self.core.add()
        self.assertEqual(self.caller(lead), lead)

    def test_codex_thread_finds_its_labelled_terminal(self):
        lead = self.core.add(labels=codex(SID_A))
        self.assertEqual(self.caller(CODEX_THREAD_ID=SID_A), lead)

    def test_codex_thread_finds_its_titled_terminal_full_or_short(self):
        full = self.core.add(status={"app": "codex"}, title=SID_A)
        short = self.core.add(status={"app": "codex"}, title=SID_B[:29] + "...")
        self.assertEqual((self.caller(CODEX_THREAD_ID=SID_A), self.caller(CODEX_THREAD_ID=SID_B)), (full, short))

    def test_codex_thread_ignores_the_terminal_variable_even_without_a_match(self):
        shell = self.core.add()
        self.assertIsNone(self.caller(CODEX_THREAD_ID=SID_A, HC_TERMINAL_ID=shell, HC_TERMINAL_SOCKET=self.core.path))

    def test_claude_session_finds_its_labelled_terminal(self):
        lead = self.core.add(labels=claude(SID_A))
        shell = self.core.add()
        self.assertEqual(self.caller(CLAUDE_CODE_SESSION_ID=SID_A, HC_TERMINAL_ID=shell, HC_TERMINAL_SOCKET=self.core.path), lead)

    def test_unmatched_claude_session_falls_back_to_the_terminal_variable(self):
        shell = self.core.add()
        self.assertEqual(self.caller(CLAUDE_CODE_SESSION_ID=SID_A, HC_TERMINAL_ID=shell, HC_TERMINAL_SOCKET=self.core.path), shell)

    def test_terminal_variable_counts_only_on_this_core_and_live(self):
        shell = self.core.add()
        gone = self.core.add(state="finished")
        found = [self.caller(HC_TERMINAL_ID=shell, HC_TERMINAL_SOCKET=self.core.path),
                 self.caller(HC_TERMINAL_ID=shell, HC_TERMINAL_SOCKET=self.core.path + ".other"),
                 self.caller(HC_TERMINAL_ID=gone, HC_TERMINAL_SOCKET=self.core.path),
                 self.caller(HC_TERMINAL_ID=shell)]
        self.assertEqual(found, [shell, None, None, None])

    def test_no_hint_is_a_lead(self):
        self.core.add(labels=claude(SID_A))
        self.assertIsNone(self.caller())

    def test_unknown_explicit_parent_starts_nothing(self):
        proc = self.host("run", "--tool", "codex", "--cwd", str(self.work), "--title", "x", "--parent", "missing-terminal", "--", "zsh")
        self.assertEqual((proc.returncode, self.calls("terminal.run")), (1, []))


class RunTest(Case):
    def run_host(self, *extra, **env):
        proc = self.host("run", "--tool", "codex", "--cwd", str(self.work), "--title", "Lane A", *extra,
                         "--", "zsh", "-c", "exec true", **env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip(), self.calls("terminal.run")[-1]

    def test_lead_gets_a_tab_in_the_agents_space_and_no_parent(self):
        _, params = self.run_host()
        self.assertEqual(
            (params["labels"]["herdr.space"], params["labels"]["herdr.tab"][:4], params.get("no_parent"),
             params.get("keep"), params.get("no_notify"), "parent" in params),
            ("flakelab-agents", "tab-", True, True, True, False))

    def test_lead_tab_is_named_in_the_app_document(self):
        address, params = self.run_host()
        space = next(s for s in self.core.doc["value"]["spaces"] if s["id"] == "flakelab-agents")
        tab = next(t for t in space["tabs"] if t["id"] == params["labels"]["herdr.tab"])
        self.assertEqual((tab["name"], tab["root"]["children"][0]["content"]), ("Lane A", {"terminal": address}))

    def test_existing_unnamed_tab_gets_the_name(self):
        self.core.doc = {"version": 3, "value": {"spaces": [
            {"id": "flakelab-agents", "name": "Agents", "tabs": [{"id": "tab-x", "root": {"id": "r"}}]}]}}
        with self.environ(), Core() as core:
            herdr_host.name_tab(core, "tab-x", "Lane A", "t9")
        self.assertEqual(self.core.doc["value"]["spaces"][0]["tabs"], [{"id": "tab-x", "root": {"id": "r"}, "name": "Lane A"}])

    def test_a_document_it_cannot_read_still_reports_the_started_terminal(self):
        # The terminal runs once terminal.run answered: a failure after it must not read as a failed start.
        self.core.doc = {"version": 2, "value": {"spaces": "not a list"}}
        address, _ = self.run_host()
        self.assertEqual((address, list(self.core.terminals)), ("t1", ["t1"]))

    def test_doc_conflict_is_retried(self):
        self.core.conflicts = 1
        _, params = self.run_host()
        tabs = self.core.doc["value"]["spaces"][0]["tabs"]
        self.assertEqual((len(self.calls("doc.set")), [t["name"] for t in tabs if t["id"] == params["labels"]["herdr.tab"]]),
                         (2, ["Lane A"]))

    def test_worker_goes_under_its_parent_and_outlives_it(self):
        lead = self.core.add(labels=claude(SID_A))
        _, params = self.run_host("--parent", lead)
        self.assertEqual((params.get("parent"), params.get("outlive_parent"), "no_parent" in params), (lead, True, False))

    def test_worker_keeps_its_original_parent_conversation_after_the_lead_switches(self):
        lead = self.core.add(labels=codex(SID_A), title=SID_A)
        old_worker, _ = self.run_host("--parent", lead)
        self.core.terminals[lead]["title"] = SID_B
        new_worker, _ = self.run_host("--parent", lead)
        self.assertEqual(
            [self.core.terminals[worker]["labels"]["flakelab.parent-session"] for worker in (old_worker, new_worker)],
            [SID_A, SID_B])

    def test_old_native_caller_finds_its_parent_through_existing_workers_after_a_switch(self):
        lead = self.core.add(labels=codex(SID_A), title=SID_A)
        self.run_host(CODEX_THREAD_ID=SID_A)
        self.core.terminals[lead]["title"] = SID_B
        _, later = self.run_host(CODEX_THREAD_ID=SID_A)
        self.assertEqual((later.get("parent"), later["labels"]["flakelab.parent-session"]), (lead, SID_A))
        _, explicit = self.run_host("--parent", SID_A, CODEX_THREAD_ID=SID_C)
        self.assertEqual((explicit.get("parent"), explicit["labels"]["flakelab.parent-session"]), (lead, SID_A))

    def test_a_native_owner_is_retained_when_it_has_no_physical_view(self):
        self.core.add(labels=codex(SID_B), title=SID_B)
        for hints, env in (([], {"CODEX_THREAD_ID": SID_A}), ([], {"CLAUDE_CODE_SESSION_ID": SID_A}),
                           (["--parent", SID_A], {"CODEX_THREAD_ID": SID_C})):
            with self.subTest(hints=hints, env=env):
                _, params = self.run_host(*hints, **env)
                self.assertEqual((params.get("parent"), params.get("no_parent"),
                                  params["labels"].get("flakelab.parent-session")), (None, True, SID_A))

    def test_ambiguous_historical_parent_keeps_logical_ownership_without_guessing_a_view(self):
        for current in (SID_B, SID_C):
            lead = self.core.add(labels=codex(current), title=current)
            self.core.add(parent=lead, labels={**codex(SID_D), "flakelab.parent-session": SID_A})
        _, params = self.run_host("--parent", SID_A)
        self.assertEqual((params.get("parent"), params["labels"]["flakelab.parent-session"]), (None, SID_A))

    def test_an_explicit_lead_keeps_no_inherited_native_parent(self):
        _, params = self.run_host("--lead", CODEX_THREAD_ID=SID_A)
        self.assertTrue(params["no_parent"])
        self.assertNotIn("flakelab.parent-session", params["labels"])

    def test_worker_has_no_tab_and_writes_no_document(self):
        lead = self.core.add(labels=claude(SID_A))
        _, params = self.run_host("--parent", lead)
        self.assertEqual(({"herdr.space", "herdr.tab"} & set(params["labels"]), self.calls("doc.set")), (set(), []))

    def test_env_values_travel_in_params_and_never_on_argv(self):
        secret = "fixture-secret-value-0451"
        _, params = self.run_host("--env", "FIXTURE_TOKEN", "--env", "FIXTURE_ABSENT", FIXTURE_TOKEN=secret)
        self.assertEqual((params["env"].get("FIXTURE_TOKEN"), "FIXTURE_ABSENT" in params["env"],
                          secret in json.dumps([params["argv"], params["labels"]])), (secret, False, False))

    def test_set_pairs_land_in_env(self):
        _, params = self.run_host("--set", "CODEX_HOME=/x/codex", "--set", "PATH=/custom/bin")
        self.assertEqual({k: params["env"].get(k) for k in ("CODEX_HOME", "PATH")}, {"CODEX_HOME": "/x/codex", "PATH": "/custom/bin"})

    def test_valid_free_name_is_passed(self):
        _, params = self.run_host("--name", "lane-a")
        self.assertEqual(params.get("name"), "lane-a")

    def test_invalid_name_is_dropped(self):
        for name in ("Lane-A", "lane a", "x" * 33, "lane.a"):
            with self.subTest(name=name):
                _, params = self.run_host("--name", name)
                self.assertNotIn("name", params)

    def test_name_of_a_live_terminal_is_dropped_but_a_finished_ones_is_free(self):
        self.core.add(name="lane-a")
        self.core.add(name="lane-b", state="finished")
        _, live = self.run_host("--name", "lane-a")
        _, finished = self.run_host("--name", "lane-b")
        self.assertEqual((live.get("name"), finished.get("name")), (None, "lane-b"))

    def test_refused_name_is_retried_once_without_it(self):
        address, _ = self.run_host("--name", "t7")
        self.assertEqual(([("name" in p) for p in self.calls("terminal.run")], self.core.terminals[address]["name"]), ([True, False], None))

    def test_model_and_effort_labels_only_when_given(self):
        _, bare = self.run_host()
        _, chosen = self.run_host("--model", "m1", "--effort", "high")
        self.assertEqual(({"flakelab.model", "flakelab.effort"} & set(bare["labels"]),
                          chosen["labels"].get("flakelab.model"), chosen["labels"].get("flakelab.effort")), (set(), "m1", "high"))


class ListingTest(Case):
    def fixture(self):
        self.core.add(argv=["zsh", "-c", "exec lane"], name="lane-a", parent="t9", pid=4242,
                      labels={**codex(SID_A), "flakelab.name": "Lane A"}, status={"app": "codex", "state": "working"})
        # After a core loss argv is the recovery shell: the labels name the start.
        self.core.add(argv=["flakelab-herdr-recover"], labels=claude(SID_B), pid=4343)
        self.core.add(argv=["/bin/zsh", "-c", "exec codex\nresume"], pid=4444, status={"app": "codex"})
        self.core.add(argv=["claude"], labels={"flakelab.tool": "claude"}, pid=4545)
        self.core.add(state="finished")

    def rows(self, command):
        return [line.split(US) for line in self.host(command).stdout.splitlines()]

    def test_panes_rows(self):
        self.fixture()
        self.assertEqual(self.rows("panes"), [
            ["4242", "t1", "Lane A", SID_A, "t9", "working", f"flakelab:codex:{SID_A}", SID_A],
            ["4343", "t2", "t2", f"claude:{SID_B}", "", "", f"flakelab:claude:{SID_B}", SID_B],
            ["4444", "t3", "t3", "", "", "", "exec codex resume", "-"],
            ["4545", "t4", "t4", "", "", "", "claude", ""]])

    def test_windows_rows(self):
        self.fixture()
        self.assertEqual(self.rows("windows"), [
            ["t1", "Lane A", SID_A, "1", f"flakelab:codex:{SID_A}"],
            ["t2", "t2", f"claude:{SID_B}", "1", f"flakelab:claude:{SID_B}"],
            ["t3", "t3", "", "1", "exec codex resume"],
            ["t4", "t4", "", "1", "claude"]])

    def test_claude_panes_lists_live_claude_code_with_a_pid(self):
        self.core.add(status={"app": "claude-code", "state": "idle"}, pid=4545)
        self.core.add(status={"app": "codex"}, pid=4646)
        self.core.add(status={"app": "claude-code"}, pid=None)
        self.core.add(status={"app": "claude-code"}, pid=4747, state="finished")
        self.core.add(status={"app": "claude-code"}, pid=4848, labels={"flakelab.restored": "1764600000"})
        self.core.add(status={"app": "claude-code"}, pid=4949, labels={"flakelab.restored": "not a time"})
        self.assertEqual(self.host("claude-panes").stdout, "ht1 0 claude 4545\nht5 0 claude 4848 1764600000\nht6 0 claude 4949\n")


class KillTest(Case):
    """kill() itself, called as main() would call it; the command line is broken (below)."""

    def lane(self):
        return self.core.add(argv=["zsh", "-c", "exec lane"], labels=codex(SID_A))

    def kill(self, lane, mark, command=None):
        with self.environ():
            return herdr_host.kill(argparse.Namespace(terminal=lane, mark=mark, command=command))

    def assert_refused(self, lane, mark, command=None):
        with self.assertRaisesRegex(Refusal, "changed since it was judged"):
            self.kill(lane, mark, command)
        self.assertEqual((self.core.terminals[lane]["state"], self.calls("terminal.kill")), ("live", []))

    def test_refuses_when_the_mark_changed(self):
        self.assert_refused(self.lane(), SID_B, f"flakelab:codex:{SID_A}")

    def test_refuses_when_the_start_command_changed(self):
        self.assert_refused(self.lane(), SID_A, f"flakelab:codex:{SID_B}")

    def test_kills_and_removes_the_judged_lane(self):
        lane = self.lane()
        code = self.kill(lane, SID_A, f"flakelab:codex:{SID_A}")
        self.assertEqual((code, len(self.calls("terminal.kill")), lane in self.core.terminals), (0, 1, False))

    # The kill subcommand's --command must not clash with the subcommand dest.
    def test_command_line_kill_with_a_command_check(self):
        lane = self.lane()
        proc = self.host("kill", lane, SID_A, "--command", f"flakelab:codex:{SID_A}")
        self.assertEqual((proc.returncode, lane in self.core.terminals), (0, False), proc.stderr)
    def test_command_line_kill_without_a_command_check(self):
        lane = self.lane()
        proc = self.host("kill", lane, SID_A)
        self.assertEqual((proc.returncode, lane in self.core.terminals), (0, False), proc.stderr)


class RecoverTest(Case):
    def recover(self, terminal):
        return self.host("recover", HC_TERMINAL_ID=terminal, HC_TERMINAL_SOCKET=self.core.path)

    def test_prints_the_claude_binding_from_labels(self):
        lead = self.core.add(labels={**claude(SID_A), "flakelab.model": "opus", "flakelab.effort": "high"})
        proc = self.recover(lead)
        self.assertEqual((proc.returncode, proc.stdout), (0, US.join(["claude", SID_A, "opus", "high"]) + "\n"))

    def test_codex_rollout_selection_wins_over_labels(self):
        self.rollout(SID_A, ("old-model", "low"), ("gpt-new", "xhigh"))
        lead = self.core.add(labels={**codex(SID_A), "flakelab.model": "m1", "flakelab.effort": "high"})
        self.assertEqual(self.recover(lead).stdout, US.join(["codex", SID_A, "gpt-new", "xhigh"]) + "\n")

    def test_native_selection_changed_after_the_last_turn_survives_server_loss(self):
        self.rollout(SID_A, ("old-model", "low"))
        lead = self.core.add(labels={**codex(SID_A), "flakelab.identity-source": "native",
                                     "flakelab.model": "chosen-model", "flakelab.effort": "high"})
        self.assertEqual(self.recover(lead).stdout, US.join(["codex", SID_A, "chosen-model", "high"]) + "\n")

    def test_native_configured_selection_wins_over_observation_and_turn_history(self):
        self.rollout(SID_A, ("old-model", "low"))
        with self.environ(), mock.patch("codex_threads.Server") as server:
            server.return_value.call.return_value = {"thread": {"model": "current-model", "reasoningEffort": None}}
            server.return_value.need.side_effect = lambda value, key, *_: value[key]
            self.assertEqual(herdr_host.codex_selection(SID_A, ("observed-model", "high")), ("current-model", ""))
            server.return_value.call.assert_called_once_with("thread/read", {"threadId": SID_A, "includeTurns": False})

    def test_no_binding_exits_3_quietly(self):
        proc = self.recover(self.core.add())
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (3, "", ""))

    def test_an_unreachable_core_is_an_error_not_a_plain_terminal(self):
        proc = self.host("recover", HC_TERMINAL_ID="t1", HC_TERMINAL_SOCKET=str(self.tmp / "gone.sock"))
        self.assertEqual((proc.returncode, "Herdr is not reachable" in proc.stderr), (1, True), proc.stderr)


class StateTest(Case):
    def test_live_finished_and_removed_terminals(self):
        live, done = self.core.add(), self.core.add(state="finished")
        self.assertEqual([self.host("state", t).stdout for t in (live, done, "t99")], ["live\n", "finished\n", "absent\n"])

    def test_an_unreachable_core_is_no_answer(self):
        proc = self.host("state", "t1", HC_SOCKET=str(self.tmp / "gone.sock"))
        self.assertEqual((proc.returncode, proc.stdout), (1, ""))


class LabelTest(Case):
    def test_owned_labels_only_a_live_terminal_of_that_tool(self):
        mine = self.core.add(labels={"flakelab.tool": "codex"})
        other = self.core.add(labels={"flakelab.tool": "claude"})
        gone = self.core.add(labels={"flakelab.tool": "codex"}, state="finished")
        raw = self.core.add()
        codes = [self.host("label", t, f"flakelab.session={SID_A}", "--owned", "codex").returncode for t in (mine, other, gone, raw)]
        self.assertEqual((codes, [p["terminal"] for p in self.calls("terminal.label")]), ([0, 1, 1, 1], [mine]))


class SessionsTest(Case):
    def test_state_reports_a_held_restore_without_querying_the_model_server(self):
        self.core.add(labels=codex(SID_C), title="flakelab: restore held",
                      status={"app": "flakelab", "state": "blocked", "kind": "question"})
        proc = self.sessions("--state", SID_C)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["state"], "held")
        log = (self.tmp / "stub.log").read_text() if (self.tmp / "stub.log").exists() else ""
        self.assertNotIn("codex-threads state", log)

    def test_lab_lists_a_held_conversation_before_its_client_starts(self):
        lane = self.core.add(labels={**codex(SID_C), "flakelab.model": "selected-model", "flakelab.effort": "high"},
                             title="flakelab: restore held", status={"app": "flakelab", "state": "blocked"})
        proc = self.sessions("--json", FLAKELAB_SESSION_SCOPE="host")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = json.loads(proc.stdout)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["session"], rows[0]["state"], rows[0]["model"]),
                         (SID_C, "held", "selected-model"))
        self.assertIn(lane, proc.stdout)

    def test_lab_controls_refuse_a_session_outside_its_core(self):
        proc = self.sessions("--steer", SID_C, "--prompt", "hello", FLAKELAB_SESSION_SCOPE="host")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        log = (self.tmp / "stub.log").read_text() if (self.tmp / "stub.log").exists() else ""
        self.assertNotIn("codex-threads send", log)
        self.assertEqual(self.calls("terminal.keys") + self.calls("terminal.send"), [])

    """claude-sessions with FLAKELAB_SESSIONS_BACKEND=herdr against the fake core."""

    def start_lane(self):
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("do the task\n")
        proc = self.sessions("--start", "codex", str(self.work), "--prompt-file", str(prompt), "--model", "m1",
                             "--effort", "high", "--name", "lane-a", "--detach")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        runs = self.calls("terminal.run")
        self.assertEqual(len(runs), 1)
        return runs[0]

    def test_codex_lane_runs_the_shared_server_resume(self):
        argv = self.start_lane()["argv"]
        self.assertEqual(argv[:2], [ZSH, "-c"])
        self.assertTrue(argv[2].startswith("exec python3 "), argv[2])
        self.assertIn(f"/lib/tycsnap-codex.py --herdr resume {SID_LANE} --model m1 -c", argv[2])

    def test_codex_lane_is_labelled_with_its_session(self):
        labels = self.start_lane()["labels"]
        self.assertEqual({k: labels.get(k) for k in ("flakelab.tool", "flakelab.session", "flakelab.model")},
                         {"flakelab.tool": "codex", "flakelab.session": SID_LANE, "flakelab.model": "m1"})

    def test_claude_task_reports_window_and_session(self):
        proc = self.sessions("--start", "claude", str(self.work), "--prompt", "hi", "--detach")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        labels = self.core.terminals[out["window"]]["labels"]
        self.assertEqual((labels["flakelab.tool"], labels["flakelab.session"]), ("claude", out["session"]))

    def test_claude_task_started_by_a_claude_lead_goes_under_it(self):
        lead = self.core.add(labels=claude(SID_A), status={"app": "claude-code"})
        proc = self.sessions("--start", "claude", str(self.work), "--prompt", "hi", "--detach", CLAUDE_CODE_SESSION_ID=SID_A)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        run = self.calls("terminal.run")[0]
        self.assertEqual((run.get("parent"), "herdr.space" in run["labels"]), (lead, False))

    def test_claude_lifecycle_finds_its_herdr_terminal(self):
        # The panes row has 8 fields; a 7-field read made every Claude --state/--read/--close miss.
        lane = self.core.add(labels=claude(SID_A), status={"app": "claude-code"})
        self.core.terminals[lane]["screen"] = "the lane's screen\n"
        proc = self.sessions("--state", SID_A)
        self.assertEqual(json.loads(proc.stdout).get("window"), lane, proc.stderr)
        proc = self.sessions("--read", SID_A)
        self.assertEqual((proc.returncode, proc.stdout), (0, "the lane's screen\n"), proc.stderr)

    def test_interactive_claude_start_uses_the_native_hook_launcher(self):
        proc = self.sessions("--start", "claude", str(self.work), "--detach")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        command = self.calls("terminal.run")[0]["argv"][2]
        self.assertIn("FLAKELAB_CLAUDE_PROMPT_PID=$PPID", command)
        self.assertIn("/lib/claude_lane.py launch-file --", command)
        import shlex
        self.assertEqual(json.loads(Path(shlex.split(command)[-1]).read_text())["args"], [])

    def test_interactive_claude_arguments_and_provider_reach_the_hook_launcher(self):
        proc = self.sessions("--start", "claude", str(self.work), "--detach", "--", "--model", "fable",
                             ANTHROPIC_API_KEY="fixture-only")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        started = self.calls("terminal.run")[0]
        self.assertIn("/lib/claude_lane.py launch-file ANTHROPIC_API_KEY --", started["argv"][2])
        import shlex
        context = Path(shlex.split(started["argv"][2])[-1])
        self.assertEqual(json.loads(context.read_text())["args"], ["--model", "fable"])
        self.assertEqual(started["env"]["ANTHROPIC_API_KEY"], "fixture-only")

    def test_claude_inline_settings_never_enter_persisted_terminal_arguments(self):
        value = {"env": {"FIXTURE_SECRET": "private-test-value"}, "permissions": {"defaultMode": "plan"}}
        proc = self.sessions("--start", "claude", str(self.work), "--detach", "--", "--settings", json.dumps(value))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        started = self.calls("terminal.run")[0]
        self.assertNotIn("private-test-value", json.dumps(started))
        import shlex
        context = Path(shlex.split(started["argv"][2])[-1])
        args = json.loads(context.read_text())["args"]
        settings = Path(args[args.index("--settings") + 1])
        self.assertEqual(json.loads(settings.read_text()), value)
        self.assertEqual((context.stat().st_mode & 0o777, settings.stat().st_mode & 0o777,
                          context.parent.stat().st_mode & 0o777), (0o600, 0o600, 0o700))

    def test_recover_without_a_binding_opens_the_login_shell_on_the_saved_path(self):
        saved = f"{self.tmp}/herdr-path{os.pathsep}{SYSTEM_PATH}"
        proc = self.sessions("--herdr-recover", HC_TERMINAL_ID=self.core.add(), HC_TERMINAL_SOCKET=self.core.path,
                             FLAKELAB_HERDR_PATH=saved)
        self.assertEqual((proc.stdout.splitlines(), proc.stderr), (["argv=-l", f"PATH={saved}", "HERDR_PATH=unset"], ""))

    def test_recover_with_an_unreachable_core_opens_the_login_shell_and_says_why(self):
        # fl-3: a lookup that fails must still give the terminal its shell, and say why.
        proc = self.sessions("--herdr-recover", HC_TERMINAL_ID="t1", HC_TERMINAL_SOCKET=str(self.tmp / "gone.sock"))
        self.assertEqual((proc.stdout.splitlines()[:1], "Herdr is not reachable" in proc.stderr,
                          "it opens a shell" in proc.stderr), (["argv=-l"], True, True), proc.stderr)

    def test_recover_resumes_a_claude_session_with_its_model_and_effort(self):
        lane = self.core.add(labels={**claude(SID_A), "flakelab.model": "opus", "flakelab.effort": "high"})
        self.sessions("--herdr-recover", HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path)
        self.assertIn(f"claude --resume {SID_A} --model opus --effort high", (self.tmp / "stub.log").read_text())

    def selected(self, sid, model, effort):
        """What the session's statusline last reported (lib/claude_selection.py)."""
        record = self.home / ".local/state/flakelab/claude-selection" / f"{sid}.json"
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps({"model": model, "effort": effort}))

    def test_recover_resumes_claude_on_the_selection_it_last_reported(self):
        # Started on opus/high, switched to Fable at xhigh before the crash: it comes back on Fable.
        lane = self.core.add(labels={**claude(SID_A), "flakelab.model": "opus", "flakelab.effort": "high"})
        self.selected(SID_A, "claude-fable-5-2", "xhigh")
        self.sessions("--herdr-recover", HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path)
        self.assertIn(f"claude --resume {SID_A} --model claude-fable-5-2 --effort xhigh", (self.tmp / "stub.log").read_text())

    def test_open_resumes_an_interactive_claude_lead_on_its_selection(self):
        saved = self.tmp / "saved.txt"
        saved.write_text(f"claude  {self.work}  {SID_A}\n")
        self.selected(SID_A, "claude-fable-5-2", "xhigh")
        proc = self.sessions("--open", str(saved))
        run = self.calls("terminal.run")[0]
        self.assertEqual((proc.returncode, run["argv"][2].endswith(f"--resume {SID_A} --model claude-fable-5-2 --effort xhigh"),
                          run["labels"].get("flakelab.model"), run["labels"].get("flakelab.effort")),
                         (0, True, "claude-fable-5-2", "xhigh"), proc.stderr)

    def test_a_restored_claude_terminal_records_when_it_came_back(self):
        # q-resume: claude-wake-parked leaves it alone until a prompt or --release.
        saved = self.tmp / "saved.txt"
        saved.write_text(f"claude  {self.work}  {SID_A}\ncodex  {self.work}  {SID_C}\n")
        self.assertEqual(self.sessions("--open", str(saved)).returncode, 0)
        recovered = self.core.add(labels=claude(SID_B))
        self.sessions("--herdr-recover", HC_TERMINAL_ID=recovered, HC_TERMINAL_SOCKET=self.core.path)
        stamps = {info["labels"].get("flakelab.session"): info["labels"].get("flakelab.restored", "")
                  for info in self.core.terminals.values()}
        self.assertEqual((stamps[SID_A].isdigit(), stamps[SID_B].isdigit(), stamps[SID_C]), (True, True, ""))

    def test_release_lets_the_wake_reach_a_restored_claude_again(self):
        held = self.core.add(labels={**claude(SID_A), "flakelab.restored": "1764600000"}, status={"app": "claude-code"})
        free = self.core.add(labels=claude(SID_B), status={"app": "claude-code"})
        released = self.sessions("--release", SID_A)
        refused = self.sessions("--release", SID_B)
        self.assertEqual((released.returncode, self.core.terminals[held]["labels"]["flakelab.restored"], refused.returncode,
                          "is not held" in refused.stderr, "flakelab.restored" in self.core.terminals[free]["labels"]),
                         (0, "", 1, True, False), released.stderr)

    def test_recover_holds_a_codex_session_until_someone_releases_it(self):
        # q-resume: a restore never lets Codex go on by itself before a person or a lead says so.
        # Here the shared server cannot confirm a quiet resume, which holds as well.
        lane = self.core.add(labels=codex(SID_C))
        proc = self.sessions("--herdr-recover", HC_TERMINAL_ID=lane, HC_TERMINAL_SOCKET=self.core.path)
        log = (self.tmp / "stub.log").read_text()
        self.assertEqual((f"flakelab sessions --release {SID_C}" in proc.stdout, "resume" in log), (True, False), log)

    def open_saved(self):
        saved = self.tmp / "saved.txt"
        saved.write_text(f"codex  {self.work}  {SID_C}\ncodex  {self.work}  {SID_D}\n")
        self.core.add(labels=codex(SID_D), status={"app": "codex", "state": "idle"})
        proc = self.sessions("--open", str(saved))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc

    def test_open_resumes_a_saved_codex_session_as_a_lead(self):
        self.open_saved()
        runs = self.calls("terminal.run")
        self.assertEqual(len(runs), 1)
        self.assertIn(f"tycsnap-codex.py --restore {SID_C}", runs[0]["argv"][2])
        self.assertEqual((runs[0]["labels"]["flakelab.session"], runs[0]["labels"].get("herdr.space")), (SID_C, "flakelab-agents"))

    def test_open_restores_the_rollouts_model_and_effort(self):
        self.rollout(SID_C, ("gpt-new", "xhigh"))
        self.open_saved()
        self.assertIn(f"--restore {SID_C} --model gpt-new -c", self.calls("terminal.run")[0]["argv"][2])

    def test_open_skips_a_session_a_live_terminal_holds(self):
        proc = self.open_saved()
        self.assertIn(f"codex {SID_D} already has a Herdr terminal", proc.stderr)

    def test_open_rejoins_a_loaded_conversation_without_a_viewer(self):
        rollout = self.rollout(SID_C, ("native-model", "high"))
        proc = self.tmp / "proc/4242"
        (proc / "fd").mkdir(parents=True)
        (proc / "cwd").symlink_to(self.work)
        (proc / "cmdline").write_bytes(b"codex\0app-server\0--listen\0unix://fixture\0")
        (proc / "fd/8").symlink_to(rollout)
        (self.bin / "pgrep").write_text("#!/usr/bin/env zsh\n[[ $* == *codex* ]] && print 4242\n")
        opened = self.open_saved()
        self.assertIn(f"codex {SID_C} resumed in Herdr terminal", opened.stdout)
        self.assertEqual(len(self.calls("terminal.run")), 1)

    def test_simultaneous_opens_reuse_one_terminal(self):
        saved = self.tmp / "saved.txt"
        saved.write_text(f"codex  {self.work}  {SID_C}\n")
        gate = self.tmp / "gathered"
        gate.mkdir()
        # Both callers finish their original host snapshot before either creates
        # a terminal. The creation path must recheck under one conversation lock.
        (self.bin / "pgrep").write_text(
            f"#!{sys.executable}\nimport os,time\nfrom pathlib import Path\n"
            f"gate=Path({str(gate)!r}); (gate/str(os.getpid())).touch()\n"
            "until=time.monotonic()+5\n"
            "while len(list(gate.iterdir())) < 2 and time.monotonic() < until: time.sleep(.01)\n")
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(lambda i: self.sessions("--open", str(saved),
                                                           XDG_STATE_HOME=str(self.tmp / f"caller-{i}")), range(2)))
        for answer in answers:
            self.assertEqual(answer.returncode, 0, answer.stderr)
        self.assertEqual(len(self.calls("terminal.run")), 1)
        addresses = [re.search(r"resumed in Herdr terminal (t\d+)", answer.stdout)[1] for answer in answers]
        self.assertEqual(addresses[0], addresses[1])

    def claude_transcript(self):
        project = self.home / ".claude/projects/x"
        project.mkdir(parents=True)
        (project / f"{SID_A}.jsonl").write_text('{"type":"user","message":{"content":"hello"}}\n')
        return self.core.add(labels=claude(SID_A), status={"app": "claude-code", "state": "idle"})

    def claude_inbox(self):
        # SO_PEERCRED reports this test process. Its recorded /proc fixture
        # supplies the native executable and start time checked by the client.
        pid = os.getpid()
        self.claude_process(pid, SID_A)
        inbox = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

        def stop_inbox():
            with contextlib.suppress(OSError):
                inbox.shutdown(socket.SHUT_RDWR)
            inbox.close()

        self.addCleanup(stop_inbox)
        endpoint = str(Path(self.core.path).with_name("claude.sock"))
        inbox.bind(endpoint)
        inbox.listen(4)
        frames = []

        def receive():
            while True:
                try:
                    conn, _ = inbox.accept()
                except (OSError, socket.timeout):
                    return
                with conn, conn.makefile("rb") as stream:
                    frames.append(json.loads(stream.readline()))

        threading.Thread(target=receive, daemon=True).start()
        entry = self.home / f".claude/sessions/{pid}.json"
        native = json.loads(entry.read_text())
        native["messagingSocketPath"] = endpoint
        entry.write_text(json.dumps(native))
        self.core.add(labels=claude(SID_A), pid=pid, status={"app": "claude-code", "state": "idle"})
        return frames

    def test_send_and_steer_deliver_distinct_native_priorities(self):
        frames = self.claude_inbox()
        for action in ("send", "steer"):
            proc = self.sessions("--" + action, SID_A, "--prompt", "hi")
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([frame["priority"] for frame in frames], ["next", "now"])
        self.assertEqual(self.calls("terminal.send") + self.calls("terminal.keys"), [])

    def test_native_message_keeps_literal_text_without_terminal_input(self):
        frames = self.claude_inbox()
        text = "first\r\n\tline\x1b[201~\r1"
        proc = self.sessions("--send", SID_A, "--prompt", text)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(frames[0]["message"]["content"], text)
        self.assertEqual(self.calls("terminal.send") + self.calls("terminal.keys"), [])

    def test_close_does_not_take_an_unanswered_lookup_for_a_closed_lane(self):
        # The lane leaves the second listing and the core stops answering: its end is unproven.
        lane = self.core.add(argv=["zsh", "-c", "exec lane"], labels=codex(SID_C))
        lists = []

        def hook(method, _params):
            if method == "terminal.list":
                lists.append(method)
                if len(lists) == 2:
                    del self.core.terminals[lane]
                    self.core.close()
        self.core.hook = hook
        proc = self.sessions("--close", SID_C, "--archive")
        log = (self.tmp / "stub.log").read_text()
        self.assertEqual((proc.returncode, "nothing was archived" in proc.stderr, f"archive {SID_C}" in log), (1, True, False), proc.stderr)

    def test_compact_of_claude_uses_native_command_after_styled_input_guards(self):
        self.echo_keys(self.claude_at_rest())
        proc = self.sessions("--compact", SID_A)
        self.assertEqual((proc.returncode, [p["keys"] for p in self.calls("terminal.keys")]),
                         (0, [list("/compact"), ["enter"]]), proc.stderr)
    def test_close_removes_a_finished_herdr_lane(self):
        self.start_lane()
        lane = next(iter(self.core.terminals))
        proc = self.sessions("--close", "lane-a")
        self.assertEqual((proc.returncode, lane in self.core.terminals), (0, False), proc.stderr)

    def claude_process(self, pid, sid, parent=1):
        """A Claude Code process in the suite's /proc, idle, with its registry entry."""
        proc = self.tmp / "proc" / str(pid)
        (proc / "fd").mkdir(parents=True)
        exe = self.home / ".local/share/claude/versions/2.1.332"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.touch()
        (proc / "exe").symlink_to(exe)
        (proc / "cwd").symlink_to(self.work)
        (proc / "cmdline").write_bytes(b"claude\0")
        (proc / "environ").write_bytes(b"HOME=/nonexistent\0")
        self.claude_started(pid, 1000, parent)
        registry = self.home / ".claude/sessions"
        registry.mkdir(parents=True, exist_ok=True)
        (registry / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": sid, "startedAt": 1, "procStart": "1000",
                                                         "status": "idle", "cwd": str(self.work), "version": "2.1.332"}))

    def claude_started(self, pid, ticks, parent=1):
        """/proc/<pid>/stat with its start time (field 22); new ticks mean another process."""
        fields = ["S", str(parent)] + ["0"] * 17 + [str(ticks)] + ["0"] * 5
        (self.tmp / "proc" / str(pid) / "stat").write_text(f"{pid} (claude) {' '.join(fields)}\n")

    def claude_at_rest(self, typed=""):
        """A Claude task whose turn ended, in its Herdr terminal, with this text in its input box."""
        self.claude_process(4101, SID_A)
        project = self.home / ".claude/projects/x"
        project.mkdir(parents=True, exist_ok=True)
        (project / f"{SID_A}.jsonl").write_text(json.dumps({"type": "assistant", "message": {"stop_reason": "end_turn"}}) + "\n")
        rule = "─" * 20
        fixture = json.loads((LIB / "testdata/herdr/claude-input-paints.json").read_text())
        paint = fixture["plain_with_dim_suggestion"].replace("\x1b[2msuggested next input", typed or "\x1b[2msuggested next input")
        return self.core.add(labels=claude(SID_A), pid=4101, status={"app": "claude-code", "state": "idle"},
                             screen=f"done\n{rule}\n❯ {typed}\n{rule}\n  ? for shortcuts\n",
                             paint=paint, rows=fixture["rows"], cols=fixture["cols"], title="pilot-ansi-source")

    def echo_keys(self, lane):
        """The terminal shows typed characters in its box; Enter after /exit ends Claude."""
        def hook(method, params):
            if method != "terminal.keys":
                return
            if params["keys"] == ["enter"]:
                self.claude_started(4101, 2000)
            else:
                info = self.core.terminals[lane]
                info["screen"] = info["screen"].replace("❯ ", "❯ " + "".join(params["keys"]), 1)
                info["paint"] = info["paint"].replace("\x1b[2msuggested next input", "".join(params["keys"]), 1)
        self.core.hook = hook

    def test_close_ignores_a_dim_suggestion_and_submits_exit_once_shown(self):
        self.echo_keys(self.claude_at_rest())
        proc = self.sessions("--close", SID_A)
        keys = [params["keys"] for params in self.calls("terminal.keys")]
        self.assertEqual((proc.returncode, keys, f"claude --resume {SID_A}" in proc.stdout),
                         (0, [["/", "e", "x", "i", "t"], ["enter"]], True), proc.stderr)

    def test_close_types_nothing_into_a_box_holding_text(self):
        self.echo_keys(self.claude_at_rest(typed="my draft"))
        proc = self.sessions("--close", SID_A)
        self.assertEqual((proc.returncode, self.calls("terminal.keys"), "unsent draft" in proc.stderr), (1, [], True), proc.stderr)

    def test_close_presses_no_enter_unless_the_box_shows_exactly_exit(self):
        # Keys that never showed up, or a person typing meanwhile, are never submitted.
        self.claude_at_rest()
        proc = self.sessions("--close", SID_A)
        self.assertEqual((proc.returncode, [params["keys"] for params in self.calls("terminal.keys")]),
                         (1, [["/", "e", "x", "i", "t"]]), proc.stderr)

    def test_close_leaves_a_codex_terminal_flakelab_did_not_start(self):
        raw = self.core.add(argv=["zsh"], status={"app": "codex"}, title=SID_C)
        proc = self.sessions("--close", SID_C)
        self.assertEqual((proc.returncode, raw in self.core.terminals, self.calls("terminal.kill")), (1, True, []), proc.stderr)

    def test_release_presses_enter_only_in_a_held_restore(self):
        held = self.core.add(labels=codex(SID_C), status={"app": "flakelab", "state": "blocked"})
        proc = self.sessions("--release", SID_C)
        self.assertEqual((proc.returncode, self.calls("terminal.keys")), (0, [{"terminal": held, "keys": ["enter"]}]), proc.stderr)

    def test_release_types_nothing_into_a_codex_that_runs(self):
        self.core.add(labels=codex(SID_C), status={"app": "codex", "state": "idle"})
        proc = self.sessions("--release", SID_C)
        self.assertEqual((proc.returncode, self.calls("terminal.keys"), "is not held" in proc.stderr), (1, [], True), proc.stderr)

    def test_open_with_a_file_resumes_only_that_files_sessions(self):
        # fl-1: --open FILE resumed every saved conversation, not only the file's.
        saves = self.tmp / "state/claude/sessions"
        saves.mkdir(parents=True, exist_ok=True)
        (saves / f"{socket.gethostname()}-{MACHINE[:12]}-saved.txt").write_text(f"codex  {self.work}  {SID_D}\n")
        chosen = self.tmp / "chosen.txt"
        chosen.write_text(f"codex  {self.work}  {SID_C}\n")
        proc = self.sessions("--open", str(chosen))
        self.assertEqual((proc.returncode, [run["labels"]["flakelab.session"] for run in self.calls("terminal.run")]),
                         (0, [SID_C]), proc.stderr)

    def test_autosave_labels_the_session_its_terminal_runs_now(self):
        lead = self.core.add(labels=claude(SID_A), pid=4101, status={"app": "claude-code"})
        self.claude_process(4101, SID_B)
        proc = self.sessions("--autosave")
        self.assertEqual((proc.returncode, self.core.terminals[lead]["labels"]["flakelab.session"]), (0, SID_B), proc.stderr)

    def test_autosave_keeps_the_label_while_a_nested_claude_runs_in_the_terminal(self):
        lead = self.core.add(labels=claude(SID_A), pid=4101, status={"app": "claude-code"})
        self.claude_process(4101, SID_A)
        self.claude_process(4102, SID_B, parent=4101)
        proc = self.sessions("--autosave")
        self.assertEqual((proc.returncode, self.core.terminals[lead]["labels"]["flakelab.session"], self.calls("terminal.label")),
                         (0, SID_A, []), proc.stderr)

    def test_autosave_labels_only_terminals_flakelab_started(self):
        raw = self.core.add(pid=4101, status={"app": "claude-code"})
        self.claude_process(4101, SID_B)
        proc = self.sessions("--autosave")
        self.assertEqual((proc.returncode, self.core.terminals[raw]["labels"], self.calls("terminal.label")), (0, {}, []), proc.stderr)

    # zsh's $HOST is the hostname that names every save: the backend switch must not overwrite it.
    def test_save_names_the_box_by_its_hostname(self):
        saved = self.tmp / "save.txt"
        self.sessions("--save", str(saved))
        header = saved.read_text().splitlines()[0]
        self.assertTrue(header.startswith(f"# claude-sessions {socket.gethostname()}-{MACHINE[:12]} "), header)


class LegacyTmuxTest(Case):
    """A box that switched to Herdr still closes and reads the tmux lanes it started before."""

    def setUp(self):
        super().setUp()
        native = shutil.which("tmux", path=SYSTEM_PATH)
        self.assertTrue(native, "the legacy tmux cases need tmux")
        sockets = Path(tempfile.mkdtemp(prefix="ht-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, sockets, True)
        self.tmux_stub = self.bin / "tmux"
        self.tmux_stub.write_text(f'#!/usr/bin/env zsh\nexec {native} -f /dev/null -S {sockets / "s"} "$@"\n')
        # The lane's client shows a line and stays, as a finished lane's window does.
        (self.bin / "codex").write_text('#!/usr/bin/env zsh\nprint -r -- "legacy lane $*"; exec sleep 60\n')
        self.addCleanup(subprocess.run, [str(self.tmux_stub), "kill-server"], env=self.env, capture_output=True)
        self.lane = self.tmux("new-session", "-d", "-P", "-F", "#{window_id}", "-s", "agents", "-c", str(self.work),
                              f"codex resume {SID_C}")
        self.tmux("set-option", "-w", "-t", self.lane, "@flakelab_session", SID_C)
        self.tmux("new-window", "-d", "-t", "agents", "sleep 60")

    def tmux(self, *args):
        return subprocess.run([str(self.tmux_stub), *args], env={**self.env, "SHELL": ZSH}, capture_output=True,
                              text=True, check=True, timeout=10).stdout.strip()

    def test_force_close_and_archive_reach_a_tmux_lane(self):
        proc = self.sessions("--close", self.lane, "--force", "--archive")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        log = (self.tmp / "stub.log").read_text()
        self.assertEqual((self.lane in self.tmux("list-windows", "-a", "-F", "#{window_id}").splitlines(),
                          f"codex-threads stop --with-deadline {SID_C}" in log, f"codex-threads archive {SID_C}" in log,
                          f"codex unarchive {SID_C}" in proc.stdout, self.calls("terminal.kill")),
                         (False, True, True, True, []))

    def test_close_by_session_id_reaches_a_tmux_lane(self):
        proc = self.sessions("--close", SID_C)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(self.lane, self.tmux("list-windows", "-a", "-F", "#{window_id}").splitlines())

    def test_read_shows_a_tmux_lane(self):
        proc = self.sessions("--read", SID_C)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"legacy lane resume {SID_C}", proc.stdout)

    def test_a_session_a_herdr_terminal_holds_stays_on_herdr(self):
        lane = self.core.add(argv=["zsh", "-c", "exec lane"], labels=codex(SID_C))
        proc = self.sessions("--close", SID_C)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((lane in self.core.terminals, self.lane in self.tmux("list-windows", "-a", "-F", "#{window_id}").splitlines()),
                         (False, True))

    def wait_for(self, predicate, what):
        for _ in range(100):
            if predicate():
                return
            time.sleep(0.1)
        self.fail(what)

    def test_a_tmux_restore_holds_until_release_presses_enter(self):
        # q-resume on the tmux backend: the real hold, with no Codex server to vouch for a quiet resume.
        held = self.tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "agents",
                         f"exec python3 {LIB}/tycsnap-codex.py --restore {SID_D}")
        self.tmux("set-option", "-w", "-t", held, "@flakelab_session", SID_D)
        title = lambda: self.tmux("display-message", "-p", "-t", held, "#{pane_title}")
        screen = lambda: self.tmux("capture-pane", "-p", "-J", "-t", held)
        self.wait_for(lambda: title() == "flakelab: restore held", "the hold never showed")
        self.assertEqual(("Restored, not resumed" in screen(), f"resume {SID_D}" in screen()), (True, False))
        refused = self.sessions("--release", SID_C, FLAKELAB_SESSIONS_BACKEND="tmux")
        released = self.sessions("--release", SID_D, FLAKELAB_SESSIONS_BACKEND="tmux")
        self.assertEqual((refused.returncode, "is not held" in refused.stderr, released.returncode), (1, True, 0), released.stderr)
        # The client stand-in prints its arguments: the same conversation resumes, once released.
        self.wait_for(lambda: f"resume {SID_D}" in screen(), "Enter did not resume it")

    def test_an_unknown_target_is_still_a_usage_error(self):
        proc = self.sessions("--close", "@999")
        self.assertEqual((proc.returncode, self.lane in self.tmux("list-windows", "-a", "-F", "#{window_id}").splitlines()), (2, True))


if __name__ == "__main__":
    unittest.main()
