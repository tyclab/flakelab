# Tasks

## 1. Policy-Gated Archive Wiring in `tycswap.nix`

- [x] 1.1 Update `nix/home/tycswap.nix` to define `spendArchiveEnabled = cfg.installTycswap && cfg.stateRoot != null && lib.hasPrefix "/" cfg.stateRoot && cfg.stateTranscripts`, append the quoted, C-escaped, `%`-doubled `TYCSWAP_SPEND_ARCHIVE_DIR` entry to `flakelab-tycswap-app.Service.Environment` inside the existing `app` branch (preserving `TYCSWAP_AUTO_MANAGED_BY`), set `UnsetEnvironment = [ "TYCSWAP_SPEND_ARCHIVE_DIR" ]` when `!spendArchiveEnabled`, set `home.sessionVariables` when `spendArchiveEnabled`, and refuse `flakelab.sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR` with an assertion.
- [x] 1.2 Export `TYCSWAP_SPEND_ARCHIVE_DIR` (`lib.escapeShellArg`) in `programs.zsh.envExtra` strictly when `spendArchiveEnabled`, from `nix/home/tycswap.nix` (`envExtra` merges with `nix/home/zsh.nix`'s), so non-login subshells and tmux panes match login shells.

## 2. Evaluation Matrix and Runtime Validation

- [x] 2.1 Add the flake check `tycswap-spend-archive` in `nix/checks.nix` covering: (a) `app` enabled with timer on and timer off, (b) `installTycswap = true` with `tycswapAppPort = null` (shell-only export, no app unit), (c) `installTycswap = false` with ports/intervals null, (d) `stateRoot = null` and a relative `stateRoot`, (e) `stateTranscripts = false` (omitted from service + sessionVariables + `envExtra` and `UnsetEnvironment` present), (f) a path containing spaces and `%`, read back by zsh from the session-variable and `envExtra` forms and accepted by `systemd-analyze verify` in the rendered unit, and (g) the overlay `sessionVariables` assertion.
- [x] 2.2 Build `checks.x86_64-linux.tycswap-spend-archive`; run `make lint`, `nix fmt` with `git diff --exit-code`, `gitleaks dir openspec/` and `openspec validate wire-tycswap-spend-archive --strict`; the pull request's CI runs `nix flake check`. Fresh-shell reload and live service verification after rollout are listed in the hand-over.

## Review round 2

- [x] R2.1 Shells passed on an inherited archive where the policy is off (reproduced: a zsh with
      the policy-off `.zshenv` kept an inherited value): `programs.zsh.envExtra` unsets
      `TYCSWAP_SPEND_ARCHIVE_DIR` where `spendArchiveEnabled` is false.
- [x] R2.2 The check never started a policy-off shell with an inherited value:
      `tycswap-spend-archive` runs each policy-off box's whole `envExtra` (and the enabled one's)
      in a zsh started with a stale value; it failed on the previous head and passes with R2.1.
- R2.3 Not a code defect, a rollout step: the spend view needs the `tycswap` release carrying
  `spend-ingestion` and `spend-pace-dashboard` and its pin in `flake.nix` before rollout can show it.
