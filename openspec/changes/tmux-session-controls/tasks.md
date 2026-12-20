# Tasks

## 1. Extract Shared Helpers and Native Vendor Transports

- [ ] 1.1 Create `files/scripts/lib/session_common.py` holding `Refusal`, `clean_agent_env` (sanitizing `TMUX`, `TMUX_PANE`, `HOLD`, `FAMILY`, and current-pin `TYCSWAP_START_RETURN` while retaining child tmux coordinates and deliberate provider settings), per-lane serialization locks, and content-free delivery-edge bookkeeping (`count`, `last`, `steer`); re-export bridge symbols in `herdr_core.py`/`herdr_sessions.py`.
- [ ] 1.2 Extract Claude's native Unix inbox client (`messagingSocketPath`, single registry-row check across profile registries, owned socket + peer UID/PID/start/state verification, `next`/`now` priorities, strict no-keyboard-retry on uncertain post-submit outcomes) from `herdr_claude.py` into `files/scripts/lib/claude_inbox.py`.
- [ ] 1.3 Restore Codex app-server `send` (`turn/start`), `steer` (`turn/steer` with single `expectedTurnId`), `compact` (`thread/compact/start` after second idle check), `--wait`, cold daemon start, pre-window trust, and `--close --force` interrupt + background cleanup + revalidation in `files/scripts/lib/codex_threads.py`.
- [ ] 1.4 Update `files/scripts/lib/agy_lane.py` to import `Refusal` and `clean_agent_env` from `session_common.py` (zero `herdr_*` imports on the tmux path).

## 2. Align Tmux CLI Grammar, Targeting, Profile Isolation, Wake, and WT Views

- [ ] 2.1 Implement full bridge-compatible CLI flags on the `tmux` backend in `files/scripts/claude-sessions`: positional `--start claude|codex|agy`, bare list/`--json`, `--state`, `--read`, `--wait` (Claude, Codex, `agy`), `--send`, `--steer`, `--compact`, `--close [--force] [--archive]` (preserving Claude/`agy` force/archive refusals), `--attach`, `--here`, `--recent`, `--save`, `--resume`, `--open`, `--autosave`, `--map`, and `--prompt-file`.
- [ ] 2.2 Enforce unique verified targeting (server/socket, window/pane, PID/start, current native conversation across respawn/split/in-client switch; window handle retained while ID pending; ambiguous/missing refused) and consistent `@flakelab_session` marks passing launch-command checks across plain `--start`, prompted `--start`, restored views, and `files/scripts/lib/web.py`.
- [ ] 2.3 Fix `files/scripts/lib/claude_lane.py` to capture caller identity first, distinguish inherited managed `CLAUDE_SECURESTORAGE_CONFIG_DIR` / stale server auth from explicit profile/provider settings, resolve the installed `claude-start-launcher` + placement broker, and retain standard, `sessions/*/projects`, and group profile discovery (`claude-sessions:551,925-993`).
- [ ] 2.4 Harden `files/scripts/claude-wake-parked` on `tmux` with `(session_id, pid, start_time)` binding, held-restore protection, and pane-reuse/newer-turn/login-reset/manual-send-race guards.
- [ ] 2.5 Fix `files/scripts/lib/open_tab.py` and `claude-sessions:1026-1092,1815-1829` to propagate custom tmux sockets, target exact grouped views idempotently without duplicating children on WT failure, keep title sanitization (semicolon, quote, Unicode, leading dash), and fall back cleanly on headless hosts without `wt.exe`.

## 3. Two-Phase `agy` Launch, Independent `session_map`, and Graceful Absence

- [ ] 3.1 Implement two-phase prompted `agy` launch on `tmux` handling raw conflicting `--remote-control` flags, exact PID/start binding, empty-prompt readiness, no double first send before session ID, post-paste/pre-Enter re-verification, unchanged-only marker rollback, dedicated idle `/compact`, and explicit mid-turn `--steer` refusal.
- [ ] 3.2 Refactor `files/scripts/lib/session_map.py` so `--map` and `/api/agents` run natively on `tmux` with zero `herdr_*` imports when `FLAKELAB_SESSIONS_BACKEND=tmux`, conditioning Herdr enrichment/saves strictly on `herdr` mode, preserving content-free delivery edges and non-managed processes, and reporting missing managed `agy` gracefully.

## 4. Test Migration, Acceptance Matrix, and Validation

- [ ] 4.1 Port recorded paint/draft fixtures from `files/scripts/lib/test-herdr-claude.py` and `files/scripts/lib/testdata/herdr/claude-input-paints.json` into `files/scripts/test-claude-sessions` (preserving `lib/claude_input.zsh` faint-SGR filter), update `files/scripts/lib/test_agy_lane.py` and `files/scripts/lib/test_session_map.py` off `herdr_core`, and register independent map/agy test runs in `Makefile` and `nix/checks.nix` ahead of `remove-herdr`.
- [ ] 4.2 Add isolated-tmux-socket acceptance tests covering all 9 cross-vendor directions (Claude, Codex, `agy` launching each other) on the installed wrapper: caller identity, launcher/broker selection, model/effort/login, visible handle, start time, `--state`/`--read`/`--wait`, idle `--send`, busy Codex `--steer`, uncertain Claude inbox non-retry, busy `agy` `--steer` refusal, idle `--compact`, per-tool `--close [--force]`, surviving sibling, partial stop failure, `--save`/`--resume`, held-restore wake safety, no-daemon, no-WT, custom socket WT attach, stale server PATH, denied trust, post-submit timeout, in-client thread switch, and `sys.modules` zero-`herdr_*` assertion.
- [ ] 4.3 Update legacy `agy` prompted-start assertions in `files/scripts/test-claude-sessions:1519-1531,1665-1695` only after proving the two-phase flow; verify real `session_map` + `/api/agents` graph projection in `test-web` (non-stubbed).
- [ ] 4.4 Run `test-claude-sessions`, `test-agy-lane`, `test-claude-wake-parked`, `test-web`, `test-herdr-sessions` (bridge parity), `make lint`, `nix fmt`, `nix flake check`, and `openspec validate tmux-session-controls --strict`.
