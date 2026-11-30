#!/usr/bin/env python3
"""WSLg startup fixtures use private Unix sockets, never the installed core."""

import contextlib
import io
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from herdr_start import main, wslg_environment


class WslgEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.x11 = self.root / "x11"
        self.x11.mkdir()
        self.wayland = self.root / "wayland-0"

    def socket(self, path):
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(path))

    def environment(self, values):
        return wslg_environment(values, self.x11, self.wayland)

    def test_missing_displays_use_only_existing_sockets(self):
        self.socket(self.x11 / "X0")
        self.socket(self.wayland)
        self.assertEqual(self.environment({"XDG_RUNTIME_DIR": "/runtime"}), {"DISPLAY": ":0", "WAYLAND_DISPLAY": str(self.wayland), "XDG_RUNTIME_DIR": "/runtime"})

    def test_regular_files_do_not_claim_a_display(self):
        (self.x11 / "X0").touch()
        self.wayland.touch()
        self.assertEqual(self.environment({}), {})

    def test_valid_custom_displays_are_preserved(self):
        self.socket(self.x11 / "X3")
        self.socket(self.root / "custom-wayland")
        initial = {"DISPLAY": ":3.1", "WAYLAND_DISPLAY": "custom-wayland", "XDG_RUNTIME_DIR": str(self.root), "PATH": "/chosen/bin", "WSL_INTEROP": "/caller/interop"}
        self.assertEqual(self.environment(initial), initial)

    def test_remote_x11_and_absolute_wayland_are_preserved(self):
        self.socket(self.root / "custom-wayland")
        initial = {"DISPLAY": "remote:7", "WAYLAND_DISPLAY": str(self.root / "custom-wayland")}
        self.assertEqual(self.environment(initial), initial)

    def test_stale_local_displays_fall_back_without_inventing_interop(self):
        self.socket(self.x11 / "X0")
        self.socket(self.wayland)
        result = self.environment({"DISPLAY": "unix:8", "WAYLAND_DISPLAY": "missing"})
        self.assertEqual(result, {"DISPLAY": ":0", "WAYLAND_DISPLAY": str(self.wayland)})

    def test_missing_fallbacks_remove_stale_displays_only(self):
        self.assertEqual(self.environment({"DISPLAY": ":8", "WAYLAND_DISPLAY": "/missing", "HC_SESSION": "private"}), {"HC_SESSION": "private"})

    def start(self, core):
        with patch("sys.argv", ["herdr_start", "/bin/sh", str(core)]), patch("os.execvpe") as execute:
            main()
        args = execute.call_args.args[1]
        # Use the system shell without login setup for the disposable command.
        return subprocess.run(["sh", "-c", *args[2:]], check=False)

    def test_a_failed_core_start_is_the_services_failure(self):
        core = self.root / "fake core"
        core.write_text("#!/bin/sh\nexit 7\n")
        core.chmod(0o700)
        self.assertEqual(self.start(core).returncode, 7)

    def test_the_core_path_reaches_hc_literally(self):
        core = self.root / "literal $(false) core"
        marker = self.root / "started"
        core.write_text(f'#!/bin/sh\n[ "$1 $2" = "server start" ] && touch "{marker}"\n')
        core.chmod(0o700)
        self.assertEqual((self.start(core).returncode, marker.exists()), (0, True))

    def test_nothing_runs_after_the_core_starts(self):
        # #479's reconcile step ran here; a command after the core's path is refused, not run.
        with patch("sys.argv", ["herdr_start", "/bin/sh", "/core", "touch", "x"]), patch("os.execvpe") as execute, \
                self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            main()
        execute.assert_not_called()

if __name__ == "__main__":
    unittest.main()
