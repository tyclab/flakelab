"""Offline native session opening and grouped-close regressions."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
CMD = SCRIPTS / "claude-sessions"
SID = "dddddddd-dddd-dddd-dddd-dddddddddddd"


class SessionsOpen(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.proc = self.base / "proc"
        self.boot = self.base / "boot"
        self.boot.write_text("aaaaaaaaaaaa")
        self.env = dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(self.base / "state"),
                        PATH=f"{self.bin}:{SCRIPTS}:{os.environ['PATH']}", WSL_DISTRO_NAME="test",
                        FLAKELAB_BOOT_ID_FILE=str(self.boot), FLAKELAB_MACHINE_ID_FILE=str(self.base / "missing"),
                        FLAKELAB_STATE_ROOT=str(self.base), FLAKELAB_PROC_ROOT=str(self.proc),
                        FLAKELAB_SESSIONS_BACKEND="tmux")
        for var in ("CLAUDECODE", "CODEX_THREAD_ID", "TMUX"):
            self.env.pop(var, None)
        self.stub("pgrep", 'cat "$HOME/pids-$2" 2>/dev/null')
        self.stub("ps", "echo 1")
        self.stub("tmux", 'case "$1" in -V) echo stub;; list-clients) cat "$HOME/clients";; *) exit 1;; esac')
        self.stub("claude", 'printf "%s\\n" "$@" > "$HOME/claude-args"')
        self.stub("codex", 'printf "%s\\n" "$@" > "$HOME/codex-args"')
        self.stub("wt.exe", 'exit 1')
        self.proc.mkdir()
        self.cwd = str(self.base / 'a directory; "quoted"')
        Path(self.cwd).mkdir()

    def cli(self, *args):
        run = subprocess.run([CMD, *args], cwd=self.cwd, capture_output=True, text=True, env=self.env)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout

    def stub(self, name, cmd):
        file = self.bin / name
        file.write_text("#!" + shutil.which("sh") + "\n" + cmd + "\n")
        file.chmod(0o755)

    def process(self, pid, ppid, pane, pg=None, fg=None, args=()):
        directory = self.proc / pid
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "fd").mkdir(exist_ok=True)
        (directory / "cmdline").write_bytes(b"\0".join(a.encode() for a in args))
        (directory / "environ").write_bytes(f"WT_SESSION={pane}\0".encode())
        stat = ["S", ppid, pg or pid, "1", "2", fg or pg or pid] + ["0"] * 13 + [str(int(pid) * 3)]
        (directory / "stat").write_text(f"{pid} (a name with )) " + " ".join(stat))
        if not (directory / "cwd").exists():
            (directory / "cwd").symlink_to(self.base)

    def rollout(self, pid, sid):
        transcript = self.home / f"rollout-2026-11-20-{sid}.jsonl"
        transcript.write_text(json.dumps({"type": "session_meta", "payload": {"cwd": self.cwd, "source": "cli"}}) + "\n")
        fd = self.proc / pid / "fd"
        (fd / str(3 + len(list(fd.iterdir())))).symlink_to(transcript)

    def test_explicit_open_preserves_quoted_directory_and_native_arguments(self):
        self.stub("tmux", "exit 1")
        self.stub("wt.exe", 'printf "%s\\n" "$@" > "$HOME/wt-args"')
        self.stub("claude", 'pwd -P > "$HOME/claude-cwd"; printf "%s\\n" "$@" > "$HOME/claude-args"')
        saved = self.base / "manual.txt"
        saved.write_text(f"claude  {self.cwd}  {SID}\n")
        self.cli("--open", str(saved))
        argv = (self.home / "wt-args").read_text().splitlines()
        for arg in argv:
            self.assertNotIn(";", arg)
            self.assertNotIn(chr(34), arg)
        # The directory's name is the tab's title, with what wt.exe cannot carry made harmless.
        self.assertEqual(argv[:11], ["-w", "0", "new-tab", "--title", "a directory_ _quoted_",
                                     "wsl.exe", "-d", "test", "--shell-type", "login", "--"])
        # Windows Terminal rebuilds one command line from the arguments, and wsl.exe's login shell reads it.
        subprocess.run(["zsh", "-f", "-c", " ".join(argv[11:])], env=self.env, check=True)
        self.assertEqual((self.home / "claude-args").read_text().splitlines(), ["--resume", SID])
        self.assertEqual((self.home / "claude-cwd").read_text().splitlines(), [os.path.realpath(self.cwd)])

    def test_explicit_open_titles_a_tab_wt_exe_would_misread(self):
        self.stub("tmux", "exit 1")
        self.stub("wt.exe", 'printf "%s\\n" "$@" >> "$HOME/wt-args"; echo "=== end of call" >> "$HOME/wt-args"')
        dash = self.base / "-x\\y\x01"
        dash.mkdir()
        saved = self.base / "manual.txt"
        saved.write_text(f"claude  {dash}  {SID}\nclaude  /  {SID.replace('d', 'e')}\n")
        self.cli("--open", str(saved))
        calls = (self.home / "wt-args").read_text().split("=== end of call\n")
        self.assertEqual(calls[0].splitlines()[3:6], ["--title", "_x_y_", "wsl.exe"], "a leading - would read as an option")
        self.assertEqual(calls[1].splitlines()[3], "wsl.exe", "/ has no name: no title")

    def test_close_resolves_a_grouped_window_in_its_owner_session(self):
        native = os.environ.get("FLAKELAB_TEST_TMUX") or shutil.which("tmux")
        self.assertTrue(native, "the grouped close regression needs tmux")
        sock = str(self.home / "tmux.sock")
        self.stub("tmux", f'exec {shlex.quote(native)} -S {shlex.quote(sock)} "$@"')
        self.stub("codex", "exec sleep 60")
        answer = json.dumps(dict(session=SID, finished=True, state="idle", reasons=[], cwd=self.cwd))
        # The shared server has SID loaded: the title naming it names that conversation.
        shown = json.dumps([dict(title=SID, session=SID)])
        self.stub("codex-helper", f'case "$1" in shown) printf "%s\\n" {shlex.quote(shown)};; '
                                  f'*) printf "%s\\n" {shlex.quote(answer)};; esac')
        self.env["FLAKELAB_CODEX_THREADS"] = str(self.bin / "codex-helper")

        def tmux(*args):
            return subprocess.run([str(self.bin / "tmux"), *args], env=self.env,
                                  capture_output=True, text=True, check=True).stdout.strip()

        self.addCleanup(lambda: subprocess.run([str(self.bin / "tmux"), "kill-server"], env=self.env,
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        # flakelab's Codex window command, titled with the conversation it shows as Codex titles itself.
        command = (f"exec python3 {shlex.quote(str(SCRIPTS))}/lib/session_common.py exec -- codex --remote "
                   f"unix://{self.home}/.codex/app-server-control/app-server-control.sock "
                   f"-c 'tui.terminal_title=[\"thread-id\"]' resume {SID}")
        wid = tmux("-f", "/dev/null", "new-session", "-d", "-P", "-F", "#{window_id}",
                   "-s", "agents", "-c", self.cwd, command)
        tmux("set-option", "-w", "-t", "agents:" + wid, "@flakelab_session", SID)
        tmux("select-pane", "-t", "agents:" + wid, "-T", SID)
        tmux("new-window", "-d", "-t", "agents", "sleep 60")
        tmux("new-session", "-d", "-t", "agents", "-s", "agents-view")
        server = tmux("display-message", "-p", "-t", "agents-view", "#{pid}")
        group = tmux("display-message", "-p", "-t", "agents-view", "#{session_id}").removeprefix("$")
        self.env["TMUX"] = f"{sock},{server},{group}"
        self.assertEqual(tmux("display-message", "-p", "-t", wid, "#{session_name}"), "agents-view")
        self.cli("--close", SID)
        self.assertNotIn(wid, tmux("list-windows", "-a", "-F", "#{window_id}").splitlines())

    def restored_provider(self, caller, profile=""):
        native = os.environ.get("FLAKELAB_TEST_TMUX") or shutil.which("tmux")
        self.assertTrue(native, "the restore provider regression needs tmux")
        sock = str(self.home / "tmux.sock")
        self.stub("tmux", f'exec {shlex.quote(native)} -f /dev/null -S {shlex.quote(sock)} "$@"')
        self.stub("wt.exe", "exit 0")
        self.env = {key: self.env[key] for key in (
            "HOME", "PATH", "WSL_DISTRO_NAME", "FLAKELAB_STATE_ROOT", "FLAKELAB_PROC_ROOT",
            "FLAKELAB_BOOT_ID_FILE", "FLAKELAB_MACHINE_ID_FILE",
        )}
        self.env.update(SHELL=shutil.which("sh"), TERM="xterm", FLAKELAB_SESSIONS_BACKEND="tmux")
        keys = ["ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CONFIG_DIR",
                "CLAUDE_SECURESTORAGE_CONFIG_DIR", "AWS_SESSION_TOKEN"]
        report = self.home / "restored-provider.json"
        for name, path in (("managed", self.bin / "claude"), ("native", self.home / ".local/bin/claude")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"#!{sys.executable}\nimport json,os,subprocess,sys,time\nfrom pathlib import Path\n"
                            f"Path({str(report)!r}).write_text(json.dumps({{'launcher': {name!r}, 'args': sys.argv[1:], "
                            f"'provider': {{key: os.environ[key] for key in {keys!r} if key in os.environ}}}}))\n"
                            "subprocess.run(['tmux', 'wait-for', '-S', 'restored-provider'], check=True)\ntime.sleep(60)\n")
            path.chmod(0o755)

        def tmux(*args, env=None):
            return subprocess.run([str(self.bin / "tmux"), *args], env=env or self.env,
                                  capture_output=True, text=True, check=True, timeout=10).stdout.strip()

        self.addCleanup(lambda: subprocess.run([str(self.bin / "tmux"), "kill-server"], env=self.env,
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        stale = {key: "stale-server-value" for key in keys}
        tmux("new-session", "-d", "-s", "agents", "exec sleep 60", env={**self.env, **stale})
        self.env.update(caller)
        saved = self.base / "provider-snapshot.txt"
        saved.write_text(json.dumps(dict(tool="claude", cwd=self.cwd, session=SID, profile=profile)) + "\n")
        self.cli("--open", str(saved))
        tmux("wait-for", "restored-provider")
        command = tmux("list-panes", "-a", "-F", "#{pane_start_command}")
        for key in ("ANTHROPIC_API_KEY", "AWS_SESSION_TOKEN"):
            self.assertNotIn(caller.get(key, "stale-server-value"), command)
        return json.loads(report.read_text())

    def test_restore_preserves_explicit_caller_provider(self):
        caller = {"ANTHROPIC_API_KEY": "caller-test-key", "ANTHROPIC_BASE_URL": "https://provider.example.invalid",
                  "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(self.base / "caller store")}
        self.assertEqual(self.restored_provider(caller),
                         dict(launcher="native", args=["--resume", SID], provider=caller))

    def test_restore_saved_profile_overrides_callers_profile(self):
        caller = {"ANTHROPIC_API_KEY": "caller-test-key", "CLAUDE_CONFIG_DIR": str(self.base / "caller profile")}
        saved_profile = str(self.base / "saved profile")
        self.assertEqual(self.restored_provider(caller, saved_profile),
                         dict(launcher="native", args=["--resume", SID],
                              provider={**caller, "CLAUDE_CONFIG_DIR": saved_profile}))

    def test_restore_without_provider_ignores_stale_tmux_credentials(self):
        self.assertEqual(self.restored_provider({}), dict(launcher="managed", args=["--resume", SID], provider={}))

    def test_explicitly_opening_codex_is_possible_when_only_the_daemon_holds_its_rollout(self):
        self.stub("tmux", "exit 1")
        self.stub("wt.exe", 'printf "%s\\n" "$@" > "$HOME/wt-args"')
        self.process("400", "1", "", args=["codex", "app-server", "--listen", "unix://"])
        self.rollout("400", SID)
        (self.home / "pids-codex").write_text("400")
        saved = self.base / "requested.txt"
        saved.write_text(f"codex  {self.cwd}  {SID}\n")
        self.cli("--open", str(saved))
        argv = (self.home / "wt-args").read_text().splitlines()
        self.assertEqual(json.loads(bytes.fromhex(argv[-1])), [self.cwd, "codex", "resume", SID])


if __name__ == "__main__":
    unittest.main()
