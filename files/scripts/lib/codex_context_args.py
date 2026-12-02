"""Recognize native interactive Codex starts and resumes with a context override."""

import os
from dataclasses import dataclass
from pathlib import Path
import tomllib


@dataclass
class ContextLaunch:
    window: int
    cwd: str
    explicit_cwd: bool
    explicit_remote: bool
    model: str | None
    selector: str | None
    last: bool
    all_sessions: bool
    include_non_interactive: bool
    _parts: list[list[str]]
    _resume_index: int | None
    _selection_indices: set[int]

    @property
    def resume(self):
        return self._resume_index is not None

    @property
    def argv(self):
        return _flatten(self._parts)

    def attach_argv(self, thread_id):
        """Native arguments to attach to the chosen UUID with the original prompt and options."""
        if not self.resume:
            return ["resume", thread_id, *self.argv]
        parts = []
        for index, part in enumerate(self._parts):
            if index not in self._selection_indices:
                parts.append(part)
            if index == self._resume_index:
                parts.append([thread_id])
        return _flatten(parts)


# Includes hidden commands and aliases from `codex completion bash`.
OTHER_COMMANDS = frozenset("""
    a agents app-server apply archive cloud completion debug delete doctor e exec exec-server
    execpolicy features fork git-credential help login logout mcp migrate-nfs-db migrate-rollouts
    plugin queue remote-control responses-api-proxy review sandbox tcp-tunnel unarchive update
""".split())

VALUE_OPTIONS = {"-C", "--cd", "-i", "--image", "-m", "--model", "-c", "--config", "--remote"}
RESUME_SWITCHES = {"--all", "--last", "--include-non-interactive"}
CUSTOM_BACKEND_ENV = (
    "CODEX_EXEC_SERVER_URL", "OPENAI_FEDERATION_RULE_ID", "OPENAI_IDENTITY_TOKEN_FILE",
    "OPENAI_IDENTITY_TOKEN_SOURCE", "OPENAI_SPIFFE_AUDIENCE", "OPENAI_SPIFFE_ID",
)


def _window(value):
    try:
        parsed = tomllib.loads("window = " + value)
    except (ValueError, RecursionError):
        return None
    integer = parsed.get("window")
    if len(parsed) == 1 and type(integer) is int and 0 < integer < 2**63:
        return integer
    return None


def _local_remote(value, control_socket):
    if value == "unix://":
        return True
    if not value.startswith("unix:///"):
        return False
    path = Path(value.removeprefix("unix://"))
    if path == control_socket:
        return True
    try:
        return path.samefile(control_socket)
    except (OSError, ValueError):
        return False


def _flatten(parts):
    forwarded = []
    for index, part in enumerate(parts):
        # A removed option may have ended --image FILE... before the prompt.
        following = parts[index + 1] if index + 1 < len(parts) else []
        if len(part) > 1 and part[0] in ("-i", "--image") and following and (
            not following[0].startswith("-") or following[0] == "-"
        ):
            forwarded.extend("--image=" + image for image in part[1:])
        else:
            forwarded.extend(part)
    return forwarded


def classify(argv, control_socket=None):
    """Return a ContextLaunch or None to pass the entire argv to native Codex.

    The returned argv omits the window and canonical local --remote so the
    caller can supply its transport. A '--' always protects the entire suffix.
    """
    if any(key in os.environ for key in CUSTOM_BACKEND_ENV):
        return None
    if control_socket is None:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        control_socket = home / "app-server-control" / "app-server-control.sock"
    parts = []
    window = None
    resume_index = None
    positional_indices = []
    picker = {}
    settings = {}
    scope_options = set()
    remote_seen = False
    index = 0
    while index < len(argv):
        start = index
        token = argv[index]
        index += 1
        if token == "--":
            parts.append([token])
            for literal in argv[index:]:
                positional_indices.append(len(parts))
                parts.append([literal])
            break
        if not token.startswith("-") or token == "-":
            if resume_index is None and token == "resume":
                if len(positional_indices) > 1:
                    return None
                resume_index = len(parts)
                positional_indices.clear()
                scope_options.clear()
            elif resume_index is None and token in OTHER_COMMANDS:
                return None
            else:
                positional_indices.append(len(parts))
            parts.append([token])
            continue
        if token in {"--no-alt-screen", "--strict-config"} or (resume_index is not None and token in RESUME_SWITCHES):
            if token in scope_options:
                return None
            scope_options.add(token)
            if token in RESUME_SWITCHES:
                picker[token] = len(parts)
            parts.append([token])
            continue
        option, attached, value = token.partition("=")
        if not token.startswith("--") and len(token) > 2:
            option, attached, value = token[:2], True, token[2:].removeprefix("=")
        if option not in VALUE_OPTIONS:
            return None
        if not attached:
            if index == len(argv) or (argv[index].startswith("-") and argv[index] != "-"):
                return None
            value = argv[index]
            index += 1
        if option in ("-c", "--config"):
            key, equals, raw = value.partition("=")
            if equals and key.strip() == "model_context_window":
                window = _window(raw)
                if window is None:
                    return None
                continue
            if not equals or key.strip() != "tui.terminal_title":
                return None
        elif option == "--remote":
            if remote_seen or not _local_remote(value, control_socket):
                return None
            remote_seen = True
            continue
        elif option in ("-i", "--image") and not attached:
            while index < len(argv) and (not argv[index].startswith("-") or argv[index] == "-"):
                index += 1
        elif option in ("-m", "--model", "-C", "--cd"):
            key = "model" if option in ("-m", "--model") else "cwd"
            if key in scope_options:
                return None
            scope_options.add(key)
            settings[key] = value
        parts.append(argv[start:index])
    last = "--last" in picker
    if window is None or len(positional_indices) > (2 if resume_index is not None and not last else 1):
        return None
    selection_indices = set(picker.values())
    selector = None
    if resume_index is not None and not last and positional_indices:
        selector_index = positional_indices[0]
        selector = parts[selector_index][0]
        selection_indices.add(selector_index)
    return ContextLaunch(
        window=window, cwd=os.path.abspath(settings.get("cwd", ".")), explicit_cwd="cwd" in settings, explicit_remote=remote_seen,
        model=settings.get("model"), selector=selector, last=last, all_sessions="--all" in picker,
        include_non_interactive="--include-non-interactive" in picker,
        _parts=parts, _resume_index=resume_index, _selection_indices=selection_indices,
    )
