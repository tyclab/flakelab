# Proposal

## Why

The Herdr backend (`herdr_sessions.py`, `herdr_codex.py`, `herdr_claude.py`) imposes continuous
background polling/heartbeat overhead across open terminals (observed at 15 s ticks in
`herdr_codex.py` scanning session state per wrapper), triggers false-positive close refusals
("unsent draft" / "screen changed"), and couples shared commands (`session_map.py`, `agy_lane.py`,
`web.py`, `claude-wake-parked`) to `herdr_*` modules. Before dropping Herdr, `flakelab sessions` on
`tmux` (with optional detachable Windows Terminal views via `open_tab.py`) must reach full 3-vendor
operational parity using the existing CLI grammar while both `tmux` and `herdr` backends stay
selectable during the cross-host rollout bridge.

## What Changes

- Extract vendor-native transports and shared helpers out of `herdr_*` into backend-independent
  modules under `files/scripts/lib/` so `tmux` mode never imports `herdr_core` or `herdr_sessions`:
  - `session_common.py`: `Refusal`, `clean_agent_env` (sanitizing `TMUX`, `TMUX_PANE`, `HOLD`,
    `FAMILY`, `TYCSWAP_START_RETURN` on current pins and the tycswap-inherited login link while
    preserving child tmux coordinates and deliberate provider settings), and the delivery ledger.
  - `claude_inbox.py`: native Claude Unix inbox socket delivery (`messagingSocketPath`) with
    registry/socket/UID/PID/start verification, `next`/`now` priorities, explicit non-retry on
    uncertain post-submit outcomes, and separate idle `/compact`.
  - Restore Codex app-server `turn/start`, `turn/steer` (with single `expectedTurnId`),
    `thread/compact/start`, and `--wait` parity in `files/scripts/lib/codex_threads.py` (preserving
    cold daemon start, pre-window trust, and interrupt + background cleanup on `--close --force`).
- Align `files/scripts/claude-sessions` (`tmux` backend) to the bridge-compatible CLI grammar:
  positional `--start claude|codex|agy`, bare listing / `--json`, `--state`, `--read`, `--wait`
  (Claude, Codex, `agy`), `--send`, `--steer`, `--compact`, `--close [--force] [--archive]`
  (preserving Claude/`agy` force/archive refusals), `--attach`, `--here`, `--recent`, `--save`,
  `--resume`, `--open`, `--autosave`, `--map`, and `--prompt-file`.
- Fix `tmux` targeting, identity, wake, mapping, and WT view gaps:
  - Enforce unique verified targeting (server/socket, window/pane, PID/start, current native
    conversation across respawn/split/in-client switch) and per-lane serialization of wake, send,
    compact, and close; fix plain-start launch checks and `@flakelab_session` marks across
    `claude-sessions`, `claude_lane.py`, `agy_lane.py`, and `web.py`.
  - Fix `claude_lane.py` to distinguish inherited managed `CLAUDE_SECURESTORAGE_CONFIG_DIR` / stale
    tmux server auth from explicit profile/provider configuration and resolve the actual managed
    `claude-start-launcher` + placement broker.
  - Harden `files/scripts/claude-wake-parked` on `tmux` with session+process identity binding,
    restore hold, and pane-reuse/newer-turn/login-reset/manual-send-race guards before cutover.
  - Decouple `files/scripts/lib/session_map.py` from unconditional `herdr_core` imports, preserve
    content-free message-delivery edge bookkeeping (`count`, `last`, `steer`), keep `/api/agents`
    (`agent_explorer.py`) projection explicit, and register independent map/agy tests in `Makefile`
    and `nix/checks.nix` before `remove-herdr` deletes `test-herdr-sessions`.
  - Fix custom tmux socket propagation and exact grouped-view targeting in `claude-sessions` for
    Windows Terminal views while keeping headless `tmux attach` intact and
    preserving standard, `sessions/*/projects`, and group Claude profile transcript discovery.
- Keep `sessionsBackend = "herdr"` selectable during the bridge window.

## Capabilities

### New Capabilities

- `tmux-session-host`: full multi-vendor (Claude, Codex, `agy`) session lifecycle, cross-vendor
  spawning, safe targeting, native messaging/steering/compaction, parked-session wake, dependency
  mapping, save/resume, and optional Windows Terminal views hosted on `tmux`.

### Modified Capabilities

None.

## Impact

- Scripts and libraries: `files/scripts/claude-sessions`, `files/scripts/claude-wake-parked`,
  `files/scripts/lib/{session_common.py,claude_inbox.py,codex_threads.py,claude_lane.py,agy_lane.py,session_map.py}`
  and the Herdr modules that now import from them; `agent_explorer.py`, `open_tab.py`, `web.py` and
  `claude_input.zsh` needed no change.
- Tests and build: `files/scripts/test-claude-sessions`, `files/scripts/lib/test-sessions-tmux.py`,
  `files/scripts/lib/test_agy_lane.py`, `files/scripts/lib/test_session_map.py`,
  `files/scripts/test-session-map`, `files/scripts/test-claude-wake-parked`, `files/scripts/test-web`,
  `Makefile`, `nix/scripts.nix`, `nix/checks.nix`.
- Docs: `docs/agents/cli-development.md` and `known-issues.md` describe the tmux controls.
- Backward compatibility: `sessionsBackend = "herdr"` remains selectable and functional until
  `remove-herdr` lands after all overlays migrate.
