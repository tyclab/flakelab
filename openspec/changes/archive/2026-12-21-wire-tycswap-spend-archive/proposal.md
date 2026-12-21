# Proposal

## Why

Token spend ingestion and the Spend & Pace dashboard are moving into `tycswap` (its
`spend-ingestion` and `spend-pace-dashboard` changes; the dashboard is `flakelab-tycswap-app`), so
`tycswap` needs to know where the replicated transcript archive (`stateRoot`) resides
when—and only when—transcript replication is enabled on the host (`flakelab.stateTranscripts = true`).
Exporting `stateRoot` unconditionally when `stateTranscripts = false` (such as on a headless VM
where transcripts never leave the host) would risk exposing stale leftover archive files against
host policy, and omitting `programs.zsh.envExtra` would leave non-login subshells without the
variable.

## What Changes

- Export `TYCSWAP_SPEND_ARCHIVE_DIR=<stateRoot>` strictly when `cfg.installTycswap`, `cfg.stateRoot`
  is an absolute path (tycswap ignores any other) and `cfg.stateTranscripts`, across three surfaces,
  all set in `nix/home/tycswap.nix`:
  1. `flakelab-tycswap-app.service`'s `Environment` list, inside the existing `app` branch
     (`cfg.tycswapAppPort != null`), beside `TYCSWAP_AUTO_MANAGED_BY`; the entry is quoted and
     C-escaped as NixOS writes `Environment=`, with `%` doubled for systemd's specifiers.
  2. `home.sessionVariables` (independent of `tycswapAppPort` / `tycswapAutoSwitchInterval`) and
     `programs.zsh.envExtra`, so login shells and non-login subshells, tmux panes and manual
     `tycswap` runs see it.
- Omit it everywhere otherwise, give the app unit `UnsetEnvironment=TYCSWAP_SPEND_ARCHIVE_DIR`
  so a value the systemd user manager still carries never reaches a restarted
  `flakelab-tycswap-app.service`, and unset it in `programs.zsh.envExtra` so a new shell drops an
  inherited value.
- Refuse `flakelab.sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR` with an assertion: the variable is
  flakelab's own, set by the policy above.
- Add the flake check `tycswap-spend-archive` in `nix/checks.nix` covering `installTycswap`,
  `tycswapAppPort`, `tycswapAutoSwitchInterval`, `stateRoot` (null, relative), `stateTranscripts`,
  a path with spaces and `%`, and the overlay assertion.

## Capabilities

### New Capabilities

- `tycswap-spend-archive-wiring`: policy-gated export (and clean disable) of the replicated
  transcript archive root from `flakelab` to `tycswap` across service and shell environments.

### Modified Capabilities

None.

## Impact

- Nix: `nix/home/tycswap.nix`, `nix/checks.nix`.
- Cross-repo: pairs with `tycswap`'s `spend-ingestion` change, whose `internal/spend` reads
  `<dir>/claude/{projects,diverged}`, `<dir>/codex/{sessions,diverged}` and
  `<dir>/agy/{conversations,diverged}`: the trees flakelab's state sync writes under `stateRoot`.
  Harmless before a `tycswap` pin reads the variable; end-to-end live proof needs a pin carrying
  `spend-pace-dashboard`, whose app reads it once at start, and a refreshed
  `flakelab-tycswap-app.service`.
