# Proposal

## Why

The browser-hosted terminal (`ttyd` behind `flakelab web` at `/terminal/`) adds a cookie-session
tunnel, WebSocket proxy, systemd unit (`flakelab-ttyd.service`), and `ttyd` package dependency for
a workflow replaced by native terminal/SSH attachment to `tmux`. Removing the browser terminal
reduces attack surface and server complexity while preserving the `/` dashboard and `/agents`
dependency explorer (including remote VPN/LAN access on headless VMs where `tycswap` is not
exposed).

## What Changes

- **BREAKING**: Remove `flakelab.web.terminal` and `flakelab.web.tmuxSession` Nix options from
  `nix/options.nix` (requires downstream overlays to withdraw these keys in the bridge rollout
  first).
- Remove `flakelab-ttyd.service`, `ttydStart`, `ttydTheme`, and the `pkgs.ttyd` dependency from
  `nix/home/web.nix` and Nix closures (verified via realized requisites on both `default` and
  `proxmox-vm`).
- Remove `--terminal-socket` / `FLAKELAB_WEB_TERMINAL_SOCKET`, `http.cookies`, `flakelab_terminal`
  session storage (including `self.sessions` / `self.sessions.clear()`), `POST /api/terminal`,
  `/terminal` and `/terminal/` HTTP/WebSocket tunnel handlers, `"terminal"` from `/api/state`, and
  the terminal UI link/modal from `files/scripts/web`, `files/scripts/lib/web.py`,
  `files/config/web/index.html`, `files/scripts/flakelab-menu`, `files/scripts/nix-doctor`,
  `remote-sessions.md`, and `ARCHITECTURE.md`.
- Preserve `flakelab-web.service`, `GET /`, `GET /agents` (`/agents.html`, `/agents.js`),
  `GET /api/health`, configured `/logo`, `GET /api/state`, `GET /api/agents`, account switching,
  restricted session launching on `tmux`, Host validation (`421`), and bearer token authentication
  and CLI rotation (`flakelab web --rotate-token`).
- Delete relay-only `files/scripts/lib/test_web.py` (keeping `test_agent_explorer.py` in
  `files/scripts/test-web:399`), clean stale `${SID}` assertions in `test-web`, update
  `test-flakelab-cli` and `test-nix-doctor`, and add a complete negative route matrix matching
  `web.py`'s Host -> auth -> routing pipeline.

## Capabilities

### New Capabilities

- `web-dashboard`: defines the `flakelab web` dashboard surface without a browser terminal proxy,
  preserving root status, agents explorer, account switching, restricted session launch, Host
  validation, and bearer-token controls.

### Modified Capabilities

None.

## Impact

- Nix: `nix/options.nix`, `nix/home/web.nix`, `nix/scripts.nix`, `nix/checks.nix`.
- Scripts, UI, docs, and tests: `files/scripts/web`, `files/scripts/lib/web.py`,
  `files/scripts/flakelab-menu`, `files/scripts/nix-doctor`, `files/config/web/index.html`,
  `files/scripts/lib/test_web.py` (deleted), `files/scripts/test-web`,
  `files/scripts/test-flakelab-cli`, `files/scripts/test-nix-doctor`, `remote-sessions.md`,
  `ARCHITECTURE.md`, `CHANGELOG.md`.
- Dependency: MUST merge and roll out only after downstream overlays withdraw `web.terminal` and
  `web.tmuxSession` across all hosts (both WSL and headless VM).
