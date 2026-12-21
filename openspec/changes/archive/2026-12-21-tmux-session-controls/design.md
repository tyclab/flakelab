# Design

## Context

`files/scripts/claude-sessions` currently dispatches `--map` ahead of backend selection
(`claude-sessions:5-11`), dispatches `FLAKELAB_SESSIONS_BACKEND=herdr` to
`files/scripts/lib/herdr_sessions.py`, and implements the `tmux` backend in zsh + helper Python
modules (`claude_lane.py`, `agy_lane.py`, `codex_threads.py`, `open_tab.py`, `session_map.py`,
`claude_input.zsh`). Currently:

- The `tmux` CLI lacks `--state`, `--send`, `--steer`, `--compact`, `--prompt-file`, and Codex
  `--wait` parity that `herdr_sessions.py:1265-1285,1339-1358` supports.
- `agy_lane.py:21,346-361` imports `Refusal` from `herdr_core` and `clean_agent_env` from
  `herdr_sessions`; `session_map.py:507` unconditionally imports `Core` from `herdr_core`.
- `claude-sessions:1752-1761` plain starts and `web.py:588-607` do not write full managed marks
  compatible with launch-command checks (`claude-sessions:1398-1410,1530-1555`); `agy_lane.py:621-649`
  picks the first matching pane without unique-target or per-lane serialization guards.
- `claude_lane.py:77-107` conflates inherited `CLAUDE_SECURESTORAGE_CONFIG_DIR` with explicit
  profile identity, and `herdr_sessions.py:643-653` strips `TMUX`/`TMUX_PANE`/`HOLD`/`FAMILY` but
  misses `TYCSWAP_START_RETURN` (`tycswap/internal/cli/startcmd.go:53-65`).
- `claude-wake-parked:16-20,101-143` keys suppression only by reusable tmux pane ID with no restore
  hold or race guard.
- `open_tab.py` / `claude-sessions:1045-1092` invokes `tmux attach-session -t` without propagating
  a custom tmux socket.
- `test-herdr-sessions:4,7` currently hosts `test_session_map.py` and `test-claude-selection.py`,
  so those suites must be decoupled and registered independently before `remove-herdr`.

## Goals / Non-Goals

**Goals:**

- Bring the `tmux` backend of `flakelab sessions` to complete 3-vendor operational parity using the
  verified existing CLI grammar with zero `herdr_*` imports when `FLAKELAB_SESSIONS_BACKEND=tmux`.
- Preserve every safety invariant for Claude inbox, Codex RPC, `agy` two-phase launch,
  `claude-wake-parked`, unique targeting, and WT socket propagation.
- Keep `sessionsBackend = "herdr"` functional during this PR as a reversible migration bridge.

**Non-Goals:**

- Deleting Herdr packages, scripts, or options (handled in `remove-herdr` after overlays cut over).
- Adding unsafe keyboard-retry on uncertain Claude inbox sends or unsafe mid-turn `agy` steering.
- Changing `web.py` `/terminal/` (handled in `remove-browser-terminal`).

## Decisions

1. **Extract backend-independent transport and utility modules.**
   - `files/scripts/lib/session_common.py`: `Refusal`, `clean_agent_env` (capturing caller identity
     first, then stripping parent/stale `TMUX`, `TMUX_PANE`, `HOLD`, `FAMILY`, current-pin
     `TYCSWAP_START_RETURN` and the tycswap-inherited `CLAUDE_SECURESTORAGE_CONFIG_DIR`, while
     keeping child tmux coordinates and deliberate provider settings; a tmux server that
     `flakelab sessions` starts gets the same environment), and the content-free delivery-edge
     ledger (`count`, `last`, `steer`, kept in a window's `@flakelab_messages`) so `session_map.py`
     keeps message-edge provenance without Herdr. The per-lane lock is zsh's `zsystem flock` in
     `claude-sessions` and `claude-wake-parked`, its only takers, on one file per lane under
     `$XDG_RUNTIME_DIR/flakelab-sessions`.
   - `files/scripts/lib/claude_inbox.py`: native Claude Unix inbox client extracted from
     `herdr_claude.py:24-64,204-245` preserving single-registry-row lookup (resolving the actual
     profile registry at `claude-sessions:1425-1435`), owned direct socket check, peer UID/PID and
     process-start check, `next`/`now` priorities, explicit refusal when waiting for approval or
     wrong ownership, and strict ban on keyboard retry after an uncertain post-submit error.
   - `files/scripts/lib/codex_threads.py`: restore direct app-server `send`/`steer` (the thread's
     state decides for both, as in the Herdr adapter: `turn/start` idle, `turn/steer` with one
     `expectedTurnId` working), `compact` (`thread/compact/start` after second idle check),
     `--wait`, cold daemon startup, pre-window trust, and `--close --force` interrupt + background
     cleanup + revalidation.
   - Claude `--send`/`--steer` go only through the inbox: a Claude without `messagingSocketPath` is
     refused, never typed into. Typing (with the faint-SGR filter of `lib/claude_input.zsh`) stays
     for `/compact`, `/exit` and the wake's fallback.

2. **Safe unique targeting and consistent managed marks across CLI and web.**
   Ensure plain `--start`, prompted `--start`, restored views, and `web.py` launches (which go
   through `claude-sessions --start`) write complete `@flakelab_session` marks passing
   launch-command verification: `claude:<id>` for every Claude start, `agy:`/`agy:<id>`, the bare
   id for a prompted Codex start and `codex:` for a plain one, whose id stays unknown. Resolve a
   target to one window by id or by the one mark naming it, refusing ambiguous, unmarked or missing
   matches; check the native process by PID/start before typing; send Claude and Codex messages to
   the conversation id through the native transport, so a thread switched inside a Codex client
   does not redirect them. Keep `--close --force`/`--archive` refused for Claude and `agy`.

3. **Harden `claude-wake-parked` and `agy` two-phase launch on `tmux` before cutover.**
   - `claude-wake-parked`: bind suppression and eligibility to `(session_id, pid, start_time)` rather
     than bare tmux pane ID, honor held restores (no automatic wake of a held session before
     explicit input), and re-check turn/login/reset state immediately before waking to prevent races
     with manual sends.
   - `agy_lane.py`: with Remote Control on (agy then drops `-i`), start without the prompt, bind
     exact PID/start, wait for the empty safe prompt, type the first prompt once after the session
     ID appears, re-check pane state after paste and before Enter, and undo only unchanged working
     markers; without Remote Control `-i` carries it. Reject a raw `--remote-control` beside a raw
     `-i`, preserve idle `/compact`, and refuse `--steer` always: agy takes a message only while
     idle.

4. **Decouple `session_map.py` and keep `/api/agents` projection explicit.**
   Reuse tmux enumeration in `session_map.py`, gate Herdr enrichment and Herdr save reads strictly
   on `FLAKELAB_SESSIONS_BACKEND=herdr` AND importability, sanitize stale `HC_TERMINAL_ID` in caller
   records, distinguish `shell` graph state from input readiness, and document/test both
   `session_map.py --json` (carrying `host`) and `web.py` `/api/agents` (`agent_explorer.py`
   projection) explicitly. Preserve standard, `sessions/*/projects`, and group profile discovery.

5. **Fix Windows Terminal socket propagation and test ownership.**
   The tab `claude-sessions --open` hands `open_tab.py` runs `tmux -S <socket> attach-session -t
=<view>`, the socket read from the server that holds the view (`open_tab.py` itself is
   unchanged); a WT failure removes the view, never the window. Keep title sanitization and
   hex-encoded argv, and port `test-herdr-claude.py` + `testdata/herdr/claude-input-paints.json`
   cases plus independent `test_session_map.py` / `test_agy_lane.py` registrations in `Makefile` and
   `nix/checks.nix` now. `test-claude-selection.py` stays in `test-herdr-sessions`:
   `claude_selection.py` serves only `herdr_claude.py`.

## Risks / Trade-offs

- **Pre-cutover Herdr save files** (`claude/sessions/herdr/<machine-id>.json`) use a different
  format from `claude-sessions` text snapshots (`claude-sessions:811-843`). _Mitigation:_ preserve
  old saves read-only during migration, inventory full metadata (ID, cwd, login/home, model,
  effort, caller, held status) in `withdraw-herdr-and-terminal`, and never auto-wake held restores.
- **Tycswap `add-no-start-mark` retirement of `TYCSWAP_START_RETURN`:** stripping it defensively on
  today's pin is harmless once `tycswap` retires the variable; avoid depending on it existing.
