# Tasks

## 1. Extract Shared Helpers and Native Vendor Transports

- [x] 1.1 Create `files/scripts/lib/session_common.py` holding `Refusal`, `clean_agent_env` (sanitizing `TMUX`, `TMUX_PANE`, `HOLD`, `FAMILY`, current-pin `TYCSWAP_START_RETURN` and the tycswap-inherited `CLAUDE_SECURESTORAGE_CONFIG_DIR` while retaining child tmux coordinates and deliberate provider settings), and content-free delivery-edge bookkeeping (`count`, `last`, `steer`); `herdr_core.py`/`herdr_sessions.py` import them from there. Correction: the per-lane lock is not in Python; `claude-sessions` and `claude-wake-parked`, its only takers, hold it with zsh `zsystem flock` on one file per lane under `$XDG_RUNTIME_DIR/flakelab-sessions`.
- [x] 1.2 Extract Claude's native Unix inbox client (`messagingSocketPath`, single registry-row check across profile registries, owned socket + peer UID/PID/start/state verification, `next`/`now` priorities, strict no-keyboard-retry on uncertain post-submit outcomes) from `herdr_claude.py` into `files/scripts/lib/claude_inbox.py`.
- [x] 1.3 Restore Codex app-server `send`/`steer` (the thread's state decides: `turn/start` while idle, `turn/steer` with the single `expectedTurnId` while working, other states refused), `compact` (`thread/compact/start` after a second idle check), `--wait`, and cold daemon start in `files/scripts/lib/codex_threads.py`; pre-window trust and `--close --force` interrupt + background cleanup + revalidation were already there and stay.
- [x] 1.4 Update `files/scripts/lib/agy_lane.py` to import `Refusal` and `clean_agent_env` from `session_common.py` (zero `herdr_*` imports on the tmux path).

## 2. Align Tmux CLI Grammar, Targeting, Profile Isolation, Wake, and WT Views

- [x] 2.1 Implement full bridge-compatible CLI flags on the `tmux` backend in `files/scripts/claude-sessions`: positional `--start claude|codex|agy`, bare list/`--json`, `--state`, `--read`, `--wait` (Claude, Codex, `agy`), `--send`, `--steer`, `--compact`, `--close [--force] [--archive]` (preserving Claude/`agy` force/archive refusals), `--attach`, `--here`, `--recent`, `--save`, `--resume`, `--open`, `--autosave`, `--map`, and `--prompt-file`.
- [x] 2.2 Enforce unique targeting (a window id, or the one window whose `@flakelab_session` names the conversation; ambiguous, unmarked and missing targets refused; the native process checked by pid/start before any typing; window handle retained while the ID is pending, as `codex:` for a Codex window whose conversation is not known yet) and consistent `@flakelab_session` marks across plain `--start`, prompted `--start`, restored views, and `files/scripts/lib/web.py` (which starts through `claude-sessions --start` and needed no change). Messages to Claude and Codex go to the conversation id through its native transport, only while a window shows it; a Codex window's mark follows the conversation its client shows (review round 2).
- [x] 2.3 Fix `files/scripts/lib/claude_lane.py` to capture caller identity first, distinguish inherited managed `CLAUDE_SECURESTORAGE_CONFIG_DIR` / stale server auth from explicit profile/provider settings, resolve the installed `claude-start-launcher` + placement broker (the `claude-sessions` wrapper in `nix/scripts.nix`), and retain standard, `sessions/*/projects`, and group profile discovery.
- [x] 2.4 Harden `files/scripts/claude-wake-parked` on `tmux` with `(session_id, pid, start_time)` binding, held-restore protection (`<wake state>/holds/<id>`, written before the restored window starts: no wake until the restored session has had input), the lane lock, and pane-reuse/login-reset/manual-send-race guards (inbox first; a typed wake re-reads identity, store and room before Enter).
- [x] 2.5 Propagate the tmux server's socket into Windows Terminal views (the tab runs `tmux -S <socket> attach-session -t =<view>`), target the exact grouped view, remove the view on a WT failure, keep title sanitization, and leave sessions untouched on hosts without `wt.exe`. Correction: `files/scripts/lib/open_tab.py` needed no change; the socket travels in the argv it runs.

## 3. Two-Phase `agy` Launch, Independent `session_map`, and Graceful Absence

- [x] 3.1 Implement two-phase prompted `agy` launch on `tmux`, refusing raw `--remote-control` beside a raw `-i`, with exact PID/start binding, empty-prompt readiness, one first send after the session ID, post-paste/pre-Enter re-verification, unchanged-only marker rollback, dedicated idle `/compact`, and `--steer` refusal. Corrections: the two phases apply only with Remote Control on (agy drops `-i` then); without it `-i` carries the first prompt in one phase. agy takes a message only while idle, so `--steer` is always refused and `--send` refuses a working lane.
- [x] 3.2 Refactor `files/scripts/lib/session_map.py` so `--map` and `/api/agents` run natively on `tmux` with zero `herdr_*` imports when `FLAKELAB_SESSIONS_BACKEND=tmux`, conditioning Herdr enrichment/saves strictly on `herdr` mode, preserving content-free delivery edges (from the window's `@flakelab_messages` on tmux) and non-managed processes.

## 4. Test Migration, Acceptance Matrix, and Validation

- [x] 4.1 Port recorded paint fixtures from `files/scripts/lib/test-herdr-claude.py` and `files/scripts/lib/testdata/herdr/claude-input-paints.json` into `files/scripts/test-claude-sessions` against `lib/claude_input.zsh`, move `files/scripts/lib/test_agy_lane.py` and `files/scripts/lib/test_session_map.py` off `herdr_core`, and register `test-session-map` in `Makefile` and `nix/checks.nix` (`test-agy-lane` already was). Correction (review round 2): `test-claude-selection.py` runs in `test-claude-sessions`; `--save` reads `claude_selection.py`'s record on every backend.
- [x] 4.2 Add an isolated-tmux-socket acceptance test (`files/scripts/lib/test-sessions-tmux.py`, run by `test-claude-sessions`) on the repository script with stand-in agent programs: all 9 cross-vendor directions (caller identity, clean environment, the child's own tmux pane), `--state`/`--read`/`--wait`, idle `--send`, Claude `--steer` through the inbox, busy Codex `--steer`, uncertain Claude inbox non-retry, `agy` `--steer` refusal, idle `--compact`, per-tool `--close [--force]`, surviving siblings, plain-start marks, ambiguous and unmarked targets, custom-socket WT attach with restore hold, no-WT, and zero `herdr_*` in `sys.modules`. Covered by the existing suites instead: launcher/broker, model/effort/login and `--save`/`--resume` (`test-claude-sessions`), held-restore wake (`test-claude-wake-parked`), cold daemon start, denied trust and post-submit errors (`test-codex-threads`). The test found that `agy_lane.observe` took a lane whose launcher exec'd agy between its two `/proc` reads for ended (about 1 start in 10 under load); it now reads the launcher first.
- [x] 4.3 Update legacy `agy` prompted-start assertions in `files/scripts/test-claude-sessions` after proving the two-phase flow; verify real `session_map` + `/api/agents` graph projection in `test-web` (non-stubbed).
- [x] 4.4 Run `test-claude-sessions`, `test-agy-lane`, `test-session-map`, `test-claude-wake-parked`, `test-web`, `test-codex-threads`, `test-herdr-sessions` (bridge parity), `make lint`, `nix fmt`, the changed flake checks, and `openspec validate tmux-session-controls --strict`; `nix flake check` runs in CI.

## Open

- An agy message whose pasted text does not read back (very long or collapsed by agy) is refused before Enter and stays as a draft in agy's box; a typed wake whose recheck fails leaves its line in Claude's box.

## Review round 2

Findings of the Astra review of #652, each reproduced by a test that failed on ca09b9f for its reason unless said otherwise.

- [x] Codex mark accepted without its pane or command (High): reproduced and fixed; a Codex mark counts only on a one-pane window running the Codex window command, and a conversation no window shows is refused (`test-sessions-tmux.py` test_9, `test-claude-sessions` refusals).
- [x] Codex close after an in-client thread switch (High): reproduced and fixed; the window's title names the conversation it shows and its mark follows (test_9b).
- [x] Claude controls dropped the resolved window (High): reproduced and fixed; `--read`, `--send`, `--compact` and `--close` act on the window the target resolved to (test_6, `--read @10`).
- [x] Close of a conversation two windows show (High): reproduced and fixed; refused for every tool, each window closed by its id.
- [x] Plain and dashboard Codex starts kept `codex:` (Medium): reproduced and fixed by the title (test_5).
- [x] Raw `--model opus --resume <uuid>` unmarked (Medium): reproduced and fixed; the words' conversation is the mark (test_5).
- [x] Multi-target close kept every lane lock (Medium): reproduced and fixed; one lock at a time.
- [x] Attach took the first duplicate; a view ignored hook or select failures (Medium): reproduced and fixed; duplicates refused, a failed view removed and reported.
- [x] Codex wait ignored its deadline (Medium): reproduced and fixed in `codex_threads.py`.
- [x] Steer read two turns; a turnless answer counted (Medium): reproduced and fixed; every turn read, a turnless answer is an unknown outcome.
- [x] Codex window kept the server's stale environment and home (High): reproduced and fixed; `session_common.py exec` with `CODEX_HOME` (test_9c).
- [x] Every non-group profile treated as a retired tycswap profile (High, predates the branch): reproduced and fixed for the restore goal; 32beba8 (2026-11-16) added the copy for tycswap 0.13's run/env profiles under the store's `sessions/`, now the only ones moved.
- [x] Deduplication before profile migration (Medium): reproduced and fixed; duplicates dropped by the login a session resumes on.
- [x] Inherited-login classification unlike tycswap (Medium): reproduced and fixed against tycswap `GetBackupRoot` and `startOverride` (`test-claude-native.py`).
- [x] Custom profile visible but unreachable for send and map (Medium): reproduced and fixed; running Claudes' profiles are searched (`test-claude-native.py`, `test_session_map.py`).
- [x] `--here` bypassed the launch contract (Medium): reproduced and fixed; `--trust` and raw Remote Control beside `-i` refused, a Codex prompt after `--`, the Remote Control trade-off said.
- [x] Typed wake without an idle native process (High): reproduced and fixed.
- [x] Missing transcript released the hold (High): reproduced and fixed; an unknown input keeps it.
- [x] Inbox wake checked before its lock (High): reproduced and fixed; the lock first, every check after it.
- [x] Restored Claude started before its hold (High): reproduced and fixed; hold written first, a failed hold is no restore.
- [x] Missing socket counted as an unknown outcome (Medium): reproduced and fixed; "no message sent" before the first byte.
- [x] agy presence lock lost during a paste (High): reproduced and fixed.
- [x] agy first prompt's second phase unbound and unlocked (High): reproduced and fixed (`--expect`, lane lock).
- [x] agy marker rollback race (Medium): reproduced and fixed with a state lock.
- [x] agy read-back ignored whitespace and cursor; brief allowed a slash command (Medium): reproduced and fixed; the real-tmux test also found trailing whitespace typed, now dropped.
- [x] Session map skipped the pane process itself (Medium): reproduced and fixed.
- [x] Descendant inherited caller and messages; grouped views overwrote rows (Medium): reproduced and fixed.
- [x] Scalar ledger raised AttributeError (Low): reproduced and fixed.
- [x] Test teardown signalled registry pids without their start (Low): fixed without a failing test (a recycled pid cannot be made on demand); a pid is signalled only while its start matches.
- [x] Saved format lacked model, effort, caller and hold (High, withdrawal): reproduced and fixed; `--save` records model, effort and caller, the statusline selection is recorded on every backend, and a restore writes a fresh hold.
- [x] 30-second lane-lock timeout (By builder): fixed; a held lock refuses at once.
- [x] Racy inbox-reset socket test (By builder): fixed by reading; the reset server now resets after the whole frame, so the case is the post-write side; the pre-connect side has its own refusal cases.
