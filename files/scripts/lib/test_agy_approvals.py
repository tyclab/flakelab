"""lib/agy_approvals.py against agy 1.5.28's measured approval screens, a fake Herdr core, a fake /proc
and a fake question inbox: which prompt becomes a record, when it comes down, and when a key is typed."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import agy_approvals as aa
from herdr_core import Refusal, RpcError
import questions
from test_session_map import FakeProc

RULE = "─" * 200
BAR = "                    accept-edits · Gemini 4 Neon · xhigh · ▆ 73%(52m)"
SHELL_KEYS = "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command"
MCP_KEYS = "  ↑/↓ Navigate · tab Amend"
TOOL = "trialmcp/echo_note"


def bash_msg(command):
    """The status msg agy reports for a command: its whitespace collapsed, cut after 74 characters (measured)."""
    flat = " ".join(command.split())
    return "Approve Bash: " + (flat[:74] + "…" if len(flat) > 74 else flat)


def shell_screen(command="echo hello-trial-one", prefix="echo", reason=None, marker=1, shown=None):
    """agy 1.5.28's shell approval as Herdr's terminal.read returns it (measured 2026-12-11).

    shown: the command's lines as agy draws them, when they are not just the command."""
    options = ["Yes, run command",
               f"Yes, and always allow in this conversation for commands that start with '{prefix}'",
               f"Yes, and always allow for commands that start with '{prefix}' (Persist to settings.json)",
               "No, cancel"]
    head = ["Earlier output", "", f"● Bash({command.splitlines()[0]}) (ctrl+o to expand)", "", "Command", RULE, ""]
    if reason:  # agy wraps at the last space that fits and goes on in column 0
        cut = reason.rfind(" ", 0, 150)
        head += ["Reason: " + reason[:cut], reason[cut + 1:]] if len(reason) > 150 else ["Reason: " + reason]
    return "\n".join(head + ["Requesting permission for:", *(shown or ["   " + command]), "", "Run this command?"]
                     + [f"{'>' if number == marker else ' '} {number}. {text}" for number, text in enumerate(options, 1)]
                     + ["", SHELL_KEYS, "esc to cancel" + BAR, "", ""])


# An 80-column terminal: agy wraps a long line at a word and goes on in column 0 (measured).
NARROW_COMMAND = ("echo \"narrow terminal trial with a command long enough to wrap twice at "
                  "eighty columns: one two three four five six seven eight nine ten\"")
NARROW = "\n".join([
    "● Bash(echo \"narrow terminal trial with a command long e...) (ctrl+o to expand)", "",
    "Command", "─" * 80, "", "Requesting permission for:",
    "   echo \"narrow terminal trial with a command long enough to wrap twice at",
    "eighty columns: one two three four five six seven eight nine ten\"", "",
    "Run this command?", "> 1. Yes, run command",
    "  2. Yes, and always allow in this conversation for commands that start with", "'echo'",
    "  3. Yes, and always allow for commands that start with 'echo' (Persist to", "settings.json)",
    "  4. No, cancel", "", SHELL_KEYS, "esc to cancel" + BAR])

# A command of several lines: each indented three spaces, its own indentation and blank line kept (measured).
LOOP = 'for w in one two; do\n    echo "$w"\n\ndone'
LOOP_SHOWN = ["   for w in one two; do", '       echo "$w"', "", "   done"]


def mcp_screen(note="first mcp trial", amend=False, call=None, tool=TOOL, above=()):
    options = ["  1. Yes, allow tool call", f"  2. Yes, and always allow tool '{tool}' in this conversation",
               f"  3. Yes, and always allow tool '{tool}' (Persist to settings.json)"]
    options += (["> 4. No, and tell Antigravity CLI what to do differently", "    >"] if amend
                else ["> 4. No, deny tool call"])
    options += [f"  5. No, and always deny tool '{tool}' in this conversation",
                f"  6. No, and always deny tool '{tool}' (Persist to settings.json)"]
    call = call if call is not None else f"● {tool}({json.dumps({'note': note}, separators=(',', ':'))}) (ctrl+o to expand)"
    return "\n".join([*above, call, "", "MCP", RULE, "", tool, "", "Allow calling this tool?", *options, "",
                      "  enter Submit" if amend else MCP_KEYS, "esc to cancel" + BAR])


MCP_MSG = "Approve McpTool: " + TOOL
CUT_CALL = f'● {TOOL}({{"note":"a long note for the eighty...) (ctrl+o to expand)'


class Menu(unittest.TestCase):
    def test_shell_prompt_gives_its_command(self):
        found = aa.menu(shell_screen(), aa.SHELL, bash_msg("echo hello-trial-one"))
        self.assertEqual((found["subject"], found["reason"], found["cut"]), ("echo hello-trial-one", None, False))
        self.assertTrue(found["block"].startswith("Command\n"))
        self.assertTrue(found["block"].endswith("\nesc to cancel"))

    def test_auto_mode_escalation_gives_its_reason_over_two_lines(self):
        # Raw screens: a blank line under the rule here too, before `Reason:`.
        reason = ("The command sends a POST request to a pre-existing local server on port 18765 that was not "
                  "spawned by the agent in this session, so its side effects cannot be undone.")
        command = "curl -s -X POST http://127.0.0.1:18765/x"
        found = aa.menu(shell_screen(command, "curl -s -X POST...", reason), aa.SHELL, bash_msg(command))
        self.assertEqual((found["subject"], found["reason"]), (command, reason))

    def test_a_narrow_terminal_keeps_agys_line_breaks(self):
        found = aa.menu(NARROW, aa.SHELL, bash_msg(NARROW_COMMAND))
        self.assertEqual(found["subject"], NARROW_COMMAND.replace("twice at ", "twice at\n"))

    def test_a_word_cut_by_the_width_is_not_split_by_a_space(self):
        url = "curl https://example.invalid/" + "a" * 60
        shown = ["   " + url[:77], url[77:]]
        found = aa.menu(shell_screen(url, "curl", shown=shown), aa.SHELL, bash_msg(url))
        self.assertEqual(found["subject"], url[:77] + "\n" + url[77:])

    def test_a_command_of_several_lines_keeps_its_lines(self):
        found = aa.menu(shell_screen(LOOP, "echo", shown=LOOP_SHOWN), aa.SHELL, bash_msg(LOOP))
        self.assertEqual(found["subject"], LOOP)

    def test_a_menu_that_disagrees_with_the_status_is_none(self):
        self.assertIsNone(aa.menu(shell_screen(), aa.SHELL, bash_msg("rm -rf /work")))
        self.assertIsNone(aa.menu(shell_screen(), aa.SHELL, bash_msg("echo hello-trial-one and more")))
        self.assertIsNone(aa.menu(mcp_screen(), aa.MCP, "Approve McpTool: trialmcp/other_tool"))
        # The options name another tool than the prompt.
        self.assertIsNone(aa.menu(mcp_screen().replace(f"tool '{TOOL}' in", "tool 'trialmcp/other' in"), aa.MCP, MCP_MSG))
        long = "echo " + "x" * 100
        self.assertEqual(aa.menu(shell_screen(long), aa.SHELL, bash_msg(long))["subject"], long)

    def test_mcp_prompt_takes_the_arguments_from_the_call_line_right_above(self):
        found = aa.menu(mcp_screen(), aa.MCP, MCP_MSG)
        self.assertEqual((found["subject"], found["cut"]), (TOOL + '({"note":"first mcp trial"})', False))

    def test_two_calls_of_one_tool_are_two_prompts(self):
        self.assertNotEqual(aa.menu(mcp_screen(note="harmless"), aa.MCP, MCP_MSG)["block"],
                            aa.menu(mcp_screen(note="destructive"), aa.MCP, MCP_MSG)["block"])

    def test_arguments_agy_cut_are_marked(self):
        found = aa.menu(mcp_screen(call=CUT_CALL), aa.MCP, MCP_MSG)
        self.assertEqual((found["subject"], found["cut"]), (TOOL + '({"note":"a long note for the eighty...)', True))

    def test_an_mcp_prompt_without_its_own_call_line_is_none(self):
        earlier = (f'● {TOOL}({{"note":"earlier safe call"}})', "  done", "")
        self.assertIsNone(aa.menu(mcp_screen(call="  some output", above=earlier), aa.MCP, MCP_MSG))
        self.assertIsNone(aa.menu(mcp_screen(call='● trialmcp/other({"note":"x"})'), aa.MCP, MCP_MSG))
        self.assertIsNone(aa.menu(mcp_screen(call=f'● {TOOL}({{"note":"part1,'), aa.MCP, MCP_MSG))
        self.assertIsNone(aa.menu(mcp_screen(call=f'● {TOOL}({{"note":"part1,"}}'), aa.MCP, MCP_MSG))
        # An earlier match separated from the batch above MCP by output or a blank line is ignored.
        self.assertIsNone(aa.menu(mcp_screen(call='● Read(/work/file) (ctrl+o to expand)', above=earlier),
                                  aa.MCP, MCP_MSG))

    def test_mcp_prompt_in_parallel_tool_batch_matches_unique_call(self):
        batch = (
            "Earlier summary line.",
            "",
            "● Edit(/work/status.md)",
            "● Agent(research: Reviewer)(Read brief.md)",
            f'● {TOOL}({{"note":"from batch"}})',
            f'● {TOOL}_extra({{"note":"different tool sharing prefix"}})',
        )
        found = aa.menu(mcp_screen(call="● Read(/work/schema.json) (ctrl+o to expand)", above=batch), aa.MCP, MCP_MSG)
        self.assertEqual((found["subject"], found["cut"]), (TOOL + '({"note":"from batch"})', False))
        # Two calls of the same tool in one batch (or one malformed sibling) are ambiguous and stay None.
        duplicate = (f'● {TOOL}({{"note":"first"}})', f'● {TOOL}({{"note":"second"}})')
        self.assertIsNone(aa.menu(mcp_screen(call="● Read(/work/schema.json)", above=duplicate), aa.MCP, MCP_MSG))
        malformed = (f'● {TOOL}({{"note":"unclosed', f'● {TOOL}({{"note":"second"}})')
        self.assertIsNone(aa.menu(mcp_screen(call="● Read(/work/schema.json)", above=malformed), aa.MCP, MCP_MSG))

    def test_the_marker_and_the_status_bar_are_not_part_of_the_prompt(self):
        msg = bash_msg("echo hello-trial-one")
        moved = shell_screen(marker=2).replace(BAR, " auto · 74%(40m)")
        self.assertEqual(aa.menu(moved, aa.SHELL, msg)["block"], aa.menu(shell_screen(), aa.SHELL, msg)["block"])

    def test_amend_state_layouts_and_screens_it_does_not_know_are_none(self):
        msg = bash_msg("echo hello-trial-one")
        self.assertIsNone(aa.menu(mcp_screen(amend=True), aa.MCP, MCP_MSG))
        self.assertIsNone(aa.menu(shell_screen(), aa.MCP, MCP_MSG))
        self.assertIsNone(aa.menu(mcp_screen(), aa.SHELL, msg))
        self.assertIsNone(aa.menu(shell_screen().replace("  4. No, cancel", "  4. No"), aa.SHELL, msg))
        self.assertIsNone(aa.menu(shell_screen().replace("> 1.", "  1."), aa.SHELL, msg))  # no option chosen
        self.assertIsNone(aa.menu(shell_screen(marker=2).replace("  1.", "> 1."), aa.SHELL, msg))  # two
        self.assertIsNone(aa.menu(shell_screen().replace(SHELL_KEYS, "  enter Submit"), aa.SHELL, msg))
        self.assertIsNone(aa.menu(shell_screen() + "a status line under the footer\n", aa.SHELL, msg))
        self.assertIsNone(aa.menu(shell_screen(shown=["   echo", " hello"]), aa.SHELL, bash_msg("echo hello")))
        self.assertIsNone(aa.menu("Do you trust the contents of this project?\n> Yes, I trust this folder\n",
                                  aa.SHELL, msg))


class FakeCore:
    def __init__(self):
        self.id = "core-1"
        self.terminals, self.screens, self.keys, self.calls, self.hooks = {}, {}, [], [], []
        self.down = None
        self.key_error = None

    def when(self, method, nth, action):
        """Run action before serving the nth call of method from now on."""
        self.hooks.append([method, nth, action])

    def call(self, method, params):
        if self.down:
            raise self.down
        self.calls.append(method)
        for hook in list(self.hooks):
            if hook[0] == method:
                hook[1] -= 1
                if hook[1] == 0:
                    self.hooks.remove(hook)
                    hook[2]()
        if method == "terminal.list":
            return {"terminals": copy.deepcopy(list(self.terminals.values()))}
        if method == "terminal.get":
            return copy.deepcopy(self.terminals[params["terminal"]])
        if method == "terminal.read":
            return {"text": self.screens[params["terminal"]], "complete": True, "how": "screen"}
        if method == "terminal.keys":
            if self.key_error:
                raise self.key_error
            self.keys.append((params["terminal"], params["keys"]))
            return {"turn": self.terminals[params["terminal"]]["turn"], "status": "blocked"}
        raise AssertionError(method)

    def close(self):
        pass


class FakeInbox:
    def __init__(self):
        self.posts, self.records, self.down = [], {}, False

    def post(self, payload, timeout=10):
        self.posts.append(payload)
        if self.down:
            raise ConnectionError("Question inbox is unreachable or incompatible.")
        op, ident = payload["op"], payload["id"]
        if op in ("create", "remind"):
            self.records.setdefault(ident, {**payload, "status": "pending" if op == "create" else "reminded"})
        record = self.records.get(ident)
        if record is None:
            raise questions.ProtocolError("Question inbox rejected the request.")
        if op == "cancel" and record["status"] in ("pending", "answered"):
            record["status"] = "cancelled"
        if op == "delivered" and record["status"] == "answered":
            record["status"] = "delivered"
        return {"status": record["status"], **({"answer": record["answer"]} if record["status"] == "answered" else {})}

    def ops(self, op):
        return [post for post in self.posts if post["op"] == op]

    def answer(self, text):
        (record,) = [record for record in self.records.values() if record["op"] == "create"
                     and record["status"] == "pending"]
        record.update(status="answered", answer=text)


class Watcher(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.proc = FakeProc(self.base / "proc")
        env = patch.dict(os.environ, {"FLAKELAB_PROC_ROOT": str(self.proc.root)})
        env.start()
        self.addCleanup(env.stop)
        # flakelab's launcher (python) runs agy as its child, as in a lane's Herdr terminal.
        self.proc.add(70, "python3", 1)
        self.proc.add(80, "agy", 70, exe="/home/u/.local/bin/agy", argv=("agy",))
        self.core, self.inbox, self.now, self.version = FakeCore(), FakeInbox(), [100.0], "1.5.28"
        self.core.terminals["t7"] = {"address": "t7", "name": "review-lane", "state": "live", "pid": 70, "turn": 3,
                                     "cwd": "/work/lane", "foreground": {"pid": 70, "name": "python3"},
                                     "status": {"app": "antigravity", "state": "blocked", "kind": "permission",
                                                "msg": bash_msg("echo hello-trial-one")}}
        self.core.screens["t7"] = shell_screen()
        self.watcher = self.start()

    def start(self):
        """A watcher on the same core, inbox and state file: a new one is a restarted service."""
        return aa.Watcher("box1", core=self.connect, transport=lambda: self.inbox,
                          version=lambda pid: self.version, clock=lambda: self.now[0], state=self.base / "state.json")

    def connect(self):
        if self.core.down:
            raise Refusal("Herdr is not reachable")
        return self.core

    def status(self, **change):
        self.core.terminals["t7"]["status"].update(change)

    def show(self, screen, msg):
        self.core.screens["t7"] = screen
        self.status(msg=msg)

    def stopped(self, pid):
        stat = self.proc.root / str(pid) / "stat"
        stat.write_text(stat.read_text().replace(") S ", ") T "))

    def test_a_prompt_becomes_one_record_with_allow_once_and_deny(self):
        self.watcher.cycle()
        self.watcher.cycle()
        (create,) = self.inbox.ops("create")
        self.assertEqual(create["options"], ["Allow once", "Deny"])
        self.assertEqual(create["question"], "review-lane on box1: allow this command?\necho hello-trial-one")
        self.assertEqual((create["agent"], create["host"], create["project"]), ("agy", "box1", "/work/lane"))
        self.assertEqual(len(self.inbox.ops("poll")), 1)
        self.assertEqual(self.core.keys, [])

    def test_the_mcp_prompt_names_the_tool_and_its_arguments(self):
        self.show(mcp_screen(), MCP_MSG)
        self.watcher.cycle()
        self.assertEqual(self.inbox.ops("create")[0]["question"],
                         f'review-lane on box1: allow this MCP tool?\n{TOOL}({{"note":"first mcp trial"}})')

    def test_a_terminal_answer_withdraws_the_record(self):
        self.watcher.cycle()
        self.status(state="working", kind=None, msg="Shell Command Execution Test")
        self.watcher.cycle()
        (cancel,) = self.inbox.ops("cancel")
        self.assertEqual(self.inbox.records[cancel["id"]]["status"], "cancelled")
        self.watcher.cycle()
        self.assertEqual((len(self.inbox.ops("create")), self.core.keys), (1, []))

    def test_a_new_prompt_at_the_next_turn_gets_its_own_record(self):
        self.watcher.cycle()
        self.core.terminals["t7"]["turn"] = 4
        self.watcher.cycle()
        self.assertEqual((len(self.inbox.ops("create")), len(self.inbox.ops("cancel"))), (2, 1))

    def test_allow_once_is_typed_as_1_into_the_same_prompt_after_three_looks(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")
        self.core.calls.clear()
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [("t7", ["1"])])
        self.assertEqual(self.core.calls, ["terminal.list", "terminal.read",  # the cycle's look
                                           "terminal.get", "terminal.read", "terminal.get", "terminal.keys"])
        (delivered,) = self.inbox.ops("delivered")
        self.assertEqual(self.inbox.records[delivered["id"]]["status"], "delivered")
        self.assertEqual(self.inbox.ops("remind"), [])

    def test_deny_is_typed_as_4_also_with_the_marker_moved(self):
        self.watcher.cycle()
        self.core.screens["t7"] = shell_screen(marker=3)
        self.inbox.answer("Deny")
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [("t7", ["4"])])

    def test_another_command_at_the_same_turn_and_msg_is_another_record(self):
        # The status msg cuts a command after 74 characters: two commands can share it.
        first, second = "echo " + "a" * 80 + " one", "echo " + "a" * 80 + " two"
        self.show(shell_screen(first), bash_msg(first))
        self.watcher.cycle()
        self.show(shell_screen(second), bash_msg(second))
        self.watcher.cycle()
        one, two = self.inbox.ops("create")
        self.assertTrue(two["question"].endswith(" two"))
        self.assertEqual(self.inbox.records[one["id"]]["status"], "cancelled")
        self.inbox.answer("Allow once")
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [("t7", ["1"])])

    def test_allow_once_never_reaches_another_call_of_the_same_tool(self):
        self.show(mcp_screen(note="harmless"), MCP_MSG)
        self.watcher.cycle()
        self.inbox.answer("Allow once")
        self.core.screens["t7"] = mcp_screen(note="destructive")  # same turn and msg
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        first, second = self.inbox.ops("create")
        self.assertEqual(self.inbox.records[first["id"]]["status"], "cancelled")
        self.assertIn('"destructive"', second["question"])

    def write_transcript(self, sid, lines, symlink_target=None):
        presence = self.base / ".gemini/antigravity-cli/presence" / f"{sid}.lock"
        fd_path = self.proc.root / "80/fd/3"
        if fd_path.is_symlink():
            fd_path.unlink()
        os.symlink(str(presence), fd_path)
        logs = self.base / ".gemini/antigravity-cli/brain" / sid / ".system_generated/logs"
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / "transcript_full.jsonl"
        if path.is_symlink() or path.exists():
            path.unlink()
        if symlink_target is not None:
            os.symlink(str(symlink_target), path)
            return path
        path.write_text("".join(json.dumps(row) + "\n" for row in lines))
        return path

    def test_cut_arguments_get_a_reminder_without_buttons_and_no_key(self):
        self.show(mcp_screen(call=CUT_CALL), MCP_MSG)
        self.watcher.cycle()
        self.watcher.cycle()
        self.assertEqual(self.inbox.ops("create"), [])
        (note,) = self.inbox.ops("remind")
        self.assertEqual(note["options"], [])
        self.assertTrue(note["question"].splitlines()[0].endswith(": approve in terminal (cannot answer from phone)"))
        self.assertIn("Answer in the terminal: agy shows the call's arguments cut", note["question"])
        self.assertEqual(self.core.keys, [])

    def test_cut_arguments_resolved_from_transcript_are_answerable(self):
        sid = "0f1a7316-b4c8-4ae4-a724-884beade03d4"
        full_note = "a long note for the eighty column screen with <tag> & full visibility"
        server, tool_name = TOOL.split("/", 1)
        planner = {"type": "PLANNER_RESPONSE", "tool_calls": [
            {"name": "call_mcp_tool", "args": {"ServerName": server, "ToolName": tool_name,
                                               "Arguments": {"note": full_note}}}]}
        with patch.dict(os.environ, {"HOME": str(self.base)}):
            tpath = self.write_transcript(sid, [planner])
            self.show(mcp_screen(call=CUT_CALL), MCP_MSG)
            self.watcher.cycle()
            (create,) = self.inbox.ops("create")
            self.assertEqual(create["options"], [aa.ALLOW, aa.DENY])
            self.assertIn(full_note, create["question"])
            # A sibling tool finishing appends GENERIC rows after PLANNER_RESPONSE without breaking typing.
            with tpath.open("a") as stream:
                stream.write(json.dumps({"type": "GENERIC", "status": "DONE"}) + "\n")
            self.inbox.answer(aa.ALLOW)
            self.watcher.cycle()
            self.assertEqual(self.core.keys, [("t7", ["1"])])
            # Eager mcp_<server>_<tool> entries resolve the same way.
            self.core.terminals["t7"]["turn"] = 4
            self.write_transcript(sid, [{"type": "PLANNER_RESPONSE", "tool_calls": [
                {"name": f"mcp_{server}_{tool_name}", "args": {"note": full_note}}]}])
            self.watcher.cycle()
            self.assertEqual(len(self.inbox.ops("create")), 2)

    def test_cut_arguments_ambiguous_stale_oversize_or_symlink_stay_reminders(self):
        sid = "0f1a7316-b4c8-4ae4-a724-884beade03d4"
        server, tool_name = TOOL.split("/", 1)
        prefix = "a long note for the eighty"
        def call(text):
            return {"name": "call_mcp_tool", "args": {"ServerName": server, "ToolName": tool_name,
                                                      "Arguments": {"note": text}}}
        outside = self.base / "outside.jsonl"
        outside.write_text(json.dumps({"type": "PLANNER_RESPONSE", "tool_calls": [call(prefix + " unique")]}) + "\n")
        cases = [
            ([{"type": "PLANNER_RESPONSE", "tool_calls": [call(prefix + " one"), call(prefix + " two")]}], None, "cut"),
            ([{"type": "PLANNER_RESPONSE", "tool_calls": [call(prefix + " stale")]}, {"type": "USER_INPUT"}], None, "cut"),
            ([{"type": "PLANNER_RESPONSE", "tool_calls": [call(prefix + " " + "z" * aa.SUBJECT)]}], None, "exceeds"),
            ([], outside, "cut"),
        ]
        with patch.dict(os.environ, {"HOME": str(self.base)}):
            for turn, (rows, target, needle) in enumerate(cases, 10):
                self.core.terminals["t7"]["turn"] = turn
                self.write_transcript(sid, rows, symlink_target=target)
                self.show(mcp_screen(call=CUT_CALL), MCP_MSG)
                self.watcher.cycle()
                self.assertIn(needle, self.inbox.ops("remind")[-1]["question"])
            self.assertEqual(self.inbox.ops("create"), [])

    def test_1_5_29_layouts_are_accepted(self):
        self.version = "1.5.29"
        self.watcher.cycle()
        self.inbox.answer(aa.DENY)
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [("t7", ["4"])])
        self.core.terminals["t7"]["turn"] = 4
        self.show(mcp_screen(), MCP_MSG)
        self.watcher.cycle()
        self.inbox.answer(aa.DENY)
        self.watcher.cycle()
        self.core.terminals["t7"]["turn"] = 5
        self.show(shell_screen("print(1)", "print(1)"), "Approve RunWorkflow: print(1)")
        self.watcher.cycle()
        self.inbox.answer(aa.DENY)
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [("t7", ["4"]), ("t7", ["4"]), ("t7", ["4"])])

    def test_a_changed_prompt_gets_no_key_and_a_reminder(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")
        amend = shell_screen(marker=4).replace(
            "> 4. No, cancel", "> 4. No, and tell Antigravity CLI what to do differently\n    >")
        self.core.when("terminal.read", 2, lambda: self.core.screens.update(t7=amend))
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        (cancel,) = self.inbox.ops("cancel")
        self.assertEqual(self.inbox.records[cancel["id"]]["status"], "cancelled")
        (note,) = self.inbox.ops("remind")
        self.assertIn("“Allow once” was not typed into agy: the terminal shows another prompt", note["question"])
        self.assertTrue(note["question"].endswith("Answer in the terminal."))

    def test_the_amend_state_gets_no_key(self):
        self.show(mcp_screen(), MCP_MSG)
        self.watcher.cycle()
        self.core.screens["t7"] = mcp_screen(amend=True)
        self.inbox.answer("Deny")
        self.watcher.cycle()
        self.assertEqual((self.core.keys, len(self.inbox.ops("remind"))), ([], 1))

    def test_a_prompt_that_moved_on_after_the_list_gets_no_key(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")
        self.core.when("terminal.get", 1, lambda: self.core.terminals["t7"].update(turn=4))
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        note = self.inbox.ops("remind")[0]["question"]
        self.assertIn("no longer showing", note)
        self.assertNotIn("Answer in the terminal", note)

    def test_a_prompt_that_moved_on_after_the_menu_was_read_gets_no_key(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")
        self.core.when("terminal.get", 2, lambda: self.core.terminals["t7"].update(turn=4))
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        self.assertIn("no longer showing", self.inbox.ops("remind")[0]["question"])

    def test_another_agy_process_in_the_terminal_gets_no_key(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")

        def restarted():
            self.proc.add(81, "agy", 70, exe="/home/u/.local/bin/agy", argv=("agy",), start=1)
            os.rename(self.proc.root / "80", self.proc.root / "gone")
        self.core.when("terminal.get", 1, restarted)
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        self.assertIn("no longer showing", self.inbox.ops("remind")[0]["question"])

    def test_another_core_gets_no_key(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")
        self.core.id = "core-2"
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        self.assertIn("the Herdr core is another one", self.inbox.ops("remind")[0]["question"])

    def test_a_refused_key_was_not_typed_and_a_lost_one_may_have_been(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")
        self.core.key_error = RpcError({"message": "no such terminal"})
        self.watcher.cycle()
        self.assertIn("was not typed into agy: Herdr refused the key", self.inbox.ops("remind")[0]["question"])
        self.core.terminals["t7"]["turn"] = 4
        self.watcher.cycle()
        self.inbox.answer("Deny")
        self.core.key_error = Refusal("Herdr disconnected during terminal.keys; outcome unknown")
        self.watcher.cycle()
        self.assertIn("may not have reached agy: Herdr did not confirm the key",
                      self.inbox.ops("remind")[1]["question"])

    def test_the_foreground_agy_is_the_one_and_a_stopped_one_shows_no_prompt(self):
        # A shell (70) with a stopped agy (80) and another agy in the foreground (90).
        self.stopped(80)
        self.proc.add(90, "agy", 70, exe="/home/u/.local/bin/agy", argv=("agy",))
        self.core.terminals["t7"]["foreground"] = {"pid": 90, "name": "agy"}
        self.watcher.cycle()
        (record,) = self.watcher.records.values()
        self.assertEqual(record["base"][1], 90)
        os.rename(self.proc.root / "90", self.proc.root / "gone")
        self.core.terminals["t7"]["foreground"] = {"pid": 70, "name": "zsh"}
        self.watcher.cycle()
        self.assertEqual((self.watcher.records, len(self.inbox.ops("cancel"))), ({}, 1))

    def test_a_text_reply_is_not_typed(self):
        self.watcher.cycle()
        self.inbox.answer("yes, but only this once")
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        self.assertIn("neither Allow once nor Deny", self.inbox.ops("remind")[0]["question"])

    def test_an_unknown_agy_version_sends_a_reminder_and_types_nothing(self):
        self.version = "1.5.99"
        self.watcher.cycle()
        self.watcher.cycle()
        self.assertEqual(self.inbox.ops("create"), [])
        (note,) = self.inbox.ops("remind")
        self.assertEqual(note["options"], [])
        self.assertTrue(note["question"].splitlines()[0].endswith(": approve in terminal (cannot answer from phone)"))
        self.assertIn("Answer in the terminal: flakelab knows no prompt layout of agy 1.5.99.", note["question"])
        self.assertEqual(self.core.keys, [])

    def test_persisted_unanswerable_record_still_refuses_allow_once(self):
        self.assertEqual(self.watcher.typed({"why": "unknown layout"}, aa.ALLOW), "unknown layout")

    def test_an_unreadable_version_and_an_unknown_kind_say_so(self):
        self.version = None
        self.watcher.cycle()
        self.assertIn("flakelab cannot read the version of this agy", self.inbox.ops("remind")[0]["question"])
        self.version = "1.5.29"
        self.status(msg="Approve WriteFile: /work/x")
        self.core.terminals["t7"]["turn"] = 4
        self.watcher = self.start()  # a version is read once per agy process
        self.watcher.cycle()
        self.assertIn("flakelab knows no WriteFile prompt of agy 1.5.29", self.inbox.ops("remind")[1]["question"])

    def test_a_menu_still_drawing_waits_then_goes_out_as_a_reminder(self):
        self.core.screens["t7"] = "Earlier output\n● Bash(echo hello-trial-one)\n"
        self.watcher.cycle()
        self.assertEqual(self.inbox.ops("remind"), [])
        self.now[0] += aa.SETTLE
        self.watcher.cycle()
        (note,) = self.inbox.ops("remind")
        self.assertIn("flakelab does not recognise the menu on screen", note["question"])
        self.assertEqual(note["options"], [])

    def test_an_expired_record_is_not_pushed_again_even_while_the_screen_flickers(self):
        self.watcher.cycle()
        (create,) = self.inbox.ops("create")
        self.inbox.records[create["id"]]["status"] = "expired"
        self.watcher.cycle()
        self.core.screens["t7"] = "half a redraw\n"
        for _ in range(3):
            self.now[0] += aa.SETTLE
            self.watcher.cycle()
        self.assertEqual(len(self.inbox.ops("create")), 1)

    def test_an_unreachable_inbox_gets_the_same_record_again(self):
        self.inbox.down = True
        self.watcher.cycle()
        self.inbox.down = False
        self.watcher.cycle()
        first, second = self.inbox.ops("create")
        self.assertEqual((first["id"], first["token"]), (second["id"], second["token"]))
        self.assertEqual(len(self.inbox.records), 1)

    def test_a_restart_takes_the_open_record_over(self):
        self.inbox.down = True  # the create may have reached the inbox: its reply was lost
        self.watcher.cycle()
        self.inbox.down = False
        self.watcher.close()
        self.watcher = self.start()
        self.watcher.cycle()
        self.watcher.cycle()
        first, second = self.inbox.ops("create")
        self.assertEqual((first["id"], first["token"]), (second["id"], second["token"]))
        self.assertEqual(len(self.inbox.ops("poll")), 1)
        self.inbox.answer("Allow once")
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [("t7", ["1"])])

    def test_a_killed_service_pushes_nothing_twice(self):
        self.watcher.cycle()  # no close()
        self.watcher = self.start()
        self.watcher.cycle()
        self.assertEqual(len(self.inbox.ops("create")), 1)

    def test_a_restart_does_not_push_an_ended_prompt_again(self):
        self.watcher.cycle()
        (create,) = self.inbox.ops("create")
        self.inbox.records[create["id"]]["status"] = "expired"
        self.watcher.cycle()
        self.watcher.close()
        self.watcher = self.start()
        self.watcher.cycle()
        self.assertEqual(len(self.inbox.ops("create")), 1)

    def test_a_state_file_it_cannot_read_is_a_fresh_start(self):
        (self.base / "state.json").write_text("{not json")
        with patch("sys.stderr"):
            self.watcher = self.start()
        self.watcher.cycle()
        self.assertEqual(len(self.inbox.ops("create")), 1)
        self.assertEqual((self.base / "state.json").stat().st_mode & 0o777, 0o600)

    def test_a_core_gone_past_the_outage_takes_its_records_down(self):
        self.watcher.cycle()
        self.core.down = Refusal("Herdr disconnected")
        self.watcher.cycle()
        self.assertEqual(self.inbox.ops("cancel"), [])  # a restart of the core is short
        self.now[0] += aa.OUTAGE
        self.watcher.cycle()
        (cancel,) = self.inbox.ops("cancel")
        self.assertEqual(self.inbox.records[cancel["id"]]["status"], "cancelled")
        polls = len(self.inbox.ops("poll"))
        self.watcher.cycle()
        self.assertEqual(len(self.inbox.ops("poll")), polls)
        self.core.down = None
        self.watcher.cycle()  # the same prompt is still there: pushed once
        self.assertEqual(len(self.inbox.ops("create")), 1)

    def test_only_agy_tool_approvals_count(self):
        self.status(msg="Trust this folder?")
        self.watcher.cycle()
        self.status(msg=bash_msg("echo hello-trial-one"), app="claude-code")
        self.watcher.cycle()
        self.status(app="antigravity")
        self.core.terminals["t7"]["address"] = "box2/t7"  # another machine's terminal
        self.watcher.cycle()
        self.core.terminals["t7"]["address"] = "t7"
        self.core.terminals["t7"]["foreground"] = {"pid": 1, "name": "init"}  # no agy process under it
        self.watcher.cycle()
        self.assertEqual(self.inbox.posts, [])

    def test_an_unnamed_terminal_is_named_by_its_folder(self):
        self.core.terminals["t7"].update(name="", cwd="/work/lane/")
        self.watcher.cycle()
        self.assertTrue(self.inbox.ops("create")[0]["question"].startswith("terminal t7 (lane) on box1: "))

    def test_no_webhook_ends_the_start_with_2(self):
        empty = self.base / "empty.env"
        empty.write_text("")
        clean = {"HOME": str(self.base), "FLAKELAB_SECRETS_ENV": str(empty), "FLAKELAB_SECRETS_RENDER": str(empty)}
        with patch.dict(os.environ, clean, clear=True), patch("sys.stderr"):
            self.assertEqual(aa.main(), 2)


if __name__ == "__main__":
    unittest.main()
