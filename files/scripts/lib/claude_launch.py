"""Private native Claude launch arguments and the shared interactive classifier."""

import json
import os
from pathlib import Path
import stat
import tempfile

from herdr_core import Refusal

CONTEXT_ENV = "FLAKELAB_CLAUDE_CONTEXT"
CONTEXT_LABEL = "flakelab.claude-context"
# Native Claude 2.1.334's CLI grammar. Commands and arguments are classified in
# one place for the Windows Terminal and Lab shell entrypoints.
COMMANDS = {
    "agents", "attach", "auth", "auto-mode", "config", "doctor", "gateway", "import",
    "install", "logs", "mcp", "migrate-installer", "plugin", "plugins", "purge",
    "respawn", "rm", "setup-token", "stop", "kill", "ultrareview", "update", "upgrade",
}
VALUES = {
    "--agent", "--agents", "--append-system-prompt", "--append-system-prompt-file",
    "--autocompact", "--debug-file", "--effort", "--environment", "--fallback-model",
    "--input-format", "--json-schema", "--max-budget-usd", "--model", "--name", "-n",
    "--output-format", "--permission-mode", "--permission-prompts", "--plugin-dir",
    "--plugin-url", "--session-id", "--setting-sources", "--settings", "--system-prompt",
    "--system-prompt-file", "--system-prompt-snapshot", "--remote-control-session-name-prefix",
}
OPTIONAL = {"--debug", "-d", "--from-pr", "--prompt-suggestions", "--remote-control", "--resume", "-r",
            "--teleport", "--worktree", "-w", "--cloud"}
MULTIPLE = {"--add-dir", "--allowedTools", "--allowed-tools", "--betas", "--disallowedTools",
            "--disallowed-tools", "--file", "--mcp-config", "--tools"}
FLAGS = {
    "--allow-dangerously-skip-permissions", "--ax-screen-reader", "--background", "--bg",
    "--bare", "--brief", "--chrome", "--continue", "-c", "--dangerously-skip-permissions",
    "--desktop", "--disable-slash-commands", "--exclude-dynamic-system-prompt-sections",
    "--fork-session", "--forward-subagent-text", "--help", "-h", "--ide", "--include-hook-events",
    "--include-partial-messages", "--no-chrome", "--no-session-persistence", "--print", "-p",
    "--replay-user-messages", "--restricted", "--safe-mode", "--strict-mcp-config", "--tmux",
    "--verbose", "--version", "-v",
}
PASSTHROUGH = {"--print", "-p", "--help", "-h", "--version", "-v", "--background", "--bg",
               "--desktop", "--cloud", "--environment", "--teleport", "--tmux"}
# These select/create the initial conversation or worktree. Replaying them can
# fork the conversation or submit its original prompt again.
START_ONLY = {"--resume", "-r", "--continue", "-c", "--session-id", "--fork-session",
              "--from-pr", "--worktree", "-w", "--tmux", "--file"}


def groups(args):
    """Yield (option, argv); None denotes a positional prompt/command."""
    position = 0
    while position < len(args):
        arg = args[position]
        if arg == "--":
            yield None, args[position:]
            return
        option = arg.split("=", 1)[0] if arg.startswith("--") else arg
        if len(arg) > 2 and arg[:2] in {"-r", "-w", "-d", "-n"}:
            yield arg[:2], [arg]
            position += 1
            continue
        end = position + 1
        if option in VALUES and "=" not in arg:
            if end == len(args):
                raise Refusal(f"{option} needs a value")
            end += 1
        elif option in OPTIONAL and "=" not in arg:
            if end < len(args) and not args[end].startswith("-"):
                end += 1
        elif option in MULTIPLE and "=" not in arg:
            while end < len(args) and not args[end].startswith("-"):
                end += 1
        elif arg.startswith("-") and option not in FLAGS | VALUES | OPTIONAL | MULTIPLE:
            raise Refusal(f"Cannot restore an unrecognized Claude option: {option}")
        yield option if arg.startswith("-") else None, args[position:end]
        position = end


def interactive(args):
    try:
        parsed = list(groups(args))
    except Refusal:
        # Let native Claude diagnose new/invalid options in the caller's shell.
        return False
    if any(option in PASSTHROUGH for option, _ in parsed):
        return False
    positional = next((values for option, values in parsed if option is None), [])
    return not positional or positional[0] == "--" or positional[0] not in COMMANDS


def directory():
    from claude_selection import folder
    root = folder().parent / "claude-launches"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise Refusal("Claude launch directory must belong to this user")
    root.chmod(0o700)
    return root


def _write(root, suffix, value):
    with tempfile.NamedTemporaryFile("w", dir=root, suffix=suffix, delete=False) as stream:
        json.dump(value, stream)
        return stream.name


def prepare(args, cwd=None):
    """Keep the launch and any inline settings out of persisted terminal argv."""
    root, normalized = directory(), []
    cwd = Path(cwd or Path.cwd())
    for option, values in groups(args):
        if option == "--settings":
            source = values[0].partition("=")[2] if "=" in values[0] else values[1]
            if not source.lstrip().startswith("{"):
                path = Path(source).expanduser()
                source = (path if path.is_absolute() else cwd / path).read_text()
            settings = json.loads(source)
            if not isinstance(settings, dict):
                raise Refusal("Claude settings must be a JSON object")
            normalized.extend(["--settings", _write(root, ".settings.json", settings)])
        elif option == "--mcp-config":
            sources = [values[0].partition("=")[2]] if "=" in values[0] else values[1:]
            normalized.append("--mcp-config")
            for source in sources:
                if source.lstrip().startswith("{"):
                    normalized.append(_write(root, ".mcp.json", json.loads(source)))
                else:
                    path = Path(source).expanduser()
                    normalized.append(str(path if path.is_absolute() else cwd / path))
        else:
            normalized.extend(values)
    return _write(root, ".launch.json", {"args": normalized})


def read(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Refusal("Claude launch record must be a private file owned by this user")
    value = json.loads(path.read_text())
    args = value.get("args") if isinstance(value, dict) else None
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise Refusal("Invalid Claude launch record")
    return args


def restore(path, session, model="", effort=""):
    from claude_control import session_id
    result = []
    for option, values in groups(read(path)):
        if option is None or option in START_ONLY:
            continue
        if option == "--model" and model or option == "--effort" and effort:
            continue
        result.extend(values)
    result.extend(["--resume", session_id(session)])
    if model:
        result.extend(["--model", model])
    if effort:
        result.extend(["--effort", effort])
    return result


def context(session, terminal=None):
    """Use the session's selection record; core recovery can use its launch label."""
    from claude_selection import folder
    from claude_control import session_id
    sid = session_id(session)
    if terminal:
        from herdr_core import Core
        with Core() as core:
            info = core.call("terminal.get", {"terminal": terminal})
        labels = info.get("labels") or {}
        if labels.get("flakelab.tool") == "claude" and labels.get("flakelab.session") == sid:
            path = labels.get(CONTEXT_LABEL)
            if path:
                read(path)
                return path
    try:
        value = json.loads((folder() / f"{sid}.json").read_text())
    except (FileNotFoundError, ValueError):
        return ""
    if not isinstance(value, dict):
        return ""
    path = value.get("launch_context")
    if path:
        read(path)
    return path or ""
