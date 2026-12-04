"""Private lab launch and configuration boundaries."""

import base64
import json
import os
from pathlib import Path
import pty
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import herdr_lab as lab


class LabTests(unittest.TestCase):
    def setUp(self):
        clean_environment = patch.dict(os.environ, {"PATH": os.environ.get("PATH", "")}, clear=True)
        clean_environment.start()
        self.addCleanup(clean_environment.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace = self.root / "workspace"
        assets = self.workspace / "share/herdr-app"
        (assets / "layouts").mkdir(parents=True)
        (assets / "mods/helpers").mkdir(parents=True)
        (assets / "layouts/herdr-lab.json").write_text('{}\n')
        (assets / "mods/helpers/mod.json").write_text('{}\n')
        (assets / "shared.json").write_text('{"layout":"herdr-lab"}\n')
        self.config = lab.settings(self.root / "instance")
        self.runner = self.root / "bin/herdr-lab"

    def run_lab_shell(self, command):
        original = self.root / "user-shell"
        original.mkdir(exist_ok=True)
        zshenv = original / ".zshenv"
        if not zshenv.exists():
            zshenv.write_text("setopt no_global_rcs\n")
        with patch.dict(os.environ, {"HERDR_LAB_USER_ZDOTDIR": str(original)}):
            lab.prepare(self.config, self.workspace, self.runner)
        calls = self.root / "shell-calls.jsonl"
        after = self.root / "shell-continued"
        calls.unlink(missing_ok=True)
        after.unlink(missing_ok=True)
        wrapper = self.config["bin"] / "flakelab"
        wrapper.write_text(f"#!{sys.executable}\nimport json,sys\n"
                           f"with open({str(calls)!r}, 'a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')\n")
        wrapper.chmod(0o700)
        environment = {"PATH": os.environ["PATH"], "HOME": str(original),
                       "ZDOTDIR": str(self.config["shell"]),
                       "__ETC_ZSHENV_SOURCED": "1", "__NIXOS_SET_ENVIRONMENT_DONE": "1",
                       "HC_SOCKET": "/test/core.sock", "HC_TERMINAL_SOCKET": "/test/core.sock",
                       "HC_TERMINAL_ID": "t1"}
        script = command
        script += "\nprint continued > " + shlex.quote(str(after)) + "\n"
        master, slave = pty.openpty()
        try:
            result = subprocess.run(["zsh", "-ilc", script], env=environment,
                                    stdin=slave, stdout=slave, stderr=slave, timeout=10)
        finally:
            os.close(slave)
            os.close(master)
        self.assertEqual(result.returncode, 0)
        return [json.loads(row) for row in calls.read_text().splitlines()], after.exists()

    def test_native_commands_keep_the_lab_shell_and_skip_here(self):
        for command in ("codex --version", "codex --help", "codex exec hello", "claude --version",
                        "claude --help", "claude -p hello", "codex | cat", "claude </dev/null"):
            with self.subTest(command=command):
                calls, continued = self.run_lab_shell(command)
                self.assertTrue(continued)
                self.assertEqual(calls[0][:2], ["sessions", "--tab-state"])

    def test_interactive_clients_replace_the_lab_shell_in_its_own_terminal(self):
        for tool in ("codex", "claude"):
            with self.subTest(tool=tool):
                calls, continued = self.run_lab_shell(tool)
                self.assertFalse(continued)
                self.assertEqual(calls, [["sessions", "--here", tool, "--"]])

    def test_user_zshenv_can_relocate_startup_files_without_losing_lab_commands(self):
        original = self.root / "user-shell"
        relocated = self.root / "my zsh configuration"
        original.mkdir()
        relocated.mkdir()
        events = self.root / "startup-events"
        event_path = shlex.quote(str(events))
        (original / ".zshenv").write_text(
            "setopt no_global_rcs\nexport ZDOTDIR=" + shlex.quote(str(relocated)) + "\n")
        (relocated / ".zprofile").write_text(f"print profile >> {event_path}\n")
        (relocated / ".zshrc").write_text('source "$ZDOTDIR/helper.zsh"\n')
        (relocated / "helper.zsh").write_text(f"print rc >> {event_path}\n")
        (relocated / ".zlogin").write_text(f"print login >> {event_path}\n")
        (relocated / ".zlogout").write_text(f"print logout >> {event_path}\n")
        calls, continued = self.run_lab_shell("codex --version")
        self.assertTrue(continued)
        self.assertEqual(calls, [["sessions", "--tab-state", "codex", "--version"]])
        self.assertEqual(events.read_text().splitlines(), ["profile", "rc", "login", "logout"])

    def test_lab_selects_its_own_core_desktop_and_snapshot_paths(self):
        with patch.dict(os.environ, {"HC_SOCKET": "/live/core.sock", "HC_SESSION": "default",
                                     "HERDR_APP_HOME": "/live/app", "FLAKELAB_STATE_ROOT": "/live/state",
                                     "FLAKELAB_DISPATCH_DIR": "/installed/dispatch"}):
            env = lab.environment(self.config)
        self.assertEqual(env["HC_SOCKET"], str(self.config["socket"]))
        self.assertNotEqual(env["HC_SESSION"], "default")
        self.assertEqual(env["HERDR_APP_HOME"], str(self.config["app"]))
        self.assertEqual(env["FLAKELAB_STATE_ROOT"], str(self.config["root"] / "sessions"))
        self.assertNotIn("FLAKELAB_DISPATCH_DIR", env)
        self.assertEqual(env["FLAKELAB_SESSION_SCOPE"], "host")

    def test_repeat_setup_preserves_layout_choice_and_uses_lab_recovery(self):
        lab.prepare(self.config, self.workspace, self.runner)
        shared = self.config["app"] / "shared.json"
        shared.write_text('{"layout":"chosen-later"}')
        programs_path = self.config["app"] / "programs.json"
        programs = json.loads(programs_path.read_text())
        programs["programs"]["codex"]["name"] = "My Codex"
        programs["programs"]["shell"] = {"run": ["zsh"], "icon": "terminal"}
        programs_path.write_text(json.dumps(programs))
        lab.prepare(self.config, self.workspace, self.runner)
        self.assertEqual(json.loads(shared.read_text())["layout"], "chosen-later")
        core = tomllib.loads((self.config["config"] / "herdr-core/config.toml").read_text())
        self.assertEqual(core["shell"], [str(self.runner), "--root", str(self.config["root"]), "_recover"])
        self.assertEqual(core["socket"], str(self.config["socket"]))
        self.assertFalse(core["notes"])
        programs = json.loads((self.config["app"] / "programs.json").read_text())["programs"]
        self.assertEqual(programs["codex"]["run"][-3:], ["sessions", "--here", "codex"])
        self.assertEqual(programs["codex"]["name"], "My Codex")
        self.assertEqual(programs["shell"]["run"], ["zsh"])

    def test_core_configuration_preserves_user_settings_and_unicode_paths(self):
        self.config = lab.settings(self.root / 'a lab; "🐙"')
        lab.prepare(self.config, self.workspace, self.runner)
        path = self.config["config"] / "herdr-core/config.toml"
        path.write_text(path.read_text() + "\n# My typing pause\ndraft_wait = 120\n")
        updated_runner = self.root / "updated runner 🐙"
        lab.prepare(self.config, self.workspace, updated_runner)
        content = path.read_text()
        core = tomllib.loads(content)
        self.assertIn("# My typing pause\ndraft_wait = 120", content)
        self.assertEqual(core["draft_wait"], 120)
        self.assertEqual(core["shell"], [str(updated_runner), "--root", str(self.config["root"]), "_recover"])

    def test_invalid_user_core_configuration_is_not_replaced(self):
        lab.prepare(self.config, self.workspace, self.runner)
        path = self.config["config"] / "herdr-core/config.toml"
        invalid = 'shell = ["unfinished"\n'
        path.write_text(invalid)
        with self.assertRaises(ValueError):
            lab.prepare(self.config, self.workspace, self.runner)
        self.assertEqual(path.read_text(), invalid)

    def test_core_does_not_inherit_the_calling_agent_or_provider(self):
        env = lab.environment(self.config)
        env.update(CODEX_THREAD_ID="outer", CLAUDE_CODE_SESSION_ID="outer", ANTHROPIC_API_KEY="test-value",
                   HC_TERMINAL_ID="t1", WT_SESSION="outer", XDG_CONFIG_HOME="/user/config",
                   CLAUDECODE="1", CLAUDE_CODE_ENTRYPOINT="cli", CLAUDE_CODE_CHILD_SESSION="1",
                   CLAUDE_CODE_RESUME_PROMPT="outer turn", TYCSWAP_START_HOLD="outer hold",
                   TYCSWAP_START_FAMILY="fable", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                   CODEX_HOME="/user/codex", TYCSWAP_NO_PROMPT="1")
        with patch.object(lab.subprocess, "run") as run:
            lab.start_core(self.config, env)
        child = run.call_args.kwargs["env"]
        for key in ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID", "ANTHROPIC_API_KEY", "HC_TERMINAL_ID", "WT_SESSION",
                    "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_CHILD_SESSION",
                    "CLAUDE_CODE_RESUME_PROMPT", "TYCSWAP_START_HOLD", "TYCSWAP_START_FAMILY"):
            self.assertNotIn(key, child)
        self.assertEqual(child["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
        self.assertEqual(child["TYCSWAP_NO_PROMPT"], "1")
        self.assertEqual(child["CODEX_HOME"], "/user/codex")
        self.assertEqual(child["XDG_CONFIG_HOME"], str(self.config["config"]))
        restored = lab.agent_environment(child)
        self.assertEqual(restored["XDG_CONFIG_HOME"], "/user/config")
        self.assertEqual(restored["HC_SOCKET"], str(self.config["socket"]))

    def test_target_requires_unique_live_terminal_in_this_core(self):
        records = {"terminals": [{"address": "t1", "state": "live", "name": "review",
                                  "labels": {"flakelab.tool": "codex", "flakelab.session": "session"}}]}
        with patch.object(lab, "Core") as core:
            core.return_value.__enter__.return_value.call.return_value = records
            self.assertEqual(lab.target_terminal(self.config, "review"), "t1")
            core.assert_called_with(self.config["socket"])
            with self.assertRaises(lab.Refusal):
                lab.target_terminal(self.config, "outside")
            records["terminals"].append({**records["terminals"][0], "address": "t2"})
            with self.assertRaises(lab.Refusal):
                lab.target_terminal(self.config, "review")

    def test_windows_terminal_carries_special_root_paths_as_one_safe_argument(self):
        root = self.root / 'a lab; "quoted"'
        env = {"HERDR_LAB_RUNNER": str(self.runner), "HERDR_LAB_WORKSPACE": str(self.workspace),
               "HERDR_LAB_SCRIPTS": str(self.root / "scripts"), "WSL_DISTRO_NAME": "test"}
        with patch.dict(os.environ, env), patch.object(lab, "start_core"), \
                patch.object(lab, "target_terminal", return_value="t1"), \
                patch.object(lab.os, "isatty", return_value=False), \
                patch.object(lab.shutil, "which", return_value="wt.exe"), \
                patch.object(lab.subprocess, "run") as run:
            lab.main(["--root", str(root), "terminal", "test"])
        command = run.call_args.args[0]
        encoded = command[command.index("--root-base64") + 1]
        self.assertEqual(os.fsdecode(base64.urlsafe_b64decode(encoded)), str(root))
        self.assertFalse(any('"' in value or ";" in value for value in command))
        self.assertEqual(command[-3:], ["sessions", "--attach", "t1"])


if __name__ == "__main__":
    unittest.main()
