# Proposal

## Why

Once `tmux-session-controls` delivers full 3-vendor session parity on `tmux` and every host overlay
has completed `withdraw-herdr-and-terminal` (verifying Windows Herdr removal against its pre-switch
manifest, disabled Home Manager cleanup, and `flakelab-web.service` refresh), retaining `herdr-core`
(`hc`), `herdrWindows`, `nix-herdr-windows`, and the `herdr_*` modules/tests adds dead Nix pins,
Renovate churn, and maintenance burden. Removing Herdr eliminates the background heartbeat polling
stack completely and leaves `tmux` (+ optional WT views) as the sole session host.

## What Changes

- **BREAKING**: Remove all Herdr Nix options (`sessionsBackend`, `installHerdrCore`,
  `installHerdrWindowsApp`, `herdrPrograms`) from `nix/options.nix` and update `agy` option help
  text (`nix/options.nix:583-589`).
- Remove `herdrCore`, `herdrWindows`, `herdrCoreOverlay`, `packages.${system}.herdr-core`, check
  arguments (`flake.nix:232-309,471,531-532,573-574`), `checks.herdr-core`, `checks.herdr-windows`,
  `hc-serve-.service.d` test expectations (`nix/checks.nix:13-14,88-90,234-239,400,507-509,1743-1776,1885-1911`),
  and Renovate custom datasources (`renovate.json:32,49-56,75-76`).
- Remove `nix/home/herdr.nix`, its import (`nix/home/default.nix:179`), `nix/home/packages.nix:105`
  (retaining `tmux`), the Herdr hook/selection writer in `nix/home/claude.nix:244-249,263-275`
  (migrating any restore reader before dropping `claude_selection.py` and
  `test-claude-selection.py`), and settle `nix/targets/wsl.nix:64` (`flakelab-herdr-launcher`)
  cleanup after per-box WSLg shortcut verification.
- Delete all tracked Herdr config, scripts, libraries, and Herdr-only tests (`files/herdr-app/`,
  `files/scripts/nix-herdr-windows`, `files/scripts/herdr-windows-shortcut.ps1`,
  `files/scripts/lib/herdr_*.py`, `files/scripts/lib/test*herdr*.py`,
  `files/scripts/test-*herdr*`, `files/scripts/lib/testdata/herdr/` once ported in
  `tmux-session-controls`).
- Clean every active caller, router, menu, updater, web explorer label, and test suite:
  `files/scripts/claude-sessions`, `files/scripts/flakelab:47,72,98,110,121,136`,
  `files/scripts/flakelab-menu:63-64`, `files/scripts/nix-update:674-677`,
  `files/scripts/nix-doctor:867-877`, `nix/scripts.nix:186,199-203,211,223,325-332,589` (dropping
  `pyte` once unneeded), `nix/cli.nix:31`, `files/scripts/lib/{session_map.py,agy_lane.py,agent_explorer.py}`,
  `files/config/web/{index.html,agents.html,agents.js}`, `Makefile`, and test suites
  (`test-flakelab-cli`, `test-nix-update`, `test-nix-doctor`, `test-claude-wake-parked`,
  `test-sessions-open.py`, `test_agent_explorer.py`, `test-web`).
- Update docs (`README.md`, `ARCHITECTURE.md`, `remote-sessions.md`, `known-issues.md`,
  `docs/agents/cli-development.md`, `files/scripts/lib/windows-sshd.zsh:21`).

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `tmux-session-host`: removes the temporary bridge requirement allowing
  `FLAKELAB_SESSIONS_BACKEND=herdr`, enforces rejection of removed Herdr Nix options, and verifies
  zero Herdr code or store paths in realized closures.

## Impact

- Nix: `flake.nix`, `nix/options.nix`, `nix/scripts.nix`, `nix/cli.nix`, `nix/checks.nix`,
  `nix/home/{default.nix,herdr.nix,claude.nix,packages.nix}`, `nix/targets/wsl.nix`, `renovate.json`,
  `Makefile`.
- Scripts, web assets, tests, and docs: all `files/herdr-app/` and `files/scripts/*herdr*` paths
  plus active callers listed above.
- Dependency: MUST NOT merge until `tmux-session-controls` is archived AND every active host has
  verified `withdraw-herdr-and-terminal` bridge cleanup (`herdr-windows.json` converged to `{}`
  after verifying Windows removals, disabled HM units/config cleaned, `flakelab-web.service`
  refreshed).
