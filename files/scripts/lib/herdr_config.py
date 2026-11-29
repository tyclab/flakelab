#!/usr/bin/env python3
"""Merge only flakelab-owned fields into mutable Herdr settings."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import tomlkit

kind, filename, desired_json, previous_json = sys.argv[1:]
desired = json.loads(desired_json)
previous = json.loads(previous_json)
if not desired and not previous:
    sys.exit(0)
path = Path(filename)
if path.is_symlink() and str(path.resolve()).startswith("/nix/store/"):
    raise ValueError("configuration is owned by a Nix store link")
path = path.resolve()
original = path.read_text() if path.exists() else ""
if kind == "core":
    data = tomlkit.parse(original)
    for key in previous:
        if key not in desired:
            data.pop(key, None)
    data.update(desired)
    updated = tomlkit.dumps(data)
else:
    data = json.loads(original) if original.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("programs configuration must be an object")
    programs = data.setdefault("programs", {})
    if not isinstance(programs, dict):
        raise ValueError("programs must be an object")
    for key in previous:
        if key not in desired and key in programs:
            programs[key].pop("run", None)
            if not programs[key]:
                del programs[key]
    for key, run in desired.items():
        entry = programs.setdefault(key, {})
        if not isinstance(entry, dict):
            raise ValueError("program entry must be an object")
        entry["run"] = run
    if not programs:
        data.pop("programs", None)
    updated = json.dumps(data, indent=2) + "\n"
if updated == original:
    sys.exit(0)
path.parent.mkdir(parents=True, exist_ok=True)
mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
fd, temporary = tempfile.mkstemp(prefix=".flakelab-", dir=path.parent)
try:
    with os.fdopen(fd, "w") as stream:
        stream.write(updated)
        stream.flush()
        os.fsync(stream.fileno())
        os.fchmod(stream.fileno(), mode)
    os.replace(temporary, path)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
