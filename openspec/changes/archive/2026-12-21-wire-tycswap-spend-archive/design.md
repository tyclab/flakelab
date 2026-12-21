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
  `cfg.installTycswap`, an absolute `cfg.stateRoot` and `cfg.stateTranscripts`.
- Prevent stale environment inheritance after disabling transcript sync and safely quote paths with
  spaces or systemd `%` specifiers (`%%`).
- Keep `tycswap` free of `FLAKELAB_*` naming coupling.

**Non-Goals:**

- Enabling `tycswapAppPort` on headless VMs or exposing `tycswap` off loopback.
- Adding a separate CLI flag or config setting in `tycswap` (only `TYCSWAP_SPEND_ARCHIVE_DIR` is
  wired here; precedence is owned by `spend-ingestion`).
- Changing `FLAKELAB_STATE_ROOT` exports used by `nix-backup` or `claude-sessions`.

## Decisions

1. **One gate, `spendArchiveEnabled`, in `nix/home/tycswap.nix`, independent of `app` and `on`:**
   `cfg.installTycswap && cfg.stateRoot != null && lib.hasPrefix "/" cfg.stateRoot && cfg.stateTranscripts`.
   `tycswap`'s `internal/spend` takes the archive only as an absolute path and reads `claude/`,
   `codex/` and `agy/` below it, the trees the state sync writes, so the value is `stateRoot` itself
   and an empty or relative `stateRoot` exports nothing.
   - The app unit (only inside `lib.optionalAttrs app`) appends
     `lib.replaceStrings [ "%" ] [ "%%" ] (builtins.toJSON "TYCSWAP_SPEND_ARCHIVE_DIR=${cfg.stateRoot}")`
     after `TYCSWAP_AUTO_MANAGED_BY`: always quoted, as nixpkgs' `systemd-lib.nix` writes
     `Environment=`, since Home Manager writes the value as is and systemd splits an unquoted entry
     at whitespace; `%%` because systemd expands specifiers before it unquotes.
   - Without the gate the app unit carries `UnsetEnvironment = [ "TYCSWAP_SPEND_ARCHIVE_DIR" ]`, so a
     value the user manager carries (an `import-environment` from an old shell) never reaches it.
   - `home.sessionVariables` (under `lib.mkIf spendArchiveEnabled`) and `programs.zsh.envExtra`
     are set in the same module: `envExtra` is `types.lines` and merges with `nix/home/zsh.nix`'s,
     so the gate is written once instead of in two modules. `envExtra` exports the root
     (`lib.escapeShellArg`) under the gate and unsets the variable without it, so a zsh started
     from an old `tmux` server or shell drops an inherited value; `tycswap` takes any absolute
     path it is handed and knows nothing of the transcript policy.
   - An overlay's `flakelab.sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR` fails an assertion naming it:
     merged into `home.sessionVariables` it would either conflict with flakelab's value or export
     the archive where the policy is off.

2. **Old shells and the running app.**
   Existing interactive shells opened before activation retain their prior environment until a
   fresh login (`docs/agents/provisioning.md`); a shell started after activation reads the new
   `.zshenv`, which exports or unsets the variable whatever it inherited. `flakelab-tycswap-app.service` does not use
   `neverRestartedByActivation`, so Home Manager activation restarts it when its unit changes.

## Risks / Trade-offs

- **Overlay conflict on `sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR`:** _Mitigation:_ the assertion
  above, held by `checks.tycswap-spend-archive`.
- **Unmigrated `tycswap` binary:** `tycswap` releases without `spend-ingestion` and
  `spend-pace-dashboard` ignore `TYCSWAP_SPEND_ARCHIVE_DIR`; end-to-end verification needs a pin
  carrying both and a refreshed service process.
