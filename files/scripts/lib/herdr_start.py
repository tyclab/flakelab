#!/usr/bin/env python3
"""Start the core through the login shell, preserving available WSLg displays."""

import argparse
import os
from pathlib import Path
import re


def is_socket(path):
    try:
        return path.is_socket()
    except OSError:
        return False


def wslg_environment(environment, x11_directory=Path("/tmp/.X11-unix"), wayland_socket=Path("/mnt/wslg/runtime-dir/wayland-0")):
    result = dict(environment)
    display = result.get("DISPLAY", "")
    local = re.fullmatch(r"(?:unix)?:([0-9]+)(?:\.[0-9]+)?", display)
    if not display or (local and not is_socket(x11_directory / ("X" + local[1]))):
        result.pop("DISPLAY", None)
        if is_socket(x11_directory / "X0"):
            result["DISPLAY"] = ":0"

    wayland = result.get("WAYLAND_DISPLAY", "")
    current = Path(wayland)
    if not current.is_absolute():
        runtime = result.get("XDG_RUNTIME_DIR")
        current = Path(runtime) / current if runtime else None
    if not wayland or current is None or not is_socket(current):
        result.pop("WAYLAND_DISPLAY", None)
        if is_socket(wayland_socket):
            # An absolute socket avoids changing the core's XDG_RUNTIME_DIR.
            result["WAYLAND_DISPLAY"] = str(wayland_socket)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wsl", action="store_true")
    parser.add_argument("shell")
    parser.add_argument("core")
    parser.add_argument("after_start", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    environment = wslg_environment(os.environ) if args.wsl else dict(os.environ)
    environment["SHELL"] = args.shell
    # Reconciliation is admitted only after native startup succeeds. Positional
    # arguments preserve literal paths through the login shell.
    command = '"$1" server start || exit $?; shift; if [ "$#" -gt 0 ]; then exec "$@"; fi'
    os.execvpe(args.shell, [args.shell, "-lc", command, "flakelab-herdr-start", args.core, *args.after_start], environment)


if __name__ == "__main__":
    main()
