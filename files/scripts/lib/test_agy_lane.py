"""lib/agy_lane.py against a fake /proc, a private HOME and git: trust, identity, hook state, tmux guards."""

import io
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import agy_lane
from herdr_core import Refusal
from test_session_map import FakeProc

SID = "0f1a7316-b4c8-4ae4-a724-884beade03d4"
OTHER = "6f1c0d2e-2222-4a2b-8c3d-000000000002"
FOOTER = "reply\n> \n? for shortcuts        auto · Gemini 4 Hydrogen · low\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.cli = self.home / ".gemini/antigravity-cli"
        self.cli.mkdir(parents=True)
        self.proc = FakeProc(self.base / "proc")
        (self.base / "run").mkdir()
        env = patch.dict(os.environ, {"HOME": str(self.home), "FLAKELAB_PROC_ROOT": str(self.proc.root),
                                      "XDG_RUNTIME_DIR": str(self.base / "run")})
        env.start()
        self.addCleanup(env.stop)

    def agy(self, pid=80, ppid=1, session=SID, argv=("agy",)):
        fds = [f"{self.cli}/crashes/crash_{pid}_{OTHER}.log"]
        if session:
            fds.insert(0, f"{self.cli}/presence/{session}.lock")
        self.proc.add(pid, "agy", ppid, exe="/home/u/.local/bin/agy", argv=argv, cwd=str(self.base), fds=fds)

    def settings(self):
        return json.loads((self.cli / "settings.json").read_text())


class Trust(Base):
    def test_missing_or_empty_settings_become_one_trusted_folder_at_0600(self):
        for content in (None, "", "  \n"):
            with self.subTest(content=content):
                path = self.cli / "settings.json"
                path.unlink(missing_ok=True)
                if content is not None:
                    path.write_text(content)
                self.assertTrue(agy_lane.trust("/work/a"))
                self.assertEqual(self.settings(), {"trustedWorkspaces": ["/work/a"]})
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_other_keys_and_entries_stay_and_a_listed_folder_is_not_written_again(self):
        path = self.cli / "settings.json"
        path.write_text(json.dumps({"colorScheme": "dark", "trustedWorkspaces": ["/old"],
                                    "permissions": {"allow": ["read_file(/nix)"], "deny": ["write_file(.env)"]}}))
        (self.cli / "antigravity-oauth-token").write_text("login")
        self.assertTrue(agy_lane.trust("/work/a"))
        self.assertEqual(self.settings(), {"colorScheme": "dark", "trustedWorkspaces": ["/old", "/work/a"],
                                           "permissions": {"allow": ["read_file(/nix)"], "deny": ["write_file(.env)"]}})
        before = path.stat().st_mtime_ns
        self.assertFalse(agy_lane.trust("/work/a"))
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.assertEqual((self.cli / "antigravity-oauth-token").read_text(), "login")
        self.assertEqual(sorted(p.name for p in self.cli.iterdir()), ["antigravity-oauth-token", "settings.json"])

    def test_an_unreadable_file_refuses_and_stays_as_it_was(self):
        for content in ('{"trustedWorkspaces": [', "[]", '{"trustedWorkspaces": "/a"}', '{"permissions": []}',
                        '{"permissions": {"allow": "read_file(*)"}}'):
            with self.subTest(content=content):
                (self.cli / "settings.json").write_text(content)
                with self.assertRaisesRegex(Refusal, "nothing was started"):
                    agy_lane.trust("/work/a")
                self.assertEqual((self.cli / "settings.json").read_text(), content)

    def git(self, *words, cwd):
        subprocess.run(["git", *words], cwd=cwd, check=True, capture_output=True,
                       env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t",
                            "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
                            "GIT_COMMITTER_EMAIL": "t@example.invalid"})

    def test_a_linked_worktree_gets_its_git_store_readable_once_and_a_plain_clone_does_not(self):
        main, linked = self.base / "main", self.base / "linked"
        main.mkdir()
        self.git("init", "-q", cwd=main)
        self.git("commit", "-q", "--allow-empty", "-m", "first", cwd=main)
        self.git("worktree", "add", "-q", str(linked), cwd=main)
        (linked / "sub").mkdir()
        (self.cli / "settings.json").write_text(json.dumps({"permissions": {"allow": ["read_file(/nix)"],
                                                                            "ask": ["command(git push)"]}}))
        rule = f"read_file({(main / '.git').resolve()})"
        self.assertEqual(agy_lane.git_store(str(linked / "sub")), rule)
        self.assertTrue(agy_lane.trust(str(linked)))
        self.assertEqual(self.settings(), {"permissions": {"allow": ["read_file(/nix)", rule],
                                                           "ask": ["command(git push)"]},
                                           "trustedWorkspaces": [str(linked)]})
        self.assertTrue(agy_lane.trust(str(linked / "sub")))
        self.assertEqual(self.settings()["permissions"]["allow"].count(rule), 1)
        self.assertFalse(agy_lane.trust(str(linked)))
        self.assertTrue(agy_lane.trust(str(main)))
        self.assertTrue(agy_lane.trust(str(self.base)))
        self.assertEqual(self.settings()["permissions"]["allow"], ["read_file(/nix)", rule])


class Identity(Base):
    def test_the_presence_lock_names_the_conversation_and_a_crash_log_never_does(self):
        procs = agy_lane.session_map.Procs()
        self.agy(80)
        self.assertEqual(agy_lane.session_map.agy_session(procs, 80), SID)
        self.proc.add(81, "agy", 1, fds=[f"{self.cli}/conversations/{OTHER}.db-wal", f"{self.cli}/crashes/crash_81_{SID}.log"])
        self.assertIsNone(agy_lane.session_map.agy_session(procs, 81), "the WAL alone is not the database")
        self.proc.add(82, "agy", 1, fds=[f"{self.cli}/conversations/{OTHER}.db"])
        self.assertEqual(agy_lane.session_map.agy_session(procs, 82), OTHER)
        self.agy(83, session=None)
        self.assertIsNone(agy_lane.session_map.agy_session(procs, 83))

    def test_the_lane_finds_its_agy_below_the_launcher_and_skips_subcommands(self):
        self.proc.add(70, "python3", 1)
        self.agy(71, ppid=70, session=None, argv=("agy", "mcp", "list"))
        self.agy(72, ppid=70)
        self.assertEqual(agy_lane.process(70), 72)
        self.assertEqual(agy_lane.observe(70)["session"], SID)
        self.assertEqual(agy_lane.observe(71)["state"], "exited")
        self.assertEqual(agy_lane.holder(SID), 72)

    def test_argv_starts_new_with_its_prompt_and_resumes_only_a_saved_conversation(self):
        self.assertEqual(agy_lane.argv("gemini-4-neon", "high", "do -x"),
                         ["agy", "--model", "gemini-4-neon", "--effort", "high", "-i", "do -x"])
        with self.assertRaisesRegex(Refusal, "no saved conversation"):
            agy_lane.argv(conversation=SID)
        for wrong in ("", "abc", None):
            with self.subTest(wrong=wrong), self.assertRaises(Refusal):
                agy_lane.argv(conversation=wrong if wrong is not None else 5)
        (self.cli / "conversations").mkdir()
        (self.cli / f"conversations/{SID}.db").write_text("")
        self.assertEqual(agy_lane.argv("m", None, None, SID), ["agy", "--conversation", SID, "--model", "m"])

    def test_follow_reports_a_new_conversation_and_ends_with_agy(self):
        class Stop:
            flag = False

            def wait(self, timeout):
                return self.flag

        self.agy(80)
        seen, stopped = [], Stop()

        def named(value):
            seen.append(value)
            shutil.rmtree(self.proc.root / "80")

        agy_lane.follow(80, named, self.fail, stopped).join(5)
        self.assertEqual(seen, [{"session": SID}])


class Hook(Base):
    def run_hook(self, event):
        # The hook's own process is a child of agy, as agy runs it.
        if not (self.proc.root / str(os.getpid())).exists():
            self.proc.add(os.getpid(), "python3", 80)
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(agy_lane.hook(io.StringIO(event if isinstance(event, str) else json.dumps(event))), 0)
        self.assertEqual(out.getvalue(), "{}\n")

    def test_turn_state_follows_pre_invocation_and_a_fully_idle_stop(self):
        self.agy(80)
        self.run_hook({"hookEventName": "PreInvocation", "conversationId": SID})
        self.assertEqual(agy_lane.observe(80)["state"], "working")
        self.run_hook({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": False})
        self.assertEqual(agy_lane.observe(80)["state"], "working")
        self.run_hook({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True,
                       "terminationReason": "NO_TOOL_CALL"})
        observed = agy_lane.observe(80)
        self.assertEqual((observed["state"], observed["reason"]), ("idle", "NO_TOOL_CALL"))
        saved = self.base / "run/flakelab-agy" / f"{SID}.json"
        self.assertEqual(oct(saved.parent.stat().st_mode & 0o777), oct(0o700))

    def test_bad_input_fails_open_and_writes_nothing(self):
        for event in ("not json", {"hookEventName": "Stop", "conversationId": "../x"},
                      {"hookEventName": "PreToolUse", "conversationId": SID}):
            with self.subTest(event=event):
                self.run_hook(event)
        self.assertFalse((self.base / "run/flakelab-agy").exists())

    def test_state_from_an_earlier_agy_on_the_same_conversation_is_not_this_ones(self):
        self.agy(80)
        self.run_hook({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True})
        self.proc.add(90, "agy", 1, exe="/x/agy", fds=[f"{self.cli}/presence/{SID}.lock"], start=1)
        self.assertEqual(agy_lane.observe(90)["state"], "starting")

    def test_herdr_names_a_dialog_and_readiness_before_the_first_turn(self):
        starting = {"state": "starting", "session": None}
        self.assertEqual(agy_lane.herdr_state({"state": "idle"}, {"status": {"state": "blocked", "kind": "permission"}}),
                         "waiting_for_approval")
        self.assertEqual(agy_lane.herdr_state({"state": "idle"}, {"status": {"state": "blocked"}}), "waiting_for_input")
        self.assertEqual(agy_lane.herdr_state(starting, {"status": {"app": "antigravity", "state": "idle"}}), "idle")
        self.assertEqual(agy_lane.herdr_state(starting, {}), "starting")
        self.assertEqual(agy_lane.herdr_state({"state": "working"}, {"status": {"state": "done"}}), "working")


class Tmux(Base):
    def lane(self, mark=f"agy:{SID}", panes="1", command="exec python3 /s/lib/agy_lane.py exec -- agy -i go"):
        return "\x1f".join(("@20", panes, "%40", "80", "0", mark, command)) + "\n"

    def tmux(self, rows, screen=FOOTER):
        def answer(*words):
            return rows if words[0] == "list-panes" else screen
        return patch.object(agy_lane, "tmux", side_effect=answer)

    def test_a_lane_is_found_by_window_or_conversation_and_only_where_flakelab_started_agy(self):
        self.agy(80)
        with self.tmux(self.lane()):
            self.assertEqual(agy_lane.tmux_lane("@20")["session"], SID)
            self.assertEqual(agy_lane.tmux_lane(SID)["pane"], "%40")
            self.assertIsNone(agy_lane.tmux_lane(OTHER))
        for rows in (self.lane(mark=""), self.lane(command="agy")):
            with self.subTest(rows=rows), self.tmux(rows):
                self.assertIsNone(agy_lane.tmux_lane(SID))
        with self.tmux(self.lane(mark="agy:")):
            self.assertEqual(agy_lane.tmux_lane(SID)["window"], "@20", "marked before agy named its conversation")
        with self.tmux(self.lane(mark=f"agy:{OTHER}")), self.assertRaisesRegex(Refusal, "nothing was typed"):
            agy_lane.tmux_lane("@20")
        with self.tmux(self.lane(panes="2")), self.assertRaisesRegex(Refusal, "2 panes"):
            agy_lane.tmux_lane(SID)

    def test_idle_needs_the_prompt_footer_as_well_as_the_hooks(self):
        self.agy(80)
        lane = {"state": "idle", "pane": "%40", "in_mode": False}
        with self.tmux("", FOOTER):
            self.assertEqual(agy_lane.tmux_state(lane), "idle")
            self.assertEqual(agy_lane.tmux_state({**lane, "state": "starting"}), "idle")
            self.assertEqual(agy_lane.tmux_state({**lane, "in_mode": True}), "blocked")
            self.assertEqual(agy_lane.tmux_state({**lane, "state": "working"}), "working")
        with self.tmux("", "Allow access to this file?\n> 1. Yes\n  2. No\n"):
            self.assertEqual(agy_lane.tmux_state(lane), "blocked")
            self.assertEqual(agy_lane.tmux_state({**lane, "state": "starting"}), "starting")

    def test_close_types_exit_only_while_idle_and_waits_for_agy_to_end(self):
        self.agy(80)
        self.proc.add(os.getpid(), "python3", 80)
        with patch("sys.stdout", new_callable=io.StringIO):
            agy_lane.hook(io.StringIO(json.dumps({"hookEventName": "PreInvocation", "conversationId": SID})))
        sent = []

        def keys(command, **_):
            sent.append(command[-1])
            if command[-1] == "Enter":
                (self.proc.root / "80/stat").unlink()

        with self.tmux(self.lane()), patch.object(agy_lane.subprocess, "run", side_effect=keys), \
                patch.object(agy_lane.time, "sleep"), patch("sys.stdout", new_callable=io.StringIO) as out:
            with self.assertRaisesRegex(Refusal, "is working"):
                agy_lane.tmux_close(SID)
            self.assertEqual(sent, [])
            with patch("sys.stdout", new_callable=io.StringIO):
                agy_lane.hook(io.StringIO(json.dumps({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True})))
            self.assertEqual(agy_lane.tmux_close(SID), 0)
        self.assertEqual(sent, ["/exit", "Enter"])
        self.assertEqual(out.getvalue(), f"{self.base}\x1f{SID}\n")


class Cli(Base):
    def test_sessions_and_state_lines_for_the_tmux_table(self):
        self.agy(80)
        self.agy(81, session=None, argv=("agy", "plugin", "validate"))
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            agy_lane.main(["sessions", "80", "81", "82"])
            # An agy no hook has written for yet (or one without the plugin) has no state in the table.
            agy_lane.main(["state", f"80:{SID}", "80:not-an-id"])
            self.proc.add(os.getpid(), "python3", 80)
            with patch("sys.stdin", io.StringIO(json.dumps({"hookEventName": "PreInvocation", "conversationId": SID}))):
                agy_lane.main(["hook"])
            agy_lane.main(["state", f"80:{SID}"])
        self.assertEqual(out.getvalue(), f"80\x1f{SID}\n{{}}\n{SID}\x1fworking\n")

    def test_exec_strips_the_callers_agent_identity_and_keeps_its_tmux_pane(self):
        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": OTHER, "CLAUDE_CODE_SESSION_ID": OTHER,
                                     "TMUX": "/tmp/tmux-1/default,1,0", "TMUX_PANE": "%40", "PWD": "/elsewhere"}), \
                patch.object(agy_lane.os, "execvpe") as execute:
            agy_lane.main(["exec", "--", "agy", "-i", "go"])
        program, words, env = execute.call_args.args
        self.assertEqual((program, words), ("agy", ["agy", "-i", "go"]))
        self.assertNotIn("ANTIGRAVITY_CONVERSATION_ID", env)
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", env)
        self.assertEqual((env["TMUX_PANE"], env["PWD"]), ("%40", os.getcwd()))


if __name__ == "__main__":
    unittest.main()
