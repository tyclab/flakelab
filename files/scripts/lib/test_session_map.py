"""Caller recording and the session map's join, against a fake /proc, save and Herdr core."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import agy_lane
import session_map as sm

LEAD = "6f1c0d2e-1111-4a2b-8c3d-000000000001"  # a Claude lead in Windows Terminal
LANE = "6f1c0d2e-2222-4a2b-8c3d-000000000002"  # its Claude lane in Herdr
WORKER = "01a23f64-6401-70f0-ae4f-43991e55abd7"  # a Codex worker of the lane
GONE = "6f1c0d2e-3333-4a2b-8c3d-000000000003"  # a lead that has exited
AGY = "0f1a7316-b4c8-4ae4-a724-884beade03d4"


class FakeProc:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "stat").write_text("cpu 1 2 3\nbtime 1796000000\n")

    def add(self, pid, comm, ppid, exe="/usr/bin/" + "x", argv=(), cwd="/work", fds=(), start=None):
        base = self.root / str(pid)
        (base / "fd").mkdir(parents=True)
        (base / "comm").write_text(comm + "\n")
        fields = ["S", str(ppid)] + ["0"] * 17 + [str(start if start is not None else pid * 100), "0", "0"]
        (base / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n")
        os.symlink(exe, base / "exe")
        os.symlink(cwd, base / "cwd")
        (base / "cmdline").write_text("\0".join(argv or [exe]) + "\0")
        for number, target in enumerate(fds, 3):
            os.symlink(target, base / "fd" / str(number))


class Caller(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.proc = FakeProc(self.base / "proc")
        self.home = self.base / "home"
        self.runtime = self.base / "run"
        self.runtime.mkdir()
        env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.runtime)})
        env.start()
        self.addCleanup(env.stop)
        (self.home / ".claude/sessions").mkdir(parents=True)

    def procs(self):
        return sm.Procs(self.proc.root)

    def test_nearest_claude_ancestor_and_its_shell_variable_name_the_caller(self):
        self.proc.add(10, "2.1.340", 1, exe="/home/u/.local/share/claude/versions/2.1.340")
        self.proc.add(20, "zsh", 10)
        self.proc.add(30, "python3", 20)
        herdr = {"CLAUDE_CODE_SESSION_ID": LEAD, "HC_TERMINAL_ID": "t5", "FLAKELAB_SESSIONS_BACKEND": "herdr"}
        found = sm.caller(herdr, 30, self.procs(), self.home)
        self.assertEqual(found, {"tool": "claude", "session": LEAD, "pid": 10, "start": 1000, "terminal": "t5"})
        # A shell that outlived Herdr keeps its terminal's id: on the tmux host it names nothing.
        found = sm.caller({**herdr, "FLAKELAB_SESSIONS_BACKEND": "tmux"}, 30, self.procs(), self.home)
        self.assertIsNone(found["terminal"])

    def test_claude_without_the_variable_falls_back_to_its_registry(self):
        self.proc.add(10, "claude", 1, exe="/nix/store/x-claude/bin/claude")
        self.proc.add(30, "python3", 10)
        (self.home / ".claude/sessions/10.json").write_text(json.dumps({"pid": 10, "sessionId": LEAD}))
        self.assertEqual(sm.caller({}, 30, self.procs(), self.home)["session"], LEAD)

    def test_a_codex_shell_inside_a_claude_shell_is_codex_with_its_own_thread(self):
        self.proc.add(10, "claude", 1, exe="/bin/claude")
        self.proc.add(40, "codex", 10, exe="/home/u/.codex/bin/codex (deleted)")
        self.proc.add(50, "bash", 40)
        found = sm.caller({"CLAUDE_CODE_SESSION_ID": LEAD, "CODEX_THREAD_ID": WORKER}, 50, self.procs(), self.home)
        self.assertEqual((found["tool"], found["session"], found["pid"]), ("codex", WORKER, 40))

    def test_agy_is_named_by_the_conversation_variable_it_sets(self):
        self.proc.add(60, "agy", 1, exe="/home/u/.local/bin/agy")
        self.proc.add(61, "sh", 60)
        found = sm.caller({"ANTIGRAVITY_CONVERSATION_ID": AGY}, 61, self.procs(), self.home)
        self.assertEqual((found["tool"], found["session"], found["pid"]), ("agy", AGY, 60))

    def test_a_running_agy_is_named_by_its_presence_lock_not_its_crash_log(self):
        # agy 1.5.28 holds presence/<id>.lock open, its database only at times, and a crash log
        # named by another uuid; a resumed one has --conversation=<id> in its argv.
        cli = "/home/u/.gemini/antigravity-cli"
        self.proc.add(60, "agy", 1, exe="/home/u/.local/bin/agy", argv=["agy", f"--conversation={AGY}"],
                      fds=[f"{cli}/presence/{AGY}.lock", f"{cli}/crashes/crash_60_{LEAD}.log"])
        self.proc.add(61, "agy", 1, exe="/home/u/.local/bin/agy", argv=["agy", "mcp", "list"])
        found = sm.agent_processes(self.procs(), self.home)
        self.assertEqual([(item["pid"], item["session"]) for item in found], [(60, AGY)])

    def test_without_an_agent_ancestor_only_one_unambiguous_variable_counts(self):
        self.proc.add(30, "python3", 1)
        self.assertIsNone(sm.caller({}, 30, self.procs(), self.home))
        self.assertIsNone(sm.caller({"CLAUDE_CODE_SESSION_ID": LEAD, "CODEX_THREAD_ID": WORKER}, 30, self.procs(), self.home))
        self.assertIsNone(sm.caller({"CLAUDE_CODE_SESSION_ID": "not-an-id"}, 30, self.procs(), self.home))
        found = sm.caller({"CODEX_THREAD_ID": WORKER}, 30, self.procs(), self.home)
        self.assertEqual((found["tool"], found["session"], found["pid"], found["start"]), ("codex", WORKER, None, None))

    def test_a_lying_parent_chain_ends(self):
        self.proc.add(70, "a", 71)
        self.proc.add(71, "b", 70)
        self.assertIsNone(sm.caller({}, 70, self.procs(), self.home))


class Build(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.proc = FakeProc(self.base / "proc")
        self.home = self.base / "home"
        self.runtime = self.base / "run"
        self.runtime.mkdir()
        env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.runtime)})
        env.start()
        self.addCleanup(env.stop)
        (self.home / ".claude/sessions").mkdir(parents=True)
        # The lead: Claude in a WSL shell that Windows opened (Relay), outside Herdr and tmux.
        self.proc.add(900, "SessionLeader", 1)
        self.proc.add(901, "Relay(902)", 900)
        self.proc.add(902, "zsh", 901)
        self.proc.add(903, "2.1.340", 902, exe="/home/u/.local/share/claude/versions/2.1.340", cwd="/lead")
        (self.home / ".claude/sessions/903.json").write_text(json.dumps(
            {"pid": 903, "sessionId": LEAD, "name": "release-lead", "status": "busy"}))
        # Herdr's core runs the lane's launcher (pid 500) with Claude under it, and the worker's.
        self.proc.add(400, "herdr-core", 1)
        self.proc.add(500, "python3.13", 400)
        self.proc.add(501, "2.1.340", 500, exe="/home/u/.local/share/claude/versions/2.1.340")
        (self.home / ".claude/sessions/501.json").write_text(json.dumps(
            {"pid": 501, "sessionId": LANE, "name": "derived-name", "status": "idle"}))
        self.proc.add(600, "python3.13", 400)
        self.proc.add(601, "codex", 600, exe="/x/codex (deleted)",
                      argv=["/x/codex", "--remote", "unix:///s", "resume", WORKER, "--model", "m"])
        # Codex's shared server hosts many conversations: infrastructure, never a node.
        self.proc.add(700, "codex", 1, exe="/x/codex", argv=["/x/codex", "app-server", "daemon"])
        self.proc.add(701, "codex", 700, exe="/x/codex", argv=["/x/codex", "app-server", "--listen"],
                      fds=[f"/home/u/.codex/sessions/rollout-2026-12-09T01-00-00-{WORKER}.jsonl"])
        # agy in a tmux window, holding its conversation open.
        self.proc.add(800, "zsh", 1)
        self.proc.add(801, "agy", 800, exe="/home/u/.local/bin/agy",
                      fds=[f"/home/u/.gemini/antigravity-cli/presence/{AGY}.lock"])
        cache = self.home / ".gemini/antigravity-cli/cache"
        cache.mkdir(parents=True)
        (cache / "conversation_metadata.json").write_text(json.dumps(
            {"conversations": {AGY: {"summary": {"ID": AGY, "Title": "Port the lamp test"}}}}))
        self.rows = {
            "lane-key": {"key": "lane-key", "session": LANE, "tool": "claude", "name": "lane-a", "open": True,
                         "terminal": "t78", "parent": None, "parent_key": None, "created": 1796700000.4,
                         "caller": {"tool": "claude", "session": LEAD, "pid": 903, "start": 90300, "terminal": None},
                         "messages": {f"claude:{LEAD}": {"tool": "claude", "session": LEAD, "pid": 903,
                                                         "count": 3, "steer": 1, "last": 1796700100}}},
            "worker-key": {"key": "worker-key", "session": WORKER, "tool": "codex", "name": "worker-b",
                           "open": True, "terminal": "t79", "parent": LANE, "parent_key": "lane-key"},
            "orphan-key": {"key": "orphan-key", "session": "6f1c0d2e-4444-4a2b-8c3d-000000000004", "tool": "claude",
                           "name": "orphan", "open": True, "terminal": None,
                           "caller": {"tool": "claude", "session": GONE, "pid": 4, "start": 1}},
            "closed-key": {"key": "closed-key", "session": GONE, "tool": "claude", "name": "old", "open": False},
        }
        self.terminals = [
            {"address": "t78", "state": "live", "pid": 500, "parent": None, "created_ms": 1796700000000,
             "labels": {"flakelab.record": "lane-key", "where": "Agents / lane-a"},
             "status": {"app": "claude-code", "state": "working", "msg": "reading"},
             "records": {"a1": {"app": "claude-code", "state": "working", "title": "Compare mods"}}},
            {"address": "t79", "state": "live", "pid": 600, "parent": "t78",
             "labels": {"flakelab.record": "worker-key"}, "status": {"app": "codex", "state": "error"}},
            {"address": "t80", "state": "live", "pid": 650, "parent": "t78", "name": "menu-agent",
             "labels": {}, "status": {"app": "claude-code", "state": "blocked"}},
            {"address": "t81", "state": "live", "pid": 660, "labels": {}, "status": None},  # a plain shell
            {"address": "t82", "state": "finished", "pid": 670, "labels": {}, "status": {"app": "codex", "state": "done"}},
        ]
        self.panes = {800: {"session": "agents", "window": "agy-lamps", "mark": "", "caller": None}}

    def build(self):
        return sm.build(self.rows, self.terminals, sm.Procs(self.proc.root), self.home, self.panes, now=1796700200)

    def test_every_session_is_one_node_with_its_host(self):
        result = self.build()
        nodes = {node["id"]: node for node in result["nodes"]}
        self.assertEqual(set(nodes), {f"claude:{LEAD}", f"claude:{LANE}", f"codex:{WORKER}", "herdr:t80",
                                      f"agy:{AGY}", "claude:6f1c0d2e-4444-4a2b-8c3d-000000000004", f"claude:{GONE}"})
        lead = nodes[f"claude:{LEAD}"]
        self.assertEqual((lead["host"], lead["status"], lead["name"], lead["pid"], lead["cwd"]),
                         ({"kind": "windows"}, "working", "release-lead", 903, "/lead"))
        lane = nodes[f"claude:{LANE}"]
        self.assertEqual((lane["host"]["terminal"], lane["status"], lane["name"], lane["pid"], lane["record"]),
                         ("t78", "working", "lane-a", 501, "lane-key"), "Herdr's status and the saved name win")
        self.assertEqual(lane["helpers"], [{"id": "a1", "title": "Compare mods", "status": "working"}])
        worker = nodes[f"codex:{WORKER}"]
        self.assertEqual((worker["host"]["terminal"], worker["status"], worker["pid"]), ("t79", "error", 601))
        agy = nodes[f"agy:{AGY}"]
        self.assertEqual((agy["host"], agy["name"], agy["status"]),
                         ({"kind": "tmux", "session": "agents", "window": "agy-lamps"},
                          "Port the lamp test", "unknown"))
        self.assertEqual(nodes["herdr:t80"]["tool"], "claude")
        self.assertEqual((nodes[f"claude:{GONE}"]["status"], nodes[f"claude:{GONE}"]["running"]), ("ended", False))
        self.assertEqual(nodes["claude:6f1c0d2e-4444-4a2b-8c3d-000000000004"]["status"], "saved")
        for node in nodes.values():
            self.assertFalse({"caller", "messages", "parent_record", "parent_terminal", "start"} & set(node))

    def test_edges_name_who_started_and_who_messaged_which(self):
        edges = self.build()["edges"]
        started = {(edge["from"], edge["to"]) for edge in edges if edge["kind"] == "started"}
        self.assertEqual(started, {
            (f"claude:{LEAD}", f"claude:{LANE}"),  # the recorded caller, outside Herdr
            (f"claude:{LANE}", f"codex:{WORKER}"),  # the saved parent record
            (f"claude:{LANE}", "herdr:t80"),  # Herdr's terminal parent
            (f"claude:{GONE}", "claude:6f1c0d2e-4444-4a2b-8c3d-000000000004"),  # a caller that exited
        })
        message = next(edge for edge in edges if edge["kind"] == "message")
        self.assertEqual((message["from"], message["to"], message["count"], message["steer"]),
                         (f"claude:{LEAD}", f"claude:{LANE}", 3, 1))

    def test_an_agent_the_lanes_agent_runs_is_its_own_node_under_the_lane(self):
        nested = "6f1c0d2e-5555-4a2b-8c3d-000000000005"
        self.proc.add(502, "2.1.340", 501, exe="/home/u/.local/share/claude/versions/2.1.340", start=1)
        (self.home / ".claude/sessions/502.json").write_text(json.dumps({"pid": 502, "sessionId": nested}))
        result = self.build()
        nodes = {node["id"]: node for node in result["nodes"]}
        self.assertEqual((nodes[f"claude:{nested}"]["host"]["terminal"], nodes[f"claude:{nested}"]["pid"]), ("t78", 502))
        self.assertEqual((nodes[f"claude:{LANE}"]["pid"], nodes[f"claude:{LANE}"]["session"]), (501, LANE))
        started = {(e["from"], e["to"]) for e in result["edges"] if e["kind"] == "started"}
        self.assertIn((f"claude:{LANE}", f"claude:{nested}"), started)
        # The lane's own process instance still matches a caller recorded by pid alone.
        self.rows["worker-key"]["caller"] = {"tool": "claude", "session": None, "pid": 501, "start": 50100}
        started = {(e["from"], e["to"]) for e in self.build()["edges"] if e["kind"] == "started"}
        self.assertIn((f"claude:{LANE}", f"codex:{WORKER}"), started)

    def test_a_caller_is_matched_by_process_instance_when_its_session_is_unknown(self):
        self.rows["lane-key"]["caller"] = {"tool": "codex", "session": None, "pid": 903, "start": 90300}
        started = {(e["from"], e["to"]) for e in self.build()["edges"] if e["kind"] == "started"}
        self.assertIn((f"claude:{LEAD}", f"claude:{LANE}"), started)
        self.rows["lane-key"]["caller"]["start"] = 5  # the pid was reused by another process
        started = {(e["from"], e["to"]) for e in self.build()["edges"] if e["kind"] == "started"}
        self.assertIn(("pid:903:5", f"claude:{LANE}"), started)

    def test_two_records_naming_each_other_draw_no_loop(self):
        self.rows["lane-key"]["caller"] = None
        self.rows["lane-key"]["parent_key"] = "worker-key"
        started = [(e["from"], e["to"]) for e in self.build()["edges"] if e["kind"] == "started"]
        self.assertEqual(len([e for e in started if e in {(f"claude:{LANE}", f"codex:{WORKER}"),
                                                          (f"codex:{WORKER}", f"claude:{LANE}")}]), 1)

    def test_without_herdr_or_a_save_the_processes_still_show(self):
        result = sm.build({}, [], sm.Procs(self.proc.root), self.home, {}, now=0)
        nodes = {node["id"]: node for node in result["nodes"]}
        self.assertEqual(nodes[f"claude:{LANE}"]["host"], {"kind": "terminal"})
        self.assertEqual(nodes[f"codex:{WORKER}"]["status"], "unknown")
        self.assertEqual(result["edges"], [])

    def test_a_tmux_window_carries_its_starter_and_the_messages_it_got(self):
        sent = {"tool": "claude", "session": LEAD, "pid": 903, "start": 90300}
        panes = {800: {"session": "agents", "window": "agy-lamps", "mark": f"agy:{AGY}", "caller": sent,
                       "messages": {f"claude:{LEAD}": {**sent, "count": 3, "steer": 0, "last": 1796700100}}}}
        result = sm.build({}, [], sm.Procs(self.proc.root), self.home, panes, now=0)
        nodes = {node["id"]: node for node in result["nodes"]}
        self.assertEqual(nodes[f"agy:{AGY}"]["host"], {"kind": "tmux", "session": "agents", "window": "agy-lamps"})
        self.assertIn({"from": f"claude:{LEAD}", "to": f"agy:{AGY}", "kind": "started"}, result["edges"])
        self.assertIn({"from": f"claude:{LEAD}", "to": f"agy:{AGY}", "kind": "message", "count": 3, "steer": 0,
                       "last": 1796700100}, result["edges"])
        self.assertNotIn("messages", nodes[f"agy:{AGY}"], "the ledger is an edge, never node content")

    def test_an_agent_that_is_the_pane_process_itself_keeps_its_window_starter_and_messages(self):
        # A Claude window's pane execs the launcher, which execs Claude: the pane pid is Claude's own.
        own = "6f1c0d2e-6666-4a2b-8c3d-000000000006"
        self.proc.add(810, "2.1.340", 1, exe="/home/u/.local/share/claude/versions/2.1.340")
        (self.home / ".claude/sessions/810.json").write_text(json.dumps({"pid": 810, "sessionId": own}))
        sent = {"tool": "claude", "session": LEAD, "pid": 903, "start": 90300}
        panes = {810: {"session": "agents", "window": "claude-own", "mark": f"claude:{own}", "caller": sent,
                       "messages": {f"claude:{LEAD}": {**sent, "count": 2, "steer": 1, "last": 5}}}}
        result = sm.build({}, [], sm.Procs(self.proc.root), self.home, panes, now=0)
        nodes = {node["id"]: node for node in result["nodes"]}
        self.assertEqual(nodes[f"claude:{own}"]["host"], {"kind": "tmux", "session": "agents", "window": "claude-own"})
        self.assertIn({"from": f"claude:{LEAD}", "to": f"claude:{own}", "kind": "started"}, result["edges"])
        self.assertIn({"from": f"claude:{LEAD}", "to": f"claude:{own}", "kind": "message", "count": 2, "steer": 1,
                       "last": 5}, result["edges"])

    def test_a_window_s_starter_and_messages_belong_only_to_the_conversation_its_mark_names(self):
        sent = {"tool": "claude", "session": LEAD, "pid": 903, "start": 90300}
        ledger = {f"claude:{LEAD}": {**sent, "count": 3, "steer": 0, "last": 7}}
        a, b, nested = ("6f1c0d2e-7777-4a2b-8c3d-00000000000a", "6f1c0d2e-7777-4a2b-8c3d-00000000000b",
                        "6f1c0d2e-7777-4a2b-8c3d-00000000000c")
        claude = "/home/u/.local/share/claude/versions/2.1.340"
        # A window marked for B whose pane runs Claude A: A shows in it, but B's starter and messages are not A's.
        self.proc.add(820, "zsh", 1)
        self.proc.add(821, "2.1.340", 820, exe=claude)
        (self.home / ".claude/sessions/821.json").write_text(json.dumps({"pid": 821, "sessionId": a}))
        # A window marked for A2 whose Claude ran a nested Claude: the nested one is not the lane.
        self.proc.add(825, "2.1.340", 1, exe=claude)
        (self.home / ".claude/sessions/825.json").write_text(json.dumps({"pid": 825, "sessionId": b}))
        self.proc.add(826, "2.1.340", 825, exe=claude)
        (self.home / ".claude/sessions/826.json").write_text(json.dumps({"pid": 826, "sessionId": nested}))
        # An agy window not yet named (agy:): its own agy is the lane, an agy that agy ran is not.
        cli = "/home/u/.gemini/antigravity-cli/presence"
        first, second = "0f1a7316-b4c8-4ae4-a724-8800000000e1", "0f1a7316-b4c8-4ae4-a724-8800000000e2"
        self.proc.add(830, "zsh", 1)
        self.proc.add(831, "agy", 830, exe="/home/u/.local/bin/agy", fds=[f"{cli}/{first}.lock"])
        self.proc.add(832, "agy", 831, exe="/home/u/.local/bin/agy", fds=[f"{cli}/{second}.lock"])
        # A Codex window: the client of the shared server holds no rollout; its mark names what it shows.
        shown = "01a23f64-6401-70f0-ae4f-4399100000c1"
        self.proc.add(840, "zsh", 1)
        self.proc.add(841, "codex", 840, exe="/x/codex", argv=["/x/codex", "--remote", "unix:///s"])
        panes = {820: {"session": "agents", "window": "w-b", "mark": f"claude:{b}", "caller": sent, "messages": ledger},
                 825: {"session": "agents", "window": "w-b2", "mark": f"claude:{b}", "caller": sent, "messages": ledger},
                 830: {"session": "agents", "window": "w-agy", "mark": "agy:", "caller": sent, "messages": ledger},
                 840: {"session": "agents", "window": "w-codex", "mark": shown, "caller": sent, "messages": ledger}}
        result = sm.build({}, [], sm.Procs(self.proc.root), self.home, panes, now=0)
        nodes = {node["id"]: node for node in result["nodes"]}
        into = {(edge["to"], edge["kind"]) for edge in result["edges"] if edge["from"] == f"claude:{LEAD}"}
        self.assertEqual(nodes[f"claude:{a}"]["host"]["window"], "w-b", "A still runs in that window")
        self.assertEqual(into, {(f"claude:{b}", "started"), (f"claude:{b}", "message"),
                                (f"agy:{first}", "started"), (f"agy:{first}", "message"),
                                (f"codex:{shown}", "started"), (f"codex:{shown}", "message")})
        self.assertEqual(nodes[f"codex:{shown}"]["pid"], 841)
        started = {(edge["from"], edge["to"]) for edge in result["edges"] if edge["kind"] == "started"}
        self.assertIn((f"claude:{b}", f"claude:{nested}"), started, "the nested Claude hangs under its parent")
        self.assertIn((f"agy:{first}", f"agy:{second}"), started)

    def test_grouped_views_never_replace_the_agents_session_s_own_pane_row(self):
        def row(session):
            return "\x1f".join(["800", session, "agy-lamps", f"agy:{AGY}", "", ""])
        for lines in ([row("agents"), row("agents-@3-41")], [row("agents-@3-41"), row("agents"), row("agents-@3-42")]):
            def run(*args, lines=lines, **kwargs):
                return SimpleNamespace(returncode=0, stdout="\n".join(lines) + "\n")
            with self.subTest(lines=lines), patch.object(sm.shutil, "which", return_value="/bin/tmux"):
                self.assertEqual(sm.tmux_panes(run)[800]["session"], "agents")

    def test_a_caller_or_ledger_entry_that_is_no_object_is_passed_over(self):
        line = "\x1f".join(["800", "agents", "agy-lamps", f"agy:{AGY}", "5", json.dumps({"x": 3, "y": [1]})])

        def run(*args, **kwargs):
            return SimpleNamespace(returncode=0, stdout=line + "\n")
        with patch.object(sm.shutil, "which", return_value="/bin/tmux"):
            panes = sm.tmux_panes(run)
        self.rows["lane-key"]["messages"] = {"z": "text", f"claude:{LEAD}": {"tool": "claude", "session": LEAD,
                                                                             "pid": [9], "count": 1}}
        self.rows["orphan-key"]["caller"] = 7
        result = sm.build(self.rows, self.terminals, sm.Procs(self.proc.root), self.home, panes, now=0)
        nodes = {node["id"]: node for node in result["nodes"]}
        self.assertEqual(nodes[f"agy:{AGY}"]["host"]["window"], "agy-lamps")
        self.assertIn({"from": f"claude:{LEAD}", "to": f"claude:{LANE}", "kind": "message", "count": 1, "steer": 0,
                       "last": None}, result["edges"])

    def test_a_claude_of_a_custom_profile_is_named_by_that_profile_s_registry(self):
        custom = self.base / "custom-profile/sessions"
        custom.mkdir(parents=True)
        own = "6f1c0d2e-8888-4a2b-8c3d-000000000008"
        self.proc.add(860, "2.1.340", 1, exe="/home/u/.local/share/claude/versions/2.1.340")
        self.proc.add(861, "python3", 860)
        (custom / "860.json").write_text(json.dumps({"pid": 860, "sessionId": own, "name": "custom", "status": "idle",
                                                     "procStart": 86000}))
        # A stale row a recycled pid left in another registry does not name this process.
        (self.home / ".claude/sessions/861.json").write_text(json.dumps({"pid": 861, "sessionId": LEAD,
                                                                         "procStart": 1}))
        import claude_inbox
        with patch.object(claude_inbox, "registry_dirs", return_value=[self.home / ".claude/sessions", custom]):
            found = {item["pid"]: item for item in sm.agent_processes(sm.Procs(self.proc.root), self.home)}
            self.assertEqual((found[860]["session"], found[860]["name"], found[860]["status"]), (own, "custom", "idle"))
            self.assertEqual(sm.caller({}, 861, sm.Procs(self.proc.root), self.home)["session"], own)
            self.assertEqual(sm.claude_registry(861, self.home, sm.Procs(self.proc.root)), {})

    def test_the_tmux_host_reads_no_herdr_save_or_core(self):
        for backend in ("tmux", None):
            with self.subTest(backend=backend), patch.dict(os.environ, {"FLAKELAB_SESSIONS_BACKEND": backend or ""}), \
                    patch.object(sm, "store_file", side_effect=AssertionError("the Herdr save was named")), \
                    patch.object(sm, "herdr_terminals", side_effect=AssertionError("the Herdr core was asked")):
                self.assertEqual(sm.herdr_host(), ({}, None, [], "off"))
        with patch.dict(os.environ, {"FLAKELAB_SESSIONS_BACKEND": "herdr"}), \
                patch.object(sm, "store_file", return_value=None), \
                patch.object(sm, "herdr_terminals", return_value=([], "absent")) as asked:
            self.assertEqual(sm.herdr_host(), ({}, None, [], "absent"))
            asked.assert_called_once()

    def test_sources_fail_soft_and_the_save_is_only_read(self):
        save = self.base / "save.json"
        self.assertEqual(sm.read_store(save), ({}, None))
        save.write_text(json.dumps({"version": 1, "sessions": self.rows}))
        before = save.stat().st_mtime_ns, save.read_bytes()
        self.assertEqual(sm.read_store(save)[0], self.rows)
        self.assertEqual((save.stat().st_mtime_ns, save.read_bytes()), before)
        self.assertFalse(any(p.name.endswith((".lock", ".new")) for p in self.base.iterdir()))
        save.write_text("{broken")
        self.assertIn("unreadable", sm.read_store(save)[1])

        def refused():
            raise OSError("no core")
        terminals, state = sm.herdr_terminals(refused)
        self.assertEqual((terminals, state.startswith("unreachable")), ([], True))

    def test_tmux_marks_are_parsed_and_a_missing_server_is_empty(self):
        ledger = {f"claude:{LEAD}": {"tool": "claude", "session": LEAD, "count": 2, "steer": 1, "last": 5}}
        line = "\x1f".join(["800", "agents", "agy-lamps", "", json.dumps({"tool": "claude", "session": LEAD}),
                            json.dumps(ledger)])
        older = "\x1f".join(["801", "agents", "old", "", ""])  # a window from before the ledger
        run = lambda *a, **k: SimpleNamespace(returncode=0, stdout=line + "\n" + older + "\nbad\n")  # noqa: E731
        with patch.object(sm.shutil, "which", return_value="/bin/tmux"):
            panes = sm.tmux_panes(run)
            self.assertEqual(panes, {800: {"session": "agents", "window": "agy-lamps", "mark": "",
                                           "caller": {"tool": "claude", "session": LEAD}, "messages": ledger},
                                     801: {"session": "agents", "window": "old", "mark": "", "caller": None,
                                           "messages": {}}})
            self.assertEqual(sm.tmux_panes(lambda *a, **k: SimpleNamespace(returncode=1, stdout="")), {})

    def test_agy_status_reads_agy_lane_hook_state_for_matching_process(self):
        agy_lane.record(AGY, 801, 80100, "working", "PreInvocation")
        found = {item["pid"]: item for item in sm.agent_processes(sm.Procs(self.proc.root), self.home)}
        self.assertEqual(found[801]["status"], "working")
        nodes = {node["id"]: node for node in self.build()["nodes"]}
        self.assertEqual(nodes[f"agy:{AGY}"]["status"], "working")

        agy_lane.record(AGY, 801, 80100, "idle", "Stop", "NO_TOOL_CALL")
        nodes = {node["id"]: node for node in self.build()["nodes"]}
        self.assertEqual(nodes[f"agy:{AGY}"]["status"], "idle")

        # Hook state from another process instance does not apply; an unnamed agy without a terminal stays unknown.
        agy_lane.state_file(AGY, 801, 80100).unlink()
        agy_lane.record(AGY, 801, 99999, "working", "PreInvocation")
        self.proc.add(802, "agy", 1, exe="/home/u/.local/bin/agy")
        nodes = {node["id"]: node for node in self.build()["nodes"]}
        self.assertEqual(nodes[f"agy:{AGY}"]["status"], "unknown")
        self.assertEqual(nodes["pid:802:80200"]["status"], "unknown")

    def test_agy_status_in_herdr_uses_herdr_state(self):
        sid = "0f1a7316-b4c8-4ae4-a724-884beade03d5"
        self.proc.add(850, "python3.13", 400)
        self.proc.add(851, "agy", 850, exe="/home/u/.local/bin/agy",
                      fds=[f"/home/u/.gemini/antigravity-cli/presence/{sid}.lock"])
        term = {"address": "t85", "state": "live", "pid": 850, "labels": {}, "status": None}
        self.terminals.append(term)
        status_of = lambda: {node["id"]: node["status"] for node in self.build()["nodes"]}  # noqa: E731

        self.assertEqual(status_of()[f"agy:{sid}"], "unknown")
        term["status"] = {"state": "blocked", "kind": "permission"}
        self.assertEqual(status_of()[f"agy:{sid}"], "blocked")
        term["status"] = {"state": "blocked"}
        self.assertEqual(status_of()[f"agy:{sid}"], "blocked")
        term["status"] = {"app": "antigravity", "state": "idle"}
        self.assertEqual(status_of()["herdr:t85"], "idle")
        agy_lane.record(sid, 851, 85100, "working", "PreInvocation")
        term["status"] = {"app": "antigravity", "state": "done"}
        self.assertEqual(status_of()["herdr:t85"], "working")


if __name__ == "__main__":
    unittest.main()
