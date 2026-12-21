#!/usr/bin/env python3
"""Offline checks for codex_threads.py against codex_fake_server.py, a stand-in
whose answers come from exchanges recorded on a real Codex server; and, with
FLAKELAB_CODEX_LIVE=1, live checks against the box's own Codex server (see the
end of this file)."""

import base64
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

HERE = Path(__file__).parent
HELPER = HERE / "codex_threads.py"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fake_server = load("codex_fake_server", "codex_fake_server.py")
codex_threads = load("codex_threads", "codex_threads.py")
WIRE = json.loads((fake_server.DATA / "wire.json").read_text())

LUNA, SOL, ASTRA = "gpt-6-luna", "gpt-6.1-sol", "gpt-6-astra"
T1, T2, T3 = "11111111-1111-7111-8111-111111111111", "33333333-3333-7333-8333-333333333333", "44444444-4444-7444-8444-444444444444"


class Case(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "codex-home"
        self.fake = fake_server.FakeCodex(self.home)
        self.addCleanup(self.fake.stop)
        self.lane = self.root / "lane"
        self.lane.mkdir()

    def run_helper(self, *args, stdin=b"", timeout=60, env=None):
        full = {**os.environ, "CODEX_HOME": str(self.home), **(env or {})}
        done = subprocess.run([sys.executable, str(HELPER), *map(str, args)], input=stdin, capture_output=True, timeout=timeout, env=full)
        out, err = done.stdout.decode(), done.stderr.decode()
        # A crash must never pass for a refusal: failures are one "Error: ..." line.
        self.assertNotIn("Traceback", err)
        if done.returncode:
            self.assertTrue(err.startswith("Error: "), err)
            self.assertEqual(err.count("\n"), 1, err)
        return done.returncode, (json.loads(out) if out.strip() else None), err

    def start(self, *args, stdin=b"Read BRIEF.md and do what it says.", **kw):
        return self.run_helper("start", "--cwd", self.lane, *args, stdin=stdin, **kw)

    def called(self, method):
        return [p for m, p in self.fake.log if m == method]

    def git(self, *args, cwd):
        subprocess.run(["git", "-c", "init.defaultBranch=main", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd, check=True, capture_output=True)


class LiveTmuxTest(Case):
    def test_live_windows_and_cleanup_are_private_even_inside_tmux(self):
        live = load("codex_threads_live", "test-codex-threads-live.py")
        socket_dir = self.root / f"tmux-{os.getuid()}"
        socket_dir.mkdir(mode=0o700)
        caller = str(socket_dir / "default")
        env = {
            "PATH": os.environ["PATH"],
            "SHELL": shutil.which("bash"),
            "CODEX_HOME": str(self.home),
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "FLAKELAB_CODEX_LIVE": "1",
            "TMUX_TMPDIR": str(self.root),
            "TMUX": f"{caller},1,0",
        }
        sentinel = ["tmux", "-f", "/dev/null", "-S", caller]
        with mock.patch.dict(os.environ, env, clear=True):
            subprocess.run([*sentinel, "new-session", "-d", "-s", live.TMUX_SESSION,
                            "-n", "sentinel", "sleep 60"], check=True, capture_output=True)
            self.addCleanup(subprocess.run, [*sentinel, "kill-server"], capture_output=True, env=env)
            live.Live.setUpClass()
            try:
                # The real sessions script's tmux commands inherit its environment.
                # Use tmux as its stand-in so this probe can never start a client.
                with mock.patch.object(live, "SESSIONS", shutil.which("tmux")):
                    rc, _, err = live.sessions("-f", "/dev/null", "new-session", "-d",
                                               "-s", live.TMUX_SESSION, "-n", "probe", "sleep 60")
                windows = live.windows()
            finally:
                live.Live.tearDownClass()
                live.Live.doClassCleanups()
            after = subprocess.run([*sentinel, "list-windows", "-F", "#{window_name}"],
                                   capture_output=True, text=True)
        self.assertEqual((rc, sorted(windows), after.stdout.splitlines()),
                         (0, ["probe"], ["sentinel"]), err)


class FramesTest(unittest.TestCase):
    """U-frames. The handshake pair and the three frame headers are bytes a real server sent
    (wire.json); fragments, the ping, the close and the damaged frames are built here from the
    WebSocket layout, because the recording held none."""

    def reader(self, data):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        b.sendall(data)
        b.shutdown(socket.SHUT_WR)
        ws = codex_threads.WebSocket.__new__(codex_threads.WebSocket)
        ws.sock, ws.buffer = a, b""
        self.other = b
        return ws

    def payload(self, n):
        text = json.dumps({"id": 1, "result": {"pad": ""}})
        return (text[:-3] + "x" * (n - len(text)) + text[-3:]).encode()

    def test_the_recorded_handshake_pair_matches_the_computed_accept(self):
        recorded = [line.split(":", 1)[1].strip() for line in WIRE["handshake_answer"].split("\r\n") if line.lower().startswith("sec-websocket-accept")]
        # The recording used the nonce of RFC 6455's own example; the fixture keeps its text.
        key = base64.b64encode(WIRE["request_nonce_text"].encode()).decode()
        self.assertEqual([codex_threads.accept_for(key)], recorded)

    def test_recorded_headers_of_three_sizes_are_read(self):
        for name in ("short", "medium", "large"):
            n = WIRE[name]["payload_bytes"]
            ws = self.reader(bytes.fromhex(WIRE[name]["header_hex"]) + self.payload(n))
            self.assertEqual(len(ws.recv_text(codex_threads.Deadline(5))), n, name)

    def test_fragments_are_joined_and_a_ping_between_them_is_answered(self):
        body = self.payload(300)
        ws = self.reader(fake_server.frame(0x1, body[:100], fin=False) + fake_server.frame(0x9, b"hi") + fake_server.frame(0x0, body[100:]))
        self.assertEqual(ws.recv_text(codex_threads.Deadline(5)).encode(), body)
        pong = self.other.recv(64)
        self.assertEqual(pong[0], 0x8A)
        self.assertTrue(pong[1] & 0x80, "a client frame is masked")
        self.assertEqual(bytes(c ^ pong[2 + i % 4] for i, c in enumerate(pong[6:])), b"hi")

    def test_a_truncated_frame_a_close_and_an_oversized_message_end_the_read(self):
        whole = fake_server.frame(0x1, self.payload(300))
        for data, word in ((whole[:50], "closed"), (fake_server.frame(0x8, b""), "closed"), (bytes([0x81, 127]) + (17 * 1024 * 1024).to_bytes(8, "big"), "16 MiB")):
            with self.assertRaises(codex_threads.Refusal) as caught:
                self.reader(data).recv_text(codex_threads.Deadline(5))
            self.assertIn(word, str(caught.exception))


    def test_frames_out_of_order_or_of_another_kind_end_the_read(self):
        f = fake_server.frame
        for data, word in (
            (f(0x0, b"orphan"), "never began"),
            (f(0x1, b"first", fin=False) + f(0x1, b"second"), "unfinished"),
            (f(0x2, b"binary"), "not text"),
            (f(0x9, b"x" * 126), "control frame"),
            (f(0x9, b"hi", fin=False), "control frame"),
            (f(0xB, b""), "control frame"),
            (f(0x1, b"\xff\xfe"), "UTF-8"),
        ):
            with self.assertRaises(codex_threads.Refusal, msg=word) as caught:
                self.reader(data).recv_text(codex_threads.Deadline(5))
            self.assertIn(word, str(caught.exception))

    def test_the_message_limit_counts_the_message_and_not_a_ping_inside_it(self):
        f = fake_server.frame
        self.addCleanup(setattr, codex_threads, "MAX_MESSAGE", codex_threads.MAX_MESSAGE)
        codex_threads.MAX_MESSAGE = 1000
        whole = f(0x1, b"x" * 1000, fin=False) + f(0x9, b"p") + f(0x0, b"")
        self.assertEqual(len(self.reader(whole).recv_text(codex_threads.Deadline(5))), 1000)
        over = f(0x1, b"x" * 1000, fin=False) + f(0x0, b"y")
        with self.assertRaises(codex_threads.Refusal) as caught:
            self.reader(over).recv_text(codex_threads.Deadline(5))
        self.assertIn("16 MiB", str(caught.exception))

    def test_a_deadline_that_has_passed_ends_the_read_even_with_data_waiting(self):
        ws = self.reader(fake_server.frame(0x1, b'{"late": true}'))
        ws.buffer = ws.sock.recv(4096)
        with self.assertRaises(codex_threads.NoAnswer):
            ws.recv_text(codex_threads.Deadline(0))


class PreflightTest(Case):
    """U-preflight: what the command needs is asked for before anything is changed."""

    def fake_codex(self, body):
        """A `codex` on PATH that stands in for the real one: no real server is ever started."""
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "codex").write_text("#!/bin/sh\nprintf '%s ' \"$@\" > \"$CODEX_HOME/codex-args\"\n"
                                       "env > \"$CODEX_HOME/codex-env\"\n" + body)
        (bin_dir / "codex").chmod(0o755)
        return {"PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def test_no_server_is_named_with_what_to_run(self):
        self.fake.stop()
        rc, out, err = self.start("--model", LUNA, env=self.fake_codex("echo 'daemon refused' >&2; exit 1\n"))
        self.assertEqual((rc, out), (1, None))
        self.assertIn("codex app-server daemon start", err)
        self.assertIn("daemon refused", err)

    def test_a_box_without_a_server_starts_codex_s_own_daemon_once_and_goes_on(self):
        self.fake.stop()
        pid_file = self.root / "server.pid"
        # The stand-in daemon start runs the fake server in the background, as the real one detaches.
        body = (f"{sys.executable} {HERE / 'codex_fake_server.py'} \"$CODEX_HOME\" {self.root / 'scenario.json'} "
                f"> \"$CODEX_HOME/server.out\" 2>&1 &\necho $! > {pid_file}\n"
                "for i in $(seq 50); do grep -q ready \"$CODEX_HOME/server.out\" 2>/dev/null && exit 0; sleep 0.1; done; exit 1\n")
        (self.root / "scenario.json").write_text(json.dumps({"auto_trust": True}))
        env = {**self.fake_codex(body), "CLAUDECODE": "1", "CODEX_THREAD_ID": T3, "TYCSWAP_START_RETURN": "x"}

        def stop_server():
            if pid_file.exists():
                os.kill(int(pid_file.read_text()), 15)
        self.addCleanup(stop_server)
        rc, out, err = self.start("--model", LUNA, "--trust", env=env)
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.home / "codex-args").read_text().split(), ["app-server", "daemon", "start"])
        started_env = (self.home / "codex-env").read_text()
        for key in ("CLAUDECODE=", "CODEX_THREAD_ID=", "TYCSWAP_START_RETURN="):
            self.assertNotIn(key, started_env, "the shared server is nobody's child conversation")
        self.assertTrue(out["session"])

    def test_a_wrong_accept_value_is_refused(self):
        self.fake.bad_accept = True
        rc, _, err = self.start("--model", LUNA)
        self.assertEqual(rc, 1)
        self.assertIn("handshake", err)

    def test_a_missing_method_or_field_stops_before_thread_start(self):
        for attr, value, word in (("unknown", {"model/list"}, "model/list"), ("fail", {"config/read": ["drop:config"]}, "config"), ("fail", {"model/list": ["drop:data"]}, "data")):
            self.fake.log.clear()
            self.fake.unknown, self.fake.fail = set(), {}
            setattr(self.fake, attr, value)
            self.fake.projects = {str(self.lane): "trusted"}
            rc, out, err = self.start("--model", LUNA)
            self.assertEqual((rc, out), (1, None), word)
            self.assertIn(word, err)
            self.assertIn("0.169.0", err, "the server's version is named")
            self.assertNotIn("thread/start", self.fake.methods())

    def test_a_projects_table_that_is_missing_means_no_decisions_and_one_that_is_no_table_is_refused(self):
        for shape in ("absent", "null"):
            self.fake.projects_shape = shape
            self.fake.log.clear()
            rc, _, err = self.start("--model", LUNA)
            self.assertEqual(rc, 1, shape)
            self.assertIn("--trust", err)
            self.assertNotIn("thread/start", self.fake.methods())
            self.assertEqual(self.start("--model", LUNA, "--trust")[0], 0, shape)
        self.fake.projects_shape = "list"
        self.fake.log.clear()
        rc, out, err = self.start("--model", LUNA, "--trust")
        self.assertEqual((rc, out), (1, None))
        self.assertIn("projects", err)
        self.assertNotIn("thread/start", self.fake.methods())

    def test_a_malformed_model_page_cursor_stops_before_creation(self):
        self.fake.projects = {str(self.lane): "trusted"}
        original = self.fake._result
        for cursor in (False, 0, [], ""):
            def result(session, method, params):
                answer = original(session, method, params)
                if method == "model/list":
                    answer["nextCursor"] = cursor
                return answer
            self.fake._result = result
            rc, out, err = self.start("--model", LUNA)
            self.assertEqual((rc, out), (1, None), cursor)
            self.assertIn("cursor", err)
            self.assertNotIn("thread/start", self.fake.methods())
        self.fake._result = original
        self.fake.fail = {"model/list": ["drop:nextCursor"]}
        rc, out, err = self.start("--model", LUNA)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("nextCursor", err)
        self.assertNotIn("thread/start", self.fake.methods())

    def test_answers_in_fragments_with_notifications_and_server_requests_between(self):
        self.fake.fragment = self.fake.noise = True
        self.fake.projects = {str(self.lane): "trusted"}
        rc, out, err = self.start("--model", LUNA, "--effort", "low")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["model"], LUNA)


class ValidateTest(Case):
    """U-validate (G2): a wrong model or effort creates nothing and lists what is offered."""

    def setUp(self):
        super().setUp()
        self.fake.projects = {str(self.lane): "trusted"}

    def refused(self, *args):
        rc, out, err = self.start(*args)
        self.assertEqual((rc, out), (2, None), err)
        self.assertNotIn("thread/start", self.fake.methods())
        return err

    def test_unknown_model_lists_the_models(self):
        err = self.refused("--model", "gpt-9-nope")
        for name in (SOL, ASTRA, LUNA):
            self.assertIn(name, err)

    def test_effort_the_model_lacks_lists_its_efforts(self):
        err = self.refused("--model", LUNA, "--effort", "ultra")
        self.assertIn("low, medium, high, xhigh, max", err)

    def test_a_spelling_two_models_share_is_refused_with_both(self):
        self.fake.models[0]["displayName"] = self.fake.models[1]["displayName"] = "Shared Name"
        err = self.refused("--model", "shared name")
        self.assertIn(f"names several models: {self.fake.models[0]['id']}, {self.fake.models[1]['id']}", err)

    def test_model_by_id_without_case(self):
        rc, out, err = self.start("--model", "gpt-6-LUNA", "--effort", "LOW")
        self.assertEqual((rc, out["model"], out["effort"]), (0, LUNA, "low"), err)

    def test_model_by_a_display_name_that_is_no_id(self):
        self.fake.models[2]["displayName"] = "Night Owl"
        rc, out, err = self.start("--model", "night owl")
        self.assertEqual((rc, out["model"]), (0, self.fake.models[2]["model"]), err)
        self.assertEqual(self.called("thread/start")[0]["model"], self.fake.models[2]["model"])

    def test_an_id_wins_over_another_model_s_display_name(self):
        self.fake.models[0]["displayName"] = self.fake.models[2]["id"]
        rc, out, err = self.start("--model", self.fake.models[2]["id"])
        self.assertEqual((rc, out["model"]), (0, self.fake.models[2]["model"]), err)

    def test_defaults(self):
        cases = (
            ({"model": ASTRA, "model_reasoning_effort": "high"}, (), (ASTRA, "high")),
            ({"model": None, "model_reasoning_effort": None}, (), (SOL, "low")),  # the list's default model and its default effort
            ({"model": ASTRA, "model_reasoning_effort": "ultra"}, ("--model", LUNA), (LUNA, "medium")),  # luna has no ultra
            ({"model": ASTRA, "model_reasoning_effort": "high"}, ("--effort", "max"), (ASTRA, "max")),
        )
        for config, args, want in cases:
            self.fake.config = config
            rc, out, err = self.start(*args)
            self.assertEqual((rc, (out or {}).get("model"), (out or {}).get("effort")), (0, *want), f"{config} {args} {err}")

    def test_a_model_on_the_second_page_is_found(self):
        self.fake.page_size = 2
        rc, out, err = self.start("--model", LUNA)
        self.assertEqual((rc, out["model"]), (0, LUNA), err)
        self.assertEqual(len(self.called("model/list")), 2)

    def test_a_default_model_the_list_does_not_have_is_refused(self):
        self.fake.config = {"model": "my-own-model", "model_reasoning_effort": "high"}
        self.assertIn("my-own-model", self.refused())


class StartTest(Case):
    """U-start (G1): the calls, their order and what they carry."""

    def setUp(self):
        super().setUp()
        self.fake.projects = {str(self.lane): "trusted"}

    def test_calls_in_order_with_model_and_effort_on_thread_and_turn(self):
        prompt = "Lies BRIEF.md.\nDann: prüfe §3 — «alles».\n".encode()
        rc, out, err = self.start("--model", LUNA, "--effort", "low", "--name", "lane-one", stdin=prompt)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.fake.methods(), ["initialize", "initialized", "config/read", "model/list", "thread/start", "config/read", "thread/name/set", "turn/start"])
        tid = out["session"]
        self.assertEqual(self.called("thread/start"), [{"cwd": str(self.lane), "model": LUNA, "config": {"model_reasoning_effort": "low"}}])
        self.assertEqual(self.called("thread/name/set"), [{"threadId": tid, "name": "lane-one"}])
        self.assertEqual(self.called("turn/start"), [{"threadId": tid, "model": LUNA, "effort": "low", "input": [{"type": "text", "text": prompt.decode()}]}])
        self.assertEqual(out, {"session": tid, "model": LUNA, "effort": "low", "turn": self.fake.threads[tid]["turns"][-1][0], "server": "0.169.0"})

    def test_no_name_no_name_call(self):
        rc, _, err = self.start()
        self.assertEqual(rc, 0, err)
        self.assertNotIn("thread/name/set", self.fake.methods())

    def test_an_empty_or_undecodable_prompt_is_a_usage_error(self):
        for prompt in (b"", b"  \n", b"\xff\xfe"):
            rc, out, _ = self.start(stdin=prompt)
            self.assertEqual((rc, out), (2, None))
        self.assertNotIn("thread/start", self.fake.methods())

    def test_an_echo_that_differs_stops_before_the_turn(self):
        self.fake.echo = {"reasoningEffort": "high"}
        rc, out, err = self.start("--model", LUNA, "--effort", "low")
        self.assertEqual((rc, out), (1, None))
        self.assertIn("high", err)
        self.assertNotIn("turn/start", self.fake.methods())


class TrustTest(Case):
    """U-trust (G3): a start needs a trust decision Codex already holds, or --trust."""

    def verdict(self, cwd=None, *args):
        self.fake.log.clear()
        rc, out, err = self.run_helper("start", "--cwd", cwd or self.lane, *args, stdin=b"go")
        return rc, "thread/start" in self.fake.methods(), err

    def test_no_decision_is_refused_and_trust_goes_on(self):
        rc, started, err = self.verdict()
        self.assertEqual((rc, started), (1, False))
        self.assertIn("--trust", err)
        self.assertIn(str(self.lane), err)
        self.assertEqual(self.verdict(None, "--trust")[:2], (0, True))

    def test_a_decision_for_the_folder_either_way_is_a_decision(self):
        for level in ("trusted", "untrusted"):
            self.fake.projects = {str(self.lane): level}
            self.assertEqual(self.verdict()[:2], (0, True), level)

    def test_an_entry_without_a_decision_decides_nothing(self):
        for level in (None, "sometimes"):
            self.fake.projects = {str(self.lane): level}
            self.assertEqual(self.verdict()[:2], (1, False), level)

    def test_codex_filling_in_an_existing_entry_fails_the_start_and_names_it(self):
        repo = self.root / "repo"
        (repo / "sub").mkdir(parents=True)
        self.git("init", "-q", cwd=repo)
        # The root's decision lets the start pass; the folder's own entry decides nothing yet.
        self.fake.projects = {str(repo): "trusted", str(repo / "sub"): None}
        self.fake.auto_trust = True
        rc, started, err = self.verdict(repo / "sub")
        self.assertEqual((rc, started), (1, True))
        self.assertIn(f"{repo / 'sub'} (was undecided, now trusted)", err)
        self.assertNotIn("turn/start", self.fake.methods())

    def test_a_decision_for_the_repository_root_covers_a_subfolder_and_a_worktree(self):
        repo = self.root / "repo"
        (repo / "sub").mkdir(parents=True)
        self.git("init", "-q", cwd=repo)
        self.git("commit", "-q", "--allow-empty", "-m", "x", cwd=repo)
        tree = self.root / "tree"
        self.git("worktree", "add", "-q", str(tree), "-b", "side", cwd=repo)
        for folder in (repo / "sub", tree):
            self.fake.projects = {}
            self.assertEqual(self.verdict(folder)[:2], (1, False), folder)
            self.fake.projects = {str(repo): "trusted"}
            self.assertEqual(self.verdict(folder)[:2], (0, True), folder)

    def test_a_decision_for_an_ancestor_that_is_no_repository_root_does_not_count(self):
        self.fake.projects = {str(self.root): "trusted"}
        self.assertEqual(self.verdict()[:2], (1, False))

    def test_a_symlinked_spelling_is_found_by_either_name(self):
        link = self.root / "link"
        link.symlink_to(self.lane)
        for key in (self.lane, link):
            self.fake.projects = {str(key): "trusted"}
            self.assertEqual(self.verdict(link)[:2], (0, True), key)

    def test_codex_saving_an_entry_anyway_fails_the_start_and_names_it(self):
        repo = self.root / "repo"
        repo.mkdir()
        self.fake.projects = {str(repo): "untrusted", str(self.lane): "untrusted"}
        self.fake.auto_trust = True

        def start_saves(cwd, key):
            self.fake.projects.pop(key, None)
            self.fake.projects.setdefault(str(cwd), "untrusted")
            real_start = self.fake._result

            def result(session, method, params):
                answer = real_start(session, method, params)
                if method == "thread/start":
                    self.fake.projects[key] = "trusted"
                return answer

            self.fake._result = result
            self.addCleanup(lambda: setattr(self.fake, "_result", real_start))

        self.fake.auto_trust = False
        start_saves(self.lane, str(self.root))
        rc, started, err = self.verdict()
        self.assertEqual((rc, started), (1, True))
        self.assertIn(str(self.root), err)
        self.assertNotIn("turn/start", self.fake.methods())
        self.assertEqual(self.verdict(None, "--trust")[0], 0)

    def test_an_entry_another_session_saved_elsewhere_is_not_ours(self):
        self.fake.projects = {str(self.lane): "trusted"}
        real = self.fake._result

        def result(session, method, params):
            answer = real(session, method, params)
            if method == "thread/start":
                self.fake.projects["/somewhere/else"] = "trusted"
            return answer

        self.fake._result = result
        self.assertEqual(self.verdict()[:2], (0, True))


class PartialTest(Case):
    """U-partial (G6): what a failure after a change leaves, and that the prompt goes out once."""

    def setUp(self):
        super().setUp()
        self.fake.projects = {str(self.lane): "trusted"}

    def test_each_step_failing_or_silent(self):
        for method, plan, words in (
            ("thread/start", "error", ["thread/start"]),
            ("thread/start", "silent", ["no answer", "may have created"]),
            ("thread/start", "lost", ["no answer", "may have created"]),
            ("thread/start", "close", ["closed the connection", "may have created"]),
            ("thread/start", "garbage", ["not JSON", "may have created"]),
            ("thread/start", "drop:thread.id", ["'id'", "may have created"]),
            ("thread/name/set", "error", ["thread/name/set", "leaves no file"]),
            ("thread/name/set", "lost", ["thread/name/set", "leaves no file"]),
            ("turn/start", "error", ["turn/start", "leaves no file"]),
            ("turn/start", "silent", ["may be running", "codex resume "]),
        ):
            self.fake.log.clear()
            self.fake.fail = {method: [plan]}
            rc, out, err = self.start("--model", LUNA, "--name", "n", env={"FLAKELAB_CODEX_CALL_SECONDS": "1"})
            self.assertEqual((rc, out), (1, None), f"{method} {plan}")
            for word in words:
                self.assertIn(word, err, f"{method} {plan}")
            self.assertLessEqual(len(self.called("turn/start")), 1, "the prompt is never sent twice")
            if method != "turn/start":
                self.assertEqual(self.called("turn/start"), [], f"{method} {plan}: no prompt after a failed step")

    def test_a_second_config_read_that_fails_stops_before_the_prompt(self):
        self.fake.fail = {"config/read": ["ok", "error"]}
        rc, out, err = self.start("--model", LUNA)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("leaves no file", err)
        self.assertEqual(self.called("turn/start"), [])

    def test_a_turn_that_started_and_whose_answer_was_lost_names_the_session(self):
        # The server has started the turn in every case; only its answer differs.
        for plan, word in (("lost", "no answer"), ("close", "closed the connection"), ("garbage", "not JSON"), ("drop:turn.id", "'id'")):
            self.fake.threads.clear()
            self.fake.log.clear()
            self.fake.fail = {"turn/start": [plan]}
            rc, out, err = self.start("--model", LUNA, env={"FLAKELAB_CODEX_CALL_SECONDS": "1"})
            self.assertEqual((rc, out), (1, None), plan)
            (tid,) = self.fake.threads
            self.assertEqual(self.fake.threads[tid]["state"], "working", plan)
            self.assertIn(word, err, plan)
            self.assertIn(f"the prompt may be running in session {tid} and is not sent again: codex resume {tid}", err, plan)
            self.assertIn("0.169.0", err, plan)
            self.assertNotIn("leaves no file", err, plan)
            self.assertEqual(len(self.called("turn/start")), 1, plan)

    def test_malformed_or_contradictory_errors_after_a_mutation_are_uncertain(self):
        for method in ("turn/start", "thread/start"):
            for error in (None, {}, "bad response", {"code": True, "message": "bad"}, {"code": -1, "message": None}, {"code": "-1", "message": "bad"}, {"code": -1, "message": "bad"}):
                self.fake.threads.clear()
                self.fake.fail = {method: ["envelope"]}
                self.fake.envelope = {"error": error}
                if error == {"code": -1, "message": "bad"}:
                    self.fake.envelope["result"] = {}
                rc, out, err = self.start("--model", LUNA)
                self.assertEqual((rc, out), (1, None), (method, error))
                self.assertIn("malformed", err)
                if method == "turn/start":
                    (tid,) = self.fake.threads
                    self.assertEqual(self.fake.threads[tid]["state"], "working")
                    self.assertIn(f"codex resume {tid}", err)
                    self.assertIn("prompt may be running", err)
                    self.assertNotIn("leaves no file", err)
                else:
                    self.assertIn("may have created", err)

    def test_a_server_that_stops_reading_does_not_hold_the_command(self):
        # initialize, initialized, config/read, model/list, thread/start, config/read: then deaf.
        self.fake.deaf_after = 6
        began = time.monotonic()
        rc, out, err = self.start("--model", LUNA, stdin=b"x" * (2 * 1024 * 1024), env={"FLAKELAB_CODEX_CALL_SECONDS": "1"}, timeout=30)
        self.assertEqual((rc, out), (1, None))
        self.assertLess(time.monotonic() - began, 5)
        self.assertIn("does not take the request", err)
        self.assertIn("the prompt may be running", err)


class StateTest(Case):
    """U-state (G4)."""

    def test_each_status_has_its_word(self):
        words = {"idle": "idle", "working": "working", "approval": "approval", "question": "question", "both": "approval", "unloaded": "unloaded", "error": "error"}
        ids = [self.fake.add_thread(f"0000000{i}-0000-7000-8000-000000000000", state=s, model=SOL, effort="xhigh", name=f"lane-{s}") for i, s in enumerate(words)]
        rc, out, err = self.run_helper("state", *ids, "99999999-0000-7000-8000-000000000000")
        self.assertEqual(rc, 0, err)
        self.assertEqual([o["state"] for o in out], [*words.values(), "missing"])
        self.assertEqual(out[0], {"session": ids[0], "state": "idle", "model": SOL, "effort": "xhigh", "name": "lane-idle"})
        self.assertEqual(out[-1]["model"], None)
        self.assertEqual(len(self.called("thread/read")), len(ids) + 1, "each id is asked once")

    def test_an_error_of_the_server_is_no_answer_and_not_an_unknown_id(self):
        ids = [self.fake.add_thread(T1), self.fake.add_thread(T2)]
        self.fake.fail = {"thread/read": ["error"]}
        rc, out, err = self.run_helper("state", *ids)
        self.assertEqual(rc, 0, err)
        self.assertEqual([o["state"] for o in out], [None, "idle"])

    def test_an_unknown_status_word_is_named(self):
        self.fake.add_thread(T1, state="strange")
        rc, out, err = self.run_helper("state", T1)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("somethingNew", err)

    def test_the_deadline_returns_what_arrived(self):
        ids = [self.fake.add_thread(t) for t in (T1, T2, T3)]
        self.fake.stall_after = 2
        rc, out, err = self.run_helper("state", "--deadline", "1", *ids, timeout=20)
        self.assertEqual(rc, 0, err)
        self.assertEqual([o["state"] for o in out], ["idle", "idle", None])

    def test_the_deadline_covers_a_server_that_accepts_and_never_answers(self):
        self.fake.add_thread(T1)
        self.fake.fail = {"initialize": ["silent"]}
        began = time.monotonic()
        rc, out, err = self.run_helper("state", "--deadline", "1", T1, timeout=20)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("initialize", err)
        self.assertLess(time.monotonic() - began, 4)

    def test_repeated_ids_are_asked_once(self):
        self.fake.add_thread(T1)
        rc, out, _ = self.run_helper("state", T1, T1)
        self.assertEqual((rc, len(out), len(self.called("thread/read"))), (0, 1, 1))


class MessageTest(Case):
    """send, compact and wait: Codex's own calls, never a keystroke."""

    def send(self, tid, text=b"look at the failing test"):
        return self.run_helper("send", tid, stdin=text)

    def test_idle_starts_a_turn_and_working_steers_the_one_running_turn(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, state="working", turn="turn-running")
        rc, out, err = self.send(T1)
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["sent"], out["state"]), ("turn", "idle"))
        self.assertEqual(self.called("turn/start")[0]["input"], [{"type": "text", "text": "look at the failing test"}])
        rc, out, err = self.send(T2, "über ✓\n".encode())
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["sent"], out["turn"]), ("steer", "turn-running"))
        self.assertEqual(self.called("turn/steer")[0]["expectedTurnId"], "turn-running")
        self.assertEqual(self.fake.steered, [(T2, [{"type": "text", "text": "über ✓\n"}])])

    def test_a_waiting_session_ambiguous_turns_or_an_empty_message_send_nothing(self):
        self.fake.add_thread(T1, state="approval")
        self.fake.add_thread(T2, state="working")
        self.fake.threads[T2]["turns"].insert(0, ["other-running", "inProgress"])
        self.fake.threads[T2]["turns"].append(["second-running", "inProgress"])
        for tid, text, code, word in ((T1, b"go", 1, "approval"), (T2, b"go", 1, "3 running turns"), (T1, b"  \n", 2, "empty")):
            rc, out, err = self.send(tid, text)
            self.assertEqual((rc, out), (code, None))
            self.assertIn(word, err)
        self.assertEqual(self.called("turn/start") + self.called("turn/steer"), [])

    def test_a_lost_answer_is_reported_as_uncertain_and_never_sent_again(self):
        self.fake.add_thread(T1, state="working")
        self.fake.fail = {"turn/steer": ["lost"]}
        rc, out, err = self.run_helper("send", T1, stdin=b"go", env={"FLAKELAB_CODEX_CALL_SECONDS": "1"}, timeout=30)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("may have arrived and is not sent again", err)
        self.assertEqual(len(self.called("turn/steer")), 1)

    def test_compaction_needs_two_idle_looks(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, state="working")
        self.fake.add_thread(T3)
        self.fake.flip = {T3: [1, "working"]}
        rc, out, err = self.run_helper("compact", T1)
        self.assertEqual((rc, out), (0, {"session": T1, "compacting": True}), err)
        for tid in (T2, T3):
            rc, out, err = self.run_helper("compact", tid)
            self.assertEqual((rc, out), (1, None))
            self.assertIn("compaction needs an idle session", err)
        self.assertEqual(self.fake.compacted, [T1])

    def test_wait_reports_the_common_words_and_a_distinct_timeout(self):
        self.fake.add_thread(T1, state="question")
        self.fake.add_thread(T2, state="working")
        self.fake.add_thread(T3, state="working")
        self.fake.flip = {T3: [2, "idle"]}
        rc, out, _ = self.run_helper("wait", T1)
        self.assertEqual(out, {"session": T1, "state": "blocked", "native": "question"})
        rc, out, _ = self.run_helper("wait", "--timeout", "1", T2, timeout=30)
        self.assertEqual(out["state"], "timeout")
        rc, out, _ = self.run_helper("wait", "--timeout", "20", T3, timeout=60)
        self.assertEqual(out["state"], "idle")
        rc, out, _ = self.run_helper("wait", "99999999-0000-7000-8000-000000000000")
        self.assertEqual(out["state"], "absent")

    def test_wait_ends_at_its_timeout_even_inside_a_slow_answer(self):
        # Review round 2 (T9): a 1.4 s thread/read must not report idle after a 1 s timeout.
        self.fake.add_thread(T1)
        self.fake.read_delays = {"1": 1.4}
        rc, out, err = self.run_helper("wait", "--timeout", "1", T1, timeout=30)
        self.assertEqual((rc, out), (0, {"session": T1, "state": "timeout", "native": None}), err)

    def test_wait_that_times_out_names_the_last_state_it_read(self):
        self.fake.add_thread(T2, state="working")
        self.fake.read_delays = {"1": 0.6}
        rc, out, err = self.run_helper("wait", "--timeout", "1", T2, timeout=30)
        self.assertEqual((rc, out), (0, {"session": T2, "state": "timeout", "native": "working"}), err)

    def test_a_timeout_on_the_first_answer_of_the_server_is_a_timeout(self):
        self.fake.add_thread(T1)
        self.fake.fail = {"initialize": ["silent"]}
        began = time.monotonic()
        rc, out, err = self.run_helper("wait", "--timeout", "1", T1, timeout=30)
        self.assertEqual((rc, out), (0, {"session": T1, "state": "timeout", "native": None}), err)
        self.assertLess(time.monotonic() - began, 4)

    def test_two_running_turns_anywhere_in_the_list_refuse_a_steer(self):
        # Review round 2 (T10): a completed turn between two running ones hid the older one.
        self.fake.add_thread(T2, state="working")
        self.fake.threads[T2]["turns"] = [["older-running", "inProgress"], ["between", "completed"], ["newest", "inProgress"]]
        rc, out, err = self.send(T2)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("2 running turns", err)
        self.assertEqual(self.called("turn/steer"), [])

    def test_running_turns_on_a_later_page_are_counted(self):
        self.fake.add_thread(T2, state="working")
        self.fake.threads[T2]["turns"] = [["older-running", "inProgress"], ["a", "completed"], ["b", "completed"], ["newest", "inProgress"]]
        self.fake.page_size = 1
        rc, out, err = self.send(T2)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("2 running turns", err)
        self.assertEqual(self.called("turn/steer"), [])
        self.assertGreater(len(self.called("thread/turns/list")), 1, "every page was read")

    def test_an_answer_that_names_no_turn_is_uncertain_and_never_resent(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, state="working")
        for tid, method, plan in ((T1, "turn/start", "drop:turn"), (T2, "turn/steer", "drop:turnId")):
            with self.subTest(method=method):
                self.fake.fail = {method: [plan]}
                rc, out, err = self.send(tid)
                self.assertEqual((rc, out), (1, None))
                self.assertIn("the answer named no turn; the message may have arrived and is not sent again", err)
                self.assertEqual(len(self.called(method)), 1)


class ShownTest(Case):
    """shown: which loaded conversation a Codex TUI's terminal title names; ensure: the server a
    Codex window connects to runs."""

    def test_ensure_answers_with_the_running_server(self):
        rc, out, err = self.run_helper("ensure")
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(out), {"server"})
        self.assertEqual(len(self.called("initialize")), 1)

    TWIN_A, TWIN_B = "55555555-5555-7555-8555-555555500001", "55555555-5555-7555-8555-555555500002"

    def test_full_and_shortened_ids_resolve_to_the_one_loaded_conversation(self):
        for tid in (T1, T2, self.TWIN_A, self.TWIN_B):
            self.fake.add_thread(tid)
        self.fake.add_thread(T3, state="unloaded")
        titles = [T1, T2[:29] + "...", self.TWIN_A[:29] + "...", "99999999-0000-7000-8000-000000000000", T3,
                  "codex", "", T1.upper(), f"{T1} extra"]
        rc, out, err = self.run_helper("shown", *titles)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, [{"title": title, "session": session} for title, session in zip(titles, [
            T1, T2, None, None, None, None, None, T1, None])])
        self.assertEqual(len(self.called("initialize")), 1, "one connection for all titles")

    def test_the_loaded_list_is_read_to_its_end(self):
        for tid in (T1, T2, T3):
            self.fake.add_thread(tid)
        self.fake.page_size = 1
        rc, out, err = self.run_helper("shown", T3[:29] + "...")
        self.assertEqual((rc, out), (0, [{"title": T3[:29] + "...", "session": T3}]), err)

    def test_a_list_unanswered_by_the_deadline_names_no_one(self):
        self.fake.add_thread(T1)
        self.fake.fail = {"thread/loaded/list": ["silent"]}
        began = time.monotonic()
        rc, out, err = self.run_helper("shown", "--deadline", "1", T1, timeout=20)
        self.assertEqual((rc, out), (0, [{"title": T1, "session": None}]), err)
        self.assertLess(time.monotonic() - began, 4)

    def test_a_server_that_cannot_be_reached_is_an_error(self):
        self.fake.fail = {"initialize": ["silent"]}
        rc, out, err = self.run_helper("shown", "--deadline", "1", T1, timeout=20)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("initialize", err)
        self.fake.stop()
        rc, out, err = self.run_helper("shown", T1)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("does not answer", err)


class CloseTest(Case):
    """U-stop (G5): what counts as finished, and what a forced stop does."""

    def check(self, tid=T1):
        return self.run_helper("close-check", tid)

    def test_idle_without_helpers_or_commands_is_finished(self):
        self.fake.add_thread(T1, cwd="/work/lane")
        rc, out, err = self.check()
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, {"session": T1, "finished": True, "state": "idle", "reasons": [], "cwd": "/work/lane", "name": None})

    def test_a_session_that_starts_working_during_the_check_is_caught_by_the_last_look(self):
        self.fake.add_thread(T1)
        self.fake.flip = {T1: [1, "working"]}  # idle at the first look, working from then on
        _, out, err = self.check()
        self.assertEqual((out["finished"], out["state"], out["reasons"]), (False, "working", ["the session is working"]), err)

    def test_helpers_on_a_later_page_of_the_loaded_list_are_found_at_any_depth(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, parent=T1)
        self.fake.add_thread(T3, state="working", parent=T2, name="Arendt")
        self.fake.page_size = 1
        _, out, err = self.check()
        self.assertEqual((out["finished"], out["reasons"]), (False, ["helper agent Arendt is working"]), err)
        self.assertEqual(len(self.called("thread/loaded/list")), 3)

    def test_a_helper_set_that_cannot_be_established_refuses(self):
        for attr, value, word in (("repeat_cursor", True, "repeats its page cursor"), ("no_parent", {T2}, "parentThreadId")):
            self.fake.threads.clear()
            self.fake.repeat_cursor, self.fake.no_parent = False, set()
            self.fake.add_thread(T1)
            self.fake.add_thread(T2, state="working", parent=T1)
            setattr(self.fake, attr, value)
            rc, out, err = self.check()
            self.assertEqual((rc, out), (1, None), attr)
            self.assertIn(word, err)
            self.assertEqual(self.run_helper("stop", T1)[0], 1, attr)
            self.assertEqual(self.called("turn/interrupt"), [], attr)

    def test_loaded_descendants_through_unloaded_ancestors_are_checked(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, state="unloaded", parent=T1)
        self.fake.add_thread(T3, state="working", parent=T2)
        self.fake.terminals[T3] = ["sleep 300"]
        rc, out, err = self.check()
        self.assertEqual(rc, 0, err)
        self.assertFalse(out["finished"])
        self.assertIn(f"helper agent {T3} is working", out["reasons"])
        self.assertIn("runs: sleep 300", out["reasons"])

    def test_stop_reaches_loaded_descendants_through_unloaded_ancestors(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, state="unloaded", parent=T1)
        self.fake.add_thread(T3, state="working", parent=T2)
        self.fake.terminals[T3] = ["sleep 300"]
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["interrupted"], [T3])
        self.assertEqual(self.fake.terminals[T3], [])
        self.assertNotIn(T2, out["cleaned"])

    def test_an_unloaded_root_still_checks_and_stops_its_loaded_helpers(self):
        self.fake.add_thread(T1, state="unloaded")
        self.fake.add_thread(T2, state="working", parent=T1)
        self.fake.terminals[T2] = ["sleep 300"]
        rc, out, err = self.check()
        self.assertEqual(rc, 0, err)
        self.assertFalse(out["finished"])
        self.assertIn(f"helper agent {T2} is working", out["reasons"])
        self.assertIn("runs: sleep 300", out["reasons"])
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["interrupted"], [T2])
        self.assertEqual(out["cleaned"], [T2])
        self.assertEqual(self.fake.terminals[T2], [])
        self.assertTrue(all(p["threadId"] != T1 for p in self.called("thread/backgroundTerminals/list")))

    def test_unreadable_or_cyclic_ancestry_cannot_certify_an_unrelated_thread(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T3, state="working", parent=T2)
        for parent, word in ((None, T2), (T3, "cycle")):
            if parent:
                self.fake.add_thread(T2, state="unloaded", parent=parent)
            for command in ("close-check", "stop"):
                rc, out, err = self.run_helper(command, T1)
                self.assertEqual((rc, out), (1, None), (parent, command))
                self.assertIn(word, err)
                self.assertEqual(self.called("turn/interrupt"), [])
                self.assertEqual(self.called("thread/backgroundTerminals/clean"), [])

    def test_invalid_cursors_never_certify_complete_loaded_or_terminal_lists(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, state="working", parent=T1)
        original = self.fake._result
        for method in ("thread/loaded/list", "thread/backgroundTerminals/list"):
            for cursor in (False, 0, [], ""):
                def result(session, called, params):
                    if called == method:
                        return {"data": [T1] if called == "thread/loaded/list" else [], "nextCursor": cursor}
                    return original(session, called, params)
                self.fake._result = result
                rc, out, err = self.check()
                self.assertTrue(rc == 1 or not out["finished"], (method, cursor, err))
                self.assertIn("cursor", err if rc else " ".join(out["reasons"]))
        self.fake._result = original

    def test_after_stop_uses_the_same_error_policy_for_descendants(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, state="error", parent=T1)
        self.fake.terminals[T2] = ["sleep 300"]
        self.assertFalse(self.check()[1]["finished"])
        self.assertFalse(self.run_helper("close-check", "--after-stop", T1)[1]["finished"])
        self.assertEqual(self.run_helper("stop", T1)[0], 0)
        rc, out, err = self.run_helper("close-check", "--after-stop", T1)
        self.assertEqual((rc, out["finished"]), (0, True), err)
        self.fake.threads[T2]["state"] = "working"
        self.assertFalse(self.run_helper("close-check", "--after-stop", T1)[1]["finished"])

    def test_lost_stop_answers_name_the_uncertain_action_and_unresolved_work(self):
        for method in ("turn/interrupt", "thread/backgroundTerminals/clean"):
            self.fake.add_thread(T1, state="working")
            self.fake.terminals[T1] = ["sleep 300"]
            self.fake.fail = {method: ["lost"]}
            rc, out, err = self.run_helper("stop", T1, env={"FLAKELAB_CODEX_CALL_SECONDS": "0.1"})
            self.assertEqual((rc, out), (1, None))
            self.assertIn(f"uncertain: {method} for {T1}", err)
            self.assertIn("unresolved", err)
            self.assertIn("sleep 300", err)
            self.assertEqual(self.fake.threads[T1]["state"], "idle")
            self.assertEqual(self.fake.terminals[T1], ["sleep 300"] if method == "turn/interrupt" else [])

    def test_refused_child_stop_names_the_child_and_its_known_work(self):
        self.fake.add_thread(T1, state="working")
        self.fake.add_thread(T2, state="working", parent=T1)
        self.fake.terminals[T2] = ["child command"]
        self.fake.fail = {"turn/interrupt": ["ok", "error"]}
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual((rc, out), (1, None))
        self.assertIn(f"refused: turn/interrupt for {T2}", err)
        self.assertIn(f"interrupted before that: {T1}", err)
        self.assertIn("child command", err)

    def test_a_conversation_unloaded_while_the_helpers_are_read_is_passed_over(self):
        self.fake.add_thread(T1)
        self.fake.ghosts = [T3]
        rc, out, err = self.check()
        self.assertEqual((rc, out["finished"]), (0, True), err)

    def test_after_a_stop_an_error_state_no_longer_counts_but_work_still_does(self):
        self.fake.add_thread(T1, state="error")
        self.assertEqual(self.check()[1]["finished"], False)
        rc, out, err = self.run_helper("close-check", "--after-stop", T1)
        self.assertEqual((rc, out["finished"], out["state"]), (0, True, "error"), err)
        self.fake.terminals = {T1: ["sleep 300"]}
        self.assertEqual(self.run_helper("close-check", "--after-stop", T1)[1]["reasons"], ["runs: sleep 300"])
        self.fake.threads[T1]["state"] = "working"
        self.assertEqual(self.run_helper("close-check", "--after-stop", T1)[1]["finished"], False)

    def test_unloaded_root_checks_helpers_without_asking_for_its_terminals(self):
        self.fake.add_thread(T1, state="unloaded")
        rc, out, _ = self.check()
        self.assertEqual((rc, out["finished"], out["state"]), (0, True, "unloaded"))
        self.assertNotIn("thread/backgroundTerminals/list", self.fake.methods())
        self.assertIn("thread/loaded/list", self.fake.methods())

    def test_reasons(self):
        for state, word in (("working", "working"), ("approval", "approval"), ("question", "answer"), ("error", "error")):
            self.fake.threads.clear()
            self.fake.add_thread(T1, state=state)
            _, out, _ = self.check()
            self.assertFalse(out["finished"], state)
            self.assertIn(word, " ".join(out["reasons"]), state)

    def test_a_working_helper_agent_and_a_command_are_reasons(self):
        self.fake.add_thread(T1)
        self.fake.add_thread(T2, state="working", parent=T1, name="Darwin")
        self.fake.add_thread(T3, parent=T2)
        self.fake.add_thread("55555555-5555-7555-8555-555555555555", state="working")  # someone else's
        self.fake.terminals = {T3: ["sleep 300", "npm run dev"]}
        self.fake.page_size = 1
        _, out, err = self.check()
        self.assertEqual(out["finished"], False, err)
        self.assertEqual(out["reasons"], ["helper agent Darwin is working", "runs: sleep 300", "runs: npm run dev"])

    def test_a_terminal_list_that_cannot_be_read_is_a_reason(self):
        self.fake.add_thread(T1)
        self.fake.unknown = {"thread/backgroundTerminals/list"}
        _, out, _ = self.check()
        self.assertFalse(out["finished"])
        self.assertIn("could not be read", out["reasons"][0])

    def test_stop_interrupts_the_session_and_its_helpers_and_cleans(self):
        self.fake.add_thread(T1, state="working", turn="turn-root")
        self.fake.add_thread(T2, state="working", parent=T1, turn="turn-helper")
        self.fake.add_thread(T3, parent=T1)
        self.fake.terminals = {T1: ["sleep 300"], T3: ["tail -f log"]}
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.called("turn/interrupt"), [{"threadId": T1, "turnId": "turn-root"}, {"threadId": T2, "turnId": "turn-helper"}])
        self.assertEqual(sorted(p["threadId"] for p in self.called("thread/backgroundTerminals/clean")), [T1, T2, T3])
        self.assertEqual(out, {"session": T1, "interrupted": [T1, T2], "cleaned": [T1, T2, T3]})
        self.assertEqual(self.check()[1]["finished"], True)

    def test_a_turn_that_changes_between_read_and_interrupt_is_read_again(self):
        self.fake.add_thread(T1, state="working", turn="turn-old")
        self.fake.turn_changes = 2
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual((rc, out["interrupted"]), (0, [T1]), err)
        self.assertEqual(len(self.called("turn/interrupt")), 3)

    def test_no_interrupt_and_no_clean_is_sent_after_the_time_is_up(self):
        self.fake.add_thread(T1, state="working")
        self.fake.terminals = {T1: ["sleep 300"]}
        self.fake.delay = 0.4  # every answer takes longer than a third of the time there is
        began = time.monotonic()
        rc, out, err = self.run_helper("stop", T1, env={"FLAKELAB_CODEX_STOP_SECONDS": "1"}, timeout=30)
        self.assertEqual((rc, out), (1, None))
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(self.called("turn/interrupt") + self.called("thread/backgroundTerminals/clean"), [])
        self.assertIn("no window was closed", err)

    def test_a_stop_that_fails_midway_says_what_it_had_done(self):
        self.fake.add_thread(T1, state="working")
        self.fake.add_thread(T2, state="working", parent=T1)
        self.fake.fail = {"turn/interrupt": ["ok", "error"]}
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual((rc, out), (1, None))
        self.assertIn(f"interrupted before that: {T1}", err)
        self.assertIn("background commands ended in: none", err)
        self.assertIn("no window was closed", err)
        self.assertEqual(self.fake.threads[T2]["state"], "working")

    def test_acknowledged_cleanup_reports_the_surviving_commands_owner(self):
        self.fake.add_thread(T1, state="unloaded")
        self.fake.add_thread(T2, state="unloaded", parent=T1)
        self.fake.add_thread(T3, state="error", parent=T2)
        self.fake.terminals[T3] = ["original command"]
        self.fake.sticky = True
        original = self.fake._result

        def result(session, method, params):
            answer = original(session, method, params)
            if method == "thread/backgroundTerminals/clean":
                self.fake.terminals[T3] = ["sleep 300"]
            return answer

        self.fake._result = result
        rc, out, err = self.run_helper("stop", T1, env={"FLAKELAB_CODEX_STOP_SECONDS": "1"})
        self.assertEqual((rc, out), (1, None))
        self.assertEqual(self.fake.terminals[T3], ["sleep 300"])
        self.assertIn(f"still running: {T3}: sleep 300", err)
        self.assertIn(f"cleanup acknowledged in: {T3}", err)
        self.assertIn("background commands ended in: none", err)
        self.assertIn(f"unresolved: {T3} (last observed error; commands: sleep 300)", err)
        self.assertNotIn("original command", err)
        self.assertNotIn(f"unresolved: {T1}", err)

    def test_cleanup_is_ended_only_after_an_empty_terminal_list_is_read(self):
        self.fake.add_thread(T1, state="error")
        self.fake.add_thread(T2, state="error", parent=T1)
        self.fake.terminals = {T1: ["parent command"], T2: ["child command"]}
        self.fake.sticky = True
        original = self.fake._result

        def result(session, method, params):
            answer = original(session, method, params)
            if method == "thread/backgroundTerminals/clean":
                self.fake.terminals[T1] = []
            return answer

        self.fake._result = result
        rc, out, err = self.run_helper("stop", T1, env={"FLAKELAB_CODEX_STOP_SECONDS": "1"})
        self.assertEqual((rc, out), (1, None))
        self.assertIn(f"cleanup acknowledged in: {T1}, {T2}", err)
        self.assertIn(f"background commands ended in: {T1};", err)
        self.assertIn(f"unresolved: {T2} (last observed error; commands: child command)", err)
        self.assertTrue(any(method == "thread/backgroundTerminals/list" and params["threadId"] == T1
                            for method, params in self.fake.log[self.fake.methods().index("thread/backgroundTerminals/clean") + 1:]))

    def test_cleanup_with_an_unreadable_final_list_is_only_acknowledged(self):
        self.fake.add_thread(T1, state="error")
        self.fake.terminals[T1] = ["sleep 300"]
        self.fake.fail = {"thread/backgroundTerminals/list": ["ok", "error"]}
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual((rc, out), (1, None))
        self.assertEqual(self.fake.terminals[T1], [])
        self.assertIn(f"cleanup acknowledged in: {T1}", err)
        self.assertIn("background commands ended in: none", err)
        self.assertIn(f"unresolved: {T1} (last observed error; commands: sleep 300)", err)

    def test_a_server_without_the_turn_list_is_found_before_anything_is_interrupted(self):
        self.fake.add_thread(T1, state="working")
        self.fake.unknown = {"thread/turns/list"}
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual((rc, out), (1, None))
        self.assertIn("thread/turns/list", err)
        self.assertEqual(self.called("turn/interrupt") + self.called("thread/backgroundTerminals/clean"), [])

    def test_work_that_does_not_stop_ends_at_the_deadline(self):
        for attr, word in (("stubborn", "working"), ("sticky", "sleep 300")):
            self.fake.threads.clear()
            self.fake.stubborn = self.fake.sticky = False
            setattr(self.fake, attr, True)
            self.fake.add_thread(T1, state="working")
            self.fake.terminals = {T1: ["sleep 300"]}
            rc, out, err = self.run_helper("stop", T1, env={"FLAKELAB_CODEX_STOP_SECONDS": "2"}, timeout=30)
            self.assertEqual((rc, out), (1, None), attr)
            self.assertIn(word, err)

    def test_error_state_is_not_interrupted_and_unloaded_is_left_alone(self):
        self.fake.add_thread(T1, state="error")
        self.fake.terminals = {T1: ["sleep 300"]}
        rc, out, err = self.run_helper("stop", T1)
        self.assertEqual((rc, out), (0, {"session": T1, "interrupted": [], "cleaned": [T1]}), err)
        self.fake.log.clear()
        self.fake.add_thread(T2, state="unloaded")
        rc, out, _ = self.run_helper("stop", T2)
        self.assertEqual((rc, out), (0, {"session": T2, "interrupted": [], "cleaned": []}))
        self.assertNotIn("thread/backgroundTerminals/clean", self.fake.methods())

    def test_a_carried_deadline_bounds_verification_and_archive(self):
        self.fake.add_thread(T1)
        rc, out, err = self.run_helper("stop", "--with-deadline", T1)
        self.assertEqual(rc, 0, err)
        self.assertGreater(out["until"], time.monotonic())
        for command in ("close-check", "archive"):
            self.fake.log.clear()
            rc, result, err = self.run_helper(command, T1, env={"FLAKELAB_CODEX_UNTIL": str(time.monotonic() - 1)})
            self.assertEqual((rc, result), (1, None), command)
            self.assertIn("time for this command is up", err)
            self.assertNotIn("thread/archive", self.fake.methods())
        # Expire the carried budget after the actual thread/read is sent.
        # Interpreter startup and scheduler delays cannot consume it first.
        clock = mock.Mock()
        clock.monotonic.return_value = 0.0
        send_text = codex_threads.WebSocket.send_text

        def send_and_advance(ws, message, deadline):
            send_text(ws, message, deadline)
            if json.loads(message).get("method") == "thread/read":
                self.addCleanup(ws.sock.close)
                clock.monotonic.return_value = 2.0

        env = {"CODEX_HOME": str(self.home), "FLAKELAB_CODEX_UNTIL": "1"}
        with mock.patch.dict(os.environ, env), mock.patch.object(codex_threads, "time", clock), \
                mock.patch.object(codex_threads.WebSocket, "send_text", send_and_advance):
            with self.assertRaisesRegex(codex_threads.NoAnswer, "thread/read: no answer in time"):
                codex_threads.close_check(SimpleNamespace(id=T1, after_stop=False))

    def test_archive(self):
        self.fake.add_thread(T1)
        rc, out, _ = self.run_helper("archive", T1)
        self.assertEqual((rc, out, self.fake.archived), (0, {"session": T1, "archived": True}, [T1]))
        self.fake.fail = {"thread/archive": ["error"]}
        self.assertEqual(self.run_helper("archive", T1)[0], 1)


if __name__ == "__main__":
    if os.environ.get("FLAKELAB_CODEX_LIVE") == "1":
        live = load("codex_threads_live", "test-codex-threads-live.py")
        sys.exit(live.main())
    unittest.main()
