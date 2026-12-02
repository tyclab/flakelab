"""Capture native selection while preserving the configured statusline output."""

import json
from pathlib import Path
import shutil
import subprocess
import sys

import claude_selection
from claude_lane import effective_statusline
from herdr_core import Refusal
from herdr_host import capture_payload


def run(original, data):
    try:
        payload = json.loads(data)
        if capture_payload(payload):
            claude_selection.capture(payload)
    except (Refusal, OSError, ValueError):
        # A previous session's in-flight statusline must not change the new
        # session's identity. Its presentation still belongs to the caller.
        pass
    command = original.get("command")
    if not isinstance(command, str) or not command:
        return 0
    return subprocess.run([shutil.which("sh") or "/bin/sh", "-c", command], input=data).returncode


if __name__ == "__main__":
    descriptor = json.loads(Path(sys.argv[1]).read_text())
    original = effective_statusline(["--setting-sources=" + ",".join(descriptor["sources"])], descriptor["settings"])
    sys.exit(run(original, sys.stdin.buffer.read()))
