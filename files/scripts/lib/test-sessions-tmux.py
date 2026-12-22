"""flakelab sessions on a tmux server of its own, end to end.

The real claude-sessions runs against a private tmux socket (a `tmux` on PATH that adds -S) and
fake claude, codex and agy programs that behave as far as the controls look: Claude's registry
row, inbox socket, transcript and input box; Codex's shared server (lib/codex_fake_server.py);
agy's presence lock, hooks and input box. Nothing reaches the box's own tmux server or a real
agent. The server and the fake programs end with the case.
"""

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
LIB = SCRIPTS / "lib"
sys.path.insert(0, str(LIB))
import codex_fake_server  # noqa: E402  (after the path it is found on)

REAL_TMUX = os.environ.get("FLAKELAB_TEST_TMUX") or shutil.which("tmux")
# The interpreter itself, not a wrapper that starts it: a copy of it named as each tool is that
# tool's executable as /proc shows it.
PYTHON = os.readlink("/proc/self/exe")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# One program for all three tools, by the name it runs as. As a lane it draws the screen its tool
# draws, as far as flakelab reads it, and logs what reaches it; with --as-parent it is the calling
# agent, whose child is the command after --.
FAKE = r'''
import json, os, socket, sys, termios, threading, time, tty, uuid
from pathlib import Path

TOOL = Path(sys.argv[0]).name
HOME = Path(os.environ["HOME"])
ARGS = sys.argv[1:]


def crashed(kind, value, trace):
    import traceback
    (HOME / f"crash-{TOOL}-{os.getpid()}.txt").write_text("".join(traceback.format_exception(kind, value, trace)))


sys.excepthook = crashed
RULE = "\u2500" * 40


def log(name, value):
    with open(HOME / name, "a") as out:
        out.write(json.dumps(value) + "\n")


if ARGS[:1] == ["--as-parent"]:
    sid, command = ARGS[1], ARGS[3:]
    env = dict(os.environ)
    env[{"claude": "CLAUDE_CODE_SESSION_ID", "codex": "CODEX_THREAD_ID", "agy": "ANTIGRAVITY_CONVERSATION_ID"}[TOOL]] = sid
    if TOOL == "claude":
        env["CLAUDECODE"] = "1"
    import subprocess
    sys.exit(subprocess.run(command, env=env).returncode)

start = (Path("/proc/self/stat").read_text().rsplit(") ", 1)[1].split())[19]
if TOOL == "claude":
    session = ARGS[ARGS.index("--session-id") + 1] if "--session-id" in ARGS else ARGS[ARGS.index("--resume") + 1]
elif TOOL == "codex":
    # A client of the shared server: the conversation it resumes, else one it starts.
    session = ARGS[ARGS.index("resume") + 1] if "resume" in ARGS else str(uuid.uuid4())
else:
    session = ARGS[ARGS.index("--conversation") + 1] if "--conversation" in ARGS else None
    if session is None and ("-i" in ARGS or "--remote-control" in ARGS):
        session = str(uuid.uuid4())
# The automatic wake's hold of this conversation as the process starts (claude-sessions --open writes it).
held = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local/state")) / "flakelab/wake-parked/holds" / str(session)
log(f"started-{TOOL}.jsonl", {"session": session, "pid": os.getpid(), "argv": ARGS, "env": dict(os.environ),
                              "hold": held.read_text().strip() if held.exists() else None})

presence = None
def hold(conversation):
    global presence
    folder = HOME / ".gemini/antigravity-cli/presence"
    folder.mkdir(parents=True, exist_ok=True)
    presence = open(folder / f"{conversation}.lock", "w")

def agy_hook(state, event):
    sys.path.insert(0, os.environ["FAKE_LIB"])
    import agy_lane
    agy_lane.record(session, os.getpid(), int(start), state, event)

if TOOL == "agy" and session:
    hold(session)

registry = HOME / ".claude/sessions" / f"{os.getpid()}.json"
if TOOL == "claude":
    transcript = HOME / ".claude/projects/-work" / f"{session}.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    with transcript.open("a") as out:
        out.write(json.dumps({"type": "assistant", "message": {"stop_reason": "end_turn", "content": []}}) + "\n")
    inbox = Path(os.environ["FAKE_RUN"]) / f"in-{os.getpid()}"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(inbox))
    server.listen(4)

    def serve():
        while True:
            conn, _ = server.accept()
            if (HOME / "inbox-reset").exists():
                # Breaks off after the whole request arrived, unread: the client's answer fails
                # with the request delivered, an outcome it cannot know.
                frame = b""
                while not frame.endswith(b"\n"):
                    frame = conn.recv(65536, socket.MSG_PEEK)
                    if not frame:
                        break
                    if not frame.endswith(b"\n"):
                        time.sleep(0.01)
                conn.close()
                continue
            data = b""
            while chunk := conn.recv(65536):
                data += chunk
            conn.close()
            log(f"inbox-{session}.jsonl", json.loads(data))

    threading.Thread(target=serve, daemon=True).start()
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(json.dumps({"pid": os.getpid(), "sessionId": session, "procStart": start, "version": "9.9.9",
                                    "status": "idle", "cwd": os.getcwd(), "messagingSocketPath": str(inbox)}))

buffer = ""
pasting = False


def wrapped(prompt):
    """The input as the tool wraps it in its box, and the cursor after its last character."""
    width = os.get_terminal_size(sys.stdout.fileno()).columns - 1
    text = prompt + buffer
    rows = [text[i:i + width] for i in range(0, len(text), width)] or [""]
    return rows, len(rows), len(rows[-1]) + 1


def draw():
    if TOOL == "claude":
        box, height, col = wrapped("\u276f ")
        lines = ["\u25cf ready", RULE, *box, RULE, "  ? for shortcuts"]
        row = 2 + height
    elif TOOL == "agy":
        after = ([f"> {buffer}  Run the command", "esc to cancel"] if buffer.startswith("/")
                 else ["? for shortcuts        auto"] if not buffer else ["                auto"])
        box, height, col = wrapped("> ")
        lines = ["reply", RULE, *box, RULE, *after]
        row = 2 + height
    else:
        box, height, col = wrapped("\u203a ")
        lines = ["codex " + str(session), *box]
        row = 1 + height
    if TOOL == "codex" and 'tui.terminal_title=["thread-id"]' in ARGS:
        # The terminal title Codex sets to the conversation it shows.
        sys.stdout.write(f"\x1b]2;{session}\x07")
    sys.stdout.write("\x1b[H\x1b[2J" + "\r\n".join(lines) + f"\x1b[{row};{col}H")
    sys.stdout.flush()


tty.setraw(sys.stdin.fileno())
sys.stdout.write("\x1b[?2004h")
draw()
pending = b""
while True:
    data = os.read(sys.stdin.fileno(), 4096)
    if not data:
        break
    pending += data
    while pending:
        if pending.startswith(b"\x1b[200~"):
            pasting, pending = True, pending[6:]
            continue
        if pending.startswith(b"\x1b[201~"):
            pasting, pending = False, pending[6:]
            continue
        char, pending = pending[:1], pending[1:]
        if char in (b"\r", b"\n") and not pasting:
            line, buffer = buffer, ""
            if line == "/exit":
                registry.unlink(missing_ok=True)
                sys.exit(0)
            log(f"input-{TOOL}-{session}.jsonl", line)
            if TOOL == "codex" and line.startswith("/resume "):
                session = line.split()[1]  # the client switches; its title follows
            if TOOL == "agy":
                if session is None:
                    session = str(uuid.uuid4())
                    hold(session)
                agy_hook("idle", "Stop")
        elif char == b"\x7f":
            buffer = buffer[:-1]
        elif char in (b"\r", b"\n"):
            buffer += " "
        else:
            while pending and (pending[0] & 0xC0) == 0x80:
                char, pending = char + pending[:1], pending[1:]
            buffer += char.decode("utf-8", "replace")
    draw()
'''


@unittest.skipUnless(REAL_TMUX, "tmux is not on PATH")
class SessionsOnTmux(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="fl-acc-")
        base = cls.base = Path(cls.tmp.name)
        cls.home = base / "home"
        cls.bin = base / "bin"
        cls.run_dir = base / "run"
        cls.work = base / "work"
        cls.codex_home = base / "codex"
        for folder in (cls.home / ".claude/sessions", cls.bin, cls.run_dir, cls.work, cls.codex_home,
                       cls.home / ".local/bin", cls.home / ".gemini/antigravity-cli"):
            folder.mkdir(parents=True, exist_ok=True)
        cls.socket = base / "tmux.sock"
        sh = shutil.which("sh")
        (cls.bin / "tmux").write_text(f'#!{sh}\nexec {REAL_TMUX} -S {cls.socket} -f /dev/null "$@"\n')
        # Each tool's program starts its interpreter copy straight from its #! line, with no shell
        # between: agy's start reads the window's process as it execs. Claude's registry counts a
        # row live when its process runs a versioned Claude of this user.
        executables = {"claude": cls.home / ".local/share/claude/versions/9.9.9",
                       "codex": base / "agents/codex", "agy": base / "agents/agy"}
        for tool, executable in executables.items():
            executable.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(PYTHON, executable)
            (cls.bin / tool).write_text(f"#!{executable}\n" + FAKE)
        for program in cls.bin.iterdir():
            program.chmod(0o755)
        # No Codex app-server for the shared server's own start: the fake below is it.
        cls.codex = codex_fake_server.FakeCodex(str(cls.codex_home))
        cls.codex.auto_trust = True
        cls.codex.projects[str(cls.work)] = "trusted"
        keep = {"PATH", "TERM", "TZ"}
        cls.env = {key: value for key, value in os.environ.items() if key in keep}
        # A UTF-8 locale, as a box's /etc/zshenv gives every zsh: for a client without one, tmux
        # prints its format separators and non-ASCII text as "_" (and the build sandbox has none).
        cls.env["LC_ALL"] = "C.UTF-8"
        # The host's own wt.exe stays out (a WSL box with interop has it on PATH): the only wt.exe
        # a test reaches is the stand-in it writes into cls.bin, and "no wt.exe" means none.
        host_path = os.pathsep.join(folder for folder in os.environ["PATH"].split(os.pathsep)
                                    if not (Path(folder) / "wt.exe").exists())
        cls.env.update(
            HOME=str(cls.home), PATH=f"{cls.bin}:{host_path}", XDG_RUNTIME_DIR=str(cls.run_dir),
            XDG_STATE_HOME=str(base / "state"), XDG_DATA_HOME=str(base / "data"), CODEX_HOME=str(cls.codex_home),
            FLAKELAB_SESSIONS_SETTLE="0.3", FAKE_RUN=str(cls.run_dir),
            FAKE_LIB=str(LIB), FLAKELAB_TYCSWAP_ROOT=str(base / "tycswap"), TERM="xterm-256color")

    @classmethod
    def tearDownClass(cls):
        subprocess.run([str(cls.bin / "tmux"), "kill-server"], capture_output=True)
        for row in (cls.home / ".claude/sessions").glob("*.json"):
            record = json.loads(row.read_text())
            cls.stop(record.get("pid"), record.get("procStart"))
        cls.codex.stop()
        cls.tmp.cleanup()

    @staticmethod
    def stop(pid, start):
        """Only a fake this case started: its registry row names it, by pid and process start, so a
        pid used again by another process is left alone."""
        if not isinstance(pid, int):
            return
        try:
            now = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[19]
            if now == str(start):
                os.kill(pid, signal.SIGTERM)
        except (OSError, IndexError):
            pass

    # -- helpers ------------------------------------------------------------------------

    def sessions(self, *args, env=None, parent=None):
        """claude-sessions ARGS, as a person runs it or, with parent=(tool, sid), as that agent."""
        command = [str(SCRIPTS / "claude-sessions"), *args]
        if parent:
            command = [str(self.bin / parent[0]), "--as-parent", parent[1], "--", *command]
        return subprocess.run(command, env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=90)

    def tmux(self, *args):
        return subprocess.run([str(self.bin / "tmux"), *args], capture_output=True, text=True, timeout=10).stdout.strip()

    def started(self, tool):
        path = self.home / f"started-{tool}.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def lines(self, name):
        path = self.home / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def until(self, check, seconds=30, what="the condition"):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.1)
        last = getattr(self, "last", None)
        seen = f"; last --state: {last.returncode} {last.stdout!r} {last.stderr!r}" if last else ""
        self.fail(f"{what} did not hold within {seconds} s{seen}; {self.debug()}")

    def debug(self):
        """What tmux and Claude's registry show, for a failure message."""
        listed = subprocess.run([str(self.bin / "tmux"), "list-panes", "-a", "-F",
                                 "#{session_name}\x1f#{@flakelab_session}\x1f#{pane_pid}\x1f#{pane_start_command}"],
                                env=self.env, capture_output=True, text=True)
        return (f"panes {listed.returncode} {listed.stdout!r} {listed.stderr!r}; registry "
                f"{[p.read_text() for p in (self.home / '.claude/sessions').glob('*.json')]}")

    def state(self, target):
        """--state's state word; the answer is kept for a failure message."""
        self.last = self.sessions("--state", target)
        try:
            return json.loads(self.last.stdout).get("state")
        except ValueError:
            return None

    def idle(self, target, what):
        self.until(lambda: self.state(target) == "idle", what=what)

    def windows(self):
        rows = self.tmux("list-windows", "-t", "=agents", "-F", "#{window_id}\x1f#{@flakelab_session}\x1f#{@flakelab_caller}")
        return [dict(zip(("id", "mark", "caller"), row.split("\x1f"))) for row in rows.splitlines() if row]

    def lane(self, tool, sid):
        """The window id of a lane by its mark."""
        mark = {"claude": f"claude:{sid}", "agy": f"agy:{sid}", "codex": sid}[tool]
        return next(w["id"] for w in self.windows() if w["mark"] == mark)

    def start_child(self, child, parent=None, extra=()):
        polluted = {"TMUX": "/elsewhere/sock,1,0", "TMUX_PANE": "%99", "TYCSWAP_START_RETURN": "parent-return",
                    "TYCSWAP_START_HOLD": "1", "TYCSWAP_START_FAMILY": "parent",
                    # tycswap's link of the calling process (<pid>-<start>-<32 hex>): its login, never the child's.
                    "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(self.base / "tycswap/links" / f"4242-777-{'a' * 32}")}
        before = {row["pid"] for row in self.started(child)}
        result = self.sessions("--start", child, str(self.work), "--prompt", f"brief for {child} ✓", "--detach",
                               *extra, env=polluted if parent else None, parent=parent)
        crashes = "".join(path.read_text() for path in self.home.glob("crash-*.txt"))
        self.assertEqual(result.returncode, 0, result.stderr + crashes)
        sid = (json.loads(result.stdout)["session"] if child != "codex"
               else UUID.search(result.stderr.split("session ")[-1]).group(0))
        launched = self.until(lambda: [row for row in self.started(child)
                                       if row["pid"] not in before and row["session"] == sid],
                              what=f"the {child} lane's program")
        return sid, launched[0]

    # -- the cases ------------------------------------------------------------------------

    def test_1_every_agent_starts_every_agent_with_its_own_identity_and_a_clean_environment(self):
        callers = {"claude": "11111111-1111-4111-8111-000000000001", "codex": "22222222-2222-4222-8222-000000000002",
                   "agy": "33333333-3333-4333-8333-000000000003"}
        for parent, psid in callers.items():
            for child in ("claude", "codex", "agy"):
                with self.subTest(parent=parent, child=child):
                    sid, launched = self.start_child(child, parent=(parent, psid))
                    window = next(w for w in self.windows() if w["id"] == self.lane(child, sid))
                    caller = json.loads(window["caller"])
                    self.assertEqual((caller["tool"], caller["session"]), (parent, psid))
                    self.assertIsInstance(caller["pid"], int)
                    self.assertIsInstance(caller["start"], int)
                    env = launched["env"]
                    for key in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID",
                                "TYCSWAP_START_RETURN", "TYCSWAP_START_HOLD", "TYCSWAP_START_FAMILY",
                                "CLAUDE_SECURESTORAGE_CONFIG_DIR"):
                        self.assertNotIn(key, env, f"{parent} -> {child}: the caller's {key}")
                    self.assertTrue(env.get("TMUX", "").startswith(str(self.socket)), "the child's own tmux pane")
                    self.assertNotEqual(env.get("TMUX_PANE"), "%99")
                    if child == "claude":
                        self.assertEqual(launched["argv"][:2], ["--session-id", sid])
                        self.assertEqual(launched["argv"][-1], "brief for claude ✓")
                    if child == "agy":
                        self.assertEqual(launched["argv"][-2:], ["-i", "brief for agy ✓"])

    def test_2_claude_controls(self):
        sid, launched = self.start_child("claude")
        self.idle(sid, "the new Claude's idle")
        result = self.sessions("--read", sid)
        self.assertIn("? for shortcuts", result.stdout)
        result = self.sessions("--wait", sid, "--timeout", "5")
        self.assertEqual((result.returncode, json.loads(result.stdout)["state"]), (0, "idle"))
        # Through its own inbox, never typed; counted on its window per sender.
        sender = ("codex", "22222222-2222-4222-8222-0000000000aa")
        result = self.sessions("--send", sid, "--prompt", "one more thing ✓", parent=sender)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.sessions("--steer", self.lane("claude", sid), "--prompt", "now", parent=sender)
        self.assertEqual(result.returncode, 0, result.stderr)
        frames = self.until(lambda: len(self.lines(f"inbox-{sid}.jsonl")) == 2 and self.lines(f"inbox-{sid}.jsonl"))
        self.assertEqual([(f["message"]["content"], f["priority"], f["session_id"]) for f in frames],
                         [("one more thing ✓", "next", sid), ("now", "now", sid)])
        self.assertEqual(self.lines(f"input-claude-{sid}.jsonl"), [], "nothing was typed")
        ledger = json.loads(self.tmux("show-options", "-w", "-v", "-t", self.lane("claude", sid), "@flakelab_messages"))
        self.assertEqual({k: (v["count"], v["steer"]) for k, v in ledger.items()}, {f"codex:{sender[1]}": (2, 1)})
        # An inbox that breaks off: the outcome is unknown, said so, and nothing is typed instead.
        (self.home / "inbox-reset").touch()
        try:
            result = self.sessions("--send", sid, "--prompt", "lost?")
        finally:
            (self.home / "inbox-reset").unlink()
        self.assertEqual(result.returncode, 1)
        self.assertIn("outcome unknown, not retried", result.stderr)
        time.sleep(0.5)
        self.assertEqual(self.lines(f"input-claude-{sid}.jsonl"), [])
        # Compaction is typed into the idle box, after the same checks as /exit.
        result = self.sessions("--compact", sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.until(lambda: self.lines(f"input-claude-{sid}.jsonl") == ["/compact"], what="/compact typed")
        result = self.sessions("--close", "--force", sid)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"not closed: --force and --archive are not for Claude; use --close {sid} for", result.stderr)
        siblings = [w for w in self.windows() if w["mark"] != f"claude:{sid}"]
        result = self.sessions("--close", sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"--resume {sid}", result.stdout)
        self.assertEqual(self.windows(), siblings, "only the closed lane's window went")
        result = self.sessions("--state", sid)
        self.assertIn(json.loads(result.stdout)["state"], ("absent", "exited"))

    def test_3_codex_controls(self):
        sid, _ = self.start_child("codex")
        thread = self.codex.threads[sid]
        result = self.sessions("--state", sid)
        self.assertEqual(json.loads(result.stdout)["state"], "working")
        result = self.sessions("--steer", sid, "--prompt", "also this")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["sent"], "steer")
        self.assertEqual(self.codex.steered[-1][0], sid)
        # The turn ends; a message starts the next one, and compaction waits for idle.
        thread["state"] = "idle"
        thread["turns"] = [[turn, "completed"] for turn, _ in thread["turns"]]
        result = self.sessions("--send", self.lane("codex", sid), "--prompt", "next")
        self.assertEqual((result.returncode, json.loads(result.stdout or "{}").get("sent")), (0, "turn"), result.stderr)
        result = self.sessions("--compact", sid)
        self.assertEqual(result.returncode, 1, "a working thread is not compacted")
        thread["state"] = "idle"
        thread["turns"] = [[turn, "completed"] for turn, _ in thread["turns"]]
        result = self.sessions("--compact", sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.codex.compacted[-1], sid)
        result = self.sessions("--wait", sid, "--timeout", "2")
        self.assertEqual(json.loads(result.stdout or "{}").get("state"), "idle", result.stderr)
        self.assertIn(f"codex {sid}", self.sessions("--read", sid).stdout)
        result = self.sessions("--close", sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(sid, [w["mark"] for w in self.windows()])

    def test_4_agy_controls(self):
        sid, _ = self.start_child("agy")
        self.idle(sid, "the agy lane's idle")
        result = self.sessions("--steer", sid, "--prompt", "now")
        self.assertEqual(result.returncode, 1)
        self.assertIn("--steer is not supported", result.stderr)
        result = self.sessions("--send", sid, "--prompt", "a long message ✓ " + "word " * 30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.until(lambda: self.lines(f"input-agy-{sid}.jsonl"), what="the message's arrival")
        self.assertEqual(self.lines(f"input-agy-{sid}.jsonl")[0].split(), ("a long message ✓ " + "word " * 30).split())
        self.idle(sid, "idle again")
        result = self.sessions("--compact", sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.until(lambda: self.lines(f"input-agy-{sid}.jsonl")[-1:] == ["/compact"], what="/compact typed")
        self.idle(sid, "idle again")
        result = self.sessions("--close", sid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(f"agy:{sid}", [w["mark"] for w in self.windows()])

    def test_5_plain_starts_have_marks_and_handles(self):
        result = self.sessions("--start", "claude", str(self.work), "--detach")
        self.assertEqual(result.returncode, 0, result.stderr)
        sid = json.loads(result.stdout)["session"]
        self.assertIn(f"claude:{sid}", [w["mark"] for w in self.windows()])
        self.idle(sid, "plain Claude idle")
        named = "66666666-6666-4666-8666-00000000000b"
        result = self.sessions("--start", "claude", str(self.work), "--detach", "--", "--model", "opus", "--resume", named)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"claude:{named}", [w["mark"] for w in self.windows()], "the conversation the words name is its mark")
        launched = self.until(lambda: [row for row in self.started("claude") if row["session"] == named], what="the named Claude")
        self.assertEqual(launched[0]["argv"][:4], ["--resume", named, "--model", "opus"])
        self.idle(named, "the named Claude idle")
        self.assertEqual(self.sessions("--close", named).returncode, 0)
        before = {row["pid"] for row in self.started("codex")}
        result = self.sessions("--start", "codex", str(self.work), "--detach", "--timeout", "1", "--", "--no-alt-screen")
        self.assertEqual(result.returncode, 0, result.stderr)
        wid = re.search(r"\((@\d+)\)", result.stderr).group(1)
        launched = self.until(lambda: [row for row in self.started("codex") if row["pid"] not in before],
                              what="the plain Codex client")[0]
        self.assertEqual(launched["argv"][-1], "--no-alt-screen")
        self.assertIn("--remote", launched["argv"], "a client of the shared server")
        # Its title names a conversation the shared server does not have loaded: no id yet.
        self.assertEqual(next(w["mark"] for w in self.windows() if w["id"] == wid), "codex:")
        self.until(lambda: f"codex {launched['session']}" in self.sessions("--read", wid).stdout, what="the plain Codex screen")
        self.assertEqual(json.loads(self.sessions("--state", wid).stdout)["state"], "starting")
        result = self.sessions("--send", wid, "--prompt", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("without a known conversation", result.stderr)
        result = self.sessions("--close", wid)
        self.assertEqual(result.returncode, 1)
        self.assertIn("without a conversation flakelab knows", result.stderr)
        # Once the server has it loaded, the window's title names it: send, compact and close then work.
        csid = launched["session"]
        self.codex.add_thread(csid, cwd=str(self.work))
        self.assertEqual(json.loads(self.sessions("--state", wid).stdout)["state"], "idle")
        self.assertEqual(next(w["mark"] for w in self.windows() if w["id"] == wid), csid)
        result = self.sessions("--send", csid, "--prompt", "hi")
        self.assertEqual(result.returncode, 0, result.stderr)
        thread = self.codex.threads[csid]
        thread["state"] = "idle"
        thread["turns"] = [[turn, "completed"] for turn, _ in thread["turns"]]
        result = self.sessions("--close", csid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(wid, [w["id"] for w in self.windows()])
        self.sessions("--close", sid)

    def test_6_ambiguous_and_foreign_targets_are_refused_untouched(self):
        sid, _ = self.start_child("claude")
        wid = self.lane("claude", sid)
        other = self.tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "=agents", "sleep 300")
        self.tmux("set-option", "-w", "-t", other, "@flakelab_session", f"claude:{sid}")
        result = self.sessions("--send", sid, "--prompt", "to whom?")
        self.assertEqual(result.returncode, 2, (other, self.windows(), result.stdout, result.stderr))
        self.assertIn("2 windows", result.stderr)
        # By its window id a control acts on that window: the other window runs no flakelab Claude.
        result = self.sessions("--read", other)
        self.assertNotIn("? for shortcuts", result.stdout, "not the lane's screen")
        self.assertNotEqual(result.returncode, 0)
        self.tmux("set-option", "-w", "-u", "-t", other, "@flakelab_session")
        result = self.sessions("--send", other, "--prompt", "to a window flakelab did not start")
        self.assertEqual(result.returncode, 2)
        self.assertIn("was not started by flakelab sessions", result.stderr)
        time.sleep(0.3)
        self.assertEqual(self.lines(f"inbox-{sid}.jsonl"), [])
        self.assertIn(wid, [w["id"] for w in self.windows()], "the lane itself was left as it was")
        self.tmux("kill-window", "-t", other)
        self.sessions("--close", sid)

    def test_7_a_windows_terminal_view_attaches_this_server_by_its_socket(self):
        sid, _ = self.start_child("claude")
        self.idle(sid, "idle")
        self.assertEqual(self.sessions("--close", sid).returncode, 0)
        save = self.base / "save.txt"
        save.write_text(f"claude  {self.work}  {sid}\n")
        log = self.base / "wt.log"
        (self.bin / "wt.exe").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
        (self.bin / "wt.exe").chmod(0o755)
        try:
            result = self.sessions("--open", str(save), env={"WSL_DISTRO_NAME": "test"})
        finally:
            (self.bin / "wt.exe").unlink()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("opened 1 tab(s)", result.stderr)
        cwd, *argv = json.loads(bytes.fromhex(log.read_text().split()[-1]))
        self.assertEqual(argv[:4], ["tmux", "-S", str(self.socket), "attach-session"])
        view = argv[-1]
        self.assertTrue(view.startswith("=agents-"), view)
        self.assertIn(view[1:], self.tmux("list-sessions", "-F", "#{session_name}").split())
        wid = self.lane("claude", sid)
        hold = self.base / "state/flakelab/wake-parked/holds" / sid
        self.assertEqual(hold.read_text().strip(), "none", "a restored session is held from automatic wake until it has input")
        restored = [row for row in self.started("claude") if row["session"] == sid and "--resume" in row["argv"]]
        self.assertEqual(restored[-1]["hold"], "none", "held before its process started")
        # Without wt.exe the sessions stay and nothing else happens.
        result = self.sessions("--open", str(save), env={"WSL_DISTRO_NAME": "test"})
        self.assertEqual(result.returncode, 2)
        self.assertIn("wt.exe not on PATH", result.stderr)
        self.assertIn(wid, [w["id"] for w in self.windows()])
        self.idle(sid, "idle")
        self.sessions("--close", sid)

    def test_9_a_codex_control_needs_the_window_that_shows_the_conversation(self):
        loose = "44444444-4444-4444-8444-000000000009"
        self.codex.add_thread(loose, cwd=str(self.work))
        turns = [list(turn) for turn in self.codex.threads[loose]["turns"]]
        result = self.sessions("--send", loose, "--prompt", "to no window")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"no window of agents shows Codex session {loose}", result.stderr)
        # A split shell in a window that holds the conversation's mark.
        shell = self.tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", "=agents", "sleep 300")
        self.tmux("split-window", "-d", "-t", shell, "sleep 300")
        self.tmux("set-option", "-w", "-t", shell, "@flakelab_session", loose)
        try:
            for args in (("--send", loose, "--prompt", "hi"), ("--read", loose), ("--send", shell, "--prompt", "hi"),
                         ("--close", "--force", shell)):
                with self.subTest(args=args):
                    result = self.sessions(*args)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertEqual(self.codex.threads[loose]["turns"], turns, "nothing reached the conversation")
            self.assertIn(shell, [w["id"] for w in self.windows()])
        finally:
            self.tmux("kill-window", "-t", shell)

    def test_9b_a_codex_window_is_the_conversation_its_client_shows(self):
        sid, _ = self.start_child("codex")
        wid = self.lane("codex", sid)
        other = "55555555-5555-4555-8555-00000000000a"
        self.codex.add_thread(other, cwd=str(self.work))
        for thread in (self.codex.threads[sid], self.codex.threads[other]):
            thread["state"] = "idle"
            thread["turns"] = [[turn, "completed"] for turn, _ in thread["turns"]]
        # The client switches to another conversation; Codex retitles its terminal.
        self.tmux("send-keys", "-t", wid, "-l", f"/resume {other}")
        self.tmux("send-keys", "-t", wid, "Enter")
        self.until(lambda: self.tmux("display-message", "-p", "-t", wid, "#{pane_title}") == other, what="the new title")
        result = self.sessions("--close", sid)
        self.assertNotEqual(result.returncode, 0, "no window shows the first conversation now")
        self.assertIn(wid, [w["id"] for w in self.windows()], "the window that shows the other one stays")
        self.assertEqual(next(w["mark"] for w in self.windows() if w["id"] == wid), other)
        result = self.sessions("--close", wid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"codex resume {other}", result.stdout)
        self.assertNotIn(wid, [w["id"] for w in self.windows()])

    def test_9c_a_codex_window_gets_the_clean_agent_environment_whatever_the_server_holds(self):
        sid, _ = self.start_child("claude")
        stale = {"CODEX_THREAD_ID": "stale-thread", "CLAUDECODE": "1", "CODEX_HOME": str(self.base / "stale")}
        for key, value in stale.items():
            self.tmux("set-environment", "-g", key, value)
        try:
            csid, launched = self.start_child("codex")
        finally:
            for key in stale:
                self.tmux("set-environment", "-g", "-u", key)
        env = launched["env"]
        self.assertNotIn("CODEX_THREAD_ID", env)
        self.assertNotIn("CLAUDECODE", env)
        self.assertEqual(env.get("CODEX_HOME"), str(self.codex_home), "the home its shared server is in")
        thread = self.codex.threads[csid]
        thread["state"] = "idle"
        thread["turns"] = [[turn, "completed"] for turn, _ in thread["turns"]]
        self.assertEqual(self.sessions("--close", csid).returncode, 0)
        self.idle(sid, "idle")
        self.sessions("--close", sid)

    def test_8_the_tmux_host_imports_no_herdr_module(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]);"
                "import session_common, claude_inbox, claude_lane, agy_lane, codex_threads, session_map;"
                "print(sorted(m for m in sys.modules if m.startswith('herdr')))")
        result = subprocess.run([sys.executable, "-c", code, str(LIB)], env=self.env, capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "[]"), result.stderr)
        result = self.sessions("--map", "--json")
        self.assertEqual(set(json.loads(result.stdout)), {"version", "generated", "nodes", "edges"}, result.stderr)


if __name__ == "__main__":
    unittest.main()
