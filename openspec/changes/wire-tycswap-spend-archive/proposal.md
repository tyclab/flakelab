# Proposal

## Why

Token spend ingestion and the Spend & Pace dashboard now live in `tycswap` (`flakelab-tycswap-app`
and CLI), so `tycswap` needs to know where the replicated transcript archive (`stateRoot`) resides
when—and only when—transcript replication is enabled on the host (`flakelab.stateTranscripts = true`).
Exporting `stateRoot` unconditionally when `stateTranscripts = false` (such as on a headless VM
where transcripts never leave the host) would risk exposing stale leftover archive files against
host policy, and omitting `programs.zsh.envExtra` would leave non-login subshells without the
variable.

## What Changes

- Export `TYCSWAP_SPEND_ARCHIVE_DIR` strictly when `cfg.installTycswap && cfg.stateRoot != null &&
cfg.stateTranscripts == true` across three distinct surfaces:
  1. Appended to `flakelab-tycswap-app.service`'s `Environment` list ONLY inside the existing `app`
     branch (`cfg.tycswapAppPort != null`), preserving `TYCSWAP_AUTO_MANAGED_BY` and escaping
     spaces / systemd `%` specifiers safely.
  2. Exported in `home.sessionVariables` (independent of `tycswapAppPort` / `tycswapAutoSwitchInterval`)
     and `programs.zsh.envExtra` (`nix/home/zsh.nix`) so both login shells and non-login subshells /
     tmux panes / manual `tycswap` invocations see it.
- Omit `TYCSWAP_SPEND_ARCHIVE_DIR` whenever `installTycswap == false`, `stateRoot == null`, or
  `stateTranscripts == false`, and explicitly handle clearing any stale inherited value in the
  systemd user manager environment on disable so a previously active host that turns transcript
  sync off does not leak the old path into restarted `flakelab-tycswap-app.service`.
- Add comprehensive Nix evaluation checks in `nix/checks.nix` covering all combinations of
  `installTycswap`, `tycswapAppPort`, `tycswapAutoSwitchInterval`, `stateRoot`, `stateTranscripts`,
  spaces/`%` escaping, and conflicting overlay `sessionVariables`.

## Capabilities

### New Capabilities

- `tycswap-spend-archive-wiring`: policy-gated export (and clean disable) of the replicated
  transcript archive root from `flakelab` to `tycswap` across service and shell environments.

### Modified Capabilities

None.

## Impact

- Nix: `nix/home/tycswap.nix`, `nix/home/zsh.nix`, `nix/checks.nix`.
- Cross-repo: pairs with `tycswap`'s `spend-ingestion` change (harmless before `tycswap` reads
  `TYCSWAP_SPEND_ARCHIVE_DIR`; end-to-end live proof requires a `tycswap` pin carrying
  `spend-ingestion` and a refreshed `flakelab-tycswap-app.service`).
