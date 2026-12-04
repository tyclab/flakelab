"""Native Claude task inputs and turn completion for flakelab sessions."""

from datetime import datetime
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


def last_turn(path):
    # A turn can end with unrelated bookkeeping. Read backwards without loading
    # a long conversation (or mistaking another session's last update for ours).
    with path.open("rb") as stream:
        offset = stream.seek(0, 2)
        partial = b""
        compact_output = False
        while offset:
            size = min(offset, 65536)
            offset -= size
            stream.seek(offset)
            lines = (stream.read(size) + partial).split(b"\n")
            partial = lines.pop(0) if offset else b""
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    return "unknown"
                if not isinstance(event, dict):
                    return "unknown"
                message = event.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                local_command = event.get("type") == "user" and event.get("rowSource") == "local"
                if compact_output:
                    # Native /compact writes command output as a user record.
                    # Only its adjacent command confirms that work has ended.
                    if local_command and isinstance(content, str) and re.fullmatch(
                        r"<command-name>/compact</command-name>\s*"
                        r"<command-message>compact</command-message>\s*"
                        r"<command-args>.*</command-args>", content, re.DOTALL,
                    ):
                        return "idle"
                    return "working"
                if local_command and isinstance(content, str) and re.sub(
                    r"\x1b\[[0-9;]*m", "", content,
                ) == "<local-command-stdout>Compacted </local-command-stdout>":
                    compact_output = True
                    continue
                if event.get("type") == "assistant":
                    reason = message.get("stop_reason") if isinstance(message, dict) else None
                    if event.get("isApiErrorMessage") or reason in (
                        "refusal", "max_tokens", "model_context_window_exceeded",
                    ):
                        return "error"
                    if reason in ("end_turn", "stop_sequence"):
                        return "idle"
                    return "working"
                if event.get("type") == "user" and not event.get("isMeta"):
                    if (event.get("rowSource") == "harness" and event.get("interruptedMessageId")
                            and isinstance(message, dict) and message.get("content") == [
                                {"type": "text", "text": "[Request interrupted by user]"},
                            ]):
                        return "idle"
                    return "working"
    return "working" if compact_output else "starting"


def _backwards(path):
    """The transcript's events, newest first, without loading it whole."""
    with path.open("rb") as stream:
        offset = stream.seek(0, 2)
        partial = b""
        while offset:
            size = min(offset, 65536)
            offset -= size
            stream.seek(offset)
            lines = (stream.read(size) + partial).split(b"\n")
            partial = lines.pop(0) if offset else b""
            for line in reversed(lines):
                try:
                    event = json.loads(line) if line.strip() else None
                except ValueError:
                    continue
                if isinstance(event, dict):
                    yield event


def _prompt(event):
    """A message a person typed or another session sent (Claude 2.1.332 names its origin);
    not Claude's own task notices, tool results or local commands."""
    if event.get("type") != "user":
        return False
    origin = event.get("origin")
    if isinstance(origin, dict):
        return origin.get("kind") in ("human", "peer")
    content = event.get("message", {}).get("content") if isinstance(event.get("message"), dict) else None
    text = isinstance(content, str) or (isinstance(content, list) and bool(content) and all(
        isinstance(block, dict) and block.get("type") == "text" for block in content))
    return text and not event.get("isMeta") and event.get("rowSource") is None and "toolUseResult" not in event


def prompted(path, since):
    """Whether a prompt reached the session after since (epoch seconds)."""
    for event in _backwards(path):
        try:
            when = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp()
        except (KeyError, AttributeError, TypeError, ValueError):
            continue
        if when <= since:
            return False
        if _prompt(event):
            return True
    return False


# Pass provider inputs from this client only. Cloud credentials can have a
# provider-specific name even when Claude selects the backend with one flag.
PROVIDER_PREFIXES = (
    "ANTHROPIC_", "CLAUDE_CODE_USE_", "AWS_", "GOOGLE_", "GCLOUD_",
    "CLOUDSDK_", "AZURE_", "FOUNDRY_", "VERTEX_",
)
PROVIDER_KEYS = {
    "CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR",
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
    "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR",
}


def provider_key(key):
    return key in PROVIDER_KEYS or key.startswith(PROVIDER_PREFIXES)


IDENTITY_KEYS = PROVIDER_KEYS | {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
}


def explicit_identity(keys):
    return any(
        k in IDENTITY_KEYS or (k.startswith("ANTHROPIC_") and k.endswith("_BASE_URL"))
        for k in keys
    )


def launch(keys, args):
    if os.environ.get("HC_TERMINAL_ID") and not os.environ.get("FLAKELAB_CLAUDE_CONTEXT"):
        from claude_launch import CONTEXT_ENV, prepare, read
        os.environ[CONTEXT_ENV] = prepare(args)
        args = read(os.environ[CONTEXT_ENV])
    env = {k: v for k, v in os.environ.items() if not provider_key(k) or k in keys}
    # An explicit profile or authentication mode belongs to the caller. The
    # managed PATH launcher handles ordinary starts; a custom identity runs
    # against the installer's native executable exactly as configured.
    if explicit_identity(keys):
        program = str(Path.home() / ".local/bin/claude")
        args = session_settings(args)
    else:
        program = os.environ.get("FLAKELAB_CLAUDE_LAUNCHER", "claude")
    os.execvpe(program, [program, *args], env)


def session_settings(args):
    """Add the owned terminal's native identity hook to this launch's settings."""
    options = args[:args.index("--")] if "--" in args else args
    address, socket = os.environ.get("HC_TERMINAL_ID"), os.environ.get("HC_TERMINAL_SOCKET")
    if not address or not socket:
        return args
    from herdr_core import Core, Refusal
    with Core(socket) as core:
        terminal = core.call("terminal.get", {"terminal": address})
    if (terminal.get("labels") or {}).get("flakelab.tool") != "claude":
        return args
    from claude_launch import CONTEXT_ENV, CONTEXT_LABEL, prepare, read
    path = os.environ.get(CONTEXT_ENV)
    if not path:
        path = prepare(args)
        os.environ[CONTEXT_ENV] = path
        args = read(path)
    with Core(socket) as core:
        core.call("terminal.label", {"terminal": address, "labels": {CONTEXT_LABEL: path}})
    if "--bare" in options:
        return args
    result, settings_arg = [], None
    position = 0
    while position < len(args):
        arg = args[position]
        if arg == "--":
            result.extend(args[position:])
            break
        if arg == "--settings":
            position += 1
            if position == len(args):
                raise Refusal("--settings needs a JSON file or object")
            settings_arg = args[position]
        elif arg.startswith("--settings="):
            settings_arg = arg.partition("=")[2]
        else:
            result.append(arg)
        position += 1
    settings = {}
    if settings_arg is not None:
        source = settings_arg if settings_arg.lstrip().startswith("{") else Path(settings_arg).expanduser().read_text()
        settings = json.loads(source)
    if not isinstance(settings, dict):
        raise Refusal("Claude settings must be a JSON object")
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise Refusal("Claude hooks must be an object")
    starts = hooks.setdefault("SessionStart", [])
    if not isinstance(starts, list):
        raise Refusal("Claude SessionStart hooks must be a list")
    capture = shlex.join([sys.executable, str(Path(__file__).with_name("herdr_host.py")), "capture"])
    entry = {"hooks": [{"type": "command", "command": capture + " >/dev/null"}]}
    if entry not in starts:
        starts.append(entry)
    statusline = settings.get("statusLine")
    statusline = dict(statusline) if isinstance(statusline, dict) else {}
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "herdr-lab-claude"
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = runtime.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise Refusal("Claude runtime settings directory must belong to this user")
    runtime.chmod(0o700)
    with tempfile.NamedTemporaryFile("w", dir=runtime, suffix=".status.json", delete=False) as stream:
        # Resolve file-sourced commands on every callback, so native /cd and
        # edits to the user's statusline keep their usual effect.
        json.dump({"sources": sorted(setting_sources(result)),
                   "settings": {"statusLine": settings["statusLine"]} if "statusLine" in settings else {}}, stream)
        statusfile = stream.name
    settings["statusLine"] = {
        **statusline,
        "type": "command",
        "command": shlex.join([sys.executable, str(Path(__file__).with_name("claude_statusline.py")), statusfile]),
    }
    with tempfile.NamedTemporaryFile("w", dir=runtime, suffix=".settings.json", delete=False) as stream:
        json.dump(settings, stream)
        settingsfile = stream.name
    # Native '--settings FILE' stays a private file rather than becoming argv
    # JSON. This also keeps inline caller settings out of descendant commands.
    return ["--settings", settingsfile, *result]


def local_settings_paths(cwd):
    """Native local-file lookup, including the main checkout for linked worktrees."""
    paths = [cwd / ".claude/settings.local.json"]
    try:
        git = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                             text=True, capture_output=True)
    except OSError:
        return paths
    if git.returncode:
        return paths
    root = Path(git.stdout.strip())
    if root == Path.home() or sys.platform == "win32":
        return paths
    try:
        if any(path.lstat().st_uid != os.getuid() for path in (root, root / ".git", root / ".claude") if path.exists()):
            return paths
        worktrees = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain"],
                                  text=True, capture_output=True)
        first = worktrees.stdout.splitlines()[0] if not worktrees.returncode and worktrees.stdout else ""
        if first.startswith("worktree "):
            root = Path(first.removeprefix("worktree "))
        candidate = root / ".claude/settings.local.json"
        if candidate not in paths:
            paths.append(candidate)
    except OSError:
        pass
    return paths


def setting_sources(args):
    sources = {"user", "project", "local"}
    for index, value in enumerate(args):
        if value == "--":
            break
        if value == "--setting-sources" and index + 1 < len(args):
            sources = set(args[index + 1].split(","))
        elif value.startswith("--setting-sources="):
            sources = set(value.partition("=")[2].split(","))
    options = args[:args.index("--")] if "--" in args else args
    if "--restricted" in options:
        sources = set()
    return sources


def effective_statusline(args, settings):
    """Resolve only statusLine under native user/project/local/CLI precedence.

    The native client still reads its settings and managed policy normally.
    https://code.claude.com/docs/en/settings#settings-precedence
    """
    sources = setting_sources(args)
    cwd = Path.cwd()
    paths = []
    if "user" in sources:
        paths.append(Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))) / "settings.json")
    if "project" in sources:
        paths.append(cwd / ".claude/settings.json")
    if "local" in sources:
        paths.extend(local_settings_paths(cwd))
    selected = {}
    for path in paths:
        try:
            value = json.loads(path.read_text())
            if isinstance(value, dict) and "statusLine" in value:
                if isinstance(value["statusLine"], dict):
                    selected.update(value["statusLine"])
                else:
                    selected = {}
        except (OSError, ValueError):
            continue
    if "statusLine" in settings:
        if isinstance(settings["statusLine"], dict):
            selected.update(settings["statusLine"])
        else:
            selected = {}
    return selected


def native(mode, program, args):
    """The model picker has run. Add the hook before native account placement."""
    args = session_settings(args)
    if mode == "direct":
        os.execv(program, [program, *args])
    command = ["tycswap", "start"]
    if mode == "mythos":
        command.append("--mythos")
    os.execvp("tycswap", [*command, "--", program, *args])


def resume(environ, cwd, sid):
    # Only directory selectors can appear in a copyable command. A caller's
    # external provider needs its original credentials in the resuming shell.
    if not environ.is_file():
        sys.exit("Cannot identify the credential context of the session")
    entries = os.fsdecode(environ.read_bytes()).split("\0")
    env = dict(entry.split("=", 1) for entry in entries if "=" in entry)
    if not env:
        sys.exit("Cannot identify the credential context of the session")
    if not cwd or not Path(cwd).is_dir():
        sys.exit("Cannot locate the session's working directory")
    command = ["cd " + shlex.quote(cwd)]
    if explicit_identity(env):
        dirs = ("CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR")
        selectors = [f"{k}={env[k]}" for k in dirs if k in env]
        for key in sorted(k for k in env if provider_key(k) and k not in dirs):
            if not key.isidentifier() or not key.isascii():
                sys.exit("Unsupported provider environment name")
            command.append('test "${' + key + '+set}" = set')
        if len(command) > 1:
            print("Resume in the shell configured for the original provider.", file=sys.stderr)
        args = (["env", *selectors] if selectors else []) + [str(Path.home() / ".local/bin/claude")]
    else:
        args = ["claude"]
    command.append(shlex.join([*args, "--resume", sid]))
    print(" && ".join(command))


def new_window(keys, args):
    # tmux takes -e NAME=value on argv. Send that command on stdin instead so
    # other processes cannot see custom authentication values in ps. Octal
    # escapes are tmux's own quoted byte syntax, including quotes/newlines.
    def quoted(word):
        return '"' + "".join(f"\\{byte:03o}" for byte in os.fsencode(word)) + '"'

    env_args = [arg for key in keys for arg in ("-e", f"{key}={os.environ[key]}")]
    command = " ".join(quoted(arg) for arg in [args[0], *env_args, *args[1:]])
    proc = subprocess.run(
        ["tmux", "start-server", ";", "source-file", "-"],
        input=(command + "\n").encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if proc.returncode:
        sys.exit("tmux could not create the Claude window")
    sys.stdout.buffer.write(proc.stdout)


if __name__ == "__main__":
    if sys.argv[1] in ("tui", "prepare", "context", "launch-file", "restore"):
        from herdr_core import Refusal
        import claude_launch
        try:
            action, args = sys.argv[1], sys.argv[2:]
            if action == "tui":
                sys.exit(0 if claude_launch.interactive(args) else 1)
            elif action == "prepare":
                if len(args) != 2 or args[0] != "--cwd":
                    raise Refusal("prepare needs --cwd and NUL-delimited arguments on stdin")
                data = sys.stdin.buffer.read()
                values = [os.fsdecode(value) for value in data.removesuffix(b"\0").split(b"\0")] if data else []
                print(claude_launch.prepare(values, args[1]))
            elif action == "context":
                print(claude_launch.context(*args))
            elif action == "launch-file":
                boundary = args.index("--")
                path = args[boundary + 1]
                os.environ[claude_launch.CONTEXT_ENV] = path
                launch(args[:boundary], claude_launch.read(path))
            else:
                boundary = args.index("--")
                path, sid, model, effort = args[:boundary]
                os.environ[claude_launch.CONTEXT_ENV] = path
                launch(args[boundary + 1:], claude_launch.restore(path, sid, model, effort))
        except (Refusal, OSError, ValueError) as error:
            sys.exit(f"Claude launch context could not be prepared: {error}")
    elif sys.argv[1] == "turn":
        print(last_turn(Path(sys.argv[2])))
    elif sys.argv[1] == "prompted":
        sys.exit(0 if prompted(Path(sys.argv[2]), float(sys.argv[3])) else 1)
    elif sys.argv[1] == "resume":
        resume(Path(sys.argv[2]), *sys.argv[3:])
    elif sys.argv[1] == "keys":
        for key in sorted(os.environ):
            if provider_key(key):
                print(key)
    elif sys.argv[1] == "native":
        from herdr_core import Refusal
        try:
            native(sys.argv[2], sys.argv[3], sys.argv[4:])
        except (Refusal, OSError, ValueError) as error:
            sys.exit(f"Claude startup settings could not be prepared: {error}")
    else:
        boundary = sys.argv.index("--")
        keys, args = sys.argv[2:boundary], sys.argv[boundary + 1 :]
        if sys.argv[1] == "window":
            new_window(keys, args)
        else:
            launch(keys, args)
