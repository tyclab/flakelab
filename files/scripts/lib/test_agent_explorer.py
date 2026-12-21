#!/usr/bin/env python3
"""Tests for files/scripts/lib/agent_explorer.py on a synthetic fixture tree."""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
TOOL = TESTS / "agent_explorer.py"
WEB = TESTS.parent.parent / "config/web"
_spec = importlib.util.spec_from_file_location("agent_explorer", TOOL)
be = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(be)

T0 = 1796900000000
MIN = 60000
GENERATED = 1796929393
TEMPLATE = ('<!DOCTYPE html><html><head><title>t</title></head><body>'
            '<script id="agents-data" type="application/json" data-api="/api/agents"></script>'
            '<script src="/agents.js"></script></body></html>\n')
APP_JS = 'const DATA = JSON.parse(document.getElementById("agents-data").textContent);\n'

SID_W = "11111111-aaaa-4aaa-8aaa-111111111111"
SID_A = "22222222-bbbb-4bbb-8bbb-222222222222"
SID_N = "33333333-cccc-4ccc-8ccc-333333333333"
SECRET_DESC = "Rotate ghp_abcdefghijklmnop token=hunter2hunter2 </script><b>&x \u2028y\u2029z"
NO_LEAK = "SECRET PROMPT should not leak"


def A(n):
    """A realistic agent id."""
    return "a%016x" % n


# workflow agents
WA1B, WA1R, WA1V1, WA1V2, WA2B, WA3B, WA3R = A(0x101), A(0x102), A(0x103), A(0x104), A(0x105), A(0x106), A(0x107)
WB1B, WE1B, WG1B, WG2B, WG3B, WD1B, WD2B = A(0x108), A(0x109), A(0x10a), A(0x10b), A(0x10c), A(0x10d), A(0x10e)
WFCHILD = A(0x10f)
# other agents of session W
BG_DONE, BG_RUN, RES_LIVE, RES_GONE, RES_DONE = A(0x201), A(0x202), A(0x203), A(0x204), A(0x205)
FINISHED, STOPPED, STOPPED2, FG, FG_CHILD = A(0x206), A(0x207), A(0x208), A(0x209), A(0x20a)
SKILL, WT, REPOC, SECRET = A(0x20b), A(0x20c), A(0x20d), A(0x20e)
# session A
AA1, AA2, AA3, AA4 = A(0x301), A(0x302), A(0x303), A(0x304)

_counter = [0]


def tid():
    _counter[0] += 1
    return "toolu_%04d" % _counter[0]


def iso(ms):
    dt = datetime.fromtimestamp(ms // 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + ".%03dZ" % (ms % 1000)


def rec_user(ts, block=None, tur=None, text="go"):
    d = {"parentUuid": "p", "isSidechain": False, "type": "user",
         "message": {"role": "user", "content": [block] if block else [{"type": "text", "text": text}]},
         "timestamp": iso(ts)}
    if tur is not None:
        d["toolUseResult"] = tur
    return d


def rec_tool(ts, tool_id, name, inp):
    return {"parentUuid": "p", "isSidechain": False, "type": "assistant",
            "message": {"role": "assistant",
                        "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": inp}]},
            "timestamp": iso(ts)}


def rec_result(ts, tool_id, tur=None, is_error=None):
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}
    if is_error is not None:
        block["is_error"] = is_error
    return rec_user(ts, block, tur)


def call(ts, name, inp, tur=None, tool_id=None, is_error=None):
    tool_id = tool_id or tid()
    return [rec_tool(ts, tool_id, name, inp), rec_result(ts + 10, tool_id, tur, is_error)]


def rec_note(ts, sid, task_id, tool_use_id=None, status=None, op="enqueue"):
    parts = ["<task-notification>", "<task-id>%s</task-id>" % task_id]
    if tool_use_id:
        parts.append("<tool-use-id>%s</tool-use-id>" % tool_use_id)
    if status:
        parts.append("<status>%s</status>" % status)
    parts += ["<summary>done</summary>", "<result>%s <status>failed</status></result>" % NO_LEAK,
              "</task-notification>"]
    return {"type": "queue-operation", "operation": op, "timestamp": iso(ts), "sessionId": sid,
            "content": "\n".join(parts)}


def rec_blob(sid, blocks):
    return {"type": "api-request-blob", "sessionId": sid, "hash": "h",
            "message": {"role": "assistant", "content": blocks}}


def edit(ts, path, tool="Edit"):
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    return call(ts, tool, {key: path, "old_string": "a", "new_string": "b"})


def wf_json(run_id, task_id, lane, wt, branch, base, status, start, phases, agents):
    prog = [{"type": "workflow_phase", "index": i + 1, "title": t} for i, t in enumerate(phases)]
    for i, (agent_id, label, phase, state, summary, st) in enumerate(agents):
        prog.append({"type": "workflow_agent", "index": i + 1, "label": label, "phaseIndex": phases.index(phase) + 1,
                     "phaseTitle": phase, "agentId": agent_id, "model": "claude-opus-5-5", "state": state,
                     "startedAt": st, "queuedAt": st, "attempt": 1, "lastProgressAt": st + 1000,
                     "tokens": 1000 + i, "toolCalls": 5, "durationMs": 1000, "lastToolSummary": summary,
                     "promptPreview": NO_LEAK, "resultPreview": NO_LEAK})
    d = {"runId": run_id, "taskId": task_id, "workflowName": "build-lane", "status": status, "startTime": start,
         "durationMs": 5 * MIN, "phases": [{"title": t} for t in phases],
         "args": {"lane": lane, "worktree": wt, "branch": branch, "base": base},
         "workflowProgress": prog, "script": NO_LEAK, "result": {"text": NO_LEAK}, "summary": NO_LEAK}
    if status == "killed":
        d["error"] = "Error: Workflow aborted"
    return d


def wf_meta(label, phase):
    return {"agentType": "workflow-subagent", "isBuiltIn": True, "description": label, "workflowPhase": phase,
            "spawnDepth": 1, "requestShape": "foreground", "model": "claude-opus-5-5", "inWorkflowRun": True}


def bg_meta(desc, tool_use, **extra):
    d = {"agentType": "general-purpose", "isBuiltIn": True, "description": desc, "toolUseId": tool_use,
         "spawnDepth": 1, "requestShape": "background", "model": "claude-opus-5-5"}
    d.update(extra)
    return d


class Fixture:
    def __init__(self, root):
        self.root = Path(root)
        self.home = self.root / "home"
        self.claude = self.root / "claude"
        h = str(self.home)
        self.h = h
        self.wt_alpha = h + "/git/worktrees/repoA/feat/alpha"
        self.wt_beta = h + "/git/worktrees/repoA/fix/beta"
        self.wt_gamma = h + "/git/worktrees/repoX/feat/gamma"
        self.wt_eps = h + "/git/worktrees/repoX/feat/eps"
        self.wt_delta = h + "/git/worktrees/repoX/feat/delta"
        self.wt_agent = h + "/git/grp/repoC/.claude/worktrees/agent-" + WT

    # -------------------------------------------------------------- writers
    def write(self, path, text):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def jsonl(self, path, records, partial=None):
        text = "".join(json.dumps(r, separators=(",", ":"), ensure_ascii=False) + "\n" for r in records)
        if partial is not None:
            text += json.dumps(partial, separators=(",", ":"))  # no trailing newline
        self.write(path, text)

    def jsonf(self, path, obj):
        self.write(path, json.dumps(obj))

    def agent(self, sdir, agent_id, meta, records, run=None, partial=None):
        base = sdir / "subagents" / ("workflows/" + run if run else "")
        self.jsonf(base / ("agent-%s.meta.json" % agent_id), meta)
        self.jsonl(base / ("agent-%s.jsonl" % agent_id), records, partial)

    # -------------------------------------------------------------- the tree
    def build(self):
        self.session_w()
        self.session_a()
        self.write_map()

    def session_w(self):
        h, sid = self.h, SID_W
        proj = self.claude / "-fake-lanes-demo"
        sdir = proj / sid
        tu = {k: tid() for k in ("bg1", "bgr", "rl", "rg", "rtd", "fin", "st", "st2", "fg", "wt", "rc", "sec")}
        self.tu = tu
        stop_ms = T0 + 110 * MIN

        # finished runs
        self.jsonf(sdir / "workflows/wf_a1.json", wf_json(
            "wf_a1", "tA1", "alpha", self.wt_alpha, "feat/alpha", "origin/main", "completed", T0 + 10 * MIN,
            ["Build", "Review", "Verify"],
            [(WA1B, "build:alpha", "Build", "done", "committed", T0 + 10 * MIN),
             (WA1R, "review:alpha", "Review", "done", "Review of alpha", T0 + 20 * MIN),
             (WA1V1, "verify:alpha:F1", "Verify", "done", "CONFIRMED", T0 + 30 * MIN),
             (WA1V2, "verify:alpha:F2", "Verify", "done", "REFUTED", T0 + 30 * MIN + 5)]))
        self.jsonf(sdir / "workflows/wf_a2.json", wf_json(
            "wf_a2", "tA2", "alpha", self.wt_alpha, "feat/alpha", "origin/main", "killed", T0 + 40 * MIN,
            ["Build", "Review", "Verify"], [(WA2B, "build:alpha", "Build", "progress", "editing", T0 + 40 * MIN)]))
        self.jsonf(sdir / "workflows/wf_b1.json", wf_json(
            "wf_b1", "tB1", "beta", self.wt_beta, "fix/beta", "origin/feat/alpha", "completed", T0 + 45 * MIN,
            ["Build"], [(WB1B, "build:beta", "Build", "done", "committed", T0 + 45 * MIN)]))
        self.jsonf(sdir / "workflows/wf_e1.json", wf_json(
            "wf_e1", "tE1", "eps", self.wt_eps, "feat/eps", "origin/feat/alpha", "completed", T0 + 5 * MIN,
            ["Build"], [(WE1B, "build:eps", "Build", "done", "committed", T0 + 5 * MIN)]))
        self.jsonf(sdir / "workflows/wf_g1.json", wf_json(
            "wf_g1", "tG1", "gamma", self.wt_gamma, "feat/gamma", "feat/external-x", "completed", T0 + 60 * MIN,
            ["Build"], [(WG1B, "build:gamma", "Build", "done", "committed", T0 + 60 * MIN)]))
        self.jsonf(sdir / "workflows/wf_g3.json", wf_json(
            "wf_g3", "tG3", "gamma", self.wt_gamma, "feat/gamma", "origin/feat/gamma", "completed", T0 + 80 * MIN,
            ["Build"], [(WG3B, "build:gamma", "Build", "done", "committed", T0 + 80 * MIN)]))
        # a partial wf json is ignored, not fatal
        self.write(sdir / "workflows/wf_zz.json", '{"runId": "wf_zz", "status": "comp')

        wf_runs = {"wf_a1": [(WA1B, "build:alpha", "Build"), (WA1R, "review:alpha", "Review"),
                             (WA1V1, "verify:alpha:F1", "Verify"), (WA1V2, "verify:alpha:F2", "Verify")],
                   "wf_a2": [(WA2B, "build:alpha", "Build")], "wf_b1": [(WB1B, "build:beta", "Build")],
                   "wf_e1": [(WE1B, "build:eps", "Build")], "wf_g1": [(WG1B, "build:gamma", "Build")],
                   "wf_g3": [(WG3B, "build:gamma", "Build")],
                   "wf_a3": [(WA3B, "build:alpha", "Build"), (WA3R, "review:alpha", "Review")],
                   "wf_g2": [(WG2B, "build:gamma", "Build")], "wf_d1": [(WD1B, "build:delta", "Build")],
                   "wf_d2": [(WD2B, "build:delta", "Build")]}
        starts = {WA3B: T0 + 50 * MIN, WA3R: T0 + 55 * MIN, WG2B: T0 + 70 * MIN, WD1B: T0 + 90 * MIN,
                  WD2B: T0 + 95 * MIN}
        edits_by_agent = {
            WA1B: edit(T0 + 11 * MIN, self.wt_alpha + "/src/app.py") +
            edit(T0 + 12 * MIN, self.wt_alpha + "/README.md", "Write"),
            WA3B: edit(T0 + 51 * MIN, self.wt_alpha + "/README.md"),
            WB1B: edit(T0 + 46 * MIN, self.wt_beta + "/src/app.py"),
        }
        for run, members in sorted(wf_runs.items()):
            for agent_id, label, phase in members:
                st = starts.get(agent_id, T0)
                self.agent(sdir, agent_id, wf_meta(label, phase),
                           [rec_user(st, text=NO_LEAK)] + edits_by_agent.get(agent_id, []) +
                           [rec_tool(st + 2000, tid(), "Bash", {"command": "true"})], run=run)
        # journals of the runs without json
        journal = {
            "wf_a3": [{"type": "launched"},
                      {"type": "started", "key": "k1", "agentId": WA3B, "label": "build:alpha", "phase": "Build"},
                      {"type": "result", "key": "k1", "agentId": WA3B, "result": NO_LEAK},
                      {"type": "started", "key": "k2", "agentId": WA3R, "label": "review:alpha", "phase": "Review"}],
            "wf_g2": [{"type": "launched"},
                      {"type": "started", "key": "k3", "agentId": WG2B, "label": "build:gamma", "phase": "Build"}],
            "wf_d1": [{"type": "launched"},
                      {"type": "started", "key": "k4", "agentId": WD1B, "label": "build:delta", "phase": "Build"},
                      {"type": "result", "key": "k4", "agentId": WD1B, "result": NO_LEAK}],
            "wf_d2": [{"type": "launched"},
                      {"type": "started", "key": "k5", "agentId": WD2B, "label": "build:delta", "phase": "Build"}],
        }
        for run, recs in journal.items():
            self.jsonl(sdir / "subagents/workflows" / run / "journal.jsonl", recs)
        # depth-2 child of a workflow agent: flat in subagents/, edits through the run worktree
        self.agent(sdir, WFCHILD, {"agentType": "general-purpose", "parentAgentId": WA1B, "spawnDepth": 2,
                                   "requestShape": "foreground", "inWorkflowRun": True},
                   [rec_user(T0 + 13 * MIN)] + edit(T0 + 14 * MIN, self.wt_alpha + "/src/app.py"))

        # other agents
        lanes_demo = h + "/git/worktrees/_lanes/demo"
        self.agent(sdir, BG_DONE, bg_meta("Fix alpha findings", tu["bg1"]),
                   [rec_user(T0 + 100 * MIN)] +
                   edit(T0 + 101 * MIN, h + "/git/grp/repoB/nb.ipynb", "NotebookEdit") +
                   edit(T0 + 102 * MIN, "/tmp/shared.txt") +
                   edit(T0 + 103 * MIN, h + "/work/scratchpad/notes.md"))
        self.agent(sdir, BG_RUN, bg_meta("Watch CI", tu["bgr"]), [rec_user(T0 + 100 * MIN)])
        self.agent(sdir, RES_LIVE, bg_meta("Resumable live", tu["rl"], finished=True), [rec_user(T0 + 100 * MIN)])
        self.agent(sdir, RES_GONE, bg_meta("Resumable gone", tu["rg"], finished=True), [rec_user(T0 + 100 * MIN)])
        self.agent(sdir, RES_DONE, bg_meta("Resumed then done", tu["rtd"]), [rec_user(T0 + 100 * MIN)])
        t1, t2 = tid(), tid()
        self.agent(sdir, FINISHED, bg_meta("Notes writer", tu["fin"], finished=True), [
            rec_user(T0 + 104 * MIN),
            rec_tool(T0 + 104 * MIN + 1, t1, "Edit", {"file_path": lanes_demo + "/notes.md"}),
            rec_tool(T0 + 104 * MIN + 1, t1, "Edit", {"file_path": lanes_demo + "/notes.md"}),  # repeated record
            rec_result(T0 + 104 * MIN + 2, t1),                      # is_error absent = false
            rec_tool(T0 + 104 * MIN + 3, t2, "Bash", {"command": "false"}),
            rec_result(T0 + 104 * MIN + 4, t2, is_error=True),
            rec_result(T0 + 104 * MIN + 5, t2, is_error=True),        # duplicate result
            rec_blob(SID_W, [{"type": "tool_use", "id": t2, "name": "Bash", "input": {}},
                             {"type": "tool_use", "id": "toolu_blob_only", "name": "Edit",
                              "input": {"file_path": lanes_demo + "/blob-only.md"}},
                             {"type": "tool_result", "tool_use_id": "toolu_blob_only", "is_error": True}]),
            {"type": "data-flow-records", "v": 1, "sessionId": SID_W, "records": []},
        ])
        self.agent(sdir, STOPPED, bg_meta("Build tidy fix", tu["st"]),
                   [rec_user(T0 + 100 * MIN)] + edit(T0 + 101 * MIN, h + "/git/worktrees/chore/tidy/x.txt"))
        self.agent(sdir, STOPPED2, bg_meta("build  tidy FIX", tu["st2"], finished=True),
                   [rec_user(stop_ms + MIN)] + edit(stop_ms + 2 * MIN, h + "/git/worktrees/chore/tidy/x.txt"))
        self.agent(sdir, FG, dict(bg_meta("Check docs", tu["fg"]), requestShape="foreground"),
                   [rec_user(T0 + 120 * MIN)] +
                   edit(T0 + 121 * MIN, h + "/git/worktrees/repoB/somebranch/nb.ipynb") +
                   edit(T0 + 122 * MIN, "/tmp/shared.txt") +
                   edit(T0 + 123 * MIN, h + "/work/scratchpad/notes.md") +
                   call(T0 + 124 * MIN, "SendMessage", {"to": "main", "message": "hi"},
                        {"success": True, "message": "Message queued for the main conversation's next turn."}))
        self.agent(sdir, FG_CHILD, {"agentType": "Explore", "parentAgentId": FG, "spawnDepth": 2,
                                    "requestShape": "foreground"}, [rec_user(T0 + 125 * MIN)])
        self.agent(sdir, SKILL, {"agentType": "general-purpose", "spawnDepth": 1, "requestShape": "foreground"},
                   [rec_user(T0 + 130 * MIN)])
        self.agent(sdir, WT, bg_meta("Worktree agent", tu["wt"], finished=True, worktreePath=self.wt_agent),
                   [rec_user(T0 + 131 * MIN)] + edit(T0 + 132 * MIN, self.wt_agent + "/lib/m.py"))
        self.agent(sdir, REPOC, bg_meta("RepoC agent", tu["rc"], finished=True),
                   [rec_user(T0 + 133 * MIN)] + edit(T0 + 134 * MIN, h + "/git/grp/repoC/lib/m.py") +
                   edit(T0 + 135 * MIN, h + "/git/grp/repoA/src/app.py") +
                   edit(T0 + 136 * MIN, h + "/other/thing.txt") +
                   edit(T0 + 137 * MIN, h + "/other/partial.txt"))
        self.agent(sdir, SECRET, bg_meta(SECRET_DESC, tu["sec"], finished=True),
                   [rec_user(T0 + 138 * MIN)] + edit(T0 + 139 * MIN, h + "/other/thing.txt"),
                   partial=rec_tool(T0 + 140 * MIN, tid(), "Edit", {"file_path": h + "/other/partial.txt"}))

        # parent transcript
        sm_rl, sm_rg, sm_rtd = tid(), tid(), tid()
        recs = [rec_user(T0, text=NO_LEAK)]
        recs += edit(T0 + 1 * MIN, lanes_demo + "/notes.md") + edit(T0 + 2 * MIN, lanes_demo + "/notes.md", "Write")
        recs += call(T0 + 3 * MIN, "Agent", {"description": "Fix alpha findings", "prompt": NO_LEAK,
                                             "run_in_background": True},
                     {"status": "async_launched", "agentId": BG_DONE, "isAsync": True}, tool_id=tu["bg1"])
        for run, task, lane, wt, branch, base, at in (
                ("wf_a3", "tRunning", "alpha", self.wt_alpha, "feat/alpha", "main", T0 + 50 * MIN),
                ("wf_g2", "tStopped", "gamma", self.wt_gamma, "feat/gamma", "6db70c265", T0 + 70 * MIN),
                ("wf_d1", "tD1", "delta", self.wt_delta, "feat/delta", "origin/main", T0 + 90 * MIN),
                ("wf_d2", "tD2", "delta", self.wt_delta, "feat/delta", "origin/main", T0 + 95 * MIN)):
            recs += call(at - 10, "Workflow", {"script": NO_LEAK,
                                               "args": {"lane": lane, "worktree": wt, "branch": branch, "base": base}},
                         {"status": "async_launched", "taskId": task, "taskType": "local_workflow",
                          "workflowName": "build-lane", "runId": run, "summary": NO_LEAK})
        recs += call(T0 + 75 * MIN, "TaskStop", {"task_id": "tStopped"},
                     {"message": "Successfully stopped task: tStopped", "task_id": "tStopped",
                      "task_type": "local_workflow"})
        recs += [
            rec_note(T0 + 105 * MIN, sid, BG_DONE, tu["bg1"], "completed"),                 # G1
            rec_note(T0 + 105 * MIN, sid, "bShell1", "toolu_bash1", "completed"),          # Bash: ignored
            rec_note(T0 + 105 * MIN, sid, BG_RUN),                                          # Monitor: no status
            rec_note(T0 + 105 * MIN, sid, BG_RUN, tu["bgr"], "completed", op="remove"),    # remove: ignored
            rec_note(T0 + 106 * MIN, sid, RES_LIVE, tu["rl"], "completed"),
            rec_note(T0 + 106 * MIN, sid, RES_GONE, tu["rg"], "completed"),
            rec_note(T0 + 106 * MIN, sid, RES_DONE, None, "completed"),                     # joined by task-id
        ]
        recs += call(T0 + 107 * MIN, "SendMessage", {"to": RES_LIVE, "message": "more"},
                     {"success": True, "message": "Resuming", "resumedAgentId": RES_LIVE}, tool_id=sm_rl)
        recs += call(T0 + 107 * MIN, "SendMessage", {"to": RES_GONE, "message": "more"},
                     {"success": True, "message": "Resuming", "revivedAgentId": RES_GONE}, tool_id=sm_rg)
        recs += call(T0 + 107 * MIN, "SendMessage", {"to": RES_DONE, "message": "more"},
                     {"success": True, "message": "Resuming", "resumedAgentId": RES_DONE}, tool_id=sm_rtd)
        recs += [rec_note(T0 + 108 * MIN, sid, RES_DONE, tu["rtd"], "completed")]
        for _ in range(2):
            recs += call(T0 + 108 * MIN, "SendMessage", {"to": BG_RUN, "message": "x"},
                         {"success": True, "message": "Message queued for delivery"})
        recs += call(T0 + 108 * MIN, "SendMessage", {"to": FINISHED, "message": "x"},
                     {"success": False, "message": "No agent named it is reachable."})
        recs += call(T0 + 108 * MIN, "SendMessage", {"to": "other-session", "message": "x"},
                     {"success": True, "message": "sent"})
        recs += call(stop_ms, "TaskStop", {"task_id": STOPPED},
                     {"message": "Successfully stopped task", "task_id": STOPPED, "task_type": "local_agent"})
        recs += call(stop_ms, "TaskStop", {"task_id": BG_RUN},
                     {"message": "Successfully stopped task", "task_id": BG_RUN, "task_type": "local_bash"})
        recs += call(stop_ms, "TaskStop", {"task_id": "tD2"},
                     {"message": "Successfully stopped task", "task_id": "tD2", "task_type": "local_bash"})
        recs += call(T0 + 120 * MIN, "Agent", {"description": "Check docs", "prompt": NO_LEAK},
                     {"status": "completed", "agentId": FG}, tool_id=tu["fg"])
        recs += call(T0 + 130 * MIN, "Skill", {"skill": "skills:demo"},
                     {"success": True, "commandName": "skills:demo", "status": "forked", "agentId": SKILL,
                      "result": NO_LEAK})
        recs += [
            {"type": "pr-link", "sessionId": sid, "prNumber": 12, "prUrl": "https://gitlab.com/grp/repoA/-/merge_requests/12",
             "prRepository": "grp/repoA", "timestamp": iso(T0)},
            {"type": "pr-link", "sessionId": sid, "prNumber": 12, "prUrl": "https://gitlab.com/grp/repoA/-/merge_requests/12",
             "prRepository": "grp/repoA", "timestamp": iso(T0 + 1)},
            {"type": "pr-link", "sessionId": sid, "prNumber": 3, "prUrl": "https://gitlab.com/grp/repoB/-/merge_requests/3",
             "prRepository": "grp/repoB", "timestamp": iso(T0 + 2)},
            rec_blob(sid, [{"type": "tool_use", "id": "toolu_parent_blob", "name": "Edit",
                            "input": {"file_path": lanes_demo + "/blob-only.md"}}]),
            {"type": "data-flow-records", "v": 1, "sessionId": sid, "records": []},
        ]
        self.jsonl(proj / (sid + ".jsonl"), recs)

    def session_a(self):
        h, sid = self.h, SID_A
        proj = self.claude / "-fake-git"
        sdir = proj / sid
        app = h + "/git/grp/repoA/src/app.py"
        self.agent(sdir, AA1, bg_meta("Background without evidence", tid()),
                   [rec_user(T0 + 1 * MIN)] + edit(T0 + 2 * MIN, app))
        self.agent(sdir, AA2, dict(bg_meta("Foreground without result", tid()), requestShape="foreground"),
                   [rec_user(T0 + 3 * MIN)] + edit(T0 + 4 * MIN, app, "Write"))
        self.agent(sdir, AA3, bg_meta("Finished parent", tid(), finished=True), [rec_user(T0 + 5 * MIN)])
        self.agent(sdir, AA4, {"agentType": "general-purpose", "parentAgentId": AA3, "spawnDepth": 2,
                               "requestShape": "foreground"}, [rec_user(T0 + 6 * MIN)])
        self.jsonl(proj / (sid + ".jsonl"), [rec_user(T0)])

    def map_data(self, w_running=True, w_helpers="default", w_state=None):
        h = self.h
        data = {
            "version": 1, "generated": GENERATED,
            "nodes": [
                {"id": "pid:1:2", "tool": "codex", "session": None, "name": "codex sk-ant-api03-abcdef",
                 "status": "unknown", "running": True, "host": {"kind": "windows"}, "cwd": h, "started": GENERATED},
                {"id": "claude:" + SID_W, "tool": "claude", "session": SID_W, "name": "demo-build",
                 "status": "working" if w_running else "ended", "running": w_running,
                 "cwd": h + "/git/worktrees/_lanes/demo", "started": GENERATED - 3600,
                 "model": "claude-opus-5-5",
                 "helpers": [{"id": "tRunning", "title": "w", "status": "working"},
                             {"id": "tStopped", "title": "w", "status": "working"},
                             {"id": BG_RUN, "title": "a", "status": "working"},
                             {"id": RES_LIVE, "title": "a", "status": "working"}]},
                {"id": "claude:" + SID_A, "tool": "claude", "session": SID_A, "name": "agents-only",
                 "status": "saved", "running": False, "cwd": h + "/git", "started": GENERATED - 7200,
                 "helpers": [{"id": AA1, "title": "a", "status": "working"}]},
                {"id": "claude:" + SID_N, "tool": "claude", "session": SID_N, "name": "no-transcript",
                 "status": "ended", "running": False, "host": None},
                {"id": "agy:agyconv", "tool": "agy", "session": "agyconv", "name": "agy --conversation=agyconv",
                 "status": "working", "running": True, "cwd": h, "started": GENERATED - 60},
            ],
            "edges": [
                {"from": "claude:" + SID_W, "to": "claude:" + SID_A, "kind": "started"},
                {"from": "agy:agyconv", "to": "claude:" + SID_W, "kind": "message", "count": 3, "steer": 1,
                 "last": GENERATED - 30},
                {"from": "agy:agyconv", "to": "claude:gone", "kind": "message", "count": 1, "steer": 0, "last": 1},
            ],
        }
        w = data["nodes"][1]
        if w_state is not None:
            w["status"] = w_state
        if w_helpers is None:
            del w["helpers"]
        elif w_helpers != "default":
            w["helpers"] = w_helpers
        return data

    def write_map(self):
        self.map_file = self.root / "map.json"
        self.jsonf(self.map_file, self.map_data())
        self.template = self.root / "template.html"
        self.write(self.template, TEMPLATE)
        self.app_js = self.root / "app.js"
        self.write(self.app_js, APP_JS)


def extract_payload(html):
    m = re.search(r'<script id="agents-data" type="application/json">(.*?)</script>', html, re.S)
    return m.group(1)


class ExplorerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix=".fixture-", dir=str(TESTS))  # not under /tmp: /tmp paths are skipped
        cls.fx = Fixture(cls.tmp)
        cls.fx.build()
        cls.data = be.build_data(cls.fx.map_data(), cls.fx.claude, cls.fx.home)
        cls.html = be.render_html(cls.data, TEMPLATE, APP_JS)
        cls.W = next(s for s in cls.data["sessions"] if s["sid"] == SID_W)
        cls.AS = next(s for s in cls.data["sessions"] if s["sid"] == SID_A)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -------------------------------------------------------------- lookups
    def agent(self, agent_id, session=None):
        s = session or self.W
        return next(n for n in s["nodes"] if n["type"] == "agent" and n["agent_id"] == agent_id)

    def run_node(self, run_id):
        return next(n for n in self.W["nodes"] if n["type"] == "run" and n["run_id"] == run_id)

    def lane(self, key):
        return next(n for n in self.W["nodes"] if n["type"] == "lane" and n["label"] == key)

    def edges(self, kind, session=None):
        s = session or self.W
        return {(e["from"], e["to"]) for e in s["edges"] if e["kind"] == kind}

    def run_cli(self, out, *extra, seed="0"):
        env = dict(os.environ, HOME=str(self.fx.home), PYTHONHASHSEED=seed, PYTHONDONTWRITEBYTECODE="1")
        cmd = [sys.executable, str(TOOL), "--map-file", str(self.fx.map_file), "--claude-dir", str(self.fx.claude),
               "--template", str(self.fx.template), "--app-js", str(self.fx.app_js), "--out", str(out)] + list(extra)
        return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)

    # -------------------------------------------------------------- determinism
    def test_byte_identical_in_process(self):
        again = be.render_html(be.build_data(self.fx.map_data(), self.fx.claude, self.fx.home), TEMPLATE, APP_JS)
        self.assertEqual(hashlib.sha256(again.encode()).hexdigest(), hashlib.sha256(self.html.encode()).hexdigest())

    def test_byte_identical_across_hash_seeds(self):
        digests = []
        for seed in ("1", "2"):
            out = Path(self.tmp) / ("seed%s/out.html" % seed)
            proc = self.run_cli(out, "--now", "2026-12-10T19:00:00Z", seed=seed)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            digests.append(hashlib.sha256(out.read_bytes()).hexdigest())
        self.assertEqual(digests[0], digests[1])

    def test_now_default_and_override(self):
        self.assertEqual(self.data["generated_ms"], GENERATED * 1000)
        d = be.build_data(self.fx.map_data(), self.fx.claude, self.fx.home, now_ms=be.parse_now("1796900000123"))
        self.assertEqual(d["generated_ms"], 1796900000123)
        self.assertEqual(be.parse_now("2026-12-10T19:00:00Z"), be.iso_ms("2026-12-10T19:00:00.000Z"))

    # -------------------------------------------------------------- CLI and output
    def test_cli_output_mode_dirs_and_summary(self):
        out = Path(self.tmp) / "nested/deeper/page.html"
        proc = self.run_cli(out)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        lines = proc.stderr.splitlines()
        self.assertEqual(lines[0].split(), ["sid8", "name", "agents", "running", "runs", "lanes",
                                            "inspect_nodes", "inspect_running", "faults"])
        row = next(line for line in lines if line.startswith(SID_W[:8])).split()
        self.assertEqual(row, [SID_W[:8], "demo-build", "29", "3", "10", "5", "53", "5", "3"])
        self.assertNotIn("session-01", proc.stderr)  # the summary uses real names, not aliases

    def test_the_page_the_dashboard_serves_is_the_default_template(self):
        # files/config/web as `flakelab web` serves it: its data element and its script tag take the
        # snapshot and the app, so the standalone page needs no server.
        out = Path(self.tmp) / "default/page.html"
        env = {k: v for k, v in os.environ.items() if k != "FLAKELAB_WEB_STATIC"}
        env.update(HOME=str(self.fx.home), PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run([sys.executable, str(TOOL), "--map-file", str(self.fx.map_file), "--claude-dir",
                               str(self.fx.claude), "--out", str(out)], capture_output=True, text=True, env=env,
                              timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        html = out.read_text(encoding="utf-8")
        self.assertEqual(json.loads(extract_payload(html))["v"], 2)
        app = (WEB / "agents.js").read_text(encoding="utf-8")
        self.assertIn("<script>" + app + "</script>", html)
        self.assertNotIn('src="/agents.js"', html)
        self.assertNotIn("data-api", html, "a snapshot asks no server")

    def test_session_filter(self):
        d = be.build_data(self.fx.map_data(), self.fx.claude, self.fx.home, session_filter=(SID_A[:8],))
        self.assertEqual([s["sid"] for s in d["sessions"]], [SID_A])
        self.assertEqual(len(d["fleet"]["nodes"]), 5)

    def test_placeholder_and_script_errors(self):
        with self.assertRaises(be.BuildError):
            be.render_html(self.data, TEMPLATE.replace(be.DATA_TAG, ""), APP_JS)
        with self.assertRaises(be.BuildError):
            be.render_html(self.data, TEMPLATE.replace(be.APP_TAG, be.APP_TAG * 2), APP_JS)
        with self.assertRaises(be.BuildError):
            be.render_html(self.data, TEMPLATE, "var x = '</SCRIPT>';")
        bad = Path(self.tmp) / "bad.html"
        bad.write_text("<html>no placeholders</html>", encoding="utf-8")
        env = dict(os.environ, HOME=str(self.fx.home), PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run([sys.executable, str(TOOL), "--map-file", str(self.fx.map_file), "--claude-dir",
                               str(self.fx.claude), "--template", str(bad), "--app-js", str(self.fx.app_js),
                               "--out", str(Path(self.tmp) / "x.html")], capture_output=True, text=True, env=env)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('<script id="agents-data"', proc.stderr)

    def test_placeholders_replaced_once_each(self):
        # app.js text that ends in the data element's opening tag must not be filled with data
        app = "// " + be.DATA_TAG.removesuffix("</script>")
        html = be.render_html(self.data, TEMPLATE, app)
        self.assertIn("<script>" + app + "</script>", html)
        self.assertNotIn(be.APP_TAG, html)
        self.assertEqual(json.loads(extract_payload(html))["v"], 2)

    def test_json_escaping(self):
        payload = extract_payload(self.html)
        for ch in ("<", ">", "&", "\u2028", "\u2029"):
            self.assertNotIn(ch, payload)
        self.assertEqual(self.html.lower().count("</script"), 2)
        data = json.loads(payload)
        desc = self.agent(SECRET, next(s for s in data["sessions"] if s["sid"] == SID_W))["label"]
        self.assertIn("</script><b>&x \u2028y\u2029z", desc)
        self.assertEqual(be.dump_data({"a": "</script>&\u2028"}), '{"a":"\\u003c/script\\u003e\\u0026\\u2028"}')

    def test_no_excerpts(self):
        self.assertNotIn(NO_LEAK, self.html)

    # -------------------------------------------------------------- scrub
    def test_scrub_patterns(self):
        samples = ["glpat-AbC123_x", "ghp_abcdefghij0123", "github_pat_11ABCDEF_x", "sk-ant-api03-abc-def",
                   "hvs.CAESIabc", "AKIA" + "A" * 16, "-----BEGIN RSA PRIVATE KEY-----\nMIIE",
                   "password: hunter2hunter2", "passwd=abcdefghij", "Token" + " = " + "0" * 12, "secret:xxxxxxxxxx"]
        for s in samples:
            out = be.scrub("before " + s + " after")
            self.assertIn("[redacted]", out, s)
            self.assertNotIn(s.split("\n")[0], out, s)
        self.assertEqual(be.scrub("token=short"), "token=short")
        self.assertEqual(be.scrub("Build tidy fix"), "Build tidy fix")

    def test_scrub_applied_to_output(self):
        for token in ("ghp_abcdefghijklmnop", "hunter2hunter2", "sk-ant-api03"):
            self.assertNotIn(token, self.html)
        self.assertIn("Rotate [redacted] [redacted]", self.agent(SECRET)["label"])

    # -------------------------------------------------------------- statuses
    def test_g1_notification_ends_background_agent(self):
        self.assertEqual(self.agent(BG_DONE)["status"], "done")
        self.assertEqual(self.agent(RES_DONE)["status"], "done")  # joined by task-id, last notification wins

    def test_bash_monitor_remove_and_local_bash_change_nothing(self):
        # BG_RUN has a Monitor event (no status), a removed notification and a TaskStop(local_bash)
        self.assertEqual(self.agent(BG_RUN)["status"], "running")

    def test_g2_meta_finished(self):
        self.assertEqual(self.agent(FINISHED)["status"], "done")
        self.assertEqual(self.agent(STOPPED2)["status"], "done")

    def test_g3_resume_reopens(self):
        self.assertEqual(self.agent(RES_LIVE)["status"], "running")    # in helpers, session running
        self.assertEqual(self.agent(RES_GONE)["status"], "attention")  # not in helpers

    def test_g4_killed_runs_never_running(self):
        self.assertEqual(self.run_node("wf_a2")["status"], "killed")
        self.assertEqual(self.run_node("wf_g2")["status"], "killed")  # TaskStop'd although in helpers
        self.assertEqual(self.agent(WA2B)["status"], "killed")
        self.assertEqual(self.agent(WG2B)["status"], "killed")
        self.assertEqual(self.agent(STOPPED)["status"], "killed")

    def test_run_and_workflow_agent_statuses(self):
        expect = {"wf_a1": "done", "wf_a3": "running", "wf_b1": "done", "wf_e1": "done", "wf_g1": "done",
                  "wf_g3": "done", "wf_d1": "done", "wf_d2": "attention"}
        for run, st in expect.items():
            self.assertEqual(self.run_node(run)["status"], st, run)
        self.assertEqual(self.agent(WA3B)["status"], "done")
        self.assertEqual(self.agent(WA3R)["status"], "running")
        self.assertEqual(self.agent(WD2B)["status"], "attention")  # a TaskStop(local_bash) on its task id is ignored
        self.assertFalse(any(n["run_id"] == "wf_zz" for n in self.W["nodes"]))

    def w_statuses(self, helpers):
        d = be.build_data(self.fx.map_data(w_helpers=helpers), self.fx.claude, self.fx.home)
        w = next(s for s in d["sessions"] if s["sid"] == SID_W)
        agents = {n["agent_id"]: n["status"] for n in w["nodes"] if n["type"] == "agent"}
        runs = {n["run_id"]: n["status"] for n in w["nodes"] if n["type"] == "run"}
        return agents, runs

    def test_helpers_absent_means_unknown(self):
        agents, runs = self.w_statuses(None)                # no helpers key, as every map node now
        self.assertEqual(agents[RES_GONE], "running")        # resumed, no later finish evidence
        self.assertEqual(agents[BG_RUN], "running")
        self.assertEqual(runs["wf_d2"], "running")           # no json, journal without result
        self.assertEqual(agents[WD2B], "running")
        self.assertEqual(runs["wf_d1"], "done")              # finish evidence still wins
        self.assertEqual(runs["wf_g2"], "killed")
        self.assertEqual(agents[BG_DONE], "done")
        self.assertEqual(agents[FINISHED], "done")

    def test_helpers_present_is_authoritative(self):
        agents, runs = self.w_statuses([])                   # key present, empty list
        self.assertEqual(agents[BG_RUN], "attention")
        self.assertEqual(agents[RES_LIVE], "attention")
        self.assertEqual(runs["wf_a3"], "attention")
        self.assertEqual(runs["wf_d2"], "attention")
        self.assertEqual(runs["wf_d1"], "done")

    def test_foreground_rules(self):
        self.assertEqual(self.agent(FG)["status"], "done")         # parent tool_result
        self.assertEqual(self.agent(FG_CHILD)["status"], "done")   # child of a finished parent
        self.assertEqual(self.agent(WFCHILD)["status"], "done")    # child of a done workflow agent
        self.assertEqual(self.agent(SKILL)["status"], "done")      # forked Skill result
        self.assertEqual(self.agent(SKILL)["label"], "skills:demo")
        self.assertEqual(self.agent(AA3, self.AS)["status"], "done")
        self.assertEqual(self.agent(AA4, self.AS)["status"], "done")

    def test_non_running_session_has_nothing_running(self):
        self.assertEqual(self.agent(AA1, self.AS)["status"], "attention")  # in helpers, session not running
        self.assertEqual(self.agent(AA2, self.AS)["status"], "attention")  # foreground without result
        d = be.build_data(self.fx.map_data(w_running=False), self.fx.claude, self.fx.home)
        w = next(s for s in d["sessions"] if s["sid"] == SID_W)
        self.assertEqual([n["id"] for n in w["nodes"] if n["status"] == "running"], [])
        self.assertEqual(w["counts"]["running"], 0)
        self.assertEqual(next(n for n in w["nodes"] if n["run_id"] == "wf_a3" and n["type"] == "run")["status"],
                         "attention")

    def test_lane_status_is_latest_run(self):
        self.assertEqual(self.lane("alpha")["status"], "running")    # r3 running (r2 killed)
        self.assertEqual(self.lane("gamma")["status"], "done")       # r3 done although r2 was killed
        self.assertEqual(self.run_node("wf_g2")["status"], "killed")  # the killed run stays visible
        self.assertEqual(self.lane("delta")["status"], "attention")  # r2 attention, r1 done
        self.assertEqual(self.lane("beta")["status"], "done")

    def test_main_status_from_state(self):
        def main_of(**kw):
            d = be.build_data(self.fx.map_data(**kw), self.fx.claude, self.fx.home)
            w = next(s for s in d["sessions"] if s["sid"] == SID_W)
            agents = {n["agent_id"]: n["status"] for n in w["nodes"] if n["type"] == "agent"}
            return next(n for n in w["nodes"] if n["type"] == "main")["status"], agents[BG_RUN]
        self.assertEqual(next(n for n in self.W["nodes"] if n["type"] == "main")["status"], "running")  # working
        self.assertEqual(next(n for n in self.AS["nodes"] if n["type"] == "main")["status"], "done")    # saved
        self.assertEqual(main_of(w_state="idle"), ("done", "running"))       # agents still follow the process
        self.assertEqual(main_of(w_state="done"), ("done", "running"))
        self.assertEqual(main_of(w_state="blocked"), ("attention", "running"))
        self.assertEqual(self.W["state"], "working")

    def test_rollups(self):
        cluster = next(n for n in self.W["nodes"] if n["type"] == "cluster")
        self.assertEqual(cluster["status"], "running")

    # -------------------------------------------------------------- graph
    def test_hierarchy(self):
        nodes = {n["id"]: n for n in self.W["nodes"]}
        a1 = self.run_node("wf_a1")
        self.assertEqual(a1["parent"], self.lane("alpha")["id"])
        self.assertEqual(self.agent(WA1B)["parent"], a1["id"])            # single-agent phase: agent is the phase
        verify = nodes[self.agent(WA1V1)["parent"]]
        self.assertEqual((verify["type"], verify["label"], verify["parent"]), ("phase", "Verify", a1["id"]))
        self.assertEqual(verify["members"], 2)
        self.assertEqual(verify["verdicts"], {"CONFIRMED": 1, "REFUTED": 1})
        self.assertEqual(a1["verdicts"], {"CONFIRMED": 1, "REFUTED": 1})
        self.assertEqual(self.agent(WFCHILD)["parent"], self.agent(WA1B)["id"])
        cluster = next(n for n in self.W["nodes"] if n["type"] == "cluster")
        self.assertEqual(cluster["label"], "Other agents (14)")
        self.assertEqual(self.agent(BG_DONE)["parent"], cluster["id"])
        self.assertEqual(self.agent(FG_CHILD)["parent"], self.agent(FG)["id"])
        self.assertEqual(self.W["kind"], "workflow")
        self.assertEqual(self.AS["kind"], "agents")
        self.assertIsNone(self.agent(AA1, self.AS)["parent"])
        self.assertEqual(self.agent(AA4, self.AS)["parent"], self.agent(AA3, self.AS)["id"])
        self.assertEqual(self.lane("alpha")["runs"], [self.run_node(r)["id"] for r in ("wf_a1", "wf_a2", "wf_a3")])
        self.assertEqual([self.run_node(r)["label"] for r in ("wf_a1", "wf_a2", "wf_a3")], ["r1", "r2", "r3"])
        self.assertEqual(self.lane("alpha")["sub"], "repoA · feat/alpha")

    def test_canonical_order(self):
        lanes = [n["label"] for n in self.W["nodes"] if n["type"] == "lane"]
        self.assertEqual(lanes, ["alpha", "eps", "beta", "gamma", "delta"])  # running first, then first start
        self.assertEqual([n["order"] for n in self.W["nodes"]], list(range(len(self.W["nodes"]))))
        for n in self.W["nodes"]:
            if n["parent"]:
                parent = next(p for p in self.W["nodes"] if p["id"] == n["parent"])
                self.assertLess(parent["order"], n["order"])
        self.assertEqual([s["sid"] for s in self.data["sessions"]], [SID_W, SID_A])
        self.assertEqual(self.data["default_session"], self.W["id"])

    def test_phase_chain(self):
        a1 = self.run_node("wf_a1")
        verify = next(n for n in self.W["nodes"] if n["type"] == "phase" and n["parent"] == a1["id"])
        phase = self.edges("phase")
        self.assertIn((self.agent(WA1B)["id"], self.agent(WA1R)["id"]), phase)
        self.assertIn((self.agent(WA1R)["id"], verify["id"]), phase)
        self.assertIn((self.agent(WA3B)["id"], self.agent(WA3R)["id"]), phase)  # journal order for a live run
        self.assertEqual(len(phase), 3)

    def test_round_and_replaced_runs(self):
        r = {k: self.run_node(k)["id"] for k in ("wf_a1", "wf_a2", "wf_a3", "wf_g1", "wf_g2", "wf_g3",
                                                 "wf_d1", "wf_d2")}
        self.assertEqual(self.edges("round"), {(r["wf_a1"], r["wf_a2"]), (r["wf_g1"], r["wf_g2"]),
                                               (r["wf_d1"], r["wf_d2"])})
        replaced = self.edges("replaced")
        self.assertIn((r["wf_a2"], r["wf_a3"]), replaced)
        self.assertIn((r["wf_g2"], r["wf_g3"]), replaced)

    def test_replaced_agent(self):
        self.assertIn((self.agent(STOPPED)["id"], self.agent(STOPPED2)["id"]), self.edges("replaced"))
        self.assertEqual(len(self.edges("replaced")), 3)

    def test_stacked_edges(self):
        stacked = self.edges("stacked")
        branch = next(n for n in self.W["nodes"] if n["type"] == "branch")
        self.assertEqual(branch["label"], "feat/external-x")
        self.assertEqual(stacked, {
            (self.run_node("wf_a1")["id"], self.run_node("wf_e1")["id"]),  # nothing earlier: owner's first run
            (self.run_node("wf_a2")["id"], self.run_node("wf_b1")["id"]),  # latest owner run started before
            (branch["id"], self.run_node("wf_g1")["id"]),                  # external base branch
        })  # main, SHA and the lane's own branch draw nothing
        self.assertEqual(len([n for n in self.W["nodes"] if n["type"] == "branch"]), 1)

    def test_spawn_edges(self):
        spawn = self.edges("spawn")
        main = next(n for n in self.W["nodes"] if n["type"] == "main")["id"]
        self.assertIn((main, self.agent(BG_DONE)["id"]), spawn)
        self.assertIn((self.agent(FG)["id"], self.agent(FG_CHILD)["id"]), spawn)
        self.assertIn((self.agent(WA1B)["id"], self.agent(WFCHILD)["id"]), spawn)
        self.assertFalse(any(dst == self.agent(WA1B)["id"] for _src, dst in spawn))

    def test_message_edges(self):
        main = next(n for n in self.W["nodes"] if n["type"] == "main")["id"]
        msgs = {(e["from"], e["to"]): (e["count"], e["resumes"]) for e in self.W["edges"] if e["kind"] == "message"}
        self.assertEqual(msgs, {
            (main, self.agent(BG_RUN)["id"]): (2, 0),
            (main, self.agent(RES_LIVE)["id"]): (1, 1),
            (main, self.agent(RES_GONE)["id"]): (1, 1),
            (main, self.agent(RES_DONE)["id"]): (1, 1),
            (self.agent(FG)["id"], main): (1, 0),
        })  # success:false and other-session sends draw nothing

    def test_edges_sorted_unique_and_resolvable(self):
        for s in self.data["sessions"]:
            ids = {n["id"] for n in s["nodes"]}
            keys = [(e["from"], e["to"], e["kind"]) for e in s["edges"]]
            self.assertEqual(len(keys), len(set(keys)))
            for e in s["edges"]:
                self.assertIn(e["from"], ids)
                self.assertIn(e["to"], ids)
                self.assertNotEqual(e["from"], e["to"])

    # -------------------------------------------------------------- counting
    def test_dedupe_and_errors(self):
        n = self.agent(FINISHED)
        self.assertEqual(n["tools"], 2)   # repeated record and api-request-blob copies not counted
        self.assertEqual(n["errors"], 1)  # duplicate error result counted once, absent is_error = false
        self.assertEqual(self.agent(WA1B)["tools"], 5)   # wf json toolCalls
        self.assertEqual(self.agent(WA1B)["tokens"], 1000)
        self.assertEqual(self.agent(BG_DONE)["errors"], 0)

    def test_counts_and_inspect_formula(self):
        c = self.W["counts"]
        pairs = 3 + 1 + 2 + 7  # (run, phase): a1 Build/Review/Verify, a2 Build, a3 Build/Review, seven 1-phase runs
        self.assertEqual(c, {"agents": 29, "running": 3, "faults": 3, "runs": 10, "lanes": 5, "tokens": 9006,
                             "inspect_nodes": 1 + 29 + 10 + pairs, "inspect_running": 3 + 1 + 1})
        self.assertEqual(self.AS["counts"], {"agents": 4, "running": 0, "faults": 0, "runs": 0, "lanes": 0, "tokens": None,
                                             "inspect_nodes": 5, "inspect_running": 0})
        self.assertEqual(self.data["counts"], {"sessions": 2, "running_sessions": 1, "agents": 33,
                                               "running_agents": 3, "tokens": 9006})
        self.assertEqual(self.W["mrs"], [
            {"repo": "grp/repoA", "n": 12, "url": "https://gitlab.com/grp/repoA/-/merge_requests/12"},
            {"repo": "grp/repoB", "n": 3, "url": "https://gitlab.com/grp/repoB/-/merge_requests/3"}])

    # -------------------------------------------------------------- files
    def test_file_key_patterns(self):
        h = self.fx.h
        rules = be.PathRules(h, roots=[self.fx.wt_alpha, self.fx.wt_agent, h + "/git/worktrees/infra/feat/x"],
                             pr_repos=["acme/infra", "grp/repoB"])
        k = rules.key
        self.assertEqual(rules.repos, {"infra", "repoB", "repoA"})
        self.assertEqual(rules.groups, {"acme", "grp"})
        self.assertEqual(k(self.fx.wt_alpha + "/src/a.py"), ("repoA", "src/a.py"))       # known root
        self.assertEqual(k(self.fx.wt_agent + "/lib/m.py"), ("repoC", "lib/m.py"))       # agent worktree root
        self.assertEqual(k(h + "/git/worktrees/repoA/feat/other/a/b.py"), ("repoA", "a/b.py"))
        self.assertEqual(k(h + "/git/worktrees/repoB/merge-images/c.py"), ("repoB", "c.py"))
        self.assertEqual(k(h + "/git/worktrees/_lanes/demo/n.md"), ("_lanes/demo", "n.md"))
        flat = h + "/git/worktrees/home-restructure-openspec"                            # flat worktrees
        self.assertEqual(k(flat + "/packages/party.yaml"), ("home-restructure-openspec", "packages/party.yaml"))
        self.assertEqual(k(flat + "/tests/party.yaml"), ("home-restructure-openspec", "tests/party.yaml"))
        self.assertEqual(k(flat + "/docs/agents/traps.md"), ("home-restructure-openspec", "docs/agents/traps.md"))
        self.assertEqual(k(flat + "/ZONES.md"), ("home-restructure-openspec", "ZONES.md"))
        self.assertEqual(k(h + "/git/worktrees/chore/tidy/x.txt"), ("chore", "tidy/x.txt"))
        self.assertEqual(k(h + "/git/acme-wallpaper/output/x.jpg"), ("acme-wallpaper", "output/x.jpg"))
        main_checkout = k(h + "/git/acme/infra/modules/a.tf")                            # group/repo checkout
        self.assertEqual(main_checkout, ("infra", "modules/a.tf"))
        self.assertEqual(k(h + "/git/worktrees/infra/feat/x/modules/a.tf"), main_checkout)
        self.assertEqual(k(h + "/git/worktrees/infra/fix/y/modules/a.tf"), main_checkout)
        self.assertEqual(k(h + "/other/t.txt"), (None, "~/other/t.txt"))
        self.assertIsNone(k("/tmp/x.txt"))
        self.assertIsNone(k(h + "/a/scratchpad/x.txt"))
        nested = be.PathRules(h, roots=[h + "/git/worktrees/_lanes/demo", h + "/git/worktrees/_lanes/demo/sub"])
        self.assertEqual(nested.key(h + "/git/worktrees/_lanes/demo/sub/f.md"), ("_lanes/demo", "f.md"))  # longest

    def test_session_files(self):
        files = self.W["files"]["files"]
        units = {u for f in files for u in f["units"]}
        got = [(f["repo"], f["path"], len(f["units"]), f["edits"]) for f in files]
        self.assertEqual(got, [
            ("repoA", "src/app.py", 3, 4),          # lanes alpha + beta + one agent; child counts for its lane
            ("_lanes/demo", "notes.md", 2, 3),      # main + agent
            (None, "~/other/thing.txt", 2, 2),
            ("chore", "tidy/x.txt", 2, 2),          # flat worktree rule
            ("repoB", "nb.ipynb", 2, 2),            # NotebookEdit + Edit, two layouts
            ("repoC", "lib/m.py", 2, 2),            # agent worktree + group checkout
        ])  # README.md (one lane), /tmp, scratchpad, blob-only and partial-line edits are gone
        app = files[0]
        self.assertEqual(app["units"], [self.lane("alpha")["id"], self.lane("beta")["id"], self.agent(REPOC)["id"]])
        self.assertEqual(self.W["files"]["units"], sorted(units, key=lambda u: next(
            n["order"] for n in self.W["nodes"] if n["id"] == u)))
        self.assertEqual(self.W["files"]["total"], 6)
        self.assertEqual([(f["repo"], f["path"]) for f in self.AS["files"]["files"]], [("repoA", "src/app.py")])

    def test_files_all(self):
        fa = self.data["files_all"]
        self.assertEqual(fa["units"], [self.W["id"], self.AS["id"]])
        self.assertEqual([(f["repo"], f["path"], f["units"], f["edits"]) for f in fa["files"]],
                         [("repoA", "src/app.py", [self.W["id"], self.AS["id"]], 6)])
        same = [f for f in self.W["files"]["files"] if f["path"] == "src/app.py"][0]
        self.assertEqual((same["id"], same["alias"]), (fa["files"][0]["id"], fa["files"][0]["alias"]))

    # -------------------------------------------------------------- aliases and ids
    def test_aliases_cover_names(self):
        pairs = [("label", "alias_label"), ("sub", "sub_alias"), ("branch", "branch_alias"), ("repo", "repo_alias"),
                 ("workflow", "workflow_alias"), ("base", "base_alias")]
        for s in self.data["sessions"]:
            self.assertTrue(s["alias"].startswith("session-"))
            for n in s["nodes"]:
                self.assertTrue(n["alias"], n)
                for raw, alias in pairs:
                    if n[raw] is not None:
                        self.assertIsNotNone(n[alias], (n["id"], raw))
            for f in s["files"]["files"]:
                self.assertTrue(f["alias"].startswith("file-"))
                if f["repo"] is not None:
                    self.assertTrue(f["repo_alias"].startswith("repo-"))
        for f in self.data["fleet"]["nodes"]:
            self.assertTrue(f["alias"])
        aliases = {f["name"]: f["alias"] for f in self.data["fleet"]["nodes"]}
        self.assertEqual(aliases["demo-build"], "session-01")
        self.assertEqual(aliases["agents-only"], "session-02")
        self.assertEqual(aliases["no-transcript"], "session-03")
        self.assertEqual(aliases["codex [redacted]"], "codex-01")
        self.assertEqual(aliases["agy --conversation=agyconv"], "agy-01")

    def test_aliases_unique_stable_and_name_free(self):
        lanes = [n for n in self.W["nodes"] if n["type"] == "lane"]
        self.assertEqual(len({n["alias"] for n in lanes}), len(lanes))
        agents = [n for s in self.data["sessions"] for n in s["nodes"] if n["type"] == "agent"]
        self.assertEqual(len({n["alias"] for n in agents}), len(agents))
        self.assertTrue(all(re.fullmatch(r"agent-\d{3,}", n["alias"]) for n in agents))
        files = {f["id"]: f["alias"] for s in self.data["sessions"] for f in s["files"]["files"]}
        self.assertEqual(len(set(files.values())), len(files))
        self.assertEqual(self.agent(WA1V1)["alias_label"], "verify:" + self.lane("alpha")["alias"])
        self.assertEqual(self.agent(BG_DONE)["alias_label"], "general-purpose · " + self.agent(BG_DONE)["alias"])
        raw = {"alpha", "beta", "gamma", "delta", "repoA", "repoB", "repoC", "repoX", "feat/", "fix/", "demo",
               "build-lane", "Fix alpha", "Check docs", "skills:demo", "external"}
        alias_fields = ("alias", "alias_label", "sub_alias", "branch_alias", "repo_alias", "workflow_alias",
                        "base_alias")
        for s in self.data["sessions"]:
            for n in s["nodes"]:
                for field in alias_fields:
                    for token in raw:
                        self.assertNotIn(token, n[field] or "", (n["id"], field))
            for f in s["files"]["files"]:
                for token in raw | {"app.py", "notes", "thing"}:
                    self.assertNotIn(token, f["alias"])

    def test_opaque_ids(self):
        ids = [n["id"] for s in self.data["sessions"] for n in s["nodes"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(re.fullmatch(r"[MLRPABG]\d+", i) for i in ids))
        self.assertEqual([s["id"] for s in self.data["sessions"]], ["S1", "S2"])
        self.assertTrue(all(re.fullmatch(r"X\d+", f["id"]) for f in self.data["fleet"]["nodes"]))
        session_of = {f["name"]: f["session"] for f in self.data["fleet"]["nodes"]}
        self.assertEqual(session_of["demo-build"], "S1")
        self.assertIsNone(session_of["no-transcript"])
        fleet_edges = self.data["fleet"]["edges"]
        self.assertEqual(len(fleet_edges), 2)  # the edge to an unknown node is dropped
        self.assertEqual([e for e in fleet_edges if e["kind"] == "message"][0]["last_ms"], (GENERATED - 30) * 1000)

    def test_node_schema(self):
        keys = {"id", "type", "parent", "label", "alias", "alias_label", "sub", "sub_alias", "status", "start_ms",
                "end_ms", "order", "round", "run_id", "workflow", "workflow_alias", "branch", "branch_alias", "base",
                "base_alias", "repo", "repo_alias", "worktree", "phase", "agent_id", "agent_type", "model", "tools",
                "errors", "tokens", "verdict", "verdicts", "runs", "members"}
        for s in self.data["sessions"]:
            for n in s["nodes"]:
                self.assertEqual(set(n), keys)
                self.assertIn(n["status"], {"running", "done", "attention", "killed", "failed"})
            self.assertEqual(set(s["edges"][0]) if s["edges"] else {"from", "to", "kind", "count", "resumes"},
                             {"from", "to", "kind", "count", "resumes"})

    def test_agy_session_tokens_subagent_and_cache(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = Path("/home/tester")
            agy = root / "brain"
            claude = root / "claude"
            claude.mkdir()
            repo_file = str(home / "git" / "worktrees" / "repo-x" / "feat" / "demo" / "app.py")
            main_sid = "11111111-1111-4111-8111-111111111111"
            sub_sid = "22222222-2222-4222-8222-222222222222"
            mp = agy / main_sid / ".system_generated" / "logs" / "transcript.jsonl"
            sp = agy / sub_sid / ".system_generated" / "logs" / "transcript.jsonl"
            mp.parent.mkdir(parents=True)
            sp.parent.mkdir(parents=True)
            mp.write_text("\n".join(json.dumps(r) for r in [
                {"type": "PLANNER_RESPONSE", "created_at": "2026-12-10T10:00:00Z", "model": "gemini-test",
                 "input_tokens": 1000, "cache_read_tokens": 50000, "output_tokens": 250,
                 "tool_calls": [
                     {"name": "edit_file", "args": {"Path": json.dumps(repo_file)}},
                     {"name": "invoke_subagent", "args": {"Role": json.dumps("Code Reviewer"), "TypeName": json.dumps("research")}},
                 ]},
                {"type": "GENERIC", "created_at": "2026-12-10T10:00:02Z", "status": "DONE",
                 "content": 'Created the following subagent:\n{"conversationId": "' + sub_sid + '"}'},
                {"type": "GENERIC", "created_at": "2026-12-10T10:00:05Z", "status": "ERROR", "content": "boom"},
            ]) + "\n", encoding="utf-8")
            sp.write_text(json.dumps({
                "type": "PLANNER_RESPONSE", "created_at": "2026-12-10T10:00:03Z", "model": "gemini-test",
                "input_tokens": 400, "cache_read_tokens": 9000, "output_tokens": 100,
                "tool_calls": [{"name": "write_file", "args": {"Path": json.dumps(repo_file)}}],
            }) + "\n", encoding="utf-8")
            map_data = {
                "generated": GENERATED,
                "nodes": [{
                    "id": "agy:" + main_sid, "tool": "agy", "session": main_sid, "name": "agy-demo",
                    "status": "working", "running": True, "cwd": str(home / "git" / "worktrees" / "repo-x" / "feat" / "demo"),
                    "started": GENERATED - 60,
                }],
                "edges": [],
            }
            cache = be.ExplorerCache()
            first = be.build_data(map_data, claude, home, agy_dir=agy, cache=cache)
            self.assertEqual(len(first["sessions"]), 1)
            sess = first["sessions"][0]
            self.assertEqual(sess["tool"], "agy")
            # Tokens exclude cache_read_tokens to match Claude workflow tokens: (1000+250) + (400+100)
            self.assertEqual(sess["counts"]["tokens"], 1750)
            self.assertEqual(first["counts"]["tokens"], 1750)
            self.assertEqual(sess["counts"]["agents"], 1)
            self.assertEqual(sess["files"]["total"], 1)
            self.assertEqual(first["fleet"]["nodes"][0]["session"], sess["id"])
            self.assertEqual(len(cache.entries), 2)
            second = be.build_data(map_data, claude, home, agy_dir=agy, cache=cache)
            self.assertEqual(first, second)
            # Updating transcript invalidates cache entry and updates token count
            sp.write_text(json.dumps({
                "type": "PLANNER_RESPONSE", "created_at": "2026-12-10T10:00:04Z", "model": "gemini-test",
                "input_tokens": 900, "cache_read_tokens": 9000, "output_tokens": 100, "tool_calls": [],
            }) + "\n", encoding="utf-8")
            third = be.build_data(map_data, claude, home, agy_dir=agy, cache=cache)
            self.assertEqual(third["sessions"][0]["counts"]["tokens"], 2250)
            self.assertEqual(len(cache.entries), 2)


if __name__ == "__main__":
    unittest.main()
