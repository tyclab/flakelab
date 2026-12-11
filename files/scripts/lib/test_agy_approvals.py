"""lib/agy_approvals.py against agy 1.5.28's measured approval screens, a fake Herdr core, a fake /proc
and a fake question inbox: which prompt becomes a record, when it comes down, and when a key is typed."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import agy_approvals as aa
import questions
from test_session_map import FakeProc

RULE = "─" * 200
BAR = "                    accept-edits · Gemini 4 Neon · xhigh · ▆ 73%(52m)"
SHELL_KEYS = "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command"
MCP_KEYS = "  ↑/↓ Navigate · tab Amend"


def shell_screen(command="echo hello-trial-one", prefix="echo", reason=None, marker=1):
    """agy 1.5.28's shell approval as Herdr's terminal.read returns it (measured 2026-12-11)."""
    options = ["Yes, run command",
               f"Yes, and always allow in this conversation for commands that start with '{prefix}'",
               f"Yes, and always allow for commands that start with '{prefix}' (Persist to settings.json)",
               "No, cancel"]
    head = ["Earlier output", "", f"● Bash({command}) (ctrl+o to expand)", "", "Command", RULE, ""]
    if reason:  # agy wraps at the last space that fits and goes on in column 0
        cut = reason.rfind(" ", 0, 150)
        head += ["Reason: " + reason[:cut], reason[cut + 1:]] if len(reason) > 150 else ["Reason: " + reason]
    return "\n".join(head + ["Requesting permission for:", "   " + command, "", "Run this command?"]
                     + [f"{'>' if number == marker else ' '} {number}. {text}" for number, text in enumerate(options, 1)]
                     + ["", SHELL_KEYS, "esc to cancel" + BAR, "", ""])


# An 80-column terminal: agy wraps a long line at a word and goes on in column 0 (measured).
NARROW = "\n".join([
    "● Bash(echo \"narrow terminal trial with a command long e...) (ctrl+o to expand)", "",
    "Command", "─" * 80, "", "Requesting permission for:",
    "   echo \"narrow terminal trial with a command long enough to wrap twice at",
    "eighty columns: one two three four five six seven eight nine ten\"", "",
    "Run this command?", "> 1. Yes, run command",
    "  2. Yes, and always allow in this conversation for commands that start with", "'echo'",
    "  3. Yes, and always allow for commands that start with 'echo' (Persist to", "settings.json)",
    "  4. No, cancel", "", SHELL_KEYS, "esc to cancel" + BAR])


def mcp_screen(note="first mcp trial", amend=False):
    tool = "trialmcp/echo_note"
    options = ["  1. Yes, allow tool call", f"  2. Yes, and always allow tool '{tool}' in this conversation",
               f"  3. Yes, and always allow tool '{tool}' (Persist to settings.json)"]
    options += (["> 4. No, and tell Antigravity CLI what to do differently", "    >"] if amend
                else ["> 4. No, deny tool call"])
    options += [f"  5. No, and always deny tool '{tool}' in this conversation",
                f"  6. No, and always deny tool '{tool}' (Persist to settings.json)"]
    return "\n".join([f"● {tool}({{\"note\":\"{note}\"}}) (ctrl+o to expand)", "", "MCP", RULE, "", tool, "",
                      "Allow calling this tool?", *options, "",
                      "  enter Submit" if amend else MCP_KEYS, "esc to cancel" + BAR])


class Menu(unittest.TestCase):
    def test_shell_prompt_gives_its_command(self):
        found = aa.menu(shell_screen(), aa.SHELL)
        self.assertEqual((found["subject"], found["reason"]), ("echo hello-trial-one", None))
        self.assertTrue(found["block"].startswith("Command\n"))
        self.assertTrue(found["block"].endswith("\nesc to cancel"))

    def test_auto_mode_escalation_gives_its_reason_over_two_lines(self):
        reason = ("The command sends a POST request to a pre-existing local server on port 18765 that was not "
                  "spawned by the agent in this session, so its side effects cannot be undone.")
        found = aa.menu(shell_screen("curl -s -X POST http://127.0.0.1:18765/x", "curl -s -X POST...", reason), aa.SHELL)
        self.assertEqual(found["subject"], "curl -s -X POST http://127.0.0.1:18765/x")
        self.assertEqual(found["reason"], reason)

    def test_a_narrow_terminal_wraps_lines_into_column_0(self):
        found = aa.menu(NARROW, aa.SHELL)
        self.assertEqual(found["subject"], "echo \"narrow terminal trial with a command long enough to wrap twice at "
                                           "eighty columns: one two three four five six seven eight nine ten\"")

    def test_mcp_prompt_takes_the_arguments_from_its_call_line(self):
        found = aa.menu(mcp_screen(), aa.MCP)
        self.assertEqual(found["subject"], 'trialmcp/echo_note({"note":"first mcp trial"})')

    def test_the_marker_and_the_status_bar_are_not_part_of_the_prompt(self):
        moved = shell_screen(marker=2).replace(BAR, " auto · 74%(40m)")
        self.assertEqual(aa.menu(moved, aa.SHELL)["block"], aa.menu(shell_screen(), aa.SHELL)["block"])

    def test_another_command_is_another_prompt(self):
        self.assertNotEqual(aa.menu(shell_screen("echo two", "echo"), aa.SHELL)["block"],
                            aa.menu(shell_screen(), aa.SHELL)["block"])

    def test_amend_state_layouts_and_screens_it_does_not_know_are_none(self):
        self.assertIsNone(aa.menu(mcp_screen(amend=True), aa.MCP))
        self.assertIsNone(aa.menu(shell_screen(), aa.MCP))
        self.assertIsNone(aa.menu(mcp_screen(), aa.SHELL))
        self.assertIsNone(aa.menu(shell_screen().replace("  4. No, cancel", "  4. No"), aa.SHELL))
        self.assertIsNone(aa.menu(shell_screen().replace("> 1.", "  1."), aa.SHELL))  # no option chosen
        self.assertIsNone(aa.menu(shell_screen().replace(SHELL_KEYS, "  enter Submit"), aa.SHELL))
        self.assertIsNone(aa.menu(shell_screen() + "a status line under the footer\n", aa.SHELL))
        self.assertIsNone(aa.menu("Do you trust the contents of this project?\n> Yes, I trust this folder\n", aa.SHELL))


class FakeCore:
    def __init__(self):
        self.terminals, self.screens, self.keys, self.calls = {}, {}, [], []
        self.after_list = None

    def call(self, method, params):
        self.calls.append(method)
        if method == "terminal.list":
            listed = [dict(terminal) for terminal in self.terminals.values()]
            if self.after_list:
                self.after_list()
            return {"terminals": listed}
        if method == "terminal.get":
            return dict(self.terminals[params["terminal"]])
        if method == "terminal.read":
            return {"text": self.screens[params["terminal"]], "complete": True, "how": "screen"}
        if method == "terminal.keys":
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
        self.proc = FakeProc(Path(tmp.name) / "proc")
        env = patch.dict(os.environ, {"FLAKELAB_PROC_ROOT": str(self.proc.root)})
        env.start()
        self.addCleanup(env.stop)
        # flakelab's launcher (python) runs agy as its child, as in a lane's Herdr terminal.
        self.proc.add(70, "python3", 1)
        self.proc.add(80, "agy", 70, exe="/home/u/.local/bin/agy", argv=("agy",))
        self.core, self.inbox, self.now, self.version = FakeCore(), FakeInbox(), [100.0], "1.5.28"
        self.core.terminals["t7"] = {"address": "t7", "name": "review-lane", "state": "live", "pid": 70, "turn": 3,
                                     "cwd": "/work/lane", "status": {"app": "antigravity", "state": "blocked",
                                                                     "kind": "permission",
                                                                     "msg": "Approve Bash: echo hello-trial-one"}}
        self.core.screens["t7"] = shell_screen()
        self.watcher = aa.Watcher("box1", core=lambda: self.core, transport=lambda: self.inbox,
                                  version=lambda pid: self.version, clock=lambda: self.now[0])

    def status(self, **change):
        self.core.terminals["t7"]["status"] = {**self.core.terminals["t7"]["status"], **change}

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
        self.status(msg="Approve McpTool: trialmcp/echo_note")
        self.core.screens["t7"] = mcp_screen()
        self.watcher.cycle()
        self.assertEqual(self.inbox.ops("create")[0]["question"],
                         'review-lane on box1: allow this MCP tool?\ntrialmcp/echo_note({"note":"first mcp trial"})')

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

    def test_allow_once_is_typed_as_1_into_the_same_prompt(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [("t7", ["1"])])
        (delivered,) = self.inbox.ops("delivered")
        self.assertEqual(self.inbox.records[delivered["id"]]["status"], "delivered")
        self.assertEqual(self.inbox.ops("remind"), [])

    def test_deny_is_typed_as_4_also_with_the_marker_moved(self):
        self.watcher.cycle()
        self.core.screens["t7"] = shell_screen(marker=3)
        self.inbox.answer("Deny")
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [("t7", ["4"])])

    def test_a_changed_prompt_gets_no_key_and_a_reminder(self):
        self.watcher.cycle()
        self.core.screens["t7"] = shell_screen("rm -rf /work/lane", "rm -rf")
        self.inbox.answer("Allow once")
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        (cancel,) = self.inbox.ops("cancel")
        self.assertEqual(self.inbox.records[cancel["id"]]["status"], "cancelled")
        (note,) = self.inbox.ops("remind")
        self.assertIn("“Allow once” was not typed into agy: the terminal shows another prompt", note["question"])
        self.assertTrue(note["question"].endswith("Answer in the terminal."))

    def test_the_amend_state_gets_no_key(self):
        self.status(msg="Approve McpTool: trialmcp/echo_note")
        self.core.screens["t7"] = mcp_screen()
        self.watcher.cycle()
        self.core.screens["t7"] = mcp_screen(amend=True)
        self.inbox.answer("Deny")
        self.watcher.cycle()
        self.assertEqual((self.core.keys, len(self.inbox.ops("remind"))), ([], 1))

    def test_a_prompt_that_moved_on_after_the_look_gets_no_key(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")

        def moved():
            self.core.terminals["t7"]["turn"] = 4
        self.core.after_list = moved
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        self.assertIn("no longer showing", self.inbox.ops("remind")[0]["question"])

    def test_another_agy_process_in_the_terminal_gets_no_key(self):
        self.watcher.cycle()
        self.inbox.answer("Allow once")

        def restarted():
            self.proc.add(81, "agy", 70, exe="/home/u/.local/bin/agy", argv=("agy",), start=1)
            os.rename(self.proc.root / "80", self.proc.root / "gone")
        self.core.after_list = restarted
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])

    def test_a_text_reply_is_not_typed(self):
        self.watcher.cycle()
        self.inbox.answer("yes, but only this once")
        self.watcher.cycle()
        self.assertEqual(self.core.keys, [])
        self.assertIn("neither Allow once nor Deny", self.inbox.ops("remind")[0]["question"])

    def test_an_unknown_agy_version_says_so_and_types_nothing(self):
        self.version = "1.5.29"
        self.watcher.cycle()
        self.assertIn("A phone answer cannot be typed (agy 1.5.29 has no prompt layout flakelab knows)",
                      self.inbox.ops("create")[0]["question"])
        self.inbox.answer("Allow once")
        self.watcher.cycle()
        self.assertEqual((self.core.keys, len(self.inbox.ops("remind"))), ([], 1))

    def test_a_menu_still_drawing_waits_then_goes_out_as_unanswerable(self):
        self.core.screens["t7"] = "Earlier output\n● Bash(echo hello-trial-one)\n"
        self.watcher.cycle()
        self.assertEqual(self.inbox.ops("create"), [])
        self.now[0] += aa.SETTLE
        self.watcher.cycle()
        self.assertIn("flakelab does not recognise the menu on screen", self.inbox.ops("create")[0]["question"])

    def test_an_expired_record_is_not_pushed_again(self):
        self.watcher.cycle()
        (create,) = self.inbox.ops("create")
        self.inbox.records[create["id"]]["status"] = "expired"
        for _ in range(3):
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

    def test_only_agy_tool_approvals_count(self):
        self.status(msg="Trust this folder?")
        self.watcher.cycle()
        self.status(msg="Approve Bash: echo hello-trial-one", app="claude-code")
        self.watcher.cycle()
        self.status(app="antigravity")
        self.core.terminals["t7"]["pid"] = 1  # no agy process under it
        self.watcher.cycle()
        self.assertEqual(self.inbox.posts, [])

    def test_stop_takes_every_open_record_down(self):
        self.watcher.cycle()
        self.watcher.close()
        (cancel,) = self.inbox.ops("cancel")
        self.assertEqual(self.inbox.records[cancel["id"]]["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
