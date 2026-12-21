#!/usr/bin/env python3
"""Native Claude identity: the login a lane start passes on, the registry that reaches a Claude.

tycswap's own rules, read from tyclab/tycswap internal/paths (GetBackupRoot) and internal/cli
(startOverride): its store is $XDG_DATA_HOME/tycswap when that is absolute after a leading ~ is
expanded, else ~/.local/share/tycswap; of CLAUDE_SECURESTORAGE_CONFIG_DIR only the Fable store, a
Mythos login folder and a per-session link are tycswap's own placement, and an empty value names
~/.claude (Claude Code's own reading), a choice like any other folder.
"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import claude_inbox
import claude_lane
from session_common import Refusal


SID = "a9bf94d0-5e28-4f53-9de3-12ea67da2c84"
KEY = "CLAUDE_SECURESTORAGE_CONFIG_DIR"


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.proc = self.base / "proc"
        self.proc.mkdir()
        environ = {k: v for k, v in os.environ.items()
                   if k not in ("FLAKELAB_TYCSWAP_ROOT", "XDG_DATA_HOME", "CLAUDE_CONFIG_DIR", KEY)}
        patcher = patch.dict(os.environ, {**environ, "HOME": str(self.home),
                                          "FLAKELAB_PROC_ROOT": str(self.proc)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)


class LaneLogin(Base):
    """What a lane drops as tycswap's placement of its caller, and what it passes on as chosen."""

    def test_the_store_is_found_where_tycswap_finds_it(self):
        self.assertEqual(claude_lane.tycswap_root(), self.home / ".local/share/tycswap")
        os.environ["XDG_DATA_HOME"] = str(self.base / "data")
        self.assertEqual(claude_lane.tycswap_root(), self.base / "data/tycswap")
        os.environ["XDG_DATA_HOME"] = "~/data"
        self.assertEqual(claude_lane.tycswap_root(), self.home / "data/tycswap", "a leading ~ is expanded")
        os.environ["XDG_DATA_HOME"] = "relative/data"
        self.assertEqual(claude_lane.tycswap_root(), self.home / ".local/share/tycswap", "a relative value is ignored")

    def test_only_tycswap_s_own_placements_are_dropped(self):
        root = claude_lane.tycswap_root()
        placed = [root / "fable/store", root / "mythos/accounts" / ("ab" * 32), root / "links" / f"4242-777-{'c' * 32}"]
        for value in placed:
            with self.subTest(value=value):
                self.assertTrue(claude_lane.inherited(KEY, str(value)))
        chosen = ["", str(root), str(root / "sessions/2-b_example.com"), str(root / "links/notes"),
                  str(root / "mythos/accounts/short"), str(root / "links" / f"4242-777-{'c' * 32}") + "/",
                  str(self.base / "elsewhere")]
        for value in chosen:
            with self.subTest(value=value):
                self.assertFalse(claude_lane.inherited(KEY, value), "the caller's own choice is passed on")
        self.assertFalse(claude_lane.inherited("CLAUDE_CONFIG_DIR", str(root / "fable/store")))

    def test_a_lane_keeps_the_caller_s_choice_and_drops_tycswap_s_placement(self):
        root = claude_lane.tycswap_root()
        chosen = claude_lane.chosen({KEY: "", "CLAUDE_CONFIG_DIR": str(self.base / "profile"), "PATH": "/bin"})
        self.assertEqual(chosen, {KEY: "", "CLAUDE_CONFIG_DIR": str(self.base / "profile")})
        self.assertEqual(claude_lane.chosen({KEY: str(root / "fable/store")}), {})


class InboxRegistry(Base):
    """A Claude the session table finds by its process is reachable by its inbox too."""

    def claude(self, pid, config=None, executable=None):
        process = self.proc / str(pid)
        process.mkdir()
        (process / "stat").write_text(f"{pid} (claude) S 1 " + "0 " * 17 + "777 0\n")
        if executable is None:
            executable = self.home / ".local/share/claude/versions/2.1.332"
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.touch()
        (process / "exe").symlink_to(executable)
        environ = [b"PATH=/bin"] + ([b"CLAUDE_CONFIG_DIR=" + os.fsencode(config)] if config else [])
        (process / "environ").write_bytes(b"\0".join(environ) + b"\0")
        registry = Path(config or self.home / ".claude") / "sessions"
        registry.mkdir(parents=True, exist_ok=True)
        row = {"pid": pid, "sessionId": SID, "procStart": "777", "version": "2.1.332", "status": "idle"}
        (registry / f"{pid}.json").write_text(json.dumps(row))
        return row

    def test_a_running_custom_profile_s_registry_is_searched(self):
        profile = self.base / "custom profile"
        row = self.claude(4100, config=str(profile))
        self.assertIn(profile / "sessions", claude_inbox.registry_dirs())
        self.assertEqual(claude_inbox.registry(SID), row)

    def test_a_profile_is_read_only_from_this_user_s_claude(self):
        profile = self.base / "other tool"
        self.claude(4200, config=str(profile), executable=Path("/bin/sh"))
        self.assertNotIn(profile / "sessions", claude_inbox.registry_dirs())
        with self.assertRaises(Refusal):
            claude_inbox.registry(SID)


if __name__ == "__main__":
    unittest.main(verbosity=1)
