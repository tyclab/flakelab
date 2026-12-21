# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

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

## REMOVED Requirements

### Requirement: Bridge compatibility preserves selectable Herdr backend

**Reason**: All host overlays have migrated off Herdr via `withdraw-herdr-and-terminal` and
completed per-box Windows and Home Manager cleanup; dual-backend dispatch is no longer required.

**Migration**: Activate `withdraw-herdr-and-terminal` on each host against the bridge `flakelab`
generation first, verify Windows removals against the pre-switch manifest (`herdr-windows.json`
converging to `{}`), verify disabled Home Manager config/unit cleanup, and refresh
`flakelab-web.service` before upgrading to this generation.
