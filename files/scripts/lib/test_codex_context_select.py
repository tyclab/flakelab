import os
from subprocess import CompletedProcess
import unittest
from unittest.mock import Mock, patch

from codex_context_select import select_resume
from codex_threads import Refusal, Server


ONE = "019e4a3f-6440-7701-a261-f82977fb89e1"
TWO = "019e4a44-411f-70eb-a209-269383a2a741"
LOCAL = "/src/current"
OTHER = "/src/with spaces"
# Observed thread/list parameters from native Codex resume.
SOURCES = {"sourceKinds": ["cli", "vscode"], "modelProviders": []}
PICKER = {**SOURCES, "sortKey": "updated_at", "currentAccountOnly": True}


def row(tid, cwd=OTHER, name=None, preview=""):
    return {"id": tid, "cwd": cwd, "name": name, "preview": preview}


def page(rows, cursor=None):
    return {"data": rows, "nextCursor": cursor}


class ResumeSelectors(unittest.TestCase):
    def setUp(self):
        self.server = Mock(spec=Server)
        self.server.need.side_effect = lambda *a: Server.need(self.server, *a)

    def select(self, *answers, **args):
        self.server.call.side_effect = answers
        return select_resume(self.server, cwd=LOCAL, **args)

    def requests(self):
        return [call.args for call in self.server.call.call_args_list]

    def test_explicit_uuid_across_projects_reads_without_listing(self):
        self.assertEqual(self.select({"thread": row(ONE)}, selector=ONE.upper()), (ONE, OTHER))
        self.assertEqual(self.requests(), [("thread/read", {"threadId": ONE, "includeTurns": False})])

    def test_last_keeps_server_order_and_stops_at_first_match(self):
        picked = self.select(page([], "second"), page([row(TWO, LOCAL)], "unneeded"),
                             {"thread": row(TWO, LOCAL)}, last=True)
        self.assertEqual(picked, (TWO, LOCAL))
        params = {**PICKER, "cwd": LOCAL, "limit": 1}
        self.assertEqual(self.requests()[:2], [
            ("thread/list", params), ("thread/list", {**params, "cursor": "second"}),
        ])
        self.assertEqual(len(self.requests()), 3)

    def test_all_removes_cwd_and_include_non_interactive_adds_only_top_level_sources(self):
        self.select(page([row(ONE)]), {"thread": row(ONE)}, last=True, all_threads=True,
                    include_non_interactive=True)
        self.assertEqual(self.requests()[0], ("thread/list", {
            **PICKER, "limit": 1, "sourceKinds": ["cli", "vscode", "exec", "appServer"],
        }))

    def test_explicit_name_requires_exact_case_sensitive_match_across_pages(self):
        got = self.select(page([row(ONE, name="shorter")], "more"),
                          page([row(TWO, name="short")]), {"thread": row(TWO)},
                          selector="short")
        self.assertEqual(got, (TWO, OTHER))
        self.assertEqual(self.requests()[:2], [
            ("thread/list", {**SOURCES, "limit": 100}),
            ("thread/list", {**SOURCES, "limit": 100, "cursor": "more"}),
        ])

    def test_duplicate_names_missing_matches_and_bad_cursors_never_resume(self):
        for answers, args, error in [
            ([page([row(ONE, name="name")], "second"), page([row(TWO, name="name")])],
             {"selector": "name"}, "More than one"),
            ([page([row(ONE, name="different")])], {"selector": "name"}, "exact name"),
            ([page([])], {"last": True}, "No matching"),
            ([page([])], {}, "No matching"),
            ([page([], "again"), page([], "again")], {"last": True}, "page cursor"),
            ([], {"last": True, "selector": ONE}, "or use --last"),
        ]:
            with self.subTest(error=error, args=args), self.assertRaisesRegex(Refusal, error):
                self.select(*answers, **args)
            self.assertTrue(all(method == "thread/list" for method, _ in self.requests()))
            self.server.reset_mock()

    def test_uuid_and_cwd_of_readback_must_be_valid(self):
        for result in (row(TWO), row(ONE, "relative"), row(ONE, "/contains\0nul"), row("bad-id")):
            with self.subTest(result=result), self.assertRaises(Refusal):
                self.select({"thread": result}, selector=ONE)
        with self.assertRaisesRegex(Refusal, "different working directory"):
            self.select(page([row(ONE, LOCAL)]), {"thread": row(ONE, OTHER)}, last=True)

    def test_picker_strips_actions_and_untrusted_controls_and_verifies_selected_row(self):
        selected_row = f"{TWO}\tsecond session\t/src/with spaces"

        def accepted(argv, **kwargs):
            self.assertEqual(argv[0], "/nix/store/pinned/bin/fzf")
            self.assertIn("--no-sort", argv)
            self.assertFalse(kwargs.get("shell"))
            self.assertFalse(any(key.startswith("FZF_") for key in kwargs["env"]))
            self.assertEqual(kwargs["input"].splitlines(), [
                f"{ONE}\tbad ]2;title [31m text\t/src/bad dir", selected_row,
            ])
            return CompletedProcess(argv, 0, selected_row + "\n")

        with patch.dict(os.environ, {"FZF_DEFAULT_OPTS": "--bind=enter:execute(false)",
                                     "FZF_DEFAULT_OPTS_FILE": "/untrusted",
                                     "FLAKELAB_CODEX_FZF": "/nix/store/pinned/bin/fzf"}), \
                patch("codex_context_select.subprocess.run", side_effect=accepted):
            got = self.select(page([row(ONE, "/src/bad\tdir", "bad\x1b]2;title\x07\x1b[31m\u202etext")], "two"),
                              page([row(TWO, preview="second\nsession")]), {"thread": row(TWO)},
                              all_threads=True)
        self.assertEqual(got, (TWO, OTHER))
        self.assertEqual(self.requests()[0], ("thread/list", PICKER))

    def test_picker_cancel_and_forged_ids_do_not_read_any_thread(self):
        for rc, stdout in [(130, ""), (1, ""), (0, f"{TWO}\tspoofed\n"), (2, "")]:
            with self.subTest(rc=rc), patch("codex_context_select.subprocess.run",
                          return_value=CompletedProcess(["fzf"], rc, stdout)):
                if rc in (130, 1):
                    self.assertIsNone(self.select(page([row(ONE)])))
                else:
                    with self.assertRaises(Refusal):
                        self.select(page([row(ONE)]))
                self.assertEqual(self.requests(), [("thread/list", {**PICKER, "cwd": LOCAL})])
                self.server.reset_mock()


if __name__ == "__main__":
    unittest.main()
