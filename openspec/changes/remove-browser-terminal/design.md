# Design

## Context

`nix/home/web.nix` currently defines `flakelab-web.service` and `flakelab-ttyd.service`, both
wrapped with `neverRestartedByActivation` (`X-RestartIfChanged=false`) and systemd's default
`KillMode=control-group`. Both `ttyd` and `files/scripts/lib/web.py:588-607` (via `claude-sessions`)
can spawn the first `tmux` server inside their respective service cgroup.

In `files/scripts/lib/web.py`:

- `do_GET` / `do_POST` enforce `Host` validation (`421`) first, then bearer authentication (`401`)
  for `/api/*`, then JSON body parsing (`400`) before route dispatch (`404`).
- `TokenStore` (`web.py:132-170`) holds `self.sessions` and calls `self.sessions.clear()` on token
  load/reload — both must be removed together cleanly.
- `files/scripts/lib/test_web.py:1-122` tests only `TerminalRelay` and is invoked alongside
  `test_agent_explorer.py` at `files/scripts/test-web:397-401`, where `test-web:365-377,392-398`
  also reference cookie `${SID}`.
- `files/scripts/flakelab-menu:53`, `files/scripts/test-flakelab-cli:430`,
  `files/scripts/nix-doctor:924-925`, `files/scripts/test-nix-doctor:925`, `ARCHITECTURE.md:165`,
  and repo-root `remote-sessions.md` still reference `--terminal-socket` or browser terminals.

## Goals / Non-Goals

**Goals:**

- Remove `ttyd`, `flakelab-ttyd.service`, `web.terminal`, `web.tmuxSession`, cookie/session state,
  WebSocket proxying, terminal menu/CLI flags, and relay-only tests completely.
- Keep `flakelab-web.service` (`/`, `/agents`, `/logo`, `/api/health`, `/api/state`, `/api/agents`,
  switching, restricted launch, `--rotate-token`) intact across loopback and single-interface VM
  binds (preserving `nix/targets/proxmox-vm.nix:51-58` firewall rules).
- Document cgroup-safe unit refresh for BOTH `flakelab-ttyd.service` and `flakelab-web.service` on
  all hosts (WSL as well as VM).

**Non-Goals:**

- Removing `flakelab-web.service` or redirecting `/` to `tycswap` (needed for remote/VM access).
- Removing Herdr options or scripts (handled in `remove-herdr`).

## Decisions

1. **Delete `web.terminal` and `web.tmuxSession` cleanly after bridge overlay withdrawal.**
   Test `web.terminal = true`, `web.terminal = false`, and `web.tmuxSession` assignments against
   this module to confirm explicit Nix eval failure on unmigrated overlays.

2. **Strip all cookie/session machinery from `web.py` while keeping Host -> Auth -> Body order.**
   Delete `http.cookies`, `COOKIE`, `self.sessions`, `self.sessions.clear()`, `terminal_session`,
   `is_terminal`, `POST /api/terminal`, `/terminal*` handlers, and `"terminal"` from `/api/state`
   (alongside `files/config/web/index.html:54,77,163-168,194-199`). Preserve exact `421` -> `401` ->
   `400`/`404` behavior so no auth check is weakened.

3. **Keep `neverRestartedByActivation` and check BOTH web and ttyd cgroups on rollout.**
   Because `flakelab-web.service` sets `X-RestartIfChanged=false` and defaults to
   `KillMode=control-group`, rollout verification must inspect BOTH `flakelab-ttyd.service` and
   `flakelab-web.service` cgroups before stopping/restarting, refresh `flakelab-web.service` on WSL
   hosts as well as VMs, and verify the running executable generation via `nix-doctor:895-925`.

## Risks / Trade-offs

- **Forgetting `self.sessions.clear()` at `web.py:140,152-170`:** would break first token load.
  _Mitigation:_ explicit task and full `test-web` coverage of token load + `--rotate-token`.
- **Breaking `test_agent_explorer.py` when deleting `test_web.py`:** both run at `test-web:397-401`.
  _Mitigation:_ remove only `test_web.py` and keep `test_agent_explorer.py` wired and green.
