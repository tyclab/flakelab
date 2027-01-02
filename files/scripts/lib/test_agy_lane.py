"""lib/agy_lane.py against a fake /proc, a private HOME and git: trust, identity, hook state, tmux guards."""

import fcntl
import io
import json
import os
import shutil
import stat
from pathlib import Path
import subprocess
import tempfile
import threading
import unicodedata
import unittest
from unittest.mock import patch

import agy_lane
from session_common import Refusal
from test_session_map import FakeProc


SID = "0f1a7316-b4c8-4ae4-a724-884beade03d4"
OTHER = "6f1c0d2e-2222-4a2b-8c3d-000000000002"
RULE = "\u2500" * 40
# agy 1.5.28's screens as tmux captures them; \u2038 marks where agy's cursor shows (none: hidden).
CURSOR = "\u2038"
EMPTY = (f"reply\n{RULE}\n> {CURSOR}Auto mode: edits & safe commands auto-approved\n"
         f"{RULE}\n? for shortcuts        auto · Gemini 4 Hydrogen · low\n")
# usageIndicators context on the bottom rule; a statusLine stacked under the footer.
CTX = f"reply\n{RULE}\n> {CURSOR}\n{RULE[:30]} ctx 15.9k/1M \u2500\u2500\n? for shortcuts    auto · low\nSTATUSX\n\n"
DRAFT = f"reply\n{RULE}\n> hello draft{CURSOR}\n{RULE}\n                auto · Gemini 4 Hydrogen · low\n"
WRAPPED = f"reply\n{RULE}\n> hello there and a long\n  draft that wraps{CURSOR}\n{RULE}\n    auto · low\n"
TYPED = (f"reply\n{RULE}\n> /exit{CURSOR}\n{RULE}\n> /exit  Exit the CLI\n"
         "↑/↓ Navigate · enter Select · tab Complete\nesc to cancel        auto · Gemini 4 Hydrogen · low\n")
DIALOG = ("Command\nRequesting permission for:\n   echo probe-ok\nRun this command?\n> 1. Yes, run command\n"
          "  4. No, cancel\nesc to cancel        Gemini 4 Hydrogen · low\n")
FOOTER = EMPTY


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

    def zombie(self, pid):
        path = self.proc.root / str(pid) / "stat"
        path.write_text(path.read_text().replace(") S ", ") Z ", 1))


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

    def test_trusted_folders_that_no_longer_exist_are_dropped(self):
        path = self.cli / "settings.json"
        kept, gone = str(self.base), str(self.base / "closed-lane")
        # The lane's own folder stays listed whether or not it exists; a non-string entry is agy's to judge.
        path.write_text(json.dumps({"trustedWorkspaces": [gone, kept, 7, "/work/a"]}))
        self.assertTrue(agy_lane.trust("/work/a"))
        self.assertEqual(self.settings(), {"trustedWorkspaces": [kept, 7, "/work/a"]})
        self.assertFalse(agy_lane.trust("/work/a"))
        path.write_text(json.dumps({"trustedWorkspaces": [gone]}))
        self.assertTrue(agy_lane.trust("/work/b"))
        self.assertEqual(self.settings(), {"trustedWorkspaces": ["/work/b"]})

    def test_other_keys_and_entries_stay_and_a_listed_folder_is_not_written_again(self):
        path = self.cli / "settings.json"
        old = str(self.base)
        path.write_text(json.dumps({"colorScheme": "dark", "trustedWorkspaces": [old],
                                    "permissions": {"allow": ["read_file(/nix)"], "deny": ["write_file(.env)"]}}))
        (self.cli / "antigravity-oauth-token").write_text("login")
        self.assertTrue(agy_lane.trust("/work/a"))
        self.assertEqual(self.settings(), {"colorScheme": "dark", "trustedWorkspaces": [old, "/work/a"],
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

    def test_a_file_that_is_not_utf8_refuses_and_null_counts_as_absent(self):
        path = self.cli / "settings.json"
        path.write_bytes(b'{"colorScheme": "\xff"}')
        with self.assertRaisesRegex(Refusal, "not UTF-8"):
            agy_lane.trust("/work/a")
        self.assertEqual(path.read_bytes(), b'{"colorScheme": "\xff"}')
        for content in ({"trustedWorkspaces": None, "permissions": {"allow": None}}, {"permissions": None}):
            with self.subTest(content=content):
                path.write_text(json.dumps(content))
                self.assertTrue(agy_lane.trust("/work/a"))
                self.assertEqual(self.settings()["trustedWorkspaces"], ["/work/a"])

    def test_a_save_between_the_read_and_the_replace_is_merged_again_and_the_folder_synced(self):
        path = self.cli / "settings.json"
        path.write_text("{}")
        real, synced = json.dump, []

        def racing(value, stream, **words):
            if not synced:  # agy saves its own key while flakelab merges
                path.write_text('{"colorScheme": "agy"}')
            real(value, stream, **words)

        def fsync(fd):
            synced.append(stat.S_ISDIR(os.fstat(fd).st_mode))

        with patch.object(agy_lane.json, "dump", side_effect=racing), patch.object(agy_lane.os, "fsync", side_effect=fsync):
            self.assertTrue(agy_lane.trust("/work/a"))
        self.assertEqual(self.settings(), {"colorScheme": "agy", "trustedWorkspaces": ["/work/a"]})
        self.assertEqual(synced[-1], True, "the folder is synced after the replace")

    def test_it_waits_for_the_folders_lock_the_activation_takes(self):
        held = os.open(self.cli, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        writer = threading.Thread(target=agy_lane.trust, args=("/work/a",))
        writer.start()
        writer.join(0.3)
        self.assertTrue(writer.is_alive())
        self.assertFalse((self.cli / "settings.json").exists())
        fcntl.flock(held, fcntl.LOCK_UN)
        writer.join(5)
        self.assertEqual(self.settings(), {"trustedWorkspaces": ["/work/a"]})

    def git(self, *words, cwd):
        subprocess.run(["git", *words], cwd=cwd, check=True, capture_output=True,
                       env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t",
                            "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
                            "GIT_COMMITTER_EMAIL": "t@example.invalid"})

    def test_a_linked_worktree_gets_its_git_store_writable_once_and_a_plain_clone_does_not(self):
        main, linked = self.base / "main", self.base / "linked"
        main.mkdir()
        self.git("init", "-q", cwd=main)
        self.git("commit", "-q", "--allow-empty", "-m", "first", cwd=main)
        self.git("worktree", "add", "-q", str(linked), cwd=main)
        (linked / "sub").mkdir()
        (self.cli / "settings.json").write_text(json.dumps({"permissions": {"allow": ["read_file(/nix)"],
                                                                            "ask": ["command(git push)"]}}))
        # write_file: a commit writes the index and the objects there, and read_file mounts read-only.
        rule = f"write_file({(main / '.git').resolve()})"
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
        self.assertEqual(agy_lane.load_grants(), {rule: [str(linked), str(linked / "sub")]})

        # Deleting the linked worktree prunes its tracked grant on the next trust call, while keeping
        # any user-added or Nix-declared allow rules untouched.
        shutil.rmtree(linked)
        self.assertTrue(agy_lane.trust(str(self.base / "other")))
        self.assertEqual(self.settings()["permissions"]["allow"], ["read_file(/nix)"])
        self.assertEqual(agy_lane.load_grants(), {})
        self.assertFalse(agy_lane.grants_file().exists())

    def test_grant_worktree_git_dir_false_skips_new_grants_and_prunes_tracked_ones(self):
        main, linked = self.base / "main2", self.base / "linked2"
        main.mkdir()
        self.git("init", "-q", cwd=main)
        self.git("commit", "-q", "--allow-empty", "-m", "first", cwd=main)
        self.git("worktree", "add", "-q", str(linked), cwd=main)
        rule = f"write_file({(main / '.git').resolve()})"
        (self.cli / "settings.json").write_text(json.dumps({"permissions": {"allow": ["read_file(/nix)"]}}))

        # First with default (enabled): grant is added and tracked.
        self.assertTrue(agy_lane.trust(str(linked)))
        self.assertIn(rule, self.settings()["permissions"]["allow"])
        self.assertEqual(agy_lane.load_grants(), {rule: [str(linked)]})

        # Now disable grantWorktreeGitDir in agy-lane.json: tracked grant is retracted and not re-added.
        cfg = self.home / ".config/flakelab/agy-lane.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"grantWorktreeGitDir": False}))
        self.assertTrue(agy_lane.trust(str(linked)))
        self.assertEqual(self.settings()["permissions"]["allow"], ["read_file(/nix)"])
        self.assertEqual(agy_lane.load_grants(), {})
        self.assertFalse(agy_lane.trust(str(linked)))

    def test_pruning_never_removes_preexisting_or_nix_declared_git_dir_grant(self):
        main, linked = self.base / "main3", self.base / "linked3"
        main.mkdir()
        self.git("init", "-q", cwd=main)
        self.git("commit", "-q", "--allow-empty", "-m", "first", cwd=main)
        self.git("worktree", "add", "-q", str(linked), cwd=main)
        rule = f"write_file({(main / '.git').resolve()})"
        # Pre-existing user rule in settings.json: trust() does not claim ownership of it.
        (self.cli / "settings.json").write_text(json.dumps({"permissions": {"allow": ["read_file(/nix)", rule]}}))
        self.assertTrue(agy_lane.trust(str(linked)))
        self.assertEqual(agy_lane.load_grants(), {})
        shutil.rmtree(linked)
        self.assertTrue(agy_lane.trust(str(self.base / "other2")))
        self.assertEqual(self.settings()["permissions"]["allow"], ["read_file(/nix)", rule])

    def test_prune_grants_keeps_live_grant_on_git_timeout_and_drops_dead_legacy_git_rules(self):
        main, linked = self.base / "main4", self.base / "linked4"
        main.mkdir()
        self.git("init", "-q", cwd=main)
        self.git("commit", "-q", "--allow-empty", "-m", "first", cwd=main)
        self.git("worktree", "add", "-q", str(linked), cwd=main)
        live_rule = f"write_file({(main / '.git').resolve()})"
        dead_legacy = f"write_file({self.base / 'gone/.git'})"
        (self.cli / "settings.json").write_text(json.dumps({"permissions": {"allow": ["read_file(/nix)", dead_legacy]}}))
        self.assertTrue(agy_lane.trust(str(linked)))
        self.assertEqual(self.settings()["permissions"]["allow"], ["read_file(/nix)", live_rule])

        # A transient git rev-parse timeout must never drop a live lane's tracked grant.
        with unittest.mock.patch.object(agy_lane.subprocess, "run", side_effect=subprocess.TimeoutExpired(["git"], 10)):
            kept, removed = agy_lane.prune_grants({live_rule: [str(linked)]}, allow_new=True)
        self.assertEqual(kept, {live_rule: [str(linked)]})
        self.assertEqual(removed, set())

        # When grantWorktreeGitDir is disabled, non-declared legacy write_file(.../.git) rules are also pruned.
        (self.cli / "settings.json").write_text(json.dumps({"permissions": {"allow": ["read_file(/nix)", live_rule]}}))
        cfg = self.home / ".config/flakelab/agy-lane.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"grantWorktreeGitDir": False}))
        agy_lane.save_grants({})
        self.assertTrue(agy_lane.trust(str(self.base / "other3")))
        self.assertEqual(self.settings()["permissions"]["allow"], ["read_file(/nix)"])


class Identity(Base):
    def test_the_presence_lock_names_the_conversation_and_a_crash_log_never_does(self):
        procs = agy_lane.session_map.Procs()
        self.agy(80)
        self.assertEqual(agy_lane.session_map.agy_session(procs, 80), SID)
        self.proc.add(81, "agy", 1, fds=[f"{self.cli}/conversations/{OTHER}.db-wal", f"{self.cli}/crashes/crash_81_{SID}.log"])
        self.assertIsNone(agy_lane.session_map.agy_session(procs, 81), "the WAL alone is not the database")
        # A starting agy reads other conversations' databases before it holds its own lock.
        self.proc.add(82, "agy", 1, fds=[f"{self.cli}/conversations/{OTHER}.db"])
        self.assertIsNone(agy_lane.session_map.agy_session(procs, 82), "an open database names no conversation")
        self.agy(83, session=None)
        self.assertIsNone(agy_lane.session_map.agy_session(procs, 83))
        # Two presence locks name no one conversation, whatever database is open.
        self.proc.add(84, "agy", 1, fds=[f"{self.cli}/presence/{SID}.lock", f"{self.cli}/presence/{OTHER}.lock",
                                         f"{self.cli}/conversations/{SID}.db"])
        self.assertIsNone(agy_lane.session_map.agy_session(procs, 84))
        # A lock is a presence file, a database a conversation file: not the other way round.
        self.proc.add(85, "agy", 1, fds=[f"{self.cli}/presence/{SID}.db", f"{self.cli}/conversations/{OTHER}.lock"])
        self.assertIsNone(agy_lane.session_map.agy_session(procs, 85))

    def test_the_lane_finds_its_agy_below_the_launcher_and_skips_subcommands(self):
        self.proc.add(70, "python3", 1)
        self.agy(71, ppid=70, session=None, argv=("agy", "mcp", "list"))
        self.agy(72, ppid=70)
        self.assertEqual(agy_lane.process(70), 72)
        self.assertEqual(agy_lane.observe(70)["session"], SID)
        self.assertEqual(agy_lane.observe(71)["state"], "exited")
        self.assertEqual(agy_lane.holder(SID), 72)
        # A zombie holds nothing and runs no turn.
        self.zombie(72)
        self.assertEqual(agy_lane.observe(70)["state"], "exited")
        self.assertIsNone(agy_lane.holder(SID))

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

    def test_remote_control_is_a_flag_without_a_first_prompt_and_never_beside_one(self):
        (self.cli / "conversations").mkdir()
        (self.cli / f"conversations/{SID}.db").write_text("")
        self.assertFalse(agy_lane.remote_control())
        self.assertEqual(agy_lane.argv(conversation=SID), ["agy", "--conversation", SID])
        option = self.home / ".config/flakelab/agy-lane.json"
        option.parent.mkdir(parents=True)
        for text in ('{"remoteControl": false}', "[true]", "{"):
            option.write_text(text)
            self.assertFalse(agy_lane.remote_control(), text)
        option.write_text('{"remoteControl": true}')
        self.assertTrue(agy_lane.remote_control())
        # argv() names the conversation and its first prompt; remote() decides on the whole command line.
        self.assertEqual(agy_lane.argv(conversation=SID), ["agy", "--conversation", SID])
        self.assertEqual(agy_lane.remote(agy_lane.argv(conversation=SID)), ["agy", "--remote-control", "--conversation", SID])
        self.assertEqual(agy_lane.remote(agy_lane.argv("m")), ["agy", "--remote-control", "--model", "m"])
        # agy 1.5.30 drops a first prompt beside the flag: there the prompt wins, wherever it stands.
        for words, started in ((["agy", "--conversation", SID], ["agy", "--remote-control", "--conversation", SID]),
                               (["agy", "--model", "m", "-i", "go"], ["agy", "--model", "m", "-i", "go"]),
                               (["agy", "--prompt-interactive", "go"], ["agy", "--prompt-interactive", "go"]),
                               (["agy", "--add-dir", "x", "--prompt-interactive=go"],
                                ["agy", "--add-dir", "x", "--prompt-interactive=go"]),
                               (["agy", "--remote-control", "--model", "m"], ["agy", "--remote-control", "--model", "m"]),
                               (["echo", "agy"], ["echo", "agy"])):
            self.assertEqual(agy_lane.remote(words) if words[0] == "agy" else words, started)
            with self.subTest(words=words), patch.object(agy_lane.os, "execvpe") as execute:
                agy_lane.main(["exec", "--", *words])
                self.assertEqual(execute.call_args.args[1], started)


class Hook(Base):
    def run_hook(self, event, parent=80):
        # The hook's own process is a child of agy, as agy runs it.
        if not (self.proc.root / str(os.getpid())).exists():
            self.proc.add(os.getpid(), "python3", parent)
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(agy_lane.hook(io.StringIO(event if isinstance(event, str) else json.dumps(event))), 0)
        stop = isinstance(event, dict) and event.get("hookEventName") == "Stop"
        self.assertEqual(out.getvalue(), '{"decision": "stop"}\n' if stop else "{}\n")

    def saved(self):
        return sorted(path.name for path in (self.base / "run/flakelab-agy").glob("*.json"))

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
        self.assertEqual(self.saved(), [f"{SID}.80.8000.json"])
        self.assertEqual(oct((self.base / "run/flakelab-agy").stat().st_mode & 0o777), oct(0o700))

    def test_bad_input_fails_open_and_writes_nothing(self):
        for event in ("not json", {"hookEventName": "Stop", "conversationId": "../x"},
                      {"hookEventName": "PreToolUse", "conversationId": SID}):
            with self.subTest(event=event):
                self.run_hook(event)
        self.assertFalse((self.base / "run/flakelab-agy").exists())

    def test_only_a_live_conversation_process_with_a_known_start_writes(self):
        stop = {"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True}
        self.proc.add(60, "zsh", 1)
        self.run_hook(stop, parent=60)
        shutil.rmtree(self.proc.root / str(os.getpid()))
        self.agy(80, argv=("agy", "mcp", "list"))
        self.run_hook(stop)
        shutil.rmtree(self.proc.root / "80")
        shutil.rmtree(self.proc.root / str(os.getpid()))
        self.agy(80)
        self.zombie(80)
        self.run_hook(stop)
        (self.proc.root / "80/stat").write_text("80 (agy) S 1 0\n")
        self.run_hook(stop)
        self.assertFalse((self.base / "run/flakelab-agy").exists())
        self.assertEqual(agy_lane.turn(SID, 80, agy_lane.session_map.Procs()), {"state": "unknown"})

    def test_a_stale_or_foreign_stop_never_flips_a_live_lane(self):
        self.agy(80)
        self.run_hook({"hookEventName": "PreInvocation", "conversationId": SID})
        # A dead agy's file of the same conversation, and another live agy on it.
        directory = self.base / "run/flakelab-agy"
        (directory / f"{SID}.99.1.json").write_text(json.dumps({"state": "idle", "pid": 99, "start": 1}))
        (directory / f"{SID}.json").write_text(json.dumps({"state": "idle", "pid": 80, "start": 8000}))
        self.proc.add(90, "agy", 1, exe="/x/agy", fds=[f"{self.cli}/presence/{SID}.lock"])
        shutil.rmtree(self.proc.root / str(os.getpid()))
        self.run_hook({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True}, parent=90)
        self.assertEqual(agy_lane.observe(80)["state"], "working")
        self.assertEqual(agy_lane.observe(90)["state"], "idle")
        self.assertEqual(self.saved(), [f"{SID}.80.8000.json", f"{SID}.90.9000.json", f"{SID}.json"])

    def test_state_from_an_earlier_agy_on_the_same_conversation_is_not_this_ones(self):
        self.agy(80)
        self.run_hook({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True})
        self.proc.add(90, "agy", 1, exe="/x/agy", fds=[f"{self.cli}/presence/{SID}.lock"], start=1)
        self.assertEqual(agy_lane.observe(90)["state"], "starting")


class Send(Base):
    """A send marks the lane working before it types; its undo restores the state unless a hook wrote since."""

    def native(self):
        self.agy(80)
        self.proc.add(os.getpid(), "python3", 80)
        with patch("sys.stdout", new_callable=io.StringIO):
            agy_lane.hook(io.StringIO(json.dumps({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True})))
        return {"session": SID, "pid": 80, "start": 8000}

    def test_a_send_marks_the_lane_working_before_it_types(self):
        agy_lane.sending(self.native())
        self.assertEqual(agy_lane.observe(80)["state"], "working", "a wait right after reads no earlier idle")

    def test_a_failed_send_restores_the_state_unless_a_hook_wrote_since(self):
        native = self.native()
        agy_lane.sending(native)()
        self.assertEqual(agy_lane.observe(80)["state"], "idle")
        undo = agy_lane.sending(native)
        with patch("sys.stdout", new_callable=io.StringIO):
            agy_lane.hook(io.StringIO(json.dumps({"hookEventName": "PreInvocation", "conversationId": SID})))
        undo()
        self.assertEqual(agy_lane.observe(80)["state"], "working")
        agy_lane.record(SID, 80, 8000, "idle", "Stop")
        real = agy_lane.record

        def hook_right_after(*args):  # agy's PreInvocation lands just after the mark
            written = real(*args)
            real(SID, 80, 8000, "working", "PreInvocation")
            return written

        with patch.object(agy_lane, "record", side_effect=hook_right_after):
            undo = agy_lane.sending(native)
        undo()
        self.assertEqual(json.loads(agy_lane.state_file(SID, 80, 8000).read_text())["event"], "PreInvocation")

    def test_a_hook_that_writes_while_the_undo_runs_still_wins(self):
        """The undo's look and its write are one step for the hook writer: a PreInvocation that lands
        between them is never overwritten by the old Stop."""
        native = self.native()
        before = agy_lane.state_file(SID, 80, 8000).read_bytes()
        undo = agy_lane.sending(native)
        real_replace, writers = os.replace, []

        def replace(source, target):
            # The undo putting the old Stop back: agy's PreInvocation arrives right then.
            if not writers and Path(source).read_bytes() == before:
                writer = threading.Thread(target=agy_lane.record, args=(SID, 80, 8000, "working", "PreInvocation"))
                writers.append(writer)
                writer.start()
                writer.join(0.5)
            return real_replace(source, target)

        with patch.object(agy_lane.os, "replace", side_effect=replace):
            undo()
        for writer in writers:
            writer.join(5)
        self.assertEqual(len(writers), 1, "the undo wrote the old state back")
        self.assertEqual(json.loads(agy_lane.state_file(SID, 80, 8000).read_text())["event"], "PreInvocation")


class Tmux(Base):
    def command(self):
        return f"exec python3 {agy_lane.LIB}/agy_lane.py exec -- agy -i go"

    def lane(self, mark=f"agy:{SID}", panes="1", command=None, dead="0"):
        return "\x1f".join(("@20", panes, "%40", "80", "0", dead, mark, command or self.command())) + "\n"

    def tmux(self, rows, *screens):
        shown, current = list(screens or [FOOTER]), [""]

        def answer(*words):
            if words[0] == "list-panes":
                return rows
            if words[0] == "display-message":  # tmux's cursor: row, and column in cells
                lines = current[0].split("\n")
                y = next((index for index, line in enumerate(lines) if CURSOR in line), None)
                if y is None:
                    return "0 0 0\n"
                x = sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in lines[y].split(CURSOR)[0])
                return f"1 {x} {y}\n"
            current[0] = shown.pop(0) if len(shown) > 1 else shown[0]
            return current[0].replace(CURSOR, "")
        return patch.object(agy_lane, "tmux", side_effect=answer)

    def test_the_tmux_start_asks_whether_remote_control_is_on(self):
        self.assertEqual(agy_lane.main(["remote-control"]), 1)
        option = self.home / ".config/flakelab/agy-lane.json"
        option.parent.mkdir(parents=True)
        option.write_text('{"remoteControl": true}')
        self.assertEqual(agy_lane.main(["remote-control"]), 0)

    def test_a_lane_is_found_by_window_or_conversation_and_only_where_flakelab_started_agy(self):
        self.agy(80)
        store = "exec python3 /nix/store/" + "0" * 32 + "-scripts/lib/agy_lane.py exec -- agy"
        for command in (self.command(), f'"{store}"'):
            with self.subTest(command=command), self.tmux(self.lane(command=command)):
                self.assertEqual(agy_lane.tmux_lane("@20")["session"], SID)
                self.assertEqual(agy_lane.tmux_lane(SID)["pane"], "%40")
                self.assertIsNone(agy_lane.tmux_lane(OTHER))
        for rows in (self.lane(mark=""), self.lane(command="agy"), self.lane(dead="1"),
                     self.lane(command="exec python3 /elsewhere/lib/agy_lane.py exec -- agy"),
                     self.lane(command=f"sh -c 'make; {self.command()}'"),
                     self.lane(command=self.command().replace("-- agy -i", "-- agyx -i"))):
            with self.subTest(rows=rows), self.tmux(rows):
                self.assertIsNone(agy_lane.tmux_lane(SID))
        with self.tmux(self.lane(mark="agy:")):
            self.assertEqual(agy_lane.tmux_lane(SID)["window"], "@20", "marked before agy named its conversation")
        with self.tmux(self.lane(mark=f"agy:{OTHER}")), self.assertRaisesRegex(Refusal, "nothing was typed"):
            agy_lane.tmux_lane("@20")
        with self.tmux(self.lane(panes="2")), self.assertRaisesRegex(Refusal, "2 panes"):
            agy_lane.tmux_lane(SID)
        # Two windows on one conversation (a copy marked by hand): neither is typed into.
        twin = self.lane().replace("@20", "@21").replace("%40", "%41")
        with self.tmux(self.lane() + twin), self.assertRaisesRegex(Refusal, "names 2 agy lanes"):
            agy_lane.tmux_lane(SID)

    def test_idle_needs_the_cursor_in_the_empty_box_above_the_footer_as_well_as_the_hooks(self):
        self.agy(80)
        lane = {"state": "idle", "pane": "%40", "in_mode": False, "pid": 80}
        with self.tmux("", FOOTER):
            self.assertEqual(agy_lane.tmux_state(lane), "idle")
            self.assertEqual(agy_lane.tmux_state({**lane, "state": "starting"}), "idle")
            self.assertEqual(agy_lane.tmux_state({**lane, "in_mode": True}), "blocked")
            self.assertEqual(agy_lane.tmux_state({**lane, "state": "working"}), "working")
            # A lane marked with a conversation its agy no longer holds is not that lane's idle.
            self.assertEqual(agy_lane.tmux_state({**lane, "state": "starting", "unnamed": True}), "starting")
            self.assertEqual(agy_lane.tmux_state({**lane, "state": "starting", "pid": None}), "starting",
                             "a pane that has not exec'd agy yet")
        with self.tmux("", CTX):
            self.assertEqual(agy_lane.tmux_state(lane), "idle", "ctx on the rule and a stacked statusLine")
        # A dialog or a viewer hides the cursor, also under an earlier prompt the pane still shows; a draft
        # moves it; a statusLine without stack_with_default replaces the footer: never idle on tmux.
        rule_lines = f"{RULE}\n{RULE}\n? for shortcuts\n{CURSOR}"
        for screen in (DIALOG, EMPTY.replace(CURSOR, "") + DIALOG, DRAFT, WRAPPED,
                       EMPTY.replace("? for shortcuts", "STATUSX"), rule_lines,
                       f"x\n{RULE}\n  {CURSOR}not a prompt\n{RULE}\n? for shortcuts\n",
                       EMPTY.replace(f"{CURSOR}Auto mode", f"Auto{CURSOR} mode"), EMPTY.replace(f"> {CURSOR}", f"{CURSOR}> "),
                       EMPTY.replace(f"> {CURSOR}Auto mode", f"> Auto mode\n  {CURSOR}"),
                       f"x\n{RULE[:12]} heading\n> {CURSOR}\n{RULE[:12]} tail\n? for shortcuts\n"):
            with self.subTest(screen=screen), self.tmux("", screen):
                self.assertEqual(agy_lane.tmux_state(lane), "blocked")
                self.assertEqual(agy_lane.tmux_state({**lane, "state": "starting"}), "starting")

    def test_a_named_lane_whose_agy_holds_no_conversation_is_never_idle(self):
        self.agy(80, session=None)
        with self.tmux(self.lane()):
            lane = agy_lane.tmux_lane(SID)
            self.assertEqual((lane["session"], lane["unnamed"]), (SID, True))
            self.assertEqual(agy_lane.tmux_state(lane), "starting")
        with self.tmux(self.lane(mark="agy:")):
            self.assertEqual(agy_lane.tmux_state(agy_lane.tmux_lane("@20")), "idle", "a new lane before its first turn")

    def test_wait_reports_exited_when_the_pane_or_session_is_gone(self):
        self.agy(80, session=None)
        gone = subprocess.CalledProcessError(1, ["tmux"])
        seen = [self.lane(mark="agy:")]

        def answer(*words):
            if words[0] == "list-panes" and seen:
                return seen.pop()
            raise gone

        for answer_ in (answer, lambda *words: (_ for _ in ()).throw(gone)):
            with self.subTest(answer=answer_), patch.object(agy_lane, "tmux", side_effect=answer_), \
                    patch.object(agy_lane.time, "sleep"), patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(agy_lane.tmux_wait("@20", 5), 1)
            self.assertEqual(json.loads(out.getvalue())["state"], "exited" if answer_ is answer else "absent")
        self.assertEqual(seen, [])

    def test_a_pane_before_it_execs_agy_is_starting_and_exited_once_gone(self):
        launcher = ("python3", f"{agy_lane.LIB}/agy_lane.py", "exec", "--", "agy", "-i", "go")
        self.proc.add(80, "python3", 1, argv=launcher)
        with patch.object(agy_lane.time, "sleep"):
            self.assertEqual(agy_lane.named(80, 0)["state"], "starting")
            with self.tmux(self.lane()), patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(agy_lane.tmux_wait("@20", 0), 1)
            self.assertEqual(json.loads(out.getvalue())["state"], "timeout")
            self.zombie(80)
            self.assertEqual(agy_lane.named(80, 30)["state"], "exited")
            shutil.rmtree(self.proc.root / "80")
            self.assertEqual(agy_lane.named(80, 30)["state"], "exited")
            self.agy(80, session=None, argv=("agy", "plugin", "validate"))
            self.assertEqual(agy_lane.named(80, 30)["state"], "exited", "an agy subcommand never names one")

    def test_a_launcher_that_execs_agy_while_it_is_read_is_still_starting(self):
        launcher = ("python3", f"{agy_lane.LIB}/agy_lane.py", "exec", "--", "agy", "-i", "go")
        self.proc.add(80, "python3", 1, argv=launcher)
        real = agy_lane.process

        def then_exec(root, procs=None):
            found = real(root, procs)
            shutil.rmtree(self.proc.root / "80")
            self.agy(80, session=None, argv=("agy", "-i", "go"))  # the exec, right after the look
            return found
        with patch.object(agy_lane, "process", side_effect=then_exec):
            self.assertEqual(agy_lane.observe(80)["state"], "starting")
        self.assertEqual(agy_lane.observe(80)["state"], "starting", "agy before its first message")

    def test_only_flakelabs_window_command_or_launcher_is_on_its_way_to_agy(self):
        shell = ("zsh", "-c", self.command().replace("-i go", "-i \"$(cat -- /x/brief)\""))
        for argv, state in ((shell, "starting"), (("sleep", "999"), "exited"), (("-zsh",), "exited"),
                            (("zsh", "-c", "make; " + self.command()), "exited"),
                            (("python3", "/elsewhere/lib/agy_lane.py", "exec", "--", "agy"), "exited"),
                            (("sh", "/nix/store/x/bin/agy", "mcp", "list"), "exited")):
            with self.subTest(argv=argv):
                shutil.rmtree(self.proc.root / "80", ignore_errors=True)
                self.proc.add(80, argv[0], 1, argv=argv)
                self.assertEqual(agy_lane.named(80, 0)["state"], state)

    def test_a_pane_whose_pid_went_to_another_process_has_exited(self):
        launcher = ("python3", f"{agy_lane.LIB}/agy_lane.py", "exec", "--", "agy")
        self.proc.add(80, "python3", 1, argv=launcher)

        def recycled(_):
            shutil.rmtree(self.proc.root / "80")
            self.proc.add(80, "python3", 1, argv=launcher, start=9999)

        clock = iter(range(0, 100, 5))
        with patch.object(agy_lane.time, "sleep", side_effect=recycled), \
                patch.object(agy_lane.time, "monotonic", side_effect=lambda: next(clock)):
            self.assertEqual(agy_lane.named(80, 30)["state"], "exited")

    def test_a_pane_before_agy_is_never_idle_nor_closed(self):
        self.proc.add(80, "python3", 1, argv=("python3", f"{agy_lane.LIB}/agy_lane.py", "exec", "--", "agy"))
        with self.tmux(self.lane(mark="agy:"), EMPTY, TYPED), patch.object(agy_lane, "keys") as typed:
            self.assertEqual(agy_lane.tmux_state(agy_lane.tmux_lane("@20")), "starting")
            with self.assertRaisesRegex(Refusal, "is starting"):
                agy_lane.tmux_close("@20")
        typed.assert_not_called()
        self.assertFalse(agy_lane.running(80, None))
        self.assertFalse(agy_lane.running(81, None), "no process, no start")

    def close(self, *screens, ends=True):
        self.agy(80)
        self.proc.add(os.getpid(), "python3", 80)
        with patch("sys.stdout", new_callable=io.StringIO):
            agy_lane.hook(io.StringIO(json.dumps({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True})))
        sent = []

        def keys(command, **_):
            sent.append(command[4:])
            if command[-1] == "Enter" and ends:
                (self.proc.root / "80/stat").unlink()

        with self.tmux(self.lane(), *screens), patch.object(agy_lane.subprocess, "run", side_effect=keys), \
                patch.object(agy_lane.time, "sleep"), patch("sys.stdout", new_callable=io.StringIO) as out:
            try:
                return agy_lane.tmux_close(SID), sent, out.getvalue()
            except Refusal as error:
                return error, sent, out.getvalue()

    def test_close_types_exit_into_the_empty_box_and_enters_only_under_its_completion(self):
        code, sent, out = self.close(EMPTY, TYPED)
        self.assertEqual((code, sent), (0, [["-l", "/exit"], ["Enter"]]))
        self.assertEqual(out, f"{self.base}\x1f{SID}\n")

    def test_close_types_nothing_while_working_or_into_a_draft(self):
        for screen in (DRAFT, WRAPPED):
            with self.subTest(screen=screen):
                error, sent, _ = self.close(screen)
                self.assertRegex(str(error), "is blocked")
                self.assertEqual(sent, [])
                shutil.rmtree(self.proc.root)

    def test_close_clears_what_it_typed_and_sends_no_enter_when_the_box_changed(self):
        dialog = "Allow access to this file?\n> 1. Yes\n  2. No\n"
        for second, cleared in ((DRAFT.replace("hello draft", "hello draft/exit"), True), (dialog, False),
                                (TYPED.replace("esc to cancel", "? for shortcuts"), True),
                                (TYPED.replace(CURSOR, ""), False),  # a dialog that took the focus
                                # the cursor moved: no Enter, and no erase that would hit other text
                                (TYPED.replace(f"/exit{CURSOR}", f"/ex{CURSOR}it"), False),
                                (TYPED.replace(f"> /exit{CURSOR}", f"> keep {CURSOR}/exit"), False),
                                (TYPED.replace(f"> /exit{CURSOR}", f"> \u65e5\u672c\u8a9e\u6f22\u5b57{CURSOR}/exit"), False),
                                (TYPED.replace(f"> /exit{CURSOR}", f"> /exit\n{CURSOR}"), False),
                                (TYPED.replace(f"> /exit{CURSOR}", f"> 12345{CURSOR}\n  /exit"), False)):
            with self.subTest(second=second):
                shutil.rmtree(self.proc.root, ignore_errors=True)
                error, sent, _ = self.close(EMPTY, second)
                self.assertRegex(str(error), "Enter was not sent")
                self.assertEqual(sent, [["-l", "/exit"]] + ([["BSpace"] * 5] if cleared else []))

    def test_close_sends_no_enter_once_another_agy_or_turn_holds_the_window(self):
        def turn_started(*_):
            with patch("sys.stdout", new_callable=io.StringIO):
                agy_lane.hook(io.StringIO(json.dumps({"hookEventName": "PreInvocation", "conversationId": SID})))

        real, reads = agy_lane.screen, []

        def screen(pane):
            reads.append(pane)
            if len(reads) == 2:  # a turn starts while /exit is typed
                turn_started()
            return real(pane)

        with patch.object(agy_lane, "screen", side_effect=screen):
            error, sent, _ = self.close(EMPTY, TYPED)
        self.assertRegex(str(error), "Enter was not sent")
        self.assertEqual(sent, [["-l", "/exit"], ["BSpace"] * 5])
        shutil.rmtree(self.proc.root)
        lanes, real_lane = [], agy_lane.tmux_lane

        def switched(target):
            lanes.append(target)
            if len(lanes) == 2:
                raise Refusal(f"window @20 runs agy conversation {OTHER}, not {SID}; nothing was typed")
            return real_lane(target)

        with patch.object(agy_lane, "tmux_lane", side_effect=switched):
            error, sent, _ = self.close(EMPTY, TYPED)
        self.assertRegex(str(error), "Enter was not sent")
        self.assertEqual(sent, [["-l", "/exit"]], "no key goes into a window that runs another conversation")

    def test_close_sends_nothing_more_once_the_pane_is_gone(self):
        lanes, real_lane = [], agy_lane.tmux_lane
        unfinished = TYPED.replace("esc to cancel", "? for shortcuts")

        def gone(target):
            lanes.append(target)
            return None if len(lanes) == 2 else real_lane(target)

        with patch.object(agy_lane, "tmux_lane", side_effect=gone):
            error, sent, _ = self.close(EMPTY, unfinished)
        self.assertRegex(str(error), "Enter was not sent")
        self.assertEqual(sent, [["-l", "/exit"]])
        shutil.rmtree(self.proc.root)

        def keys(pane, *words):
            if words[-1] != "/exit":  # the pane went between the last read and the erase
                raise subprocess.CalledProcessError(1, ["tmux", "send-keys"])

        with patch.object(agy_lane, "keys", side_effect=keys) as typed:
            error, _, _ = self.close(EMPTY, unfinished)
        self.assertRegex(str(error), "Enter was not sent")
        self.assertEqual([call.args[1:] for call in typed.call_args_list], [("-l", "/exit"), ("BSpace",) * 5])

    def test_close_waits_out_a_zombie_agy(self):
        def keys(command, **_):
            if command[-1] == "Enter":
                self.zombie(80)

        self.agy(80)
        self.proc.add(os.getpid(), "python3", 80)
        with patch("sys.stdout", new_callable=io.StringIO):
            agy_lane.hook(io.StringIO(json.dumps({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True})))
        clock = iter(range(0, 100, 5))
        with self.tmux(self.lane(), EMPTY, TYPED), patch.object(agy_lane.subprocess, "run", side_effect=keys), \
                patch.object(agy_lane.time, "sleep"), patch.object(agy_lane.time, "monotonic", side_effect=lambda: next(clock)), \
                patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(agy_lane.tmux_close(SID), 0)


class Typing(Tmux):
    """A message or a first prompt pasted into an idle agy lane, and the look before its Enter."""

    def shown(self, text, cursor_at=None):
        """agy's box showing text as typed, wrapped by the caller with \\n; the cursor after it."""
        rows = text.split("\n")
        body = "\n  ".join(rows)
        if cursor_at is None:
            body += CURSOR
        else:
            body = body[:cursor_at] + CURSOR + body[cursor_at:]
        return f"reply\n{RULE}\n> {body}\n{RULE}\n                auto · low\n"

    def idle_agy(self):
        self.agy(80)
        self.proc.add(os.getpid(), "python3", 80)
        with patch("sys.stdout", new_callable=io.StringIO):
            agy_lane.hook(io.StringIO(json.dumps({"hookEventName": "Stop", "conversationId": SID, "fullyIdle": True})))

    def typed(self, run, *screens, during=None):
        """run() against an idle agy lane: its result or refusal, what was pasted and every key sent."""
        self.idle_agy()
        pasted, sent = [], []
        with self.tmux(self.lane(), *screens), \
                patch.object(agy_lane, "paste", side_effect=lambda pane, text: pasted.append(text)), \
                patch.object(agy_lane, "keys", side_effect=lambda pane, *words: sent.append(words)), \
                patch.object(agy_lane.time, "sleep", side_effect=during):
            try:
                result = run()
            except Refusal as error:
                result = error
        return result, pasted, sent

    def test_enter_follows_only_while_agy_still_holds_the_conversation(self):
        def lock_lost(_):  # agy drops the conversation's presence lock while the text is in its box
            (self.proc.root / "80/fd/3").unlink(missing_ok=True)

        result, pasted, sent = self.typed(lambda: agy_lane.tmux_send(SID, "hello there"),
                                          EMPTY, self.shown("hello there"), during=lock_lost)
        self.assertIsInstance(result, Refusal)
        self.assertRegex(str(result), "Enter was not sent")
        self.assertEqual((pasted, sent), (["hello there"], []))

    def test_spaces_inside_the_text_must_read_back_and_only_wrapping_is_ignored(self):
        for text, box in (("a b c", "abc"), ("a  b", "a b"), ("ab", "a b"), ("hello there", "hello the")):
            with self.subTest(text=text, box=box):
                shutil.rmtree(self.proc.root, ignore_errors=True)
                result, _, sent = self.typed(lambda: agy_lane.tmux_send(SID, text), EMPTY, self.shown(box))
                self.assertIsInstance(result, Refusal)
                self.assertEqual(sent, [])
        long = "hello there and a long draft that wraps"
        for text, box in ((long, "hello there and a long\ndraft that wraps"),  # agy wraps at a space
                          ("abcdefgh", "abcd\nefgh"),  # mid-word
                          ("line one\nline two", "line one\nline two"),
                          ("brief ✓ " + "word " * 3, "brief ✓ word word\nword")):
            with self.subTest(text=text, box=box):
                shutil.rmtree(self.proc.root, ignore_errors=True)
                result, _, sent = self.typed(lambda: agy_lane.tmux_send(SID, text), EMPTY, self.shown(box))
                self.assertEqual(result, {"session": SID, "window": "@20", "submitted": True})
                self.assertEqual(sent, [("Enter",)])

    def test_trailing_whitespace_is_not_typed(self):
        # A prompt file's last line break and a trailing space: agy's cursor would stand after them.
        for text in ("first ✓\n", "brief ✓ " + "word " * 3, "a b \n\n"):
            with self.subTest(text=text):
                shutil.rmtree(self.proc.root, ignore_errors=True)
                result, pasted, sent = self.typed(lambda: agy_lane.tmux_send(SID, text), EMPTY, self.shown(text.rstrip()))
                self.assertEqual(result, {"session": SID, "window": "@20", "submitted": True})
                self.assertEqual((pasted, sent), ([text.rstrip()], [("Enter",)]))

    def test_enter_needs_the_cursor_right_after_the_text(self):
        for box, cursor_at in (("hello there", 5), ("hello there", 0), ("brief ✓ x", 6)):
            with self.subTest(box=box, cursor_at=cursor_at):
                shutil.rmtree(self.proc.root, ignore_errors=True)
                result, _, sent = self.typed(lambda: agy_lane.tmux_send(SID, box), EMPTY, self.shown(box, cursor_at))
                self.assertIsInstance(result, Refusal)
                self.assertEqual(sent, [])

    def brief(self, expect=f"80:8000:{SID}", text="first ✓"):
        out = io.StringIO()
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(text.encode()))), patch("sys.stdout", out):
            code = agy_lane.main(["tmux", "brief", "@20", "5", "--expect", expect])
        return code, out.getvalue()

    def test_the_first_prompt_goes_only_to_the_agy_and_conversation_the_start_saw(self):
        result, pasted, sent = self.typed(self.brief, EMPTY, self.shown("first ✓"))
        self.assertEqual(result[0], 0)
        self.assertEqual(json.loads(result[1]), {"session": SID, "window": "@20", "submitted": True})
        self.assertEqual((pasted, sent), (["first ✓"], [("Enter",)]))
        for expect in ("80:7999:" + SID, "81:8000:" + SID, f"80:8000:{OTHER}"):
            with self.subTest(expect=expect):
                shutil.rmtree(self.proc.root, ignore_errors=True)
                result, pasted, sent = self.typed(lambda: self.brief(expect), EMPTY, self.shown("first ✓"))
                self.assertIsInstance(result, Refusal)
                self.assertEqual((pasted, sent), ([], []))

    def test_a_first_prompt_whose_agy_was_replaced_or_lost_its_conversation_is_not_entered(self):
        def replaced(_):  # another agy on the same pid while the prompt is in the box
            shutil.rmtree(self.proc.root / "80")
            self.proc.add(80, "agy", 1, exe="/home/u/.local/bin/agy", argv=("agy",), cwd=str(self.base),
                          fds=[f"{self.cli}/presence/{SID}.lock"], start=9999)

        def lock_lost(_):
            (self.proc.root / "80/fd/3").unlink(missing_ok=True)

        for during in (replaced, lock_lost):
            with self.subTest(during=during.__name__):
                shutil.rmtree(self.proc.root, ignore_errors=True)
                result, pasted, sent = self.typed(self.brief, EMPTY, self.shown("first ✓"), during=during)
                self.assertIsInstance(result, Refusal)
                self.assertEqual((pasted, sent), (["first ✓"], []))
        shutil.rmtree(self.proc.root, ignore_errors=True)
        self.agy(80, session=None)  # the conversation is gone before the prompt is typed
        with self.tmux(self.lane(), EMPTY), patch.object(agy_lane, "paste") as paste, \
                patch.object(agy_lane.time, "sleep"), self.assertRaises(Refusal):
            self.brief()
        paste.assert_not_called()

    def servers(self, text='{"mcpServers": {"hub": {"command": "x"}, "off": {"command": "x", "disabled": true}}}'):
        config = self.home / ".gemini/config/mcp_config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(text)

    def listed(self, server, at):
        """agy's schema file of a server, as written at this second."""
        path = self.cli / "mcp" / server / "tool.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        os.utime(path, (at, at))

    def test_mcp_tools_are_listed_once_every_server_has_a_file_newer_than_the_agy(self):
        began = agy_lane.born(8000)
        self.assertEqual(began, 1796000000 + 8000 / os.sysconf("SC_CLK_TCK"))
        self.assertTrue(agy_lane.mcp_ready(8000), "no config names a server")
        self.servers()
        self.assertEqual(agy_lane.mcp_servers(), ["hub"])
        self.assertFalse(agy_lane.mcp_ready(8000), "a server without a schema folder")
        self.listed("hub", began - 60)
        self.assertFalse(agy_lane.mcp_ready(8000), "the files of an earlier agy")
        self.listed("off", began + 5)
        self.assertFalse(agy_lane.mcp_ready(8000), "another server's files")
        self.listed("hub", began + 4)
        self.assertTrue(agy_lane.mcp_ready(8000))
        for broken in ("not json", "[]", '{"mcpServers": []}'):
            with self.subTest(config=broken):
                self.servers(broken)
                self.assertEqual(agy_lane.mcp_servers(), [])
                self.assertTrue(agy_lane.mcp_ready(8000))
        self.servers()
        self.listed("hub", began - 60)
        (self.proc.root / "stat").unlink()
        self.assertTrue(agy_lane.mcp_ready(8000), "no boot time to compare with: the prompt is not held back")

    def test_the_first_prompt_waits_at_the_empty_box_until_agy_has_listed_its_mcp_tools(self):
        began = agy_lane.born(8000)
        self.servers()
        self.listed("hub", began - 60)
        looks = []

        def connects(_):  # the hub's tools arrive while the brief waits
            looks.append(1)
            if len(looks) == 3:
                self.listed("hub", began + 4)

        with patch.object(agy_lane, "MCP_WAIT", 600):
            result, pasted, sent = self.typed(self.brief, EMPTY, EMPTY, EMPTY, EMPTY, self.shown("first ✓"),
                                              during=connects)
        self.assertEqual(result[0], 0, result)
        self.assertEqual((pasted, sent), (["first ✓"], [("Enter",)]))
        self.assertGreaterEqual(len(looks), 3, "it looked again until the tools were listed")

    def test_a_server_that_stays_down_holds_the_first_prompt_back_only_for_its_limit(self):
        self.servers()
        self.listed("hub", agy_lane.born(8000) - 60)
        waits = []
        clock = iter(range(0, 5000, 5))
        with patch.object(agy_lane, "MCP_WAIT", 12), \
                patch.object(agy_lane.time, "monotonic", side_effect=lambda: next(clock)):
            # Looks at 10 s and 15 s find no tools; the one at 20 s is past the limit set at 5 s.
            result, pasted, sent = self.typed(self.brief, EMPTY, EMPTY, EMPTY, self.shown("first ✓"),
                                              during=waits.append)
        self.assertEqual(result[0], 0, result)
        self.assertEqual((pasted, sent), (["first ✓"], [("Enter",)]))
        self.assertGreaterEqual(len(waits), 2, "it waited before typing")

    def test_a_slash_command_is_never_a_first_prompt(self):
        result, pasted, sent = self.typed(lambda: self.brief(text="/compact"), EMPTY)
        self.assertIsInstance(result, Refusal)
        self.assertRegex(str(result), "slash command")
        self.assertEqual((pasted, sent), ([], []))

    def test_a_brief_without_the_process_it_is_for_is_a_usage_error(self):
        with patch("sys.stderr", new_callable=io.StringIO), patch("sys.stdin", io.StringIO("go")), \
                patch.object(agy_lane, "tmux", side_effect=AssertionError("no tmux for a usage error")):
            for words in (["tmux", "brief", "@20", "5"], ["tmux", "brief", "@20", "5", "--expect", "80:8000"],
                          ["tmux", "brief", "@20", "5", "--expect", "x:8000:" + SID],
                          ["tmux", "brief", "@20", "5", "--expect", "80:8000:not-a-uuid"]):
                with self.subTest(words=words):
                    self.assertEqual(agy_lane.main(words), 2)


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

    def test_a_lane_gets_the_lane_path_folders_after_its_own_path(self):
        option = self.home / ".config/flakelab/agy-lane.json"
        option.parent.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {"PATH": "/usr/bin:/tools/bin"}):
            self.assertEqual(agy_lane.clean_env("/work")["PATH"], "/usr/bin:/tools/bin", "no option, no change")
            # After the lane's own PATH, as Claude Code adds its plugins' bin folders; none twice.
            option.write_text('{"path": ["/tools/bin", "/plugin/bin", "", 7]}')
            self.assertEqual(agy_lane.clean_env("/work")["PATH"], "/usr/bin:/tools/bin:/plugin/bin")
            self.assertFalse(agy_lane.remote_control(), "a path alone turns Remote Control on nowhere")
            option.write_text('{"remoteControl": true, "path": "/plugin/bin"}')
            self.assertEqual(agy_lane.clean_env("/work")["PATH"], "/usr/bin:/tools/bin", "a path that is no list")
            self.assertTrue(agy_lane.remote_control())

    def test_the_managed_agy_launcher_beats_a_session_hosts_native_binary(self):
        launcher = self.home / ".local/share/flakelab/agy/bin"
        launcher.mkdir(parents=True)
        (launcher / "agy").touch(mode=0o755)
        native = self.home / ".local/bin"
        with patch.dict(os.environ, {"PATH": f"{native}:{launcher}:/bin"}):
            self.assertEqual(agy_lane.clean_env("/work")["PATH"], f"{launcher}:{native}:/bin")
        self.assertEqual(agy_lane.lane_path(None), f"{launcher}:{os.defpath}")

    def test_a_lane_whose_caller_has_no_path_keeps_the_default_search_path(self):
        option = self.home / ".config/flakelab/agy-lane.json"
        option.parent.mkdir(parents=True, exist_ok=True)
        without = {key: value for key, value in os.environ.items() if key != "PATH"}
        with patch.dict(os.environ, without, clear=True):
            # PATH="" would make the lane's folder the only place agy is looked up in.
            # Asserted on the value alone: a failure message must never print the environment.
            self.assertIsNone(agy_lane.clean_env("/work").get("PATH"))
            option.write_text('{"path": ["/plugin/bin"]}')
            self.assertEqual(agy_lane.clean_env("/work")["PATH"], os.defpath + os.pathsep + "/plugin/bin")


if __name__ == "__main__":
    unittest.main()
