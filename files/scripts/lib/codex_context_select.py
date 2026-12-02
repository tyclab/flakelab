"""Resolve the native resume selectors on the shared Codex app server."""

import os
import subprocess
from uuid import UUID

from codex_threads import Refusal, read


def _uuid(value):
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _identity(thread):
    tid = _uuid(thread.get("id")) if isinstance(thread, dict) else None
    cwd = thread.get("cwd") if tid else None
    if not tid or not isinstance(cwd, str) or not os.path.isabs(cwd) or "\0" in cwd:
        raise Refusal("Codex returned a thread without a valid ID and working directory")
    return tid, cwd


def _threads(server, params):
    seen = set()
    while True:
        result = server.call("thread/list", params)
        yield from server.need(result, "data", "thread/list", list)
        cursor = server.need(result, "nextCursor", "thread/list")
        if cursor is None:
            return
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise Refusal("thread/list returned an invalid or repeated page cursor")
        seen.add(cursor)
        params = {**params, "cursor": cursor}


def _display(value):
    if not isinstance(value, str):
        return ""
    # One row per ID. Terminal commands, bidi controls and input delimiters are data.
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def _pick(rows, all_threads, fzf):
    choices = {}
    for row in rows:
        tid, cwd = _identity(row)
        label = _display(row.get("name")) or _display(row.get("preview")) or "(untitled)"
        line = f"{tid}\t{label}"
        if all_threads:
            line += "\t" + _display(cwd)
        choices[line] = tid
    if not choices:
        raise Refusal("No matching Codex session to resume")
    # The picker reads keys from its terminal and candidates from stdin. User fzf
    # defaults can install actions that execute commands or change the output format.
    env = {k: v for k, v in os.environ.items() if not k.startswith("FZF_")}
    try:
        result = subprocess.run(
            [fzf, "--no-sort", "--no-multi", "--layout=reverse", "--prompt=Resume> "],
            input="\n".join(choices) + "\n", stdout=subprocess.PIPE,
            text=True, encoding="utf-8", env=env, check=False,
        )
    except KeyboardInterrupt:
        return None
    except OSError as err:
        raise Refusal(f"Could not run the Codex session picker: {err}") from None
    if result.returncode in (1, 130):
        return None
    if result.returncode:
        raise Refusal(f"The Codex session picker exited with status {result.returncode}")
    selected = choices.get(result.stdout.removesuffix("\n"))
    if not selected:
        raise Refusal("The Codex session picker returned an unknown selection")
    return selected


def select_resume(server, *, cwd, selector=None, last=False, all_threads=False,
                  include_non_interactive=False, fzf=None):
    """Return (validated thread UUID, its working directory) or None on picker cancel."""
    tid = _uuid(selector) if selector is not None else None
    if selector is not None and last:
        raise Refusal("Choose a session ID or name, or use --last")
    if tid is None:
        # Match the TUI's thread/list filters. Helper agents stay out of resume.
        sources = ["cli", "vscode"]
        if include_non_interactive:
            sources += ["exec", "appServer"]
        params = {"modelProviders": [], "sourceKinds": sources}
        if selector is not None:
            # Native explicit names, like IDs, can identify a session in another cwd.
            # Scan names directly, as the TUI does. searchTerm indexes extracted titles.
            params["limit"] = 100
            matches = set()
            for row in _threads(server, params):
                row_id, _ = _identity(row)
                if row.get("name") == selector:
                    matches.add(row_id)
                    if len(matches) > 1:
                        raise Refusal("More than one Codex session has this exact name. Use its ID")
            if not matches:
                raise Refusal("No Codex session has this exact name")
            tid = matches.pop()
        else:
            params.update(sortKey="updated_at", currentAccountOnly=True)
            if not all_threads:
                params["cwd"] = cwd
            if last:
                params["limit"] = 1
                first = next(_threads(server, params), None)
                if first is None:
                    raise Refusal("No matching Codex session to resume")
                tid, _ = _identity(first)
            else:
                tid = _pick(_threads(server, params), all_threads,
                            fzf or os.environ.get("FLAKELAB_CODEX_FZF", "fzf"))
                if tid is None:
                    return None
    selected = _identity(read(server, tid))
    if selected[0] != tid:
        raise Refusal("Codex returned a different thread from the selected session")
    if selector is None and not all_threads and selected[1] != cwd:
        raise Refusal("The selected Codex session has a different working directory")
    return selected
