"""Exercise the Claude launcher against fake executables and a private HOME."""

import json
import os
import pty
import select
import shlex
import signal
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest import mock


SCRIPTS = Path(__file__).resolve().parent.parent
HOOK_WRAPPER = """
import json
import os
from pathlib import Path
import sys

args = json.loads(sys.argv[1])
native_pid = int(sys.argv[2])
current = os.getpid()
while current != native_pid and current > 1:
    source = Path('/proc') / str(current) / 'stat'
    data = source.read_text()
    target = Path(os.environ['FLAKELAB_PROC_ROOT']) / str(current)
    target.mkdir(parents=True, exist_ok=True)
    (target / 'stat').write_text(data)
    current = int(data.rsplit(') ', 1)[1].split()[1])
os.execv(args[0], args)
"""
RECORDER = """
import json
import os
import sys
with open(os.environ["CALLS"], "a") as calls:
    calls.write(json.dumps({"tool": TOOL, "argv": sys.argv[1:],
                           "env": dict(os.environ)}) + "\\n")
if TOOL == "tycswap":
    if sys.argv[1:] == ["start", "--next", "show"]:
        print(os.environ.get("NEXT_REPLY", "none"))
        if "NEXT_ERROR" in os.environ:
            print("fixture query diagnostic", file=sys.stderr)
            sys.exit(int(os.environ["NEXT_ERROR"]))
        sys.exit(0)
    if sys.argv[1:3] == ["start", "--mythos"]:
        if "MYTHOS_REFUSED" in os.environ:
            print("fixture: no Mythos login", file=sys.stderr)
            sys.exit(73)
        native = os.path.join(os.environ["HOME"], ".local/bin/claude")
        command = sys.argv[4:] if sys.argv[3:4] == ["--"] else [native]
        os.execv(command[0], command)
    if "TYCSWAP_EXIT" in os.environ:
        sys.exit(int(os.environ["TYCSWAP_EXIT"]))
    assert sys.argv[1:3] == ["start", "--"], sys.argv
    os.execv(sys.argv[3], sys.argv[3:])
if TOOL == "claude" and "HOOK_EVENTS" in os.environ:
    import re
    import shlex
    import subprocess
    from pathlib import Path
    settings = json.loads(Path(sys.argv[sys.argv.index("--settings") + 1]).read_text())
    pid = os.getpid()
    proc = Path(os.environ["FLAKELAB_PROC_ROOT"]) / str(pid)
    proc.mkdir(parents=True, exist_ok=True)
    (proc / "exe").symlink_to(sys.argv[0])
    (proc / "environ").write_bytes(("HOME=" + os.environ["HOME"] + "\\0").encode())
    (proc / "stat").write_text(f"{pid} (claude) S 1 " + "0 " * 17 + "123 0\\n")
    registry = Path(os.environ["HOME"]) / ".claude/sessions"
    registry.mkdir(parents=True, exist_ok=True)
    Path(os.environ["HOOK_PID_FILE"]).write_text(str(pid))
    for source, sid in json.loads(os.environ["HOOK_EVENTS"]):
        (registry / f"{pid}.json").write_text(json.dumps({
            "pid": pid, "sessionId": sid, "procStart": "123", "status": "idle"}))
        payload = json.dumps({"session_id": sid, "source": source, "hook_event_name": "SessionStart",
                              "model": "claude-fable-5-1", "effort": "xhigh"})
        for entry in settings.get("hooks", {}).get("SessionStart", []):
            if not re.search(entry.get("matcher", ""), source):
                continue
            for hook in entry["hooks"]:
                capture = shlex.split(hook["command"])
                if len(capture) == 4 and capture[1].endswith('/herdr_host.py') and capture[2:] == ['capture', '>/dev/null']:
                    subprocess.run([sys.executable, '-c', HOOK_WRAPPER, json.dumps(capture[:-1]), str(pid)],
                                   input=payload, text=True, check=True, stdout=subprocess.DEVNULL)
                else:
                    subprocess.run([os.environ["HOOK_SHELL"], "-c", hook["command"]],
                                   input=payload, text=True, check=True)
if "RECEIVE_LINE" in os.environ:
    print("fixture client ready", flush=True)
    with open(os.environ["RECEIVE_LINE"], "w") as receiver:
        receiver.write(sys.stdin.readline())
sys.exit(int(os.environ.get("CHILD_EXIT", "0")))
"""


class LauncherFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="claude-start-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home with spaces"
        self.native = self.home / ".local/bin/claude"
        self.launcher = self.home / ".local/share/flakelab/claude/bin/claude"
        self.bin = self.root / "bin"
        for folder in (self.native.parent, self.launcher.parent, self.bin):
            folder.mkdir(parents=True)
        # Like claude.nix, pin tools without changing the child's PATH.
        packaged = os.environ.get("FLAKELAB_TEST_CLAUDE_LAUNCHER")
        if packaged:
            shutil.copyfile(packaged, self.launcher)
        else:
            self.render_launcher(SCRIPTS / "lib/claude-model-picker.py")
        self.launcher.chmod(0o755)
        self.write_recorder(self.native, "claude")
        self.write_recorder(self.bin / "tycswap", "tycswap")
        self.calls_file = self.root / "calls.jsonl"
        self.cwd = self.home
        self.env = {
            "HOME": str(self.home),
            "PATH": os.pathsep.join(map(str, (self.launcher.parent, self.bin, self.native.parent))),
            "CALLS": str(self.calls_file),
            "LC_ALL": "C.UTF-8",
            "SHLVL": "3",
            "PWD": str(self.cwd),
        }

    def render_launcher(self, picker):
        source = (SCRIPTS / "claude-start-launcher").read_text()
        source = source.replace("#!/usr/bin/env bash", f"#!{shutil.which('bash')}")
        source = source.replace("@realpath@", shutil.which("realpath"))
        source = source.replace("@python@", sys.executable)
        source = source.replace("@lane@", str(SCRIPTS / "lib/claude_lane.py"))
        self.launcher.write_text(source.replace("@picker@", str(picker)))

    def write_recorder(self, target, tool):
        target.write_text(f"#!{sys.executable}\nTOOL = {tool!r}\nHOOK_WRAPPER = {HOOK_WRAPPER!r}\n" + RECORDER)
        target.chmod(0o755)

    def run_launcher(self, *args):
        return subprocess.run(["claude", *args], env=self.env, cwd=self.cwd, capture_output=True, text=True)

    def calls(self):
        if not self.calls_file.exists():
            return []
        return [json.loads(line) for line in self.calls_file.read_text().splitlines()]

    def assert_tools(self, expected):
        calls = self.calls()
        self.assertEqual([call["tool"] for call in calls], expected)
        return calls

    def direct_environment(self):
        # The Nix Python interpreter can itself add runtime variables; compare
        # the same native executable launched directly with the shell launcher.
        subprocess.run([str(self.native)], env=self.env, cwd=self.cwd, capture_output=True, check=False)
        environment = self.calls()[0]["env"]
        self.calls_file.unlink()
        return environment

    def herdr_terminal(self):
        from test_herdr_host import FakeCore
        self.core = FakeCore(str(self.root / "core.sock"))
        self.addCleanup(self.core.close)
        self.terminal = self.core.add(labels={"flakelab.tool": "claude", "flakelab.session": ""})
        pid_file = self.root / "native-pid"

        def native_pid(method, _params):
            if method == "terminal.get" and pid_file.exists():
                self.core.terminals[self.terminal]["pid"] = int(pid_file.read_text())

        self.core.hook = native_pid
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)
        self.events = [
            ["startup", "11111111-2222-4333-8444-555555555555"],
            ["clear", "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"],
            ["resume", "11111111-2222-4333-8444-555555555555"],
        ]
        self.env.update({
            "HC_TERMINAL_ID": self.terminal, "HC_TERMINAL_SOCKET": self.core.path,
            "HC_SOCKET": self.core.path, "FLAKELAB_PROC_ROOT": str(self.root / "proc"),
            "HOOK_PID_FILE": str(pid_file), "HOOK_SHELL": shutil.which("bash"),
            "HOOK_EVENTS": json.dumps(self.events), "XDG_RUNTIME_DIR": str(runtime),
        })
        (self.bin / "git").symlink_to(shutil.which("git"))

    def assert_captured_identities(self):
        captures = [params["labels"]["flakelab.session"] for method, params in self.core.calls
                    if method == "terminal.label" and "flakelab.session" in params["labels"]]
        self.assertEqual(captures, [sid for _, sid in self.events])


class HerdrHookTests(LauncherFixture):
    def test_recovery_keeps_caller_settings_hooks_and_native_context(self):
        self.herdr_terminal()
        marker = self.root / "caller-hook"
        command = shlex.join([sys.executable, "-c", f"from pathlib import Path; p=Path({str(marker)!r}); p.write_text(p.read_text()+'called\\n' if p.exists() else 'called\\n')"])
        caller = {"permissions": {"defaultMode": "plan"}, "env": {"FIXTURE_SECRET": "private-test-value"},
                  "statusLine": {"type": "command", "command": "printf caller"},
                  "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": command}]}]}}
        self.env["HOOK_EVENTS"] = json.dumps(self.events[:1])
        proc = self.run_launcher("--settings", json.dumps(caller), "--setting-sources=user", "--model", "opus", "initial task")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        first = self.calls()[-1]
        context = first["env"]["FLAKELAB_CLAUDE_CONTEXT"]
        self.assertEqual(self.core.terminals[self.terminal]["labels"]["flakelab.claude-context"], context)
        restored = subprocess.run([sys.executable, str(SCRIPTS / "lib/claude_lane.py"), "restore", context,
                                   self.events[0][1], "claude-fable-5-2", "low", "--"],
                                  cwd=self.cwd, env=self.env, capture_output=True, text=True)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        native = self.calls()[-1]
        settings = json.loads(Path(native["argv"][1]).read_text())
        self.assertEqual(settings["permissions"], caller["permissions"])
        self.assertEqual(settings["env"], caller["env"])
        descriptor = Path(shlex.split(settings["statusLine"]["command"])[-1])
        self.assertEqual(json.loads(descriptor.read_text())["settings"]["statusLine"], caller["statusLine"])
        self.assertEqual(marker.read_text(), "called\ncalled\n")
        self.assertNotIn("initial task", native["argv"])
        self.assertNotIn("private-test-value", str(native["argv"]))
        self.assertEqual(native["argv"][2:], ["--setting-sources=user", "--resume", self.events[0][1],
                                             "--model", "claude-fable-5-2", "--effort", "low"])

    def statusline_files(self):
        self.herdr_terminal()
        self.cwd = self.root / "project/sub"
        self.cwd.mkdir(parents=True)
        subprocess.run([shutil.which("git"), "init", "-q", str(self.root / "project")], check=True)
        settings = {
            self.home / ".claude/settings.json": {"command": "printf user", "padding": 1},
            self.cwd / ".claude/settings.json": {"padding": 2},
            self.cwd / ".claude/settings.local.json": {"command": "printf legacy"},
            self.root / "project/.claude/settings.local.json": {"command": "printf root", "refreshInterval": 3},
        }
        for path, statusline in settings.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"statusLine": {"type": "command", **statusline}}))

    def launch_statusline(self, *args):
        proc = self.run_launcher(*args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        _, native = self.assert_tools(["tycswap", "claude"])
        settings = json.loads(Path(native["argv"][1]).read_text())
        statusfile = Path(shlex.split(settings["statusLine"]["command"])[-1])
        self.assertEqual(statusfile.stat().st_mode & 0o777, 0o600)
        descriptor = json.loads(statusfile.read_text())
        import claude_lane
        with mock.patch.object(Path, "cwd", return_value=self.cwd), mock.patch.object(Path, "home", return_value=self.home), \
                mock.patch.dict(os.environ, self.env, clear=True):
            original = claude_lane.effective_statusline(["--setting-sources=" + ",".join(descriptor["sources"])], descriptor["settings"])
        return settings["statusLine"], original

    def test_statusline_preserves_command_and_fields_from_each_settings_scope(self):
        self.statusline_files()
        effective, original = self.launch_statusline('--settings={"statusLine":{"hideVimModeIndicator":true}}')
        self.assertEqual(original, {"type": "command", "command": "printf root", "padding": 2,
                                    "refreshInterval": 3, "hideVimModeIndicator": True})
        self.assertEqual(effective["hideVimModeIndicator"], True)
        self.assertNotIn("padding", effective)
        self.assertNotIn("refreshInterval", effective)

    def test_statusline_honors_selected_setting_sources_and_cli_override(self):
        self.statusline_files()
        _, original = self.launch_statusline('--setting-sources=user', '--settings={"statusLine":{"command":"printf cli"}}')
        self.assertEqual(original, {"type": "command", "command": "printf cli", "padding": 1})

    def test_restricted_launch_keeps_only_explicit_statusline_settings(self):
        self.statusline_files()
        _, original = self.launch_statusline('--restricted', '--setting-sources=user',
                                             '--settings={"statusLine":{"command":"printf explicit"}}')
        self.assertEqual(original, {"command": "printf explicit"})

    def test_existing_settings_and_hooks_survive_native_session_capture(self):
        self.herdr_terminal()
        marker = self.root / "user-hook"
        command = shlex.join([sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"])
        settings = {"permissions": {"defaultMode": "plan"}, "env": {"FIXTURE_SECRET": "private-test-value"},
                    "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": command}]}]}}
        path = self.root / "settings with spaces.json"
        path.write_text(json.dumps(settings))
        proc = self.run_launcher("--model", "fable", "--settings", str(path), "hello")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_captured_identities()
        tycswap, native = self.assert_tools(["tycswap", "claude"])
        private_file = Path(native["argv"][1])
        value = json.loads(private_file.read_text())
        self.assertEqual(value["permissions"], settings["permissions"])
        self.assertEqual(value["hooks"]["SessionStart"][0], settings["hooks"]["SessionStart"][0])
        self.assertEqual(value["env"], settings["env"])
        self.assertEqual(private_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(private_file.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn("private-test-value", str(native["argv"]))
        self.assertTrue(marker.exists())
        self.assertEqual(native["argv"][2:], ["--model", "fable", "hello"])
        self.assertEqual(tycswap["argv"][3:], native["argv"])
        self.assertEqual(json.loads(path.read_text()), settings)

    def test_inline_settings_and_native_argument_boundary_survive(self):
        self.herdr_terminal()
        proc = self.run_launcher('--settings={"model":"opus"}', "--", "--settings", "a literal prompt")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_captured_identities()
        _, native = self.assert_tools(["tycswap", "claude"])
        self.assertEqual(json.loads(Path(native["argv"][1]).read_text())["model"], "opus")
        self.assertEqual(native["argv"][2:], ["--", "--settings", "a literal prompt"])


class NativeArgumentsTests(unittest.TestCase):
    def test_current_native_commands_and_other_hosts_stay_in_the_calling_shell(self):
        from claude_launch import interactive
        for args in (["auth", "status"], ["agents", "list"], ["logs", "example"], ["auto-mode", "status"],
                     ["attach", "example"], ["--model", "opus", "auth", "status"], ["--bg", "task"],
                     ["--desktop"], ["--cloud", "task"], ["--worktree", "probe", "--tmux"], ["-p", "task"]):
            with self.subTest(args=args):
                self.assertFalse(interactive(args))
        for args in ([], ["--model", "opus"], ["--resume", "example"], ["--", "--print"],
                     ["--append-system-prompt", "auth", "task"], ["Tell me about auth"]):
            with self.subTest(args=args):
                self.assertTrue(interactive(args))

    def test_recovery_replaces_start_selectors_and_never_resubmits_the_prompt(self):
        import claude_launch
        sid = "11111111-2222-4333-8444-555555555555"
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"FLAKELAB_CLAUDE_SELECTION_DIR": root + "/selection"}):
            context = claude_launch.prepare(["--session-id", sid, "--model=opus", "--effort", "high", "--worktree", "probe",
                                             "--add-dir", "/another", "--mcp-config", "servers.json", "--", "original prompt"], root)
            restored = claude_launch.restore(context, sid, "fable", "low")
            self.assertEqual(restored, ["--add-dir", "/another", "--mcp-config", root + "/servers.json", "--resume", sid,
                                        "--model", "fable", "--effort", "low"])

    def test_inline_mcp_credentials_are_materialized_privately(self):
        import claude_launch
        config = {"mcpServers": {"fixture": {"type": "http", "url": "http://127.0.0.1", "headers": {"Token": "fixture-secret"}}}}
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"FLAKELAB_CLAUDE_SELECTION_DIR": root + "/selection"}):
            context = claude_launch.prepare(["--mcp-config=" + json.dumps(config)])
            args = claude_launch.read(context)
            self.assertNotIn("fixture-secret", str(args))
            path = Path(args[1])
            self.assertEqual(json.loads(path.read_text()), config)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class ClaudeStartTests(LauncherFixture):
    def test_routes_once_and_preserves_arguments_and_environment(self):
        args = ["--resume", "a b", "", "--bare", "quote'\"$;*", "line\nbreak"]
        self.env.update({
            "CLAUDE_CONFIG_DIR": "",
            "ANTHROPIC_API_KEY": "fixture-key",
            "CLAUDECODE": "1",
            "CUSTOM_VALUE": "space = value\nsecond line",
            # Even inherited exported variables matching ordinary shell names survive.
            "real": "inherited-real",
            "tycswap": "inherited-tycswap",
        })
        expected_environment = self.direct_environment()
        result = self.run_launcher(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        tycswap, native = self.assert_tools(["tycswap", "claude"])
        self.assertEqual(tycswap["argv"], ["start", "--", str(self.native), *args])
        self.assertEqual(native["argv"], args)
        self.assertEqual(tycswap["env"], expected_environment)
        self.assertEqual(native["env"], expected_environment)
        self.assertEqual((result.stdout, result.stderr), ("", ""))

    def test_child_nonzero_is_returned_without_retry(self):
        self.env["CHILD_EXIT"] = "37"
        result = self.run_launcher("--print", "hello")
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assert_tools(["tycswap", "claude"])

    def test_tycswap_nonzero_is_returned_without_native_fallback(self):
        self.env["TYCSWAP_EXIT"] = "73"
        result = self.run_launcher("--version")
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assert_tools(["tycswap"])

    def test_missing_tycswap_executes_native_once(self):
        (self.bin / "tycswap").unlink()
        self.env["CHILD_EXIT"] = "42"
        expected_environment = self.direct_environment()
        result = self.run_launcher("", "a b")
        self.assertEqual(result.returncode, 42, result.stderr)
        native, = self.assert_tools(["claude"])
        self.assertEqual(native["argv"], ["", "a b"])
        self.assertEqual(native["env"], expected_environment)

    def test_symlinked_native_is_resolved_without_changing_installer_link(self):
        versioned = self.root / "native version"
        self.native.rename(versioned)
        intermediate = self.root / "native link"
        intermediate.symlink_to(versioned)
        self.native.symlink_to(intermediate)
        result = self.run_launcher("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        tycswap, _ = self.assert_tools(["tycswap", "claude"])
        self.assertEqual(tycswap["argv"], ["start", "--", str(versioned), "--help"])
        self.assertEqual(self.native.readlink(), intermediate)

    def test_launcher_wins_over_native_on_path(self):
        self.assertEqual(shutil.which("claude", path=self.env["PATH"]), str(self.launcher))
        result = self.run_launcher()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_tools(["tycswap", "claude"])

    def test_native_symlink_to_launcher_fails_before_tycswap(self):
        self.native.unlink()
        self.native.symlink_to(self.launcher)
        result = self.run_launcher()
        self.assertEqual(result.returncode, 126, result.stderr)
        self.assertIn("points to this launcher", result.stderr)
        self.assert_tools([])

    def test_native_hardlink_to_launcher_fails_before_tycswap(self):
        self.native.unlink()
        os.link(self.launcher, self.native)
        result = self.run_launcher()
        self.assertEqual(result.returncode, 126, result.stderr)
        self.assertIn("points to this launcher", result.stderr)
        self.assert_tools([])

    def test_missing_native_fails_without_searching_path_for_another_claude(self):
        self.native.unlink()
        self.write_recorder(self.bin / "claude", "unexpected")
        result = self.run_launcher()
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertIn("flakelab update", result.stderr)
        self.assert_tools([])

    def test_nonexecutable_native_fails(self):
        self.native.chmod(0o644)
        result = self.run_launcher()
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assert_tools([])

    def test_directory_at_native_path_fails(self):
        self.native.unlink()
        self.native.mkdir()
        result = self.run_launcher()
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assert_tools([])


SHELL_PROMPT = b"fixture-shell> "
QUERY = ["start", "--next", "show"]


class PickerTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.settings = self.home / ".claude/settings.json"
        self.settings.parent.mkdir()
        self.settings.write_text('{"model":"opus"}')
        self.env.update({
            "ZDOTDIR": str(self.home), "TERM": "dumb",
            "__ETC_ZSHENV_SOURCED": "1", "XDG_DATA_HOME": str(self.home / ".local/share"),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_STATE_HOME": str(self.home / ".local/state"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
        })
        for tool in ("zsh", "bash", "cat"):
            (self.bin / tool).symlink_to(shutil.which(tool))
        hook = shlex.quote(str(SCRIPTS / "lib/claude-model-prompt.zsh"))
        (self.home / ".zshrc").write_text(
            f"unsetopt zle promptcr promptsp\nPS1='fixture-shell> '\n"
            f"if [[ -f {hook} ]]; then source {hook}; fi\n"
        )
        pid, self.fd = pty.fork()
        if pid == 0:
            os.chdir(self.home)
            os.execve(self.bin / "zsh", ["zsh", "-di"], self.env)
        self.addCleanup(self.close_shell, pid)
        self.wait_for(SHELL_PROMPT)

    def close_shell(self, pid):
        os.close(self.fd)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)

    def wait_for(self, marker):
        output = b""
        end = time.monotonic() + 5
        while marker not in output:
            if SHELL_PROMPT in output or not select.select([self.fd], [], [], max(0, end - time.monotonic()))[0]:
                self.fail(f"expected {marker!r}, terminal showed {output!r}")
            output += os.read(self.fd, 4096)
        return output

    def command(self, line):
        os.write(self.fd, line.encode() + b"\n")
        return self.wait_for(SHELL_PROMPT)

    def wait_for_picker(self, model):
        os.write(self.fd, b"claude\n")
        # The last option completes the line. Send only the key, without Enter.
        last_option = "Fable" if "opus" in model.lower() else "Opus"
        output = self.wait_for((last_option + ": ").encode()).decode()
        echo, line = output.splitlines()
        self.assertEqual(echo, "claude")
        self.assertIn("Enter", line)
        self.assertIn(model.lower(), line.lower())
        return line.lower()

    def choose(self, model, key):
        line = self.wait_for_picker(model)
        os.write(self.fd, key)
        return line, self.wait_for(SHELL_PROMPT)

    def assert_calls(self, swap_args, native_args):
        calls = self.calls()
        expected = [("tycswap", args) for args in swap_args]
        if native_args is not None:
            expected.append(("claude", native_args))
        self.assertEqual([(call["tool"], call["argv"]) for call in calls], expected)
        for call in calls:
            self.assertNotIn("FLAKELAB_CLAUDE_PROMPT_PID", call["env"])
        self.calls_file.unlink(missing_ok=True)

    def normal_start(self, *args):
        return ["start", "--", str(self.native), *args]

    def test_one_key_or_enter_selects_once_and_rereads_the_configured_model(self):
        cases = [
            ("opus", b"\r", self.normal_start(), []),
            ("opus", b"o", self.normal_start(), []),
            ("opus", b"m", ["start", "--mythos"], []),
            ("opus", b"f", self.normal_start("--model", "fable"), ["--model", "fable"]),
            ("claude-mythos-5-2", b"o", self.normal_start("--model", "opus"), ["--model", "opus"]),
            ("fable", b"x", self.normal_start(), []),
        ]
        for model, key, invocation, native_args in cases:
            with self.subTest(model=model, key=key):
                self.settings.write_text(json.dumps({"model": model}))
                line, rest = self.choose(model, key)
                for family in ("mythos", "fable", "opus"):
                    if family not in model:
                        self.assertIn(family, line)
                    else:
                        self.assertEqual(line.count(family), 1)
                self.assertNotIn(b"Enter", rest)
                self.assert_calls([QUERY, invocation], native_args)

    def test_unconfigured_default_keeps_all_three_options(self):
        self.settings.unlink()
        line, _ = self.choose("Claude default", b"\r")
        for family in ("mythos", "fable", "opus"):
            self.assertIn(family, line)
        self.assert_calls([QUERY, self.normal_start()], [])

    def test_current_model_follows_the_launch_environment_and_project_settings(self):
        local = self.home / "project" / ".claude"
        local.mkdir(parents=True)
        self.command("cd project")
        (local / "settings.json").write_text('{"model":"fable"}')
        self.choose("fable", b"\r")
        self.assert_calls([QUERY, self.normal_start()], [])
        (local / "settings.local.json").write_text('{"env":{"ANTHROPIC_MODEL":"opus[1m]"}}')
        self.choose("opus[1m]", b"\r")
        self.assert_calls([QUERY, self.normal_start()], [])
        self.command("export ANTHROPIC_MODEL=claude-mythos-5-2")
        self.choose("claude-mythos-5-2", b"\r")
        self.assert_calls([QUERY, self.normal_start()], [])

    def test_ctrl_c_starts_nothing_and_restores_the_terminal(self):
        before = termios.tcgetattr(self.fd)
        self.choose("opus", b"\x03")
        self.assertEqual(self.command("print $?"), b"print $?\r\n130\r\n" + SHELL_PROMPT)
        self.assert_calls([QUERY], None)
        self.assertEqual(termios.tcgetattr(self.fd), before)
        self.assertIn(b"\r\nalive\r\n", self.command("print -r -- alive"))

    def test_selected_client_receives_the_rest_of_a_single_write(self):
        received = self.home / "received"
        self.command('export RECEIVE_LINE="$HOME/received"')
        self.choose("opus", b"fthe first turn\r")
        self.assertEqual(received.read_text(), "the first turn\n")
        self.assert_calls([QUERY, self.normal_start("--model", "fable")], ["--model", "fable"])

    def test_escape_key_discards_its_pending_bytes_before_start(self):
        received = self.home / "received"
        self.command('export RECEIVE_LINE="$HOME/received"')
        for sequence in (b"\x1b[A", b"\x1b[<0;12;8M", b"\x1b[M !!", b"\x1b"):
            with self.subTest(sequence=sequence):
                self.calls_file.unlink(missing_ok=True)
                self.wait_for_picker("opus")
                typed_ahead = b"typed " if sequence != b"\x1b" else b""
                os.write(self.fd, sequence + typed_ahead)
                self.wait_for(b"fixture client ready")
                os.write(self.fd, b"first turn\r")
                self.wait_for(SHELL_PROMPT)
                self.assertEqual(received.read_bytes(), typed_ahead + b"first turn\n")
                self.assert_calls([QUERY, self.normal_start()], [])

    def test_invalid_picker_answer_or_failed_picker_uses_ordinary_start(self):
        picker = self.root / "fixture-picker.py"
        self.render_launcher(picker)
        self.command("export CHILD_EXIT=37")
        for label, script, failure in (
            ("raises", "raise RuntimeError('fixture picker error')", True),
            ("empty", "", False),
            ("unknown", "print('other')", False),
            ("failed selection", "print('mythos'); raise SystemExit(2)", True),
            ("failed cancellation", "print('cancel'); raise SystemExit(2)", True),
        ):
            with self.subTest(picker=label):
                self.calls_file.unlink(missing_ok=True)
                picker.write_text(script)
                terminal = self.command("claude")
                messages = terminal.removeprefix(b"claude\r\n").removesuffix(SHELL_PROMPT).splitlines()
                if failure:
                    self.assertEqual(len(messages), 1, terminal)
                    self.assertTrue(messages[0].strip())
                self.assertNotIn(b"Traceback", terminal)
                self.assertEqual(self.command("print $?"), b"print $?\r\n37\r\n" + SHELL_PROMPT)
                self.assert_calls([self.normal_start()], [])

    def test_refused_mythos_shows_the_reason_and_starts_nothing(self):
        self.command("export MYTHOS_REFUSED=1")
        _, rest = self.choose("opus", b"m")
        self.assertIn(b"fixture: no Mythos login", rest)
        self.assert_calls([QUERY, ["start", "--mythos"]], None)

    def test_queued_unknown_unreadable_or_unsupported_query(self):
        for answer, status in (("mythos", 0), ("future", 0), ("", 0), ("none", 1), ("", 2)):
            with self.subTest(answer=answer, status=status):
                self.calls_file.unlink(missing_ok=True)
                self.command(f"export NEXT_REPLY={shlex.quote(answer)} NEXT_ERROR={status}")
                self.assertEqual(self.command("claude"), b"claude\r\n" + SHELL_PROMPT)
                self.assert_calls([QUERY, self.normal_start()], [])

    def test_arguments_pipes_redirections_and_other_shells(self):
        for command, args in [
            ("claude ''", [""]), ("claude --model fable", ["--model", "fable"]),
            ("claude --resume 'a b'", ["--resume", "a b"]),
            ("print -r -- fixture | claude", []), ("claude | cat", []),
            ("claude </dev/null", []), ("claude >out", []), ("claude 2>err", []),
            ("zsh -fc claude", []), ("zsh -dic claude", []), ("bash -c claude", []),
            ("bash --noprofile --norc -ic claude", []),
        ]:
            with self.subTest(command=command):
                self.assertNotIn(b"Enter", self.command(command))
                self.assert_calls([self.normal_start(*args)], args)
        for path in ("out", "err"):
            self.assertEqual((self.home / path).read_bytes(), b"")

    def test_each_redirected_descriptor_suppresses_even_a_marked_launch(self):
        for redirect in ("</dev/null", ">out", "2>err"):
            with self.subTest(redirect=redirect):
                self.command(f"FLAKELAB_CLAUDE_PROMPT_PID=$$ claude {redirect}")
                self.assert_calls([self.normal_start()], [])
        for path in ("out", "err"):
            self.assertEqual((self.home / path).read_bytes(), b"")

    def test_agent_ci_and_opt_out_flags_and_identity_variables(self):
        for key in (
            "CI", "CLAUDECODE", "CODEX_THREAD_ID", "TYCSWAP_NO_PROMPT", "FLAKELAB_NO_PROMPT",
            "CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN",
            "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR",
            "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_CUSTOM_HEADERS",
            "ANTHROPIC_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
        ):
            with self.subTest(key=key):
                self.command(f"export {key}=fixture")
                self.assertEqual(self.command("claude"), b"claude\r\n" + SHELL_PROMPT)
                self.assert_calls([self.normal_start()], [])
                self.command(f"unset {key}")
        self.command("CLAUDE_CONFIG_DIR=''")  # Even an empty, shell-local identity.
        self.command("claude")
        self.assert_calls([self.normal_start()], [])

    def test_alias_and_function_do_not_enter_the_picker(self):
        for define, remove in (("alias claude='command claude'", "unalias claude"),
                               ("alias -g claude='command claude'", "unalias claude"),
                               ("claude() { command claude; }", "unfunction claude")):
            self.command(define)
            self.assertEqual(self.command("claude"), b"claude\r\n" + SHELL_PROMPT)
            self.assert_calls([self.normal_start()], [])
            self.command(remove)

    def test_bare_without_tycswap_starts_native_once(self):
        (self.bin / "tycswap").unlink()
        self.assertEqual(self.command("claude"), b"claude\r\n" + SHELL_PROMPT)
        self.assert_calls([], [])

    def test_herdr_bare_picker_runs_before_settings_and_keeps_mythos_selection(self):
        self.herdr_terminal()
        for key in ("HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "HC_SOCKET", "FLAKELAB_PROC_ROOT",
                    "HOOK_PID_FILE", "HOOK_SHELL", "HOOK_EVENTS", "XDG_RUNTIME_DIR"):
            self.command(f"export {key}={shlex.quote(self.env[key])}")
        self.choose("opus", b"m")
        self.assert_captured_identities()
        calls = self.calls()
        self.assertEqual(calls[0]["argv"], QUERY)
        self.assertEqual(calls[1]["argv"][:3], ["start", "--mythos", "--"])
        self.assertEqual(calls[2]["argv"][:1], ["--settings"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
