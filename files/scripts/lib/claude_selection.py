#!/usr/bin/env python3
"""The model and effort a Claude session runs on now, so a restore resumes it on them.

Claude hands its statusline the session's current selection, at startup and on a
model or effort change (Claude 2.1.332); a default would replace a choice made at
the launcher prompt or with /model. Only those two values are kept, one private
record per session, and records older than Claude's own transcript retention go.
https://code.claude.com/docs/en/statusline#available-data
"""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# A model id or alias as Claude names it (claude-fable-5-2, claude-opus-5-5[1m], opus);
# it becomes the value of --model, so it never starts with a dash.
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,199}")
EFFORTS = {"low", "medium", "high", "xhigh", "max"}


def folder():
    return Path(os.environ.get("FLAKELAB_CLAUDE_SELECTION_DIR", Path.home() / ".local/state/flakelab/claude-selection"))


def capture(payload):
    """Record the payload's model and effort under its session; False when it names none validly."""
    if not isinstance(payload, dict):
        return False
    session, model, effort = payload.get("session_id"), payload.get("model"), payload.get("effort")
    model = model.get("id") if isinstance(model, dict) else None
    effort = effort.get("level") if isinstance(effort, dict) else None
    if not (isinstance(session, str) and UUID.fullmatch(session) and isinstance(model, str)
            and MODEL.fullmatch(model) and effort in EFFORTS | {None}):
        return False
    base = folder()
    base.mkdir(parents=True, exist_ok=True)
    base.chmod(0o700)
    path = base / f"{session}.json"
    new = not path.exists()
    name = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=base, prefix=".", suffix=".tmp", delete=False) as stream:
            name = stream.name
            value = {"model": model, "effort": effort}
            if os.environ.get("FLAKELAB_CLAUDE_CONTEXT"):
                value["launch_context"] = os.environ["FLAKELAB_CLAUDE_CONTEXT"]
            json.dump(value, stream)
        os.replace(name, path)
        name = None
    finally:
        if name:
            Path(name).unlink(missing_ok=True)
    if new:
        prune(base, path)
    return True


def retention_days():
    """Claude's cleanupPeriodDays (30 unless set): no record outlives every transcript it could resume."""
    try:
        days = json.loads((Path.home() / ".claude/settings.json").read_text()).get("cleanupPeriodDays")
    except (OSError, ValueError, AttributeError):
        days = None
    return days if isinstance(days, int) and not isinstance(days, bool) and days > 0 else 30


def prune(base, keep):
    cutoff = time.time() - retention_days() * 86400
    for path in base.glob("*.json"):
        try:
            if path != keep and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


def read(session):
    """(model, effort) last recorded for the session; empty strings for what is not known."""
    if not isinstance(session, str) or not UUID.fullmatch(session):
        return "", ""
    try:
        data = json.loads((folder() / f"{session}.json").read_text())
        model, effort = data.get("model"), data.get("effort")
    except (OSError, ValueError, AttributeError):
        return "", ""
    if not isinstance(model, str) or not MODEL.fullmatch(model) or effort not in EFFORTS | {None}:
        return "", ""
    return model, effort or ""


if __name__ == "__main__":
    if sys.argv[1:2] == ["read"] and len(sys.argv) == 3:
        print("\x1f".join(read(sys.argv[2])))
    else:
        # Called by the statusline: a failed capture never disturbs what it draws.
        try:
            capture(json.load(sys.stdin))
        except (OSError, ValueError):
            pass
