"""What every `flakelab sessions` backend shares: the refusal, a clean child environment and the
content-free count of delivered messages. (The lane lock is zsh's: claude-sessions and
claude-wake-parked, its only takers, hold it with `zsystem flock`.)

It imports no backend module, so the tmux host runs without Herdr's.
"""

import os
import time


class Refusal(Exception):
    """A request that was not carried out, with the reason a person reads."""


# The calling agent's own conversation, resume work and messaging channel, the tycswap start
# that placed it, and the terminal it runs in: none of it is the child's.
CALLER_KEYS = frozenset({
    "CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_REMOTE_SESSION_ID",
    "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_RESUME_INTERRUPTED_TURN", "CLAUDE_CODE_RESUME_INTERRUPTED_TURN_MAX_AGE_MS",
    "CLAUDE_CODE_RESUME_PROMPT", "CLAUDE_CODE_RESUME_REASON", "CLAUDE_CODE_RESUME_SHOWS_CUT_OFF_CALLS",
    "CLAUDE_CODE_RESUME_SOURCE_ALIVE", "CLAUDE_CODE_RESUME_FROM_SESSION", "CLAUDE_CODE_WORKER_EPOCH",
    "CLAUDE_CODE_SESSION_KIND", "CLAUDE_BG_POST_CLEAR_RESPAWN", "CLAUDE_BG_CARRIED_PROMPTS_SHA256",
    "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CODEX_THREAD_ID", "CODEX_SESSION_ID",
    "CODEX_TOOL_CALL_ID", "ANTIGRAVITY_CONVERSATION_ID",
    # tycswap start (v0.32.2 internal/cli/startcmd.go) marks the process it placed; a child
    # that inherits them would be taken for that start's own process.
    "TYCSWAP_START_HOLD", "TYCSWAP_START_FAMILY", "TYCSWAP_START_RETURN",
    "TMUX", "TMUX_PANE", "WT_SESSION", "WT_PROFILE_ID",
})
TMUX_KEYS = ("TMUX", "TMUX_PANE")


def clean_agent_env(environ=None, keep=(), keep_tmux=False, providers=False):
    """The environment a child agent starts with.

    keep names provider settings the caller chose for this child; every other provider setting
    is dropped unless providers is true. What tycswap start handed the caller (its login link) is
    never passed on: it would pin the child, and every window of a tmux server it reaches, to the
    caller's login. keep_tmux keeps TMUX and TMUX_PANE: in a tmux pane they name the pane the child
    itself runs in, not the caller's.
    """
    from claude_lane import inherited, provider_key

    environ = os.environ if environ is None else environ
    kept = set(keep) | (set(TMUX_KEYS) if keep_tmux else set())
    return {key: value for key, value in environ.items()
            if key in kept or (key not in CALLER_KEYS and not inherited(key, value)
                               and (providers or not provider_key(key)))}


def caller_key(value):
    """One sender: its conversation, else its process instance."""
    if value.get("session"):
        return f"{value['tool']}:{value['session']}"
    return f"{value.get('tool')}:pid:{value.get('pid')}:{value.get('start')}"


def record_delivery(ledger, sender, steer=False, now=None):
    """Count one delivered message from sender in ledger (a dict, changed in place).

    Content-free: per sender its identity, how many messages, how many were steers and when the
    last one went. Returns the ledger. A sender of None (a person's shell) is not counted.
    """
    if not sender:
        return ledger
    entry = ledger.setdefault(caller_key(sender), {field: sender.get(field) for field in ("tool", "session", "pid", "start")})
    entry["count"] = entry.get("count", 0) + 1
    entry["steer"] = entry.get("steer", 0) + int(bool(steer))
    entry["last"] = round(time.time() if now is None else now)
    return ledger


def main(argv):
    """For the zsh scripts: `record <ledger-json> <sender-json> <steer 0|1>` prints the ledger with
    one more delivery; `exec -- ARGV` runs ARGV with clean_agent_env (provider settings kept,
    tmux's own kept)."""
    import json
    import sys

    if argv[:1] == ["record"] and len(argv) == 4:
        try:
            ledger = json.loads(argv[1]) if argv[1] else {}
            sender = json.loads(argv[2]) if argv[2] else None
        except ValueError:
            return 1
        print(json.dumps(record_delivery(ledger if isinstance(ledger, dict) else {}, sender if isinstance(sender, dict) else None,
                                         argv[3] == "1"), separators=(",", ":")))
        return 0
    if argv[:1] == ["exec"] and argv[1:2] == ["--"] and len(argv) > 2:
        os.execvpe(argv[2], argv[2:], clean_agent_env(keep_tmux=True, providers=True))
    print(main.__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
