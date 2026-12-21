# Design

## Context

- `nix/home/tycswap.nix:14-16,40-49,65-87` defines `on = cfg.installTycswap && cfg.tycswapAutoSwitchInterval != null`
  and `app = cfg.installTycswap && cfg.tycswapAppPort != null`, setting
  `flakelab-tycswap-app.Service.Environment` as a list.
- `nix/home/packages.nix:113-147` merges `home.sessionVariables` (an attrset) with overlay
  `sessionVariables`, while `nix/home/zsh.nix:93` writes `programs.zsh.envExtra` so non-login
  subshells (`zsh -c`, tmux panes, agent processes) see managed variables (matching how
  `OPENSPEC_TELEMETRY` is wired and checked in `nix/checks.nix:3501-3504`).
- There is no `nix/home/shell.nix` in `flakelab`; shell env wiring lives in `nix/home/zsh.nix` and
  `nix/home/tycswap.nix`.
- On a host that transitions from `stateTranscripts = true` to `false`, merely omitting
  `Environment=` from the unit does not unset a variable previously imported into the systemd user
  manager environment (`systemctl --user show-environment`).

## Goals / Non-Goals

**Goals:**

- Export `TYCSWAP_SPEND_ARCHIVE_DIR` cleanly across service (`app` branch only), login shells
  (`home.sessionVariables`), and non-login zsh subshells (`programs.zsh.envExtra`) strictly when
  `cfg.installTycswap && cfg.stateRoot != null && cfg.stateTranscripts`.
- Prevent stale environment inheritance after disabling transcript sync and safely quote paths with
  spaces or systemd `%` specifiers (`%%`).
- Keep `tycswap` free of `FLAKELAB_*` naming coupling.

**Non-Goals:**

- Enabling `tycswapAppPort` on headless VMs or exposing `tycswap` off loopback.
- Adding a separate CLI flag or config setting in `tycswap` (only `TYCSWAP_SPEND_ARCHIVE_DIR` is
  wired here; precedence is owned by `spend-ingestion`).
- Changing `FLAKELAB_STATE_ROOT` exports used by `nix-backup` or `claude-sessions`.

## Decisions

1. **Compute `spendArchiveEnabled` independently of `app` and `on`.**
   Define `spendArchiveEnabled = cfg.installTycswap && cfg.stateRoot != null && cfg.stateRoot != "" && cfg.stateTranscripts;`:
   - Inside `flakelab-tycswap-app.Service.Environment` (only inside `lib.optionalAttrs app`), append
     `lib.optional spendArchiveEnabled "TYCSWAP_SPEND_ARCHIVE_DIR=${builtins.replaceStrings ["%"] ["%%"] cfg.stateRoot}"`
     (with proper systemd quoting if whitespace is present) alongside `TYCSWAP_AUTO_MANAGED_BY`.
   - Set `home.sessionVariables = lib.mkIf spendArchiveEnabled { TYCSWAP_SPEND_ARCHIVE_DIR = cfg.stateRoot; };`
     in `nix/home/tycswap.nix` (using an explicit assertion or merge check if an overlay already
     defines `sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR` conflictingly).
   - Export `TYCSWAP_SPEND_ARCHIVE_DIR` in `nix/home/zsh.nix`'s `programs.zsh.envExtra` when
     `spendArchiveEnabled` (properly shell-quoted via `lib.escapeShellArg`), and unset it in
     `flakelab-tycswap-app.Service.UnsetEnvironment` (or clean stale systemd user-manager env)
     when `!spendArchiveEnabled` so a prior inherited value never leaks into a disabled host.

2. **Document old shells and test effective runtime environment.**
   Existing interactive shells opened before activation retain their prior environment until a
   fresh login (`docs/agents/provisioning.md:33-35`). `flakelab-tycswap-app.service` does not use
   `neverRestartedByActivation`, so Home Manager activation refreshes the daemon automatically.

## Risks / Trade-offs

- **Overlay conflict on `sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR`:** _Mitigation:_ detect or
  document explicit precedence in `nix/checks.nix` rather than silently overwriting a conflicting
  value.
- **Unmigrated `tycswap` binary:** `tycswap` releases predating `spend-ingestion` simply ignore
  `TYCSWAP_SPEND_ARCHIVE_DIR`; end-to-end verification requires a `tycswap` pin carrying
  `spend-ingestion` and a refreshed service process.
