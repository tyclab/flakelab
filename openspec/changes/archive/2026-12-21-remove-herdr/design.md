# Design

## Context

During the migration bridge (`tmux-session-controls` + `withdraw-herdr-and-terminal`), `flakelab`
retains `herdr-core`, `herdrWindows`, `nix-herdr-windows`, and `nix/home/herdr.nix` so existing
workstations run manifest-driven Windows cleanup (note: `files/scripts/nix-herdr-windows:218-226`
retains user-edited files/fields, deletes matching owned files, and writes `{}` to
`~/.local/state/flakelab/herdr-windows.json`) and disabled Home Manager activation (clearing
`herdr-core/config.toml` `shell` and `herdr-app/programs.json` `run` fields and retiring
`hc-serve-.service.d` and `flakelab-herdr-start.service`).

Empirical audit of `flakelab` showed that deleting Herdr touches far more than `*herdr*` filenames:

- `nix/options.nix:227-254,583-589` (`sessionsBackend`, `installHerdrCore`,
  `installHerdrWindowsApp`, `herdrPrograms` — note `installHerdrApp` was already removed in
  `CHANGELOG.md:312`).
- `flake.nix:232-309,471,531-532,573-574` (`herdrCore`, `herdrWindows`, `herdrCoreOverlay`,
  `packages.${system}.herdr-core`, and check args).
- `nix/checks.nix:13-14,88-90,234-239,400,507-509,1743-1776,1885-1911` (including the
  `systemd/user/hc-serve-.service.d/10-flakelab-environment.conf` dereference at lines 400, 507-509
  — preserve the `agy` checks alongside it!).
- `nix/home/claude.nix:244-249,263-275` (`claude_selection.py` hook writer AND `sessionsBackend ==
"herdr"` condition), `nix/scripts.nix:186,199-203,211,223,325-332,589` (and `pyte` dependency),
  `nix/cli.nix:31`, `nix/targets/wsl.nix:64` (`flakelab-herdr-launcher`).
- Live entry points: `files/scripts/flakelab:47,72,98,110,121,136`, `flakelab-menu:63-64`,
  `nix-update:674-677` (invokes `flakelab herdr-windows` on every WSL update!), `nix-doctor:867-877`,
  `agent_explorer.py:21,1645`, `files/config/web/{index.html:163,agents.html:253,agents.js:1,1586}`,
  and test suites (`test-flakelab-cli`, `test-nix-update`, `test-nix-doctor`,
  `test-claude-wake-parked`, `test-sessions-open.py`, `test_agent_explorer.py`, `test-web`).

## Goals / Non-Goals

**Goals:**

- Delete all Herdr code, Nix options, packages, Renovate entries, CLI subcommands, updater hooks,
  and checks cleanly after per-box bridge verification.
- Verify that the derivation graphs of `default` and `proxmox-vm`, every derivation and store
  path their realized closures can come from, name no Herdr store path (flake check `no-herdr`,
  which builds neither system).
- Ensure `claude-wake-parked`, `session_map.py`, `agy_lane.py`, `flakelab update`, `flakelab doctor`,
  and `flakelab web` run cleanly on both fresh and migrated homes.

**Non-Goals:**

- Deleting retained OpenSpec history or negative regression tests that mention removed option names
  when auditing active dependencies.
- Removing unrelated options (`teams`/`teamCliTools`, `codexWritableConfig`, `CLAUDE.md` writer).

## Decisions

1. **Strict per-box bridge verification prerequisite.**
   Do not merge until each active box has switched through `withdraw-herdr-and-terminal` on bridge
   `flakelab`, verified actual Windows removals against its pre-switch manifest (`herdr-windows.json`
   converged to `{}`), verified disabled HM config/unit teardown, and refreshed `flakelab-web.service`
   (after checking cgroups!). Preserve a documented bridge revision for any skipped offline host.

2. **Clean `nix/home/claude.nix`, `pyte`, and `nix/targets/wsl.nix:64`; keep `claude_selection.py`.**
   - `claude_selection.py` has a restore reader on tmux: `flakelab sessions --save` records each
     Claude's model and effort from it (`tmux-session-controls` review round 2). Its statusline
     writer, `files/scripts/lib/claude_selection.py` and `files/scripts/lib/test-claude-selection.py`
     stay; only the `sessionsBackend == "herdr"` condition goes, with `tycswap` + notification hooks
     intact and `agy` settings retained in `nix/home/tooling.nix:109`.
   - Drop `pkgs.python3.withPackages (ps: [ ps.pyte ])` in `nix/scripts.nix:199,221` once nothing
     imports `pyte` (verify `herdr_claude.py:335` paint cases ported in `tmux-session-controls` do
     not need `pyte`).
   - Retire `nix/targets/wsl.nix:64` (`system.activationScripts.flakelab-herdr-launcher`) and
     `nix/checks.nix:1887-1890` once WSLg desktop cleanup is confirmed on workstations (or keep
     explicitly documented if a workstation still needs one-time `/usr/share/applications/herdr-app.desktop`
     removal).

3. **Coordinate `agent_explorer.py` and web static asset labels cleanly.**
   Rename or remove Herdr references in `files/config/web/index.html:163`,
   `files/scripts/lib/agent_explorer.py:21,1645`, `files/config/web/agents.html:253`,
   `files/config/web/agents.js:1,1586`, `files/scripts/lib/test_agent_explorer.py`, and
   `files/scripts/test-web:50,381-390` together so embedded data IDs and UI bindings stay in sync.
   The standalone export renders the page the dashboard serves: its data element takes the snapshot
   and its script tag the app, so the page needs no placeholders of its own.

4. **Reconcile `claude-wake-parked` accurately.**
   `claude-wake-parked` uses the `tmux`-native identity-bound wake path hardened in
   `tmux-session-controls`; simply drop its remaining Herdr dispatch branch and Herdr tests in
   `test-claude-wake-parked:304-379`.

## Risks / Trade-offs

- **Broken `test-herdr-sessions` dependents:** `test_session_map.py` and `test_agy_lane.py` must
  already be registered independently in `Makefile` and `nix/checks.nix` (completed in
  `tmux-session-controls`) before deleting `test-herdr-sessions`.
- **Running `flakelab-web.service` stale after switch:** Because `flakelab-web.service` uses
  `X-RestartIfChanged=false`, check cgroup ownership and explicitly restart `flakelab-web.service`
  on every active box after activating this generation so the live web server runs the Herdr-free
  wrapper.
