"""Protocol, correlation, cancellation and credential handling without a live inbox."""

import io
import json
import os
import tempfile
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

import questions


def lines(output):
    return [json.loads(line) for line in output.getvalue().splitlines()]


def dialog_requests(output):
    return [m for m in lines(output) if m.get("method") == "elicitation/create"]


def cancellations(output):
    return [m for m in lines(output) if m.get("method") == "notifications/cancelled"]


class FakeTransport:
    def __init__(self, output=None):
        self.calls = []
        self.timeouts = []
        self.created = threading.Event()
        self.answer = threading.Event()
        self.output, self.dialog_before_create = output, None
        self.answer_reply = {"status": "delivered"}
        self.fail_answer = None  # None | "protocol" | "network"
        self.fail_delivered = False
        self.down = False
        self.reject_create = False
        self.inbox_answers, self.questions = {}, {}  # question text -> its inbox answer; record id -> question

    def post(self, body, timeout=10):
        self.calls.append(body)
        self.timeouts.append(timeout)
        if body["op"] == "create":
            self.questions[body["id"]] = body["question"]
        if self.down:
            raise ConnectionError("down")
        if body["op"] == "create" and self.reject_create:
            raise questions.ProtocolError("rejected")
        if body["op"] == "create" and self.dialog_before_create is None:
            self.dialog_before_create = bool(self.output and dialog_requests(self.output))
        self.created.set()
        if body["op"] == "answer":
            if self.fail_answer == "protocol":
                raise questions.ProtocolError("rejected")
            if self.fail_answer == "network":
                raise ConnectionError("down")
            return self.answer_reply
        if body["op"] in {"create", "poll"}:
            if self.questions[body["id"]] in self.inbox_answers:
                return {"status": "answered", "answer": self.inbox_answers[self.questions[body["id"]]]}
            return {"status": "answered", "answer": "Use the blue one"} if self.answer.is_set() else {"status": "pending"}
        if body["op"] == "delivered" and self.fail_delivered:
            raise ConnectionError("down")
        return {"status": "cancelled" if body["op"] == "cancel" else "delivered"}


class StolenOnceLock:
    """A lock whose next non-blocking acquire fails once armed, like a queued call grabbing it first."""

    def __init__(self):
        self.lock, self.armed = threading.Lock(), False

    def acquire(self, blocking=True, timeout=-1):
        if self.armed and not blocking:
            self.armed = False
            return False
        return self.lock.acquire(blocking, timeout)

    def release(self):
        self.lock.release()


class BreakableOutput(io.StringIO):
    """stdout after the client died: every write raises."""

    broken = False

    def write(self, text):
        if self.broken:
            raise BrokenPipeError("client gone")
        return super().write(text)


class QuestionTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.transport = FakeTransport(self.output)
        self.server = questions.Server("claude", self.output, lambda: self.transport, interval=0.001)
        self.addCleanup(self.server.run, io.StringIO())

    def init(self, elicitation=True):
        capabilities = {"elicitation": {"form": {}, "url": {}}} if elicitation else {}
        self.server.handle({"id": 0, "method": "initialize",
                            "params": {"protocolVersion": "2025-06-18", "capabilities": capabilities}})
        self.output.seek(0)
        self.output.truncate()

    def reply(self, dialog_id, result):
        self.server.handle({"jsonrpc": "2.0", "id": dialog_id, "result": result})

    def start_without_create(self, ident=1):
        self.server.handle({"id": ident, "method": "tools/call", "params": {
            "name": "ask_question", "arguments": {"question": "Which colour?", "options": ["Red", "Blue"]}}})
        for _ in range(100):
            if dialog_requests(self.output):
                break
            time.sleep(0.01)
        with self.server.lock:
            return self.server.active[ident][1]

    def accept(self, content):
        [request] = dialog_requests(self.output)[-1:]
        self.reply(request["id"], {"action": "accept", "content": content})

    def result(self):
        [line] = [m for m in lines(self.output) if "result" in m and "method" not in m]
        return json.loads(line["result"]["content"][0]["text"])

    def start(self, ident=1, arguments=None):
        self.server.handle({"id": ident, "method": "tools/call", "params": {
            "name": "ask_question",
            "arguments": arguments or {"question": "Which colour?", "options": ["Red", "Blue"]}}})
        self.assertTrue(self.transport.created.wait(1))
        with self.server.lock:
            return self.server.active[ident][1]

    def test_both_clients_receive_answer_on_original_request(self):
        for agent in ("claude", "codex"):
            with self.subTest(agent=agent):
                output, transport = io.StringIO(), FakeTransport()
                transport.answer.set()
                server = questions.Server(agent, output, lambda: transport)
                server.ask(42, {"question": "Choose", "context": "Full detail " * 1000}, threading.Event())
                message = json.loads(output.getvalue())
                self.assertEqual(message["id"], 42)
                self.assertEqual(json.loads(message["result"]["content"][0]["text"])["answer"], "Use the blue one")
                self.assertEqual(transport.calls[0]["agent"], agent)
                self.assertEqual(transport.calls[-1]["op"], "delivered")

    def test_cancellation_clears_inbox_without_returning_an_answer(self):
        thread = self.start()
        self.server.handle({"method": "notifications/cancelled", "params": {"requestId": 1}})
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.transport.calls[-1]["op"], "cancel")
        self.assertEqual(self.output.getvalue(), "")

    def test_other_request_remains_live_after_one_is_cancelled(self):
        first, second = self.start(1), self.start(2)
        self.server.handle({"method": "notifications/cancelled", "params": {"requestId": 1}})
        first.join(1)
        self.transport.answer.set()
        second.join(1)
        self.assertEqual(json.loads(self.output.getvalue())["id"], 2)
        creates = [call for call in self.transport.calls if call["op"] == "create"]
        self.assertNotEqual(creates[0]["id"], creates[1]["id"])
        self.assertNotEqual(creates[0]["token"], creates[1]["token"])

    def test_timeout_is_an_error_not_an_answer(self):
        self.server.timeout = 0.01
        self.server.ask(9, {"question": "Choose"}, threading.Event())
        self.assertTrue(json.loads(self.output.getvalue())["result"]["isError"])
        self.assertEqual(self.transport.calls[-1]["op"], "cancel")

    def test_eof_cancels_pending_calls(self):
        thread = self.start()
        self.server.run(io.StringIO())
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.transport.calls[-1]["op"], "cancel")

    def test_a_removed_start_directory_still_asks(self):
        self.init(elicitation=False)
        with patch.object(questions.os, "getcwd", side_effect=FileNotFoundError(2, "No such file or directory")), \
                patch.dict(questions.os.environ, {"PWD": "/gone/worktree"}):
            thread = self.start()
            self.transport.answer.set(); thread.join(1)
        self.assertEqual(self.result()["answer"], "Use the blue one")
        [create] = [c for c in self.transport.calls if c["op"] == "create"]
        self.assertEqual(create["project"], "/gone/worktree")

    def test_invalid_arguments_do_not_post(self):
        self.server.ask(1, {"question": "", "options": [3]}, threading.Event())
        self.assertEqual(self.transport.calls, [])
        self.assertTrue(json.loads(self.output.getvalue())["result"]["isError"])

    def test_discovery_negotiates_supported_protocol(self):
        self.server.handle({"id": 1, "method": "initialize", "params": {"protocolVersion": "2026-07-28"}})
        self.server.handle({"id": 2, "method": "tools/list"})
        first, second = map(json.loads, self.output.getvalue().splitlines())
        self.assertEqual(first["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(second["result"]["tools"][0]["name"], "ask_question")

    def test_tool_text_says_what_each_surface_shows(self):
        # 2026-10-26: "Relevant details the user needs to decide" put the choice in context, which
        # the dialog collapsed and the phone never showed; each text must say where it appears.
        self.server.handle({"id": 1, "method": "initialize", "params": {}})
        self.server.handle({"id": 2, "method": "tools/list"})
        init, listing = map(json.loads, self.output.getvalue().splitlines())
        [tool] = listing["result"]["tools"]
        fields = tool["inputSchema"]["properties"]
        for text in (init["result"]["instructions"], tool["description"]):
            self.assertIn("three lines", text)
            self.assertIn("inbox record", text)
        self.assertIn("first line names the target and decision", fields["question"]["description"])
        self.assertIn("only the inbox record shows it in full", fields["context"]["description"])
        self.assertIn("20 characters", fields["options"]["description"])
        self.assertIn("only one or two options become phone and watch buttons", fields["options"]["description"])

    def test_secret_file_is_read_without_executing_shell(self):
        with tempfile.TemporaryDirectory() as temp:
            secret = Path(temp) / "secret.env"
            marker = Path(temp) / "should-not-exist"
            secret.write_text(f"UNRELATED=$(touch {marker})\nexport NOTIFY_WEBHOOK_URL='https://ha.invalid/api/webhook/test-secret'\n")
            with patch.dict("os.environ", {"FLAKELAB_SECRETS_ENV": str(secret), "NOTIFY_WEBHOOK_URL": ""}):
                self.assertEqual(questions.endpoint(), "https://ha.invalid/api/webhook/test-secret-questions")
            self.assertFalse(marker.exists())

    def test_http_errors_never_reveal_secret_url(self):
        with patch.dict("os.environ", {"NOTIFY_WEBHOOK_URL": "https://ha.invalid/api/webhook/test-secret"}):
            transport = questions.Transport()
        with patch.object(transport.opener, "open", side_effect=OSError(transport.url)):
            with self.assertRaises(ConnectionError) as raised:
                transport.post({})
        self.assertNotIn("test-secret", str(raised.exception))


    def test_http_400_is_a_protocol_error_without_the_secret(self):
        with patch.dict("os.environ", {"NOTIFY_WEBHOOK_URL": "https://ha.invalid/api/webhook/test-secret"}):
            transport = questions.Transport()
        for code, expected in ((400, questions.ProtocolError), (503, ConnectionError)):
            error = urllib.error.HTTPError(transport.url, code, "boom", {}, None)
            with patch.object(transport.opener, "open", side_effect=error):
                with self.assertRaises(expected) as raised:
                    transport.post({})
            self.assertNotIn("test-secret", str(raised.exception))

    def test_recovery_timeout_is_forwarded_to_the_http_transport(self):
        with patch.dict("os.environ", {"NOTIFY_WEBHOOK_URL": "https://ha.invalid/api/webhook/test-secret"}):
            transport = questions.Transport()
        with patch.object(transport.opener, "open", side_effect=TimeoutError) as opened:
            with self.assertRaises(ConnectionError):
                transport.post({}, timeout=1)
        self.assertEqual(opened.call_args.kwargs["timeout"], 1)

    def test_dialog_is_requested_before_the_inbox_when_the_client_can_show_it(self):
        self.init()
        self.start()
        [request] = dialog_requests(self.output)
        self.assertTrue(request["id"].startswith("q-"))
        # Short options ride in the message, numbered, and one typed field takes a number or words:
        # Claude Code shows three message lines and needs no picker navigation that way.
        self.assertEqual(request["params"]["message"], "Which colour?\n1) Red  2) Blue")
        schema = request["params"]["requestedSchema"]
        self.assertEqual(list(schema["properties"]), ["answer"])
        self.assertEqual(schema["required"], ["answer"])
        self.assertEqual(schema["properties"]["answer"]["maxLength"], 12000)
        self.assertIn("number", schema["properties"]["answer"]["description"])
        self.assertTrue(self.transport.dialog_before_create)

    def test_context_follows_the_numbered_options(self):
        self.init()
        self.start(arguments={"question": "Which colour?", "context": "Because.", "options": ["Red", "Blue"]})
        [request] = dialog_requests(self.output)
        self.assertEqual(request["params"]["message"], "Which colour?\n1) Red  2) Blue\nBecause.")

    def test_the_third_dialog_line_shows_the_context_not_a_blank(self):
        # A one-line question with two short options is the shape the tool asks for: the dialog's
        # third line is the context's first, wrapped like the question, never a blank separator.
        context = "Background " * 30 + "\n\nSecond paragraph."
        self.init()
        self.start(arguments={"question": "Merge !752 now? I recommend yes.", "context": context,
                              "options": ["Merge now", "Wait"]})
        [request] = dialog_requests(self.output)
        lines = request["params"]["message"].split("\n")
        self.assertEqual(lines[:questions.MESSAGE_LINES], [
            "Merge !752 now? I recommend yes.", "1) Merge now  2) Wait", questions.wrapped(context)[0]])
        self.assertTrue(all(len(line) <= questions.LINE for line in lines))
        self.assertEqual(lines[2:], questions.wrapped(context))

    LONG = ("Should the mailrelay container get a tmpfs on /run so a stale rsyslogd pid file can no longer "
            "stop its logger after a restart, or do you prefer the entrypoint hook that deletes the file?")

    def test_a_long_question_is_wrapped_into_lines_the_dialog_can_show(self):
        # Claude Code cuts each message line at the terminal width instead of wrapping it.
        self.init(); self.start(arguments={"question": self.LONG + "\n\nSecond paragraph."})
        [request] = dialog_requests(self.output)
        lines = request["params"]["message"].split("\n")
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(len(line) <= 100 for line in lines))
        self.assertEqual(" ".join(lines[:2]), self.LONG)
        self.assertEqual(lines[2:], ["", "Second paragraph."])

    def test_options_move_to_the_field_when_the_question_needs_the_message_lines(self):
        self.init()
        thread = self.start(arguments={"question": self.LONG + "\nThird line.", "options": ["Red", "Blue"]})
        [request] = dialog_requests(self.output)
        lines = request["params"]["message"].split("\n")
        self.assertEqual((" ".join(lines[:2]), lines[2:]), (self.LONG, ["Third line."]))
        schema = request["params"]["requestedSchema"]
        self.assertEqual(schema["properties"]["answer"]["description"], "1) Red  2) Blue, or your own words")
        self.accept({"answer": "2"}); thread.join(1)
        self.assertEqual(self.result()["answer"], "Blue")

    def test_two_question_lines_leave_one_message_line_for_the_options(self):
        self.init(); self.start(arguments={"question": "Which colour?\nSecond line.", "options": ["Red", "Blue"]})
        [request] = dialog_requests(self.output)
        self.assertEqual(request["params"]["message"], "Which colour?\nSecond line.\n1) Red  2) Blue")

    def test_wrapped_question_with_wide_options_keeps_the_picker(self):
        wide = [f"Option {i} " + "x" * 35 for i in range(1, 5)]      # two message lines, too long for one
        self.init(); self.start(arguments={"question": self.LONG, "options": wide})
        [request] = dialog_requests(self.output)
        self.assertEqual(request["params"]["requestedSchema"]["properties"]["choice"]["enum"], wide)

    def test_options_pack_into_two_lines_or_keep_the_picker(self):
        wide = [f"Option {i} " + "x" * 35 for i in range(1, 6)]     # 44 characters each
        self.init(); self.start(arguments={"question": "Pick", "options": wide[:4]})
        [request] = dialog_requests(self.output)
        self.assertEqual(request["params"]["message"].split("\n"), [
            "Pick", f"1) {wide[0]}  2) {wide[1]}", f"3) {wide[2]}  4) {wide[3]}"])
        self.setUp(); self.init(); self.start(arguments={"question": "Pick", "options": wide})
        [request] = dialog_requests(self.output)
        self.assertEqual(request["params"]["message"], "Pick")
        schema = request["params"]["requestedSchema"]
        self.assertEqual(schema["properties"]["choice"]["enum"], wide)
        # Codex lays the fields out by property name: "choice" must sort before the free text.
        self.assertEqual(list(schema["properties"]), ["choice", "text"])
        self.assertEqual(schema["properties"]["text"]["maxLength"], 12000)
        self.assertNotIn("required", schema)

    def test_free_text_question_requires_the_answer_field(self):
        self.init()
        self.server.handle({"id": 1, "method": "tools/call", "params": {"name": "ask_question",
                            "arguments": {"question": "Why?", "context": "Because."}}})
        self.assertTrue(self.transport.created.wait(1))
        [request] = dialog_requests(self.output)
        self.assertEqual(request["params"]["message"], "Why?\nBecause.")
        self.assertEqual(request["params"]["requestedSchema"]["required"], ["answer"])
        self.assertNotIn("choice", request["params"]["requestedSchema"]["properties"])

    def test_no_dialog_without_the_capability(self):
        self.init(elicitation=False)
        self.start()
        self.transport.answer.set()
        self.server.active[1][1].join(1)
        self.assertEqual(dialog_requests(self.output), [])
        self.assertEqual([m for m in lines(self.output) if "method" in m], [])

    def test_unknown_response_ids_are_ignored(self):
        self.server.handle({"jsonrpc": "2.0", "id": "q-99", "result": {"action": "accept"}})
        self.assertEqual(self.output.getvalue(), "")

    def test_terminal_answer_is_recorded_and_returned(self):
        self.init(); thread = self.start()
        self.accept({"answer": "2"}); thread.join(1)
        self.assertEqual(self.result() | {"question_id": None}, {"status": "answered", "answer": "Blue",
                                                                 "source": "terminal", "question_id": None})
        ops = [c["op"] for c in self.transport.calls]
        self.assertEqual(ops[0], "create"); self.assertEqual(ops[-1], "answer")
        self.assertNotIn("delivered", ops)
        self.assertEqual(self.transport.calls[-1]["answer"], "Blue")

    def test_a_number_or_an_option_prefix_answers_with_the_option_text(self):
        for typed, expected in (("2", "Blue"), (" 1) ", "Red"), ("1.", "Red"), ("blue", "Blue"), ("bl", "Blue"),
                                ("Purple", "Purple"), ("2 of them", "2 of them"), ("3", "3"), ("0", "0")):
            with self.subTest(typed=typed):
                self.setUp(); self.init(); thread = self.start()
                self.accept({"answer": typed}); thread.join(1)
                self.assertEqual(self.result()["answer"], expected)
                self.assertEqual(self.transport.calls[-1]["answer"], expected)

    def test_an_ambiguous_prefix_stays_free_text(self):
        self.init(); thread = self.start(arguments={"question": "Which?", "options": ["Red", "Rose"]})
        self.accept({"answer": "r"}); thread.join(1)
        self.assertEqual(self.result()["answer"], "r")

    def test_picker_answer_prefers_text_then_choice(self):
        wide = [f"Option {i} " + "x" * 35 for i in range(1, 6)]
        for content, expected in (({"choice": wide[0], "text": " Purple "}, "Purple"),
                                  ({"choice": wide[0], "text": "  "}, wide[0])):
            with self.subTest(content=content):
                self.setUp(); self.init()
                thread = self.start(arguments={"question": "Pick", "options": wide})
                self.accept(content); thread.join(1)
                self.assertEqual(self.result()["answer"], expected)

    def test_empty_accept_reopens_the_dialog(self):
        self.init(); thread = self.start()
        self.accept({})
        for _ in range(100):
            if len(dialog_requests(self.output)) == 2:
                break
            time.sleep(0.01)
        self.assertEqual(len(dialog_requests(self.output)), 2)
        self.accept({"answer": "1"}); thread.join(1)
        self.assertEqual(self.result()["answer"], "Red")

    def test_inbox_wins_a_tie(self):
        self.init(); thread = self.start()
        self.transport.answer_reply = {"status": "answered", "answer": "Red"}
        self.accept({"answer": "Blue"}); thread.join(1)
        result = self.result()
        self.assertEqual((result["answer"], result["source"], result["discarded_terminal_answer"]),
                         ("Red", "inbox", "Blue"))
        self.assertEqual(self.transport.calls[-1]["op"], "delivered")

    def test_cancelled_inbox_turns_a_terminal_answer_into_an_error(self):
        self.init(); thread = self.start()
        self.transport.answer_reply = {"status": "cancelled"}
        self.accept({"answer": "Blue"}); thread.join(1)
        self.assertTrue(lines(self.output)[-1]["result"]["isError"])

    def test_inbox_answer_carries_its_source(self):
        self.init(elicitation=False); thread = self.start()
        self.transport.answer.set(); thread.join(1)
        self.assertEqual(self.result()["source"], "inbox")

    def test_inbox_answer_cancels_the_dialog_once(self):
        self.init(); thread = self.start()
        self.transport.answer.set(); thread.join(1)
        [cancelled] = cancellations(self.output)
        self.assertEqual(cancelled["params"]["requestId"], dialog_requests(self.output)[0]["id"])
        self.accept({"answer": "1"})
        self.assertEqual(len([m for m in lines(self.output) if "result" in m and "method" not in m]), 1)
        self.assertEqual(self.result()["source"], "inbox")

    def test_decline_keeps_waiting_for_the_inbox(self):
        self.init(); thread = self.start()
        [request] = dialog_requests(self.output)
        self.reply(request["id"], {"action": "decline"})
        time.sleep(0.02)
        self.assertEqual([c["op"] for c in self.transport.calls if c["op"] not in {"create", "poll"}], [])
        self.transport.answer.set(); thread.join(1)
        self.assertEqual(cancellations(self.output), [])
        self.assertEqual(self.result()["source"], "inbox")

    def test_elicitation_error_is_a_decline(self):
        self.init(); thread = self.start()
        [request] = dialog_requests(self.output)
        self.server.handle({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": "no"}})
        self.transport.answer.set(); thread.join(1)
        self.assertEqual(self.result()["source"], "inbox")

    def test_call_cancellation_closes_dialog(self):
        self.init(); thread = self.start()
        self.server.handle({"method": "notifications/cancelled", "params": {"requestId": 1}})
        thread.join(1)
        self.assertEqual(len(cancellations(self.output)), 1)
        self.assertEqual(self.transport.calls[-1]["op"], "cancel")
        self.assertEqual([m for m in lines(self.output) if "result" in m and "method" not in m], [])

    def test_eof_and_expiry_close_dialogs(self):
        self.init(); thread = self.start()
        self.server.run(io.StringIO()); thread.join(1)
        self.assertEqual(len(cancellations(self.output)), 1)
        self.setUp(); self.init(); self.server.timeout = 0.01
        self.server.ask(9, {"question": "Choose"}, threading.Event())
        self.assertEqual(len(cancellations(self.output)), 1)
        self.assertTrue(lines(self.output)[-1]["result"]["isError"])

    def creates(self):
        return len([c for c in self.transport.calls if c["op"] == "create"])

    def wait_for_creates(self, count):
        for _ in range(400):
            if self.creates() >= count:
                return
            time.sleep(0.005)
        self.fail(f"only {self.creates()} create attempts")

    def test_dialog_outlives_an_unreachable_inbox(self):
        self.init(); self.transport.down = True
        thread = self.start_without_create()
        self.wait_for_creates(3)
        self.accept({"answer": "Blue"}); thread.join(2)
        result = self.result()
        self.assertEqual((result["answer"], result["source"], result["inbox"]), ("Blue", "terminal", "unavailable"))

    def test_inbox_recovers_after_the_initial_create_failures(self):
        self.init(); self.transport.down = True
        thread = self.start_without_create()
        self.wait_for_creates(4)
        self.transport.down = False
        self.transport.answer.set()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.result()["source"], "inbox")
        creates = [c for c in self.transport.calls if c["op"] == "create"]
        self.assertTrue(all(c == creates[0] for c in creates))
        self.assertEqual(len(dialog_requests(self.output)), 1)
        self.assertEqual(len(cancellations(self.output)), 1)
        self.assertEqual(self.transport.calls[-1]["op"], "delivered")

    def test_terminal_answer_is_recorded_after_the_inbox_recovers(self):
        self.init(); self.transport.down = True
        thread = self.start_without_create()
        self.wait_for_creates(4)
        self.transport.down = False
        self.assertTrue(self.transport.created.wait(1))
        self.accept({"answer": "Blue"}); thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.result()["source"], "terminal")
        self.assertNotIn("inbox", self.result())
        self.assertEqual(self.transport.calls[-1]["op"], "answer")

    def test_terminal_answer_during_outage_stops_recovery_without_late_questions(self):
        self.init(); self.transport.down = True
        entered = threading.Event()
        post = self.transport.post

        def hold_fourth_create(body, timeout=10):
            if body["op"] == "create" and self.creates() == 3:
                entered.set()
                threading.Event().wait(timeout)
            return post(body, timeout=timeout)

        self.transport.post = hold_fourth_create
        thread = self.start_without_create()
        self.assertTrue(entered.wait(1))
        started = time.monotonic()
        self.accept({"answer": "Blue"})
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.result()["inbox"], "unavailable")
        self.assertEqual(self.creates(), 4)
        self.assertEqual(self.transport.timeouts, [10, 10, 10, 1])
        finished_calls = list(self.transport.calls)
        self.transport.down = False
        time.sleep(0.02)
        self.assertEqual(self.transport.calls, finished_calls)
        self.assertEqual(self.server.active, {})

    def test_existing_inbox_recovers_after_a_minute_of_poll_failures(self):
        now = [100.0]
        with patch.object(questions, "time", SimpleNamespace(monotonic=lambda: now[0])):
            self.init(); thread = self.start()
            self.transport.down = True
            for _ in range(2):
                target = len(self.transport.calls) + 2
                for _ in range(200):
                    if len(self.transport.calls) >= target:
                        break
                    time.sleep(0.005)
                self.assertGreaterEqual(len(self.transport.calls), target)
                now[0] = 162.0
            self.transport.down = False
            self.transport.answer.set()
            thread.join(1)
            self.assertFalse(thread.is_alive())
            self.assertEqual(self.result()["source"], "inbox")
            self.assertEqual(self.creates(), 1)

    def test_cancel_during_outage_stops_recovery_without_late_questions(self):
        self.init(); self.transport.down = True
        thread = self.start_without_create()
        self.wait_for_creates(4)
        self.server.handle({"method": "notifications/cancelled", "params": {"requestId": 1}})
        thread.join(1)
        self.assertFalse(thread.is_alive())
        finished_calls = list(self.transport.calls)
        self.transport.down = False
        time.sleep(0.02)
        self.assertEqual(self.transport.calls, finished_calls)
        self.assertEqual(len(cancellations(self.output)), 1)
        self.assertEqual([m for m in lines(self.output) if "result" in m and "method" not in m], [])

    def test_headless_outage_still_fails_after_three_creates(self):
        self.init(elicitation=False); self.transport.down = True
        self.server.ask(1, {"question": "Choose"}, threading.Event())
        self.assertEqual(self.creates(), 3)
        self.assertTrue(lines(self.output)[-1]["result"]["isError"])
        self.assertEqual(dialog_requests(self.output), [])
        finished_calls = list(self.transport.calls)
        self.transport.down = False
        time.sleep(0.02)
        self.assertEqual(self.transport.calls, finished_calls)

    def test_protocol_rejection_is_not_retried_with_a_dialog(self):
        self.init(); self.transport.reject_create = True
        self.server.ask(1, {"question": "Choose"}, threading.Event())
        self.assertEqual(self.creates(), 1)
        self.assertTrue(lines(self.output)[-1]["result"]["isError"])
        self.assertEqual(len(cancellations(self.output)), 1)

    def test_declined_dialog_with_unreachable_inbox_is_the_usual_error(self):
        self.init(); self.transport.down = True
        thread = self.start_without_create()
        [request] = dialog_requests(self.output)
        self.reply(request["id"], {"action": "decline"}); thread.join(2)
        self.assertTrue(lines(self.output)[-1]["result"]["isError"])

    def test_rejected_answer_op_falls_back_to_cancel(self):
        self.init(); thread = self.start()
        self.transport.fail_answer = "protocol"
        self.accept({"answer": "Blue"}); thread.join(1)
        self.assertEqual(self.result()["inbox"], "unsupported")
        self.assertEqual(self.transport.calls[-1]["op"], "cancel")

    def test_answer_op_network_failure_retries_then_reports_unavailable(self):
        self.init(); self.server.answer_retry = 0.02; thread = self.start()
        self.transport.fail_answer = "network"
        self.accept({"answer": "Blue"}); thread.join(2)
        self.assertEqual(self.result()["inbox"], "unavailable")
        self.assertGreater(len([c for c in self.transport.calls if c["op"] == "answer"]), 1)
        self.assertNotIn("cancel", [c["op"] for c in self.transport.calls])

    def test_dialogs_are_serialised(self):
        self.init(); first, second = self.start(1), self.start(2)
        time.sleep(0.02)
        self.assertEqual(len(dialog_requests(self.output)), 1)
        self.transport.answer.set()            # inbox answers both
        first.join(1); second.join(1)
        self.assertLessEqual(len(dialog_requests(self.output)), 2)
        results = [m for m in lines(self.output) if "result" in m and "method" not in m]
        self.assertEqual(sorted(m["id"] for m in results), [1, 2])

    def test_queued_dialog_opens_when_the_first_resolves(self):
        self.init(); first, second = self.start(1), self.start(2)
        self.accept({"answer": "1"}); first.join(1)
        for _ in range(100):
            if len(dialog_requests(self.output)) == 2:
                break
            time.sleep(0.01)
        self.assertEqual(len(dialog_requests(self.output)), 2)
        self.accept({"answer": "2"}); second.join(1)
        answers = sorted(json.loads(m["result"]["content"][0]["text"])["answer"]
                         for m in lines(self.output) if "result" in m and "method" not in m)
        self.assertEqual(answers, ["Blue", "Red"])

    def test_tie_win_survives_a_failed_delivered_post(self):
        self.init(); thread = self.start()
        self.transport.answer_reply = {"status": "answered", "answer": "Red"}
        self.transport.fail_delivered = True
        self.accept({"answer": "Blue"}); thread.join(1)
        self.assertEqual((self.result()["answer"], self.result()["source"]), ("Red", "inbox"))
        ops = [c["op"] for c in self.transport.calls]
        self.assertEqual(ops[-1], "delivered")
        self.assertNotIn("cancel", ops)

    def test_broken_output_still_cancels_the_inbox_and_frees_the_dialog_lock(self):
        self.output = BreakableOutput()
        self.transport = FakeTransport(self.output)
        self.server = questions.Server("claude", self.output, lambda: self.transport, interval=0.001)
        self.init(); thread = self.start()
        self.output.broken = True
        self.server.run(io.StringIO()); thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.transport.calls[-1]["op"], "cancel")
        self.assertTrue(self.server.dialog_lock.acquire(blocking=False))
        self.assertEqual(self.server.active, {})

    def test_malformed_dialog_reply_is_a_decline(self):
        self.init(); thread = self.start()
        [request] = dialog_requests(self.output)
        self.reply(request["id"], "accept")
        self.transport.answer.set(); thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.result()["source"], "inbox")

    def test_cancelled_call_gets_no_terminal_result(self):
        self.init(); thread = self.start()
        self.transport.fail_answer = "network"          # answer op keeps retrying
        self.accept({"answer": "Blue"})
        for _ in range(100):
            if any(c["op"] == "answer" for c in self.transport.calls):
                break
            time.sleep(0.01)
        self.server.handle({"method": "notifications/cancelled", "params": {"requestId": 1}})
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual([m for m in lines(self.output) if "result" in m and "method" not in m], [])

    def test_cancellation_reason_names_the_cause(self):
        self.init(); thread = self.start()
        self.server.handle({"method": "notifications/cancelled", "params": {"requestId": 1}})
        thread.join(1)
        self.assertEqual(cancellations(self.output)[0]["params"]["reason"], "call cancelled")
        self.setUp(); self.init(); self.server.timeout = 0.01
        self.server.ask(9, {"question": "Choose"}, threading.Event())
        self.assertEqual(cancellations(self.output)[0]["params"]["reason"], "question expired or closed")
        self.setUp(); self.init(); thread = self.start()
        self.transport.answer.set(); thread.join(1)
        self.assertEqual(cancellations(self.output)[0]["params"]["reason"], "answered from the inbox")

    def test_terminal_answer_continues_the_create_count(self):
        self.init(); self.transport.down = True; self.server.interval = 0.05
        thread = self.start_without_create()
        self.wait_for_creates(1)
        self.accept({"answer": "Blue"}); thread.join(3)
        self.assertEqual(self.result()["inbox"], "unavailable")
        self.assertEqual(self.creates(), 3)

    def test_outage_empty_accept_waits_for_a_stolen_lock(self):
        self.init(); self.transport.down = True
        self.server.dialog_lock = StolenOnceLock()
        thread = self.start_without_create()
        self.wait_for_creates(3)
        self.server.dialog_lock.armed = True
        self.accept({})
        for _ in range(200):
            if len(dialog_requests(self.output)) == 2:
                break
            time.sleep(0.005)
        self.assertEqual(len(dialog_requests(self.output)), 2)
        self.accept({"answer": "1"}); thread.join(2)
        self.assertEqual((self.result()["answer"], self.result()["inbox"]), ("Red", "unavailable"))

    def test_expiry_during_inbox_recovery_reports_expiry(self):
        self.init(); self.transport.down = True; self.server.timeout = 0.2
        thread = self.start_without_create(); thread.join(3)
        self.assertFalse(thread.is_alive())
        [line] = [m for m in lines(self.output) if "result" in m and "method" not in m]
        self.assertTrue(line["result"]["isError"])
        self.assertIn("expired", line["result"]["content"][0]["text"])

    DECISIONS = {"questions": [{"question": "Which colour?", "options": ["Red", "Blue"]},
                               {"question": "Which size?", "context": "Shelf width.", "options": ["Small", "Large"]}]}

    def wait_for_dialogs(self, count):
        for _ in range(400):
            if len(dialog_requests(self.output)) >= count:
                return dialog_requests(self.output)
            time.sleep(0.005)
        self.fail(f"only {len(dialog_requests(self.output))} dialogs")

    def test_several_decisions_are_separate_records_with_dialogs_in_turn(self):
        self.init()
        self.server.dialog_lock.acquire()              # another call's dialog is open
        entered, go, post = threading.Event(), threading.Event(), self.transport.post

        def slow_first_create(body, timeout=10):
            if body["op"] == "create" and body["question"].startswith("[1/2]"):
                entered.set(); go.wait(1)
            return post(body, timeout)

        self.transport.post = slow_first_create
        thread = self.start(arguments=self.DECISIONS)
        self.assertTrue(entered.wait(1))
        self.server.dialog_lock.release()              # free while the first decision cannot take it yet
        time.sleep(0.02)
        self.assertEqual(dialog_requests(self.output), [])   # the second waits for the first
        go.set()
        [first] = self.wait_for_dialogs(1)
        self.assertEqual(first["params"]["message"], "[1/2] Which colour?\n1) Red  2) Blue")
        self.accept({"answer": "2"})
        second = self.wait_for_dialogs(2)[1]
        self.assertEqual(second["params"]["message"], "[2/2] Which size?\n1) Small  2) Large\nShelf width.")
        self.accept({"answer": "Large"}); thread.join(1)
        creates = [c for c in self.transport.calls if c["op"] == "create"]
        self.assertEqual(sorted(c["question"] for c in creates), ["[1/2] Which colour?", "[2/2] Which size?"])
        self.assertEqual(len({c["id"] for c in creates} | {c["token"] for c in creates}), 4)
        result = self.result()
        self.assertEqual([(d["decision"], d["answer"], d["source"]) for d in result["decisions"]],
                         [(1, "Blue", "terminal"), (2, "Large", "terminal")])
        self.assertEqual(sorted(c["answer"] for c in self.transport.calls if c["op"] == "answer"), ["Blue", "Large"])

    def test_a_declined_dialog_passes_the_turn_and_its_decision_stays_open_in_the_inbox(self):
        self.init(); thread = self.start(arguments=self.DECISIONS)
        [first] = self.wait_for_dialogs(1)
        self.reply(first["id"], {"action": "decline"})
        self.assertTrue(self.wait_for_dialogs(2)[1]["params"]["message"].startswith("[2/2] Which size?"))
        self.transport.inbox_answers["[1/2] Which colour?"] = "Red"
        self.accept({"answer": "1"}); thread.join(1)
        self.assertEqual([(d["answer"], d["source"]) for d in self.result()["decisions"]],
                         [("Red", "inbox"), ("Small", "terminal")])

    def test_several_decisions_name_each_answer_or_error(self):
        self.init(elicitation=False); self.server.timeout = 0.2
        self.transport.inbox_answers["[2/2] Which size?"] = "Large"
        self.server.ask(1, self.DECISIONS, threading.Event())
        message = lines(self.output)[-1]
        self.assertNotIn("isError", message["result"])
        unanswered, answered = json.loads(message["result"]["content"][0]["text"])["decisions"]
        self.assertEqual((unanswered["decision"], unanswered["status"]), (1, "unanswered"))
        self.assertIn("expired", unanswered["error"])
        self.assertEqual((answered["decision"], answered["answer"], answered["source"]), (2, "Large", "inbox"))
        self.setUp(); self.init(elicitation=False); self.server.timeout = 0.01
        self.server.ask(1, self.DECISIONS, threading.Event())
        message = lines(self.output)[-1]
        self.assertTrue(message["result"]["isError"])
        self.assertEqual([d["status"] for d in json.loads(message["result"]["content"][0]["text"])["decisions"]],
                         ["unanswered", "unanswered"])

    def test_cancelling_several_decisions_cancels_every_record(self):
        self.init(); thread = self.start(arguments=self.DECISIONS)
        self.wait_for_dialogs(1); self.wait_for_creates(2)
        self.server.handle({"method": "notifications/cancelled", "params": {"requestId": 1}})
        thread.join(1)
        self.assertFalse(thread.is_alive())
        created = {c["id"] for c in self.transport.calls if c["op"] == "create"}
        self.assertEqual({c["id"] for c in self.transport.calls if c["op"] == "cancel"}, created)
        self.assertEqual([m for m in lines(self.output) if "result" in m and "method" not in m], [])
        self.assertEqual(self.server.active, {})

    def test_questions_take_two_to_four_decisions_alone(self):
        entry = {"question": "Which?"}
        for arguments in ({"questions": [entry]}, {"questions": [entry] * 5}, {"questions": [entry] * 2, "question": "x"},
                          {"questions": [entry, {"question": "x" * questions.LABELLED + "x"}]}, {"questions": "Which?"}):
            with self.subTest(arguments=arguments):
                self.setUp()
                self.server.ask(1, arguments, threading.Event())
                self.assertEqual(self.transport.calls, [])
                self.assertTrue(lines(self.output)[-1]["result"]["isError"])
        schema = questions.TOOL["inputSchema"]["properties"]["questions"]
        self.assertEqual((schema["minItems"], schema["maxItems"]), (2, 4))


class OneQuestionTests(unittest.TestCase):
    def start_bridge(self, transport, timeout=1):
        read, write = os.pipe()
        source, caller = os.fdopen(read), os.fdopen(write, "w", buffering=1)
        self.addCleanup(source.close)
        self.addCleanup(caller.close)
        output = io.StringIO()
        server = questions.OneQuestion("fixture", output, lambda: transport, interval=0.001, timeout=timeout)
        thread = threading.Thread(target=server.run, args=(source,))
        thread.start()
        caller.write(json.dumps({"question": "Use the fixture account?", "options": ["Wait", "Use this time"]}) + "\n")
        self.assertTrue(transport.created.wait(1))
        return caller, output, thread

    def test_one_question_returns_the_brokers_confirmed_answer(self):
        transport = FakeTransport()
        transport.answer.set()
        caller, output, thread = self.start_bridge(transport)
        for _ in range(100):
            if output.getvalue():
                break
            time.sleep(0.01)
        caller.close()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(json.loads(output.getvalue()), {
            "status": "answered", "answer": "Use the blue one", "question_id": transport.calls[0]["id"],
            "source": "inbox"})
        self.assertEqual(transport.calls[-1]["op"], "delivered")

    def test_one_question_expiry_and_caller_exit(self):
        for expired in (True, False):
            with self.subTest(expired=expired):
                transport = FakeTransport()
                caller, output, thread = self.start_bridge(transport, timeout=0.03 if expired else 10)
                if expired:
                    for _ in range(100):
                        if output.getvalue():
                            break
                        time.sleep(0.01)
                caller.close()
                thread.join(1)
                self.assertFalse(thread.is_alive())
                self.assertEqual(json.loads(output.getvalue()) if expired else output.getvalue(),
                                 {"status": "unanswered"} if expired else "")
                self.assertEqual(transport.calls[-1]["op"], "cancel")


class InboxFake:
    """An inbox with the real one's lease: a pending or answered record nobody polls for LEASE requests expires.

    `answers` maps a record's question text to its phone answer, given at the next poll; `lose_create` stores a
    record and then fails the request, as a reply lost on the way does; `on_poll` runs before each poll.
    """

    LEASE = 12

    def __init__(self):
        self.calls, self.records, self.answers, self.tick = [], {}, {}, 0
        self.down = self.reject = self.lose_create = False
        self.on_poll = lambda: None

    def ops(self, op):
        return [call for call in self.calls if call["op"] == op]

    def statuses(self):
        return [record["status"] for record in self.records.values()]

    def post(self, body, timeout=10):
        self.calls.append(body)
        if self.down:
            raise ConnectionError("down")
        self.tick += 1  # the lease counts requests the inbox handled, so an outage does not use it up
        for record in self.records.values():
            if record["status"] in {"pending", "answered"} and self.tick - record["seen"] > self.LEASE:
                record["status"] = "expired"
        if body["op"] == "create":
            if self.reject:
                raise questions.ProtocolError("rejected")
            self.records.setdefault(body["id"], {"question": body["question"], "status": "pending", "seen": self.tick})
            if self.lose_create:
                raise ConnectionError("reply lost")
        elif body["id"] not in self.records:
            raise questions.ProtocolError("unknown question")
        record = self.records[body["id"]]
        if body["op"] == "poll":
            self.on_poll()
            if record["status"] == "pending" and record["question"] in self.answers:
                record["status"] = "answered"
        if body["op"] in {"create", "poll"} and record["status"] in {"pending", "answered"}:
            record["seen"] = self.tick
        elif body["op"] == "cancel" and record["status"] in {"pending", "answered"}:
            record["status"] = "cancelled"
        elif body["op"] == "delivered" and record["status"] == "answered":
            record["status"] = "delivered"
        return {"status": record["status"],
                **({"answer": self.answers[record["question"]]} if record["status"] == "answered" else {})}


class DialogHookTests(unittest.TestCase):
    """The hook on Claude Code's own AskUserQuestion dialog: phone answers to every question answer the dialog;
    any other end prints nothing and takes the pushes down."""

    QUESTIONS = [
        {"question": "Deploy the tested release now?\nRecommendation: deploy, the checks are green.",
         "header": "Deploy", "multiSelect": False,
         "options": [{"label": "Deploy", "description": "Pro: live today. Con: no soak."},
                     {"label": "Wait", "description": "Pro: a day of soak. Con: the fix is late."}]},
        {"question": "Which checks run first?", "header": "Checks", "multiSelect": True,
         "options": [{"label": "Lint", "description": ""}, {"label": "Unit", "description": "fast"},
                     {"label": "Live", "description": "slow"}]},
    ]
    FIRST = ("[1/2] " + QUESTIONS[0]["question"] + "\nDeploy: Pro: live today. Con: no soak."
             "\nWait: Pro: a day of soak. Con: the fix is late.")
    SECOND = ("[2/2] Which checks run first?\nLint\nUnit: fast\nLive: slow\n"
              "Several may apply: reply with the ones you pick.")

    def setUp(self):
        self.inbox, self.output = InboxFake(), io.StringIO()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.transcript = Path(self.dir.name) / "session.jsonl"
        self.transcript.write_text(json.dumps({"type": "user", "message": {"content": "earlier"}}) + "\n")
        self.marker = Path(self.dir.name) / "flakelab-questions" / "abc-123"

    def event(self, asked=None, **extra):
        return {"hook_event_name": "PermissionRequest", "tool_name": "AskUserQuestion", "session_id": "abc-123",
                "cwd": "/work/repo", "transcript_path": str(self.transcript),
                "tool_input": {"questions": self.QUESTIONS if asked is None else asked}, **extra}

    def hook(self, **options):
        return questions.DialogHook("claude", self.output, lambda: self.inbox, interval=0.001,
                                    **{"timeout": 1, "runtime": self.dir.name, **options})

    def run_hook(self, event=None, **options):
        self.hook(**options).run(io.StringIO(json.dumps(event or self.event())))

    def in_thread(self, **options):
        thread = threading.Thread(target=self.run_hook, kwargs=options)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.wait(lambda: len(self.inbox.records) == len(self.QUESTIONS), "the hook did not create its records")
        return thread

    def wait(self, reached, message):
        for _ in range(1000):
            if reached():
                return
            time.sleep(0.002)
        self.fail(message)

    def call_row(self, ident="toolu_1", asked=None, kind="assistant"):
        return json.dumps({"type": kind, "message": {"content": [
            {"type": "tool_use", "id": ident, "name": "AskUserQuestion",
             "input": {"questions": self.QUESTIONS if asked is None else asked}}]}}) + "\n"

    def result_row(self, ident="toolu_1", kind="user"):
        return json.dumps({"type": kind, "message": {"content": [
            {"type": "tool_result", "tool_use_id": ident, "content": "answered or rejected"}]}}) + "\n"

    def append(self, *rows):
        with self.transcript.open("a") as handle:
            handle.write("".join(rows))

    def test_phone_answers_to_every_question_answer_the_dialog(self):
        self.inbox.answers = {self.FIRST: "Wait"}
        thread = self.in_thread(timeout=5)
        # One of two answered: the dialog stays open, and the answered record is polled on, past the lease.
        self.wait(lambda: len(self.inbox.ops("poll")) > 4 * InboxFake.LEASE, "the hook stopped polling")
        self.assertEqual((self.output.getvalue(), self.inbox.statuses()), ("", ["answered", "pending"]))
        self.inbox.answers[self.SECOND] = "Lint and Unit"
        thread.join(2)
        decision = json.loads(self.output.getvalue())["hookSpecificOutput"]
        self.assertEqual(decision["hookEventName"], "PermissionRequest")
        self.assertEqual(decision["decision"]["behavior"], "allow")
        self.assertEqual(decision["decision"]["updatedInput"], {"questions": self.QUESTIONS, "answers": {
            self.QUESTIONS[0]["question"]: "Wait", "Which checks run first?": "Lint and Unit"}})
        self.assertEqual(self.inbox.statuses(), ["delivered", "delivered"])
        self.assertEqual(self.inbox.ops("cancel"), [])
        self.assertFalse(self.marker.exists())

    def test_records_carry_what_the_phone_needs(self):
        self.run_hook(timeout=0.01)
        first, second = self.inbox.ops("create")
        self.assertEqual((first["agent"], first["project"], first["context"]), ("claude", "/work/repo", ""))
        self.assertEqual((first["question"], first["options"]), (self.FIRST, ["Deploy", "Wait"]))
        # Several may apply, or more than two options: no buttons, every option on its own line.
        self.assertEqual((second["question"], second["options"]), (self.SECOND, []))
        self.assertNotEqual(first["id"], second["id"])
        one = dict(self.QUESTIONS[0], options=self.QUESTIONS[0]["options"] + [{"label": "Later"}])
        self.assertEqual(questions.dialog_record(one, 0, 1)["question"].splitlines()[-1], "Later")
        self.assertEqual(questions.dialog_record(one, 0, 1)["options"], ["Deploy", "Wait", "Later"])

    def test_a_record_stays_within_what_the_inbox_takes(self):
        many = {"question": "q" * 13000, "options": [{"label": str(n) * 400} for n in range(10)]}
        record = questions.dialog_record(many, 3, 4)
        self.assertEqual((len(record["question"]), record["question"][:7]), (12000, "[4/4] q"))
        self.assertEqual((len(record["options"]), {len(option) for option in record["options"]}), (8, {300}))

    def test_a_terminal_answer_takes_the_pushes_down_without_output(self):
        # Claude Code writes the call when the dialog opens or when it closes; the result always at the close.
        for case in ("call before the hook", "call while waiting", "call with the result"):
            with self.subTest(case=case):
                self.setUp()
                if case == "call before the hook":
                    self.append(self.call_row())
                thread = self.in_thread(timeout=5)
                if case == "call while waiting":
                    self.append(self.call_row())
                    time.sleep(0.02)
                    self.assertTrue(thread.is_alive())
                self.append(*([self.call_row()] if case == "call with the result" else []), self.result_row())
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual((self.output.getvalue(), self.inbox.statuses()), ("", ["cancelled", "cancelled"]))
                self.assertFalse(self.marker.exists())

    def test_a_result_row_cut_in_two_writes_is_read_whole(self):
        thread = self.in_thread(timeout=5)
        row = self.call_row() + self.result_row()
        self.append(row[:-40])
        time.sleep(0.02)
        self.assertTrue(thread.is_alive())
        self.append(row[-40:])
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_other_rows_do_not_end_the_wait(self):
        # An earlier dialog with the same questions and its result, on disk before the hook; another dialog's
        # result; rows of other types that repeat a call and a result; a line that is no JSON.
        self.append(self.call_row("toolu_0"), self.result_row("toolu_0"))
        thread = self.in_thread(timeout=0.3)
        self.append(self.call_row("toolu_9", asked=[{"question": "Something else?"}]), self.result_row("toolu_9"),
                    self.call_row("toolu_8", kind="api-request-blob"), self.result_row("toolu_8", kind="api-request-blob"),
                    self.result_row("toolu_0"), "not json\n",
                    json.dumps({"type": "assistant", "message": {"content": [
                        {"type": "tool_use", "id": "toolu_7", "name": "AskUserQuestion", "input": "no object"}]}}) + "\n")
        time.sleep(0.1)
        self.assertTrue(thread.is_alive())
        self.assertEqual(self.inbox.statuses(), ["pending", "pending"])

    def test_a_transcript_that_appears_or_starts_anew_is_still_read(self):
        for case in ("missing at first", "written anew"):
            with self.subTest(case=case):
                self.setUp()
                if case == "missing at first":
                    self.transcript.unlink()
                else:
                    self.append("x" * 4000 + "\n")
                thread = self.in_thread(timeout=5)
                self.transcript.write_text(self.call_row())
                time.sleep(0.02)
                self.assertTrue(thread.is_alive())
                self.append(self.result_row())
                thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_expiry_a_gone_session_and_an_ended_record_leave_the_dialog_alone(self):
        for case in ("expiry", "session", "dismissed"):
            with self.subTest(case=case):
                self.setUp()
                if case == "expiry":
                    self.run_hook(timeout=0.05)
                elif case == "session":
                    # The parent changes once both records exist: the session that asked is gone.
                    started = time.monotonic()
                    with patch.object(questions.os, "getppid", lambda: 1 if len(self.inbox.records) < 2 else 2):
                        self.run_hook(timeout=30)
                    self.assertLess(time.monotonic() - started, 5)  # it did not wait for the expiry
                else:
                    thread = self.in_thread(timeout=5)
                    next(iter(self.inbox.records.values()))["status"] = "cancelled"
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(self.output.getvalue(), "")
                self.assertEqual(len(self.inbox.records), 2)
                self.assertEqual(set(self.inbox.statuses()), {"cancelled"})

    def test_an_unreachable_or_rejecting_inbox_ends_the_hook_quietly(self):
        for case in ("down", "reject"):
            with self.subTest(case=case):
                self.setUp()
                setattr(self.inbox, case, True)
                self.run_hook(timeout=5)
                self.assertEqual(self.output.getvalue(), "")
                self.assertEqual(len(self.inbox.ops("create")), 1)
                self.assertFalse(self.marker.exists())

    def test_an_outage_while_waiting_is_ridden_out_up_to_its_limit(self):
        for limit, ends in ((5, False), (0.02, True)):
            with self.subTest(limit=limit):
                self.setUp()
                thread = self.in_thread(timeout=5, outage=limit)
                self.inbox.down = True
                time.sleep(0.1)
                self.assertEqual(thread.is_alive(), not ends)
                self.inbox.down = False
                self.inbox.answers = {self.FIRST: "Deploy", self.SECOND: "Unit"}
                thread.join(2)
                self.assertEqual(bool(self.output.getvalue()), not ends)

    def test_a_create_whose_reply_was_lost_is_cancelled_too(self):
        self.inbox.lose_create = True
        self.run_hook(timeout=5)
        self.assertEqual((self.output.getvalue(), self.inbox.statuses()), ("", ["cancelled"]))
        # The second record never reached the inbox; its cancel is refused there and the hook ends all the same.
        self.assertEqual(len(self.inbox.ops("cancel")), 2)

    def test_a_stop_from_claude_code_takes_the_pushes_down(self):
        # Claude Code sends SIGTERM on a cancelled dialog; the handler raises SystemExit wherever the hook is.
        def stopped():
            raise SystemExit(0)
        self.inbox.on_poll = stopped
        with patch.object(questions.signal, "signal") as ignore:
            with self.assertRaises(SystemExit):
                self.run_hook(timeout=5, signals=questions.SIGNALS)
        self.assertEqual((self.output.getvalue(), self.inbox.statuses()), ("", ["cancelled", "cancelled"]))
        self.assertEqual([call.args for call in ignore.call_args_list],
                         [(number, questions.signal.SIG_IGN) for number in questions.SIGNALS])
        self.assertFalse(self.marker.exists())

    def test_other_tools_and_malformed_input_do_nothing(self):
        for source in (json.dumps(self.event(tool_name="Bash")), "not json", json.dumps({"tool_name": "AskUserQuestion"}),
                       json.dumps(self.event(asked=["no object"])), json.dumps(self.event(asked=[]))):
            with self.subTest(source=source[:30]):
                self.hook().run(io.StringIO(source))
                self.assertEqual((self.output.getvalue(), self.inbox.calls), ("", []))

    def test_the_marker_is_kept_fresh_while_waiting_and_gone_after(self):
        thread = self.in_thread(timeout=0.5)
        self.wait(self.marker.exists, "no marker")
        first = self.marker.stat().st_mtime_ns
        self.wait(lambda: self.marker.exists() and self.marker.stat().st_mtime_ns > first, "the marker went stale")
        thread.join(2)
        self.assertFalse(self.marker.exists())
        self.assertIsNone(self.hook().marker({"session_id": "../escape"}))

    def test_a_runtime_directory_that_cannot_be_written_costs_only_the_marker(self):
        blocked = Path(self.dir.name) / "blocked"
        blocked.write_text("a file where the directory should be")
        self.inbox.answers = {self.FIRST: "Deploy", self.SECOND: "Unit"}
        self.run_hook(timeout=5, runtime=blocked)
        self.assertEqual(self.inbox.statuses(), ["delivered", "delivered"])
        self.assertIn('"behavior": "allow"', self.output.getvalue())

    def test_claude_and_agy_are_each_told_to_use_their_own_dialog(self):
        self.assertIn("AskUserQuestion", questions.instructions("claude"))
        self.assertIn("ask with your built-in ask_question dialog, not with this tool", questions.instructions("agy"))
        self.assertIn("such as agy -p", questions.instructions("agy"))
        self.assertEqual(questions.instructions("codex"), questions.INSTRUCTIONS)
        self.assertIn("second line the recommendation", questions.INSTRUCTIONS)


class ToolHookTests(unittest.TestCase):
    """agy's PreToolUse hook: an MCP call agy would prompt for is decided from the inbox; every other end
    answers allow, which leaves the call to agy."""

    ARGS = {"project_id": "group/repo", "body": "Fixed in 1a2b3c — see the \"notes\"."}
    QUESTION = 'agy repo: allow hub/save_note?\n' + json.dumps(ARGS, ensure_ascii=False)

    def setUp(self):
        self.inbox, self.output = InboxFake(), io.StringIO()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.settings = Path(self.dir.name) / "settings.json"
        self.rules("mcp(hub/list_notes)", "command(git status)")
        self.argv = ["agy", "--model", "some-model", "-i", "use -p for nothing"]

    def rules(self, *allow, **more):
        self.settings.write_text(json.dumps({"permissions": {"allow": list(allow)}, **more}))

    def event(self, tool="save_note", server="hub", **extra):
        return {"hookEventName": "PreToolUse", "conversationId": "0f1a7316-b4c8-4ae4-a724-884beade03d4",
                "cwd": "/work/repo", "stepIdx": 7, "toolCall": {"id": "t1", "name": "call_mcp_tool", "args": {
                    "ServerName": server, "ToolName": tool, "Arguments": self.ARGS}}, **extra}

    def hook(self, **options):
        return questions.ToolHook("agy", self.output, lambda: self.inbox, interval=0.001, settings=self.settings,
                                  argv=lambda: self.argv, **{"timeout": 1, **options})

    def decision(self, event=None, **options):
        self.output.seek(0)
        self.output.truncate()
        self.hook(**options).run(io.StringIO(json.dumps(self.event() if event is None else event)))
        return json.loads(self.output.getvalue())

    def test_an_allowed_answer_approves_the_call_and_the_record_carries_it_whole(self):
        self.inbox.answers = {self.QUESTION: "Allow once"}
        self.assertEqual(self.decision()["decision"], "auto_approve")
        create, = self.inbox.ops("create")
        self.assertEqual((create["question"], create["options"]), (self.QUESTION, ["Allow once", "Deny"]))
        self.assertEqual((create["agent"], create["project"]), ("agy", "/work/repo"))
        self.assertEqual(create["context"], "flakelab sessions --attach 0f1a7316-b4c8-4ae4-a724-884beade03d4")
        self.assertEqual((self.inbox.statuses(), self.inbox.ops("cancel")), (["delivered"], []))

    def test_a_typed_yes_approves_and_any_other_reply_denies_with_its_words(self):
        for reply in ("Yes", "Yes\n", "Allow ", "allow once"):
            self.inbox.answers = {self.QUESTION: reply}
            self.assertEqual(self.decision()["decision"], "auto_approve", reply)
        self.inbox.answers = {self.QUESTION: "Deny"}
        self.assertEqual(self.decision(), {"decision": "deny", "reason": "Denied from the question inbox."})
        self.inbox.answers = {self.QUESTION: "use the other project"}
        denied = self.decision()
        self.assertEqual(denied["decision"], "deny")
        self.assertIn("use the other project", denied["reason"])

    def test_a_call_agy_does_not_prompt_for_never_reaches_the_inbox(self):
        allow = {"decision": "allow"}
        self.assertEqual(self.decision(self.event("list_notes")), allow)
        self.assertEqual(self.decision({**self.event(), "toolCall": {"name": "run_command", "args": {
            "CommandLine": "git push"}}}), allow)
        self.rules("mcp(hub/*)")
        self.assertEqual(self.decision(), allow)
        self.rules("mcp(*)")
        self.assertEqual(self.decision(self.event(server="other")), allow)
        self.settings.write_text(json.dumps({"permissions": {"allow": [], "deny": ["mcp(hub/save_note)"]}}))
        self.assertEqual(self.decision(), allow)
        self.rules(toolPermission="always-proceed")
        self.assertEqual(self.decision(), allow)
        self.rules()
        for argv in (["agy", "-p=review this"], ["agy", "--print", "x"], ["agy", "--prompt=x"],
                     ["agy", "--dangerously-skip-permissions"], ["agy", "--settings={}"], ["sh", "-c", "hook"], []):
            self.argv = argv
            self.assertEqual(self.decision(), allow, argv)
        self.assertEqual(self.inbox.calls, [])

    def test_unreadable_settings_leave_the_call_to_agy(self):
        for text in ("not json", "{}", '{"permissions": {"allow": "mcp(*)"}}'):
            self.settings.write_text(text)
            self.assertEqual(self.decision(), {"decision": "allow"}, text)
        self.settings.unlink()
        self.assertEqual(self.decision(), {"decision": "allow"})
        self.assertEqual(self.inbox.calls, [])

    def test_an_eager_tool_is_matched_by_its_rule_and_asked_by_its_name(self):
        eager = {**self.event(), "toolCall": {"name": "mcp_plug_in_ask_question", "args": {"question": "?"}}}
        self.rules("mcp(plug_in/ask_question)")
        self.assertEqual(self.decision(eager), {"decision": "allow"})
        self.rules("mcp(plug_in/*)")
        self.assertEqual(self.decision(eager), {"decision": "allow"})
        self.assertEqual(self.inbox.calls, [])
        self.rules("mcp(plug/in_ask)")
        self.assertEqual(self.decision(eager, timeout=0.01), {"decision": "allow"})
        self.assertTrue(self.inbox.ops("create")[0]["question"].startswith(
            "agy repo: allow mcp_plug_in_ask_question?\n"))

    def test_expiry_an_ended_record_and_a_gone_agy_hand_the_call_to_agys_prompt(self):
        self.assertEqual(self.decision(timeout=0.01), {"decision": "allow"})
        self.assertEqual(self.inbox.statuses(), ["cancelled"])
        self.inbox.LEASE, polls = 0, len(self.inbox.ops("poll"))  # the inbox ends the record at once
        self.assertEqual(self.decision(timeout=5), {"decision": "allow"})
        self.assertEqual((len(self.inbox.ops("create")), len(self.inbox.ops("poll")) - polls), (2, 1))
        with patch.object(questions.os, "getppid", side_effect=[41, 42, 42]):
            self.assertEqual(self.decision(timeout=5), {"decision": "allow"})
        self.assertEqual(len(self.inbox.ops("create")), 2)

    def test_an_unreachable_or_rejecting_inbox_hands_the_call_to_agys_prompt(self):
        self.inbox.down = True
        self.assertEqual(self.decision(timeout=5), {"decision": "allow"})
        # One create, no wait for the inbox to come back; the cancel covers a create whose reply was lost.
        self.assertEqual([call["op"] for call in self.inbox.calls], ["create", "cancel"])
        self.inbox.down, self.inbox.reject = False, True
        self.assertEqual(self.decision(timeout=5), {"decision": "allow"})
        with patch.object(questions, "endpoint", side_effect=ValueError("Question inbox is not configured")):
            self.output = io.StringIO()
            questions.ToolHook("agy", self.output, settings=self.settings, argv=lambda: self.argv).run(
                io.StringIO(json.dumps(self.event())))
            self.assertEqual(json.loads(self.output.getvalue()), {"decision": "allow"})

    def test_an_outage_while_waiting_is_ridden_out_up_to_its_limit(self):
        original, ops = self.inbox.post, []

        def post(body, timeout=10):
            ops.append(body["op"])
            if len(ops) in (3, 4):
                raise ConnectionError("down")
            if len(ops) == 6:
                self.inbox.answers = {self.QUESTION: "Allow once"}
            return original(body, timeout)
        self.inbox.post = post
        self.assertEqual(self.decision(timeout=5)["decision"], "auto_approve")
        self.assertEqual(ops[:6], ["create"] + ["poll"] * 5)
        self.inbox.post, self.inbox.answers = original, {}
        self.inbox.on_poll = lambda: setattr(self.inbox, "down", True)
        started = time.monotonic()
        self.assertEqual(self.decision(timeout=30, outage=0.01), {"decision": "allow"})
        self.assertLess(time.monotonic() - started, 5)

    def test_a_call_too_long_for_a_record_and_malformed_input_are_left_to_agy(self):
        long = self.event()
        long["toolCall"]["args"]["Arguments"] = {"text": "x" * 12000}
        self.assertEqual(self.decision(long), {"decision": "allow"})
        for event in ("no event", {"toolCall": "call_mcp_tool"}, {"toolCall": {"name": "call_mcp_tool"}},
                      {"toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "hub"}}}):
            self.assertEqual(self.decision(event), {"decision": "allow"}, event)
        self.assertEqual(self.inbox.calls, [])

    def test_a_stop_from_agy_takes_the_push_down_without_a_decision(self):
        self.inbox.on_poll = lambda: (_ for _ in ()).throw(SystemExit(0))
        with self.assertRaises(SystemExit):
            self.hook(timeout=5).run(io.StringIO(json.dumps(self.event())))
        self.assertEqual((self.output.getvalue(), self.inbox.statuses()), ("", ["cancelled"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
