# Tasks

## 1. Policy-Gated Archive Wiring in `tycswap.nix` and `zsh.nix`

- [ ] 1.1 Update `nix/home/tycswap.nix` to define `spendArchiveEnabled = cfg.installTycswap && cfg.stateRoot != null && cfg.stateRoot != "" && cfg.stateTranscripts`, append the properly quoted/`%`-escaped `TYCSWAP_SPEND_ARCHIVE_DIR` entry to `flakelab-tycswap-app.Service.Environment` inside the existing `app` branch (preserving `TYCSWAP_AUTO_MANAGED_BY`), set `UnsetEnvironment = [ "TYCSWAP_SPEND_ARCHIVE_DIR" ]` when `!spendArchiveEnabled` (clearing stale inherited user-manager env), and define `home.sessionVariables` cleanly when `spendArchiveEnabled` (handling conflicting overlay keys explicitly).
- [ ] 1.2 Update `nix/home/zsh.nix` (`programs.zsh.envExtra`) to export `TYCSWAP_SPEND_ARCHIVE_DIR` (shell-escaped) strictly when `spendArchiveEnabled` so non-login subshells and tmux panes match login shells.

## 2. Evaluation Matrix and Runtime Validation

- [ ] 2.1 Add Nix evaluation checks in `nix/checks.nix` covering: (a) `app` enabled with timer on and timer off, (b) `installTycswap = true` with `tycswapAppPort = null` (shell-only export, no app unit), (c) `installTycswap = false` with ports/intervals null, (d) `stateRoot = null`, (e) `stateTranscripts = false` (omitted from service + sessionVariables + `envExtra` and `UnsetEnvironment` present), (f) paths containing spaces and `%` specifiers, and (g) overlay `sessionVariables` conflict handling.
- [ ] 2.2 Run `make lint`, `nix fmt`, `nix flake check`, `gitleaks dir openspec/`, and `openspec validate wire-tycswap-spend-archive --strict` (and document fresh-shell reload plus post-`spend-ingestion` live service verification).
