"""Failed-launch reporting and real owned-process retry release."""

import io
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import herdr_launch_hold as admission
from herdr_sessions import Store

SID = "01a224d6-a9a0-71b1-a215-e16d13a11d4b"
OTHER = "01a224d6-a9a0-71b1-a215-e16d13a11d4c"


def stamp(path):
    # A Store commit renames a new file over the old: its inode changes even
    # when both commits fall into one timestamp tick and the mtime does not.
    status = path.stat()
    return status.st_ino, status.st_mtime_ns


class StatusReport(unittest.TestCase):
    def test_status_report_uses_supported_blocked_state_and_encoded_fields(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            admission.report({"kind": "launch_failure", "reason": "Native launch failed", "command": admission.command(SID)})
            admission.report()
        text = output.getvalue()
        self.assertIn("\x1b]7501;state=blocked:kind=question:app=flakelab:", text)
        self.assertTrue(text.endswith("\x1b]7501;state=clear\x1b\\"))


class HeldLauncher(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.machine = self.root / "machine-id"
        self.machine.write_text("a" * 32)
        env = patch.dict(os.environ, {"FLAKELAB_MACHINE_ID_FILE": str(self.machine)})
        env.start()
        self.addCleanup(env.stop)
        self.store = Store(self.root / "save.json")
        self.store.put({"key": "held", "session": SID, "tool": "codex", "open": True, "phase": "restoring"})
        self.store.put({"key": "other", "session": OTHER, "tool": "codex", "open": True, "phase": "running"})

    def spawn(self, then=""):
        program = ("import sys; from pathlib import Path; from herdr_sessions import Store; "
                   "from herdr_launch_hold import await_release, command; "
                   "s=Store(Path(sys.argv[1])); "
                   "await_release(s,'held',{'held':True,'kind':'launch_failure','reason':'Native launch failed',"
                   f"'command':command('{SID}')}},announce=lambda _: print('READY',flush=True)); "
                   "s.update('held',continued=True); " + then)
        child = subprocess.Popen([sys.executable, "-u", "-c", program, str(self.store.path)],
                                 env={**os.environ, "PYTHONPATH": str(Path(__file__).parent)},
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def cleanup():
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=5)

        self.addCleanup(cleanup)
        data = b""
        while b"READY\n" not in data:
            if not select.select([child.stdout], [], [], 5)[0]:
                self.fail("Owned test holder did not become ready")
            chunk = os.read(child.stdout.fileno(), 65536)
            if not chunk:
                self.fail(child.stderr.read().decode())
            data += chunk
        self.assertIn(b"Explicit resume may continue work", data)
        return child

    def test_exact_pidfd_release_is_single_use_and_does_not_release_another_record(self):
        child = self.spawn()
        other_before = self.store.find("other")
        result = admission.release(self.store, SID)
        self.assertEqual(result["state"], "release_requested")
        self.assertIn("may continue work", result["notice"])
        child.wait(timeout=5)
        self.assertEqual(child.returncode, 0)
        self.assertTrue(self.store.find("held")["continued"])
        self.assertIn("restore_hold", self.store.find("held"))  # Visible until the launcher actually spawns.
        self.assertEqual(self.store.find("held")["phase"], "restoring")
        self.assertNotIn("hold_release", self.store.find("held"))
        self.assertEqual(self.store.find("other"), other_before)
        with self.assertRaises(admission.Refusal):
            admission.release(self.store, SID)

    def test_restarted_holder_rotates_nonce_and_old_release_cannot_admit_work(self):
        first = self.spawn()
        old = self.store.find("held")["restore_hold"]
        first.terminate()
        first.wait(timeout=5)
        second = self.spawn()
        current = self.store.find("held")["restore_hold"]
        self.assertNotEqual(old["nonce"], current["nonce"])
        self.assertNotEqual(old["pid"], current["pid"])
        stale = {key: old[key] for key in ("nonce", "session", "pid", "start", "exe")}
        self.store.update("held", hold_release=stale)
        before_signal = stamp(self.store.path)
        os.kill(second.pid, signal.SIGUSR1)
        # Even a rejected signal commits the unchanged Store transaction. Wait
        # for that observable acknowledgment before checking no work admitted.
        deadline = time.monotonic() + 5
        while stamp(self.store.path) == before_signal:
            if time.monotonic() >= deadline:
                self.fail("Owned holder did not inspect the stale release")
            time.sleep(0.01)
        self.assertIsNone(second.poll())
        self.assertNotIn("continued", self.store.find("held"))
        admission.release(self.store, SID)
        second.wait(timeout=5)
        self.assertEqual(second.returncode, 0)
        self.assertTrue(self.store.find("held")["continued"])

    def test_stray_signal_burst_leaves_the_holder_releasable(self):
        child = self.spawn()
        # Some of these land while the holder is between wakes; none may wedge it.
        for _ in range(20000):
            os.kill(child.pid, signal.SIGUSR1)
        admission.release(self.store, SID)
        child.wait(timeout=10)
        self.assertEqual(child.returncode, 0)
        self.assertTrue(self.store.find("held")["continued"])

    def test_release_signal_never_reaches_a_holder_that_already_continued(self):
        # A wake from elsewhere lets the holder read a saved release at once. Once it
        # continues, SIGUSR1 is back to its default action, which would end it.
        child = self.spawn("import time; time.sleep(60)")
        send = signal.pidfd_send_signal

        def delayed(descriptor, signum):
            os.kill(child.pid, signal.SIGUSR1)
            deadline = time.monotonic() + 1
            while self.store.find("held").get("phase") != "restoring" and time.monotonic() < deadline:
                time.sleep(0.01)
            send(descriptor, signum)

        with patch.object(signal, "pidfd_send_signal", delayed):
            admission.release(self.store, SID)
        deadline = time.monotonic() + 5
        while child.poll() is None and not self.store.find("held").get("continued"):
            if time.monotonic() >= deadline:
                self.fail("The released holder did not continue")
            time.sleep(0.01)
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=5)
        self.assertEqual(child.returncode, -signal.SIGTERM, "SIGUSR1 ended the holder after it continued")

    def test_changed_process_identity_and_closed_record_never_signal(self):
        child = self.spawn()
        hold = self.store.find("held")["restore_hold"]
        self.store.update("held", restore_hold={**hold, "start": "wrong"})
        with patch.object(signal, "pidfd_send_signal") as send, self.assertRaises(admission.Refusal):
            admission.release(self.store, SID)
        send.assert_not_called()
        self.store.update("held", restore_hold=hold, open=False, phase="closed")
        with patch.object(signal, "pidfd_send_signal") as send, self.assertRaises(admission.Refusal):
            admission.release(self.store, SID)
        send.assert_not_called()
        self.assertIsNone(child.poll())

    def test_only_failed_native_launches_can_be_held(self):
        for tool in ("claude", "codex"):
            self.store.update("held", tool=tool)
            before = self.store.read()
            with self.assertRaisesRegex(admission.Refusal, "failed native launch"):
                admission.await_release(self.store, "held", {"held": True, "reason": "an active goal"})
            self.assertEqual(self.store.read(), before)

    def test_tool_change_cannot_release_existing_holder(self):
        child = self.spawn()
        self.store.update("held", tool="claude")
        with patch.object(signal, "pidfd_send_signal") as send, self.assertRaises(admission.Refusal):
            admission.release(self.store, SID)
        send.assert_not_called()
        self.assertIsNone(child.poll())


if __name__ == "__main__":
    unittest.main()
