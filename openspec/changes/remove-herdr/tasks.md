# Tasks

## 1. Remove Herdr Packages, Pins, Options, Modules, and Checks

- [ ] 1.1 Remove `herdrCore`, `herdrWindows`, `herdrCoreOverlay`, `packages.${system}.herdr-core`, and Herdr check args from `flake.nix:232-309,471,531-532,573-574`, and remove Herdr rules/datasources from `renovate.json:32,49-56,75-76`.
- [ ] 1.2 Remove `sessionsBackend`, `installHerdrCore`, `installHerdrWindowsApp`, and `herdrPrograms` from `nix/options.nix:227-254` and revise `agy` help text (`nix/options.nix:583-589`).
- [ ] 1.3 Remove `nix/home/herdr.nix`, its import in `nix/home/default.nix:179`, `herdr-core` in `nix/home/packages.nix:105` (retaining `tmux`), the `claude_selection.py` hook writer + `cfg.sessionsBackend == "herdr"` branch in `nix/home/claude.nix:244-249,263-275` (retaining `tycswap` + notifications and `nix/home/tooling.nix:109`), and settle `nix/targets/wsl.nix:64` (`flakelab-herdr-launcher`).
- [ ] 1.4 Remove `FLAKELAB_SESSIONS_BACKEND`, `herdr-windows` wrapper, `nix-doctor` Herdr PATH, and obsolete `pyte` dependency (if unused after `tmux-session-controls`) in `nix/scripts.nix:186,199-203,211,223,325-332,589` and `nix/cli.nix:31`.
- [ ] 1.5 Remove `checks.herdr-core`, `checks.herdr-windows`, `hc-serve-.service.d` check dereferences (preserving `agy` checks), and Herdr test derivations from `nix/checks.nix:13-14,88-90,234-239,400,507-509,1743-1776,1885-1911` and `Makefile`, adding negative Nix eval checks for removed Herdr options.

## 2. Delete Herdr Files and Clean All Active Callers, Web Assets, Tests, and Docs

- [ ] 2.1 Delete `files/herdr-app/`, `files/scripts/nix-herdr-windows`, `files/scripts/herdr-windows-shortcut.ps1`, `files/scripts/lib/herdr_*.py`, `files/scripts/lib/test*herdr*.py`, `files/scripts/test-*herdr*`, `files/scripts/lib/testdata/herdr/`, and (once confirmed unused) `files/scripts/lib/claude_selection.py` + `files/scripts/lib/test-claude-selection.py`.
- [ ] 2.2 Clean Herdr dispatch/subcommands/references in `files/scripts/claude-sessions`, `files/scripts/flakelab:47,72,98,110,121,136`, `files/scripts/flakelab-menu:63-64`, `files/scripts/nix-update:674-677`, `files/scripts/nix-doctor:867-877`, `files/scripts/claude-wake-parked`, `files/scripts/lib/session_map.py`, and `files/scripts/lib/agy_lane.py`.
- [ ] 2.3 Update coordinated web/explorer identifiers and tests in `files/scripts/lib/agent_explorer.py:21,1645`, `files/config/web/{index.html:163,agents.html:253,agents.js:1,1586}`, `files/scripts/lib/test_agent_explorer.py`, `files/scripts/test-web`, `files/scripts/test-flakelab-cli`, `files/scripts/test-nix-update`, `files/scripts/test-nix-doctor`, `files/scripts/test-claude-wake-parked`, and `files/scripts/lib/test-sessions-open.py`.
- [ ] 2.4 Update docs (`README.md:114-136`, `ARCHITECTURE.md:92`, `remote-sessions.md:8,16,124-125`, `known-issues.md:536-555,585-587`, `docs/agents/cli-development.md:52-71,92-127`, and comment at `files/scripts/lib/windows-sshd.zsh:21`).

## 3. Closure, Caller, and Suite Verification

- [ ] 3.1 Run targeted reference checks across `nix/`, `files/`, `flake.nix`, `renovate.json`, and `Makefile` (excluding `openspec/` history and negative option-rejection tests) confirming zero active Herdr references or imports.
- [ ] 3.2 Realize `default` and `proxmox-vm` outputs and inspect closure requisites (`nix-store -qR`) confirming zero `herdr-core`, `herdr-app`, or `herdr-app-windows` store paths.
- [ ] 3.3 Run `test-claude-sessions`, `test-agy-lane`, `test-session-map`, `test-claude-wake-parked`, `test-web`, `test-flakelab-cli`, `test-nix-update`, `test-nix-doctor`, `make lint`, `nix fmt`, `nix flake check`, `gitleaks dir openspec/`, and `openspec validate remove-herdr --strict` (verifying both a clean home and a migrated home with `herdr-windows.json` = `{}`).
