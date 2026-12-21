# tmux-session-host Specification

## Purpose

Defines the `tmux`-backed multi-vendor session host (`flakelab sessions`) covering CLI controls,
cross-vendor spawning, unique targeting, native messaging/steering/compaction, wake safety,
mapping, save/resume, and optional Windows Terminal views without requiring Herdr.

## Requirements

### Requirement: Multi-vendor session controls operate on tmux with zero Herdr imports

`claude-sessions`, `claude-wake-parked`, `session_map.py`, `agy_lane.py`, `claude_lane.py`, and
`web.py` SHALL execute the full CLI (`--start claude|codex|agy`, list/`--json`, `--state`,
`--read`, `--wait`, `--send`, `--steer`, `--compact`, `--close [--force] [--archive]`, `--attach`,
`--here`, `--recent`, `--save`, `--resume`, `--open`, `--autosave`, `--map`, `--prompt-file`)
exclusively on `tmux` with zero `herdr_*` modules or Herdr store paths in realized closures.

#### Scenario: Running session map and web agents API with no Herdr installation

- **WHEN** `flakelab sessions --map --json` and `GET /api/agents` run on a migrated home directory
- **THEN** `--map --json` returns the live dependency graph with `tmux` host metadata and
  content-free delivery counts, and `GET /api/agents` renders cleanly with zero Herdr modules

#### Scenario: Launching an agy lane on tmux without Herdr modules

- **WHEN** `flakelab sessions --start agy` runs after Herdr removal
- **THEN** `agy_lane.py` imports `Refusal` and `clean_agent_env` from `session_common.py`, creates
  a managed tmux window with `@flakelab_session` metadata, and records zero `herdr_*` entries in
  `sys.modules`

#### Scenario: Realized closures for default and proxmox-vm contain zero Herdr store paths

- **WHEN** the derivation graphs of `default` and `proxmox-vm`, with the dashboard and agy on, are
  walked with every store path their derivations name
- **THEN** neither names `herdr-core`, `herdr-app`, `herdr-app-windows` or another Herdr store
  path, so neither realized closure can contain one, and a derivation the walk cannot read fails
  the check instead of passing as one without Herdr

### Requirement: Cross-vendor spawning enforces unique targeting, profile isolation, and close safety

Any running vendor session (Claude, Codex, `agy`) or non-interactive caller SHALL be able to start,
inspect, message, compact, and close child sessions of any vendor on `tmux` with unique targeting,
wake/send/compact/close serialized per lane, a sanitized parent environment, and preserved per-tool
`--close --force`/`--archive` rules.

#### Scenario: A control resolves its target to one window and one process

- **WHEN** a control names a window id or a conversation id
- **THEN** it acts on the one window of the tmux server it runs against with that id or with the
  one `@flakelab_session` mark naming the conversation, checks the native process by PID/start
  before anything is typed, and sends Claude and Codex messages to the conversation id through the
  native transport, only while a window shows it

#### Scenario: A Codex window is the conversation its client shows

- **WHEN** a Codex window's client shows a conversation, from its start or after a switch inside
  the client
- **THEN** the window's mark names the conversation its title shows among the shared server's
  loaded ones, a control of another conversation does not reach that window, and a Codex mark
  counts only on a window of one pane running the Codex window command in the clean agent
  environment with its `CODEX_HOME`

#### Scenario: A lane another control holds

- **WHEN** a control or the wake finds the lane's lock held
- **THEN** it is refused at once with nothing done, and a command holds one lane lock at a time

#### Scenario: Nested Claude parent spawns a child without inheriting managed profile as explicit

- **WHEN** a Claude session with inherited `CLAUDE_SECURESTORAGE_CONFIG_DIR`, `TMUX`, `TMUX_PANE`,
  or start-return variables runs `flakelab sessions --start claude` without explicit profile flags
- **THEN** `claude_lane.py` captures caller identity, sanitizes parent/stale server context before
  placement, resolves the managed launcher and placement broker, and starts the child cleanly
  without disturbing sibling windows; neither the child nor a tmux server the start brings up
  carries the caller's identity, tycswap start marks or inherited tycswap login link

#### Scenario: Ambiguous target or unsupported force close is refused safely

- **WHEN** a control, `--close` or `--attach` targets an ambiguous/missing handle, a conversation
  two windows show, or invokes `--close --force` / `--archive` on Claude or `agy` (versus Codex
  interrupt + background cleanup + revalidation)
- **THEN** the command returns an explicit refusal without typing into or killing an unintended
  pane or sibling window, and names the windows to target instead

#### Scenario: Launch via web dashboard sets managed tmux markers and passes launch checks

- **WHEN** a session starts via `flakelab web` or plain `flakelab sessions --start` on `tmux`
- **THEN** the window carries complete `@flakelab_session` metadata passing launch-command checks
  and exposes a valid handle even while native session ID discovery is still pending; a Claude
  start whose words name its conversation carries that conversation's mark

### Requirement: Claude and Codex use verified native transports on tmux

On `tmux`, Claude `--send`/`--steer` SHALL deliver only through the verified Unix inbox socket and
SHALL refuse a Claude without one; idle `/compact` is typed after the checks `/exit` uses. Codex
`--send`/`--steer` SHALL use `codex_threads.py` RPC, the thread's state choosing `turn/start`
(idle) or `turn/steer` (working), plus `thread/compact/start` and `--wait`, with cold daemon start
and pre-window trust.

#### Scenario: Messaging a Claude through its inbox

- **WHEN** `--send` or `--steer` targets a Claude session on `tmux`
- **THEN** the registry row, direct socket ownership, peer UID/PID, start and state are checked,
  the message goes with priority `next` or `now`, and nothing is typed into its pane

#### Scenario: Steering a busy Codex session uses expectedTurnId without raw keystrokes

- **WHEN** `flakelab sessions --steer` targets a working Codex session on `tmux`
- **THEN** `codex_threads.py` invokes `turn/steer` with the single active `expectedTurnId` (or
  refuses on blocked/ambiguous turn) without injecting keystrokes, and a post-submit timeout does
  not replay the turn

#### Scenario: Delivering to Claude with faint placeholder text or uncertain inbox outcome

- **WHEN** `--send` targets a Claude whose input box shows a faint SGR placeholder, `--compact`
  reads that box, or an inbox send fails ambiguously after submission
- **THEN** the message goes through the inbox regardless of the box, the placeholder counts as an
  empty box for `/compact`, a failure before the message is written says no message was sent, and
  an ambiguous inbox failure after it is reported as an unknown outcome and never retried via tmux
  `send-keys`

### Requirement: Antigravity uses guarded two-phase start, idle compaction, and explicit busy refusal

On `tmux`, an `agy` lane started with a prompt while Remote Control is on SHALL start in two
phases, typing the first prompt once after the session ID appears; without Remote Control `-i`
carries it. `agy` lanes SHALL support guarded idle `--send` and `/compact` and SHALL refuse
`--steer`, since `agy` takes a message only while idle.

#### Scenario: A raw Remote Control flag beside a raw first prompt

- **WHEN** `--start agy` gets both `--remote-control` and `-i` among its raw arguments
- **THEN** the start is refused before any window opens

#### Scenario: Starting an agy session with an initial prompt preserves Remote Control and guards input

- **WHEN** `flakelab sessions --start agy` runs with `--prompt` or `--prompt-file` on `tmux` with
  Remote Control on
- **THEN** `agy` launches once without `-i`, the lane is bound to its exact PID/start and
  conversation under its lock, the first prompt waits for the empty prompt, Unicode/wrapped text
  is delivered after pre-Enter re-verification that the same agy holds the same conversation and
  shows the text with the cursor after it, a refused send rolls back only an unchanged working
  marker, and `--steer` is refused explicitly

### Requirement: Parked-session wake, WT views, and transcript discovery work safely on tmux

`claude-wake-parked` SHALL bind wakes to verified session+process identity (guarding pane reuse,
restore holds, login/reset changes, and manual races). Optional WT views (`open_tab.py`) SHALL
attach the tmux server by its socket and the exact grouped view detachably, degrading cleanly on
headless hosts. `claude-sessions` SHALL retain standard, `sessions/*/projects`, and
group profile discovery and `--save`/`--resume`.

#### Scenario: Closing a Windows Terminal view or running on a headless host preserves sessions

- **WHEN** a WT view opened via `open_tab.py` (with custom socket and special-char title) is closed,
  or `flakelab sessions` runs on a headless host lacking `wt.exe` and managed `agy`
- **THEN** the underlying `tmux` session survives intact, headless Claude/Codex controls succeed,
  and missing `agy` is reported gracefully without crashing `--json`, `--map`, or `/api/agents`

#### Scenario: A restored Claude is held from the wake

- **WHEN** `--open` restores a Claude session
- **THEN** its hold (its last explicit input, or unknown) is written before its process starts or
  the restore is refused, and the wake leaves it until a known input differs; the wake wakes only
  a native process whose row says idle and repeats its checks after taking the lane's lock

#### Scenario: Save and restore keep a session's login, selection and caller

- **WHEN** `--save` records a session and `--resume` or `--open` brings it back
- **THEN** its profile, model, effort and its window's caller come back with it; a custom profile
  keeps its `CLAUDE_CONFIG_DIR` and history, and only a retired tycswap run/env profile resumes on
  the default login

#### Scenario: Resuming a Claude session from a legacy tycswap profile store

- **WHEN** a resumable Claude transcript exists only under `~/.local/share/tycswap/sessions/*/projects`
  or a group profile directory and not under `~/.claude/projects`
- **THEN** `claude-sessions` discovers and resumes it cleanly on `tmux` without duplicate wake of
  held restores, once even where the save also names its default-login copy

### Requirement: Removed Herdr Nix options and CLI subcommands fail explicitly

`flakelab` SHALL NOT declare `sessionsBackend`, `installHerdrCore`, `installHerdrWindowsApp`, or
`herdrPrograms`, SHALL NOT expose `packages.${system}.herdr-core` or `flakelab herdr-windows`, and
SHALL fail Nix evaluation explicitly when an unmigrated overlay assigns any removed Herdr option.

#### Scenario: Legacy Herdr option assignments are rejected at Nix evaluation

- **WHEN** an unmigrated overlay sets `sessionsBackend`, `installHerdrCore`,
  `installHerdrWindowsApp`, or `herdrPrograms`
- **THEN** Nix evaluation fails explicitly naming the unknown option

#### Scenario: Running flakelab update and doctor after Herdr removal

- **WHEN** `flakelab update`, `flakelab doctor`, and `flakelab herdr-windows` are exercised after
  removal
- **THEN** `flakelab update` and `flakelab doctor` execute cleanly with zero Herdr calls or
  warnings, and `flakelab herdr-windows` is rejected as an unknown command
