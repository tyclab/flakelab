"""One session on each host, tmux and Herdr: every row names its host, and neither host hides or re-offers the other's.

tmux runs as a private server (-S under the test directory). Herdr is a stand-in
core: this file run with --driver dispatches herdr_sessions with only the core
replaced, so legacy() runs the real claude-sessions. claude, codex and wt.exe
are stand-ins that record their arguments.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import herdr_claude
import herdr_helpers
import herdr_sessions as hs

SELF = Path(__file__).resolve()
CMD = SELF.parents[1] / "claude-sessions"
REAL_TMUX = os.environ.get("FLAKELAB_TEST_TMUX") or shutil.which("tmux")
MACHINE = "ab" * 16
CORE_ID, CORE_SOCKET = "private-core", "/private/core.sock"


class StandInCore:
    """The Herdr core, kept in the file HERDR_TEST_CORE names between calls."""

    def __init__(self, *_args, **_kwargs):
        self.path = os.environ["HERDR_TEST_CORE"]
        with open(self.path) as stream:
            data = json.load(stream)
        self.id, self.socket, self.terminals = data["id"], data["socket"], data["terminals"]

    def call(self, method, params=None):
        params = params or {}
        if method == "terminal.get":
            if params["terminal"] not in self.terminals:
                raise hs.RpcError({"data": {"kind": "not_found"}, "message": "Missing terminal"})
            return self.terminals[params["terminal"]]
        if method == "terminal.list":
            labels = params.get("labels", {})
            return {"terminals": [value for value in self.terminals.values()
                                  if all(value.get("labels", {}).get(k) == v for k, v in labels.items())]}
        if method == "terminal.run":
            address = "t%d" % (100 + len(self.terminals))
            self.terminals[address] = {"address": address, "state": "live", "labels": params["labels"],
                                       "parent": params.get("parent"), "argv": params["argv"]}
            with open(self.path, "w") as stream:
                json.dump({"id": self.id, "socket": self.socket, "terminals": self.terminals}, stream)
            return self.terminals[address]
        if method in ("terminal.label", "terminal.keep", "events.subscribe"):
            return {}
        if method == "doc.get":
            return {"value": {"spaces": []}, "version": 1}
        if method == "doc.set":
            return {"version": params["version"] + 1}
        raise AssertionError(method)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def close(self):
        pass


def drive(argv):
    """`flakelab sessions` on the Herdr backend against the stand-in core; a terminal's agent is its label."""
    with patch.object(hs, "Core", StandInCore), patch.object(hs, "for_record", lambda _row: StandInCore()), \
            patch.object(herdr_claude, "current",
                         lambda info: {"session": info.get("labels", {}).get("flakelab.session")}), \
            patch.object(herdr_claude, "observe",
                         lambda _row, info: {"state": "idle", "native": {"pid": info.get("pid")}}), \
            patch.object(herdr_helpers, "inventory", lambda _row: {"count": 0, "helpers": []}), \
            patch.object(hs, "ensure_codex", lambda: None):
        try:
            return hs.main(["--dispatch", *argv])
        except (hs.Refusal, hs.codex.Refusal, OSError, ValueError, KeyError) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1


class Hosts(unittest.TestCase):
    def setUp(self):
        self.assertTrue(REAL_TMUX, "these checks need tmux")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home, self.bin, self.proc, self.work = (self.base / name for name in ("home", "bin", "proc", "work"))
        for path in (self.home, self.bin, self.proc, self.work, self.base / "run"):
            path.mkdir()
        (self.base / "machine-id").write_text(MACHINE + "\n")
        self.boot = self.base / "boot"
        self.boot.write_text("11111111-1111-1111-1111-111111111111\n")
        self.core_file = self.base / "core.json"
        self.core_file.write_text(json.dumps({"id": CORE_ID, "socket": CORE_SOCKET, "terminals": {}}))
        self.agent_log = self.base / "agent.log"
        # Built from scratch: no tmux client, Herdr terminal or agent session of the caller reaches the commands.
        self.env = {
            "HOME": str(self.home), "PATH": f"{self.bin}:{os.path.dirname(sys.executable)}:{os.environ['PATH']}",
            "TERM": "xterm", "SHELL": shutil.which("sh"), "LANG": "C.UTF-8", "WSL_DISTRO_NAME": "test",
            "XDG_RUNTIME_DIR": str(self.base / "run"), "HC_SOCKET": str(self.base / "no-core.sock"),
            "FLAKELAB_STATE_ROOT": str(self.base / "state"), "FLAKELAB_PROC_ROOT": str(self.proc),
            "FLAKELAB_BOOT_ID_FILE": str(self.boot), "FLAKELAB_MACHINE_ID_FILE": str(self.base / "machine-id"),
            "HERDR_TEST_CORE": str(self.core_file),
        }
        sock = self.base / "tmux.sock"
        self.stub("tmux", f'exec {shlex.quote(REAL_TMUX)} -f /dev/null -S {shlex.quote(str(sock))} "$@"')
        self.addCleanup(lambda: subprocess.run([str(self.bin / "tmux"), "kill-server"], env=self.env,
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        self.stub("pgrep", '[ "$1" = -x ] && cat "$HOME/pids-$2" 2>/dev/null; exit 0')
        self.stub("ps", "echo 60")
        for tool in ("claude", "codex"):
            self.stub(tool, f'printf "%s %s\\n" {tool} "$*" >> {shlex.quote(str(self.agent_log))}; exec sleep 300')
        self.stub("wt.exe", "exit 0")
        self.registry = self.home / ".claude/sessions"
        self.registry.mkdir(parents=True)
        self.pids = []

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(f"#!{shutil.which('sh')}\n{body}\n")
        path.chmod(0o755)

    def sessions(self, backend, *args):
        """`flakelab sessions` on one backend: the real claude-sessions, or this file's driver for Herdr."""
        argv = [sys.executable, str(SELF), "--driver", *args] if backend == "herdr" else [str(CMD), *args]
        run = subprocess.run(argv, cwd=self.work, capture_output=True, text=True, timeout=60,
                             env={**self.env, "FLAKELAB_SESSIONS_BACKEND": backend})
        self.assertEqual(run.returncode, 0, f"{backend} {args}: {run.stdout}\n{run.stderr}")
        return run.stdout

    def tmux(self, *args):
        return subprocess.run([str(self.bin / "tmux"), *args], env=self.env, capture_output=True,
                              text=True, timeout=10).stdout.strip()

    def wait_for(self, path, needle, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if path.exists() and needle in path.read_text():
                return True
            time.sleep(0.1)
        return False

    def fake_claude(self, pid, sid):
        """A live Claude process as claude-sessions finds it: a /proc entry and a registry row."""
        directory = self.proc / str(pid)
        (directory / "fd").mkdir(parents=True)
        (directory / "cmdline").write_bytes(b"claude\0")
        (directory / "environ").write_bytes(b"")
        (directory / "stat").write_text(f"{pid} (claude) S 1 {pid} {pid} 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 0 0 0")
        (directory / "cwd").symlink_to(self.work)
        (directory / "exe").symlink_to("/fake/bin/claude")
        (self.registry / f"{pid}.json").write_text(json.dumps(
            {"pid": pid, "sessionId": sid, "cwd": str(self.work), "startedAt": int(time.time() * 1000) - 60000}))
        self.pids.append(str(pid))
        (self.home / "pids-claude").write_text("\n".join(self.pids) + "\n")

    def one_on_each_host(self):
        """A: flakelab's start on the tmux backend. B: flakelab's start on the Herdr backend. Both live."""
        tmux_row = json.loads(self.sessions("tmux", "--start", "claude", str(self.work), "--prompt", "brief A",
                                            "--detach"))
        self.assertTrue(self.wait_for(self.agent_log, tmux_row["session"]))
        self.fake_claude(int(self.tmux("list-panes", "-t", tmux_row["window"], "-F", "#{pane_pid}")),
                         tmux_row["session"])
        herdr_row = json.loads(self.sessions("herdr", "--start", "claude", str(self.work), "--prompt", "brief B"))
        self.fake_claude(7001, herdr_row["session"])
        self.agent_log.unlink()
        return tmux_row["session"], herdr_row["session"], herdr_row

    def close_herdr_record_for(self, sid):
        """A closed Herdr record names sid: its agent exited, or its terminal moved on to another conversation."""
        path = self.base / "state/claude/sessions/herdr" / f"{MACHINE}.json"
        store = json.loads(path.read_text())
        store["sessions"]["old-record"] = {
            "key": "old-record", "session": sid, "tool": "claude", "model": None, "effort": None,
            "cwd": str(self.work), "name": "earlier", "parent": None, "parent_key": None, "core": CORE_ID,
            "socket": CORE_SOCKET, "terminal": "t9", "open": False, "phase": "closed", "created": 0}
        path.write_text(json.dumps(store))

    def reboot(self):
        """A new boot: no process and no tmux server; the Herdr core kept B's terminal live."""
        self.tmux("kill-server")
        for pid in self.pids:
            shutil.rmtree(self.proc / pid)
            (self.registry / f"{pid}.json").unlink()
        self.pids = []
        (self.home / "pids-claude").write_text("")
        self.boot.write_text("22222222-2222-2222-2222-222222222222\n")

    def autosave_lines(self):
        return [line for path in sorted((self.base / "state/claude/sessions").glob("*-autosave-*.txt"))
                for line in path.read_text().splitlines() if not line.startswith("#")]

    def test_help_on_herdr_lists_every_flag_the_tmux_host_takes(self):
        # Dispatch answers each of them on a Herdr host, natively or through legacy().
        flags = {backend: set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", self.sessions(backend, "--help")))
                 for backend in ("tmux", "herdr")}
        self.assertEqual(sorted(flags["tmux"] - flags["herdr"]), [])

    def test_help_on_herdr_names_no_internal_entry_and_they_still_work(self):
        internal = ["--launch", "--restore", "--wake-screen", "--wake-send", "--wake-list", "--recover-terminal"]
        shown = self.sessions("herdr", "--help")
        self.assertEqual([flag for flag in internal if flag in shown], [])
        self.assertIn("--start <tool> [dir] -- <args>", shown)
        # claude-wake-parked calls the script itself, as the launcher and recovery do.
        direct = subprocess.run([sys.executable, str(SELF.with_name("herdr_sessions.py")), "--wake-list"],
                                capture_output=True, text=True, timeout=60, env=self.env)
        self.assertEqual((direct.returncode, direct.stdout, direct.stderr), (0, "", ""), "a hidden entry still parses")

    def call(self, backend, *args):
        argv = [sys.executable, str(SELF), "--driver", *args] if backend == "herdr" else [str(CMD), *args]
        return subprocess.run(argv, cwd=self.work, capture_output=True, text=True, timeout=60,
                              env={**self.env, "FLAKELAB_SESSIONS_BACKEND": backend})

    def closable_tmux_lane_with_a_closed_herdr_record(self):
        """A, on tmux, as the tmux close needs Claude: an idle prompt box, its record and finished turn, and an
        exit on /exit that ends its start ticks. A closed Herdr record names A too."""
        stat = shlex.quote(str(self.proc))
        self.stub("claude", f'printf "%s %s\\n" claude "$*" >> {shlex.quote(str(self.agent_log))}\n'
                            "printf 'fixture reply\\n────\\n❯ \\n────\\n\\033[2A\\r\\033[2C'\n"
                            f'IFS= read -r line; [ "$line" = /exit ] && rm -f {stat}/$$/stat')
        self.stub("hc", f'echo "hc $*" >> {shlex.quote(str(self.base / "hc.log"))}; exit 99')
        a, b, _ = self.one_on_each_host()
        self.close_herdr_record_for(a)
        window, pid = self.tmux("list-panes", "-a", "-F", "#{window_id} #{pane_pid} #{@flakelab_session}",
                                "-f", f"#{{==:#{{@flakelab_session}},claude:{a}}}").split()[:2]
        (self.registry / f"{pid}.json").write_text(json.dumps(
            {"pid": int(pid), "sessionId": a, "cwd": str(self.work), "procStart": "0", "status": "idle"}))
        (self.proc / pid / "environ").write_bytes(f"HOME={self.home}\0".encode())
        transcript = self.home / ".claude/projects/-work" / f"{a}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text(json.dumps({"type": "assistant", "message": {"stop_reason": "end_turn"}}) + "\n")
        deadline = time.monotonic() + 10
        while "❯" not in self.tmux("capture-pane", "-p", "-t", window) and time.monotonic() < deadline:
            time.sleep(0.1)
        return a, window

    def lanes(self):
        return self.tmux("list-windows", "-a", "-F", "#{window_id} #{@flakelab_session}")

    def test_read_reaches_a_tmux_lane_whose_herdr_record_is_closed(self):
        a, _ = self.closable_tmux_lane_with_a_closed_herdr_record()
        read = self.call("herdr", "--read", a)
        self.assertEqual((read.returncode, read.stderr), (0, ""))
        self.assertIn("fixture reply", read.stdout, "the lane's own terminal, not the closed record")

    def test_wait_reaches_a_tmux_lane_whose_herdr_record_is_closed(self):
        a, _ = self.closable_tmux_lane_with_a_closed_herdr_record()
        wait = self.call("herdr", "--wait", a, "--timeout", "0")
        self.assertEqual((wait.returncode, wait.stdout.strip(), wait.stderr), (0, json.dumps({"session": a, "state": "idle"}, separators=(",", ":")), ""))

    def test_attach_reaches_a_tmux_lane_whose_herdr_record_is_closed(self):
        a, window = self.closable_tmux_lane_with_a_closed_herdr_record()
        # No terminal here to attach: tmux's attach is recorded, and the view it would show is read.
        self.stub("tmux", f'[ "$1" = attach-session ] && {{ echo "$*" >> {shlex.quote(str(self.base / "attach.log"))}; exit 0; }}\n'
                          f'exec {shlex.quote(REAL_TMUX)} -f /dev/null -S {shlex.quote(str(self.base / "tmux.sock"))} "$@"')
        attach = self.call("herdr", "--attach", a)
        self.assertEqual((attach.returncode, attach.stderr), (0, ""))
        view = (self.base / "attach.log").read_text().split()[-1]
        self.assertEqual(self.tmux("display-message", "-p", "-t", view, "#{window_id}"), window)
        self.assertFalse((self.base / "hc.log").exists(), "the closed record's terminal was asked")

    def test_close_ends_a_tmux_lane_whose_herdr_record_is_closed(self):
        a, window = self.closable_tmux_lane_with_a_closed_herdr_record()
        forced = self.call("herdr", "--close", "--force", a)
        self.assertEqual(forced.returncode, 1)
        self.assertIn(f"claude:{a}", self.lanes(), "a refused force close leaves the lane")
        named = forced.stderr.split("use ", 1)[1].split(" for ", 1)[0].split()
        self.assertEqual(named, ["--close", a], forced.stderr)
        close = self.call("herdr", *named)
        self.assertEqual(close.returncode, 0, close.stdout + close.stderr)
        self.assertIn(f"--resume {a}", close.stdout)
        deadline = time.monotonic() + 10
        while window in self.lanes() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertNotIn(window, self.lanes(), "the lane's window still runs")
        self.assertFalse((self.base / "hc.log").exists())

    def test_json_rows_name_their_host(self):
        a, b, herdr_row = self.one_on_each_host()
        hosts = {row["session"]: row.get("host") for row in json.loads(self.sessions("herdr", "--json"))}
        self.assertEqual(hosts[a]["session"], "agents")
        self.assertEqual(hosts[b], {"herdr": herdr_row["terminal"]})

    def test_json_names_herdr_for_a_row_whose_terminal_cannot_be_inspected(self):
        a, b, herdr_row = self.one_on_each_host()
        core = json.loads(self.core_file.read_text())
        core["terminals"][herdr_row["terminal"]]["labels"]["flakelab.record"] = "someone-else"
        self.core_file.write_text(json.dumps(core))
        row = next(row for row in json.loads(self.sessions("herdr", "--json")) if row["session"] == b)
        self.assertEqual(row["state"], "unavailable", row)
        self.assertEqual(row.get("host"), {"herdr": None}, row)

    def test_recent_offers_no_conversation_open_in_herdr(self):
        a, b, _ = self.one_on_each_host()
        closed = "eeeeeeee-0000-4000-8000-00000000000e"
        self.close_herdr_record_for(closed)
        projects = self.home / ".claude/projects/-work"
        projects.mkdir(parents=True)
        for sid in (a, b, closed):
            (projects / f"{sid}.jsonl").write_text(json.dumps({"cwd": str(self.work)}) + "\n")
        out = self.sessions("herdr", "--recent")
        self.assertNotIn(a, out, "A runs in tmux")
        self.assertNotIn(b, out, "B runs in Herdr: a second resume would put two processes on its transcript")
        self.assertIn(f"claude --resume {closed}", out, "a closed Herdr record holds no running agent")

    def test_tmux_session_with_a_closed_herdr_record_is_listed(self):
        a, b, _ = self.one_on_each_host()
        self.close_herdr_record_for(a)
        out = self.sessions("herdr")
        self.assertIn(a, out, "A runs in tmux")
        self.assertEqual(out.count(b), 1, out)

    def test_tmux_session_with_a_closed_herdr_record_is_autosaved(self):
        a, b, _ = self.one_on_each_host()
        self.close_herdr_record_for(a)
        self.sessions("herdr", "--autosave")
        self.assertEqual(self.autosave_lines(), [f"claude  {self.work}  {a}"])

    def test_tmux_session_with_a_closed_herdr_record_is_reopened_after_reboot(self):
        a, b, _ = self.one_on_each_host()
        self.sessions("herdr", "--autosave")
        self.close_herdr_record_for(a)
        self.reboot()
        out = self.sessions("herdr", "--open")
        self.assertTrue(self.wait_for(self.agent_log, a, seconds=5), out)
        self.assertEqual(self.agent_log.read_text().splitlines(), [f"claude --resume {a}"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--driver"]:
        sys.exit(drive(sys.argv[2:]))
    unittest.main()
