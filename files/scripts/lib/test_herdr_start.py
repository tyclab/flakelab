#!/usr/bin/env python3
"""WSLg startup fixtures use private Unix sockets, never the installed core."""

from pathlib import Path
import socket
import tempfile
import unittest

from herdr_start import wslg_environment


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


if __name__ == "__main__":
    unittest.main()
