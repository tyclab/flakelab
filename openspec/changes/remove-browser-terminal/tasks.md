# Tasks

## 1. Remove Nix Options, Service, and Package Dependency

- [ ] 1.1 Remove `web.terminal` and `web.tmuxSession` from `nix/options.nix` and update `web.enable` and `web.bind` descriptions.
- [ ] 1.2 Remove `flakelab-ttyd`, `ttydStart`, `ttydTheme`, `pkgs.ttyd`, and `--terminal-socket` wiring from `nix/home/web.nix` and preserve non-terminal dependencies in `nix/scripts.nix:261-274`.
- [ ] 1.3 Update `nix/checks.nix` to remove ttyd/terminal checks, test that `web.terminal` (`true`/`false`) and `web.tmuxSession` fail Nix eval, and verify realized closure requisites contain zero `ttyd` store paths on both `default` and `proxmox-vm` with `web.enable = true`.

## 2. Strip Browser Terminal Code from `flakelab web`, CLI, Menu, Doctor, and Docs

- [ ] 2.1 Remove `--terminal-socket` help/arg/env handoff from `files/scripts/web:7-44,71-80`, `files/scripts/flakelab-menu:53`, and `files/scripts/test-flakelab-cli:430`; update `files/scripts/nix-doctor:924-925` and `files/scripts/test-nix-doctor:925`.
- [ ] 2.2 Remove `FLAKELAB_WEB_TERMINAL_SOCKET`, `http.cookies`, `COOKIE`, `self.sessions` / `self.sessions.clear()` (`web.py:140,152-170`), `POST /api/terminal`, `/terminal*` proxy/WS handlers, and `"terminal"` from `/api/state` in `files/scripts/lib/web.py`, preserving Host (`421`), auth (`401`), restricted launch, switch refusal, and token-rotation logic.
- [ ] 2.3 Remove the Terminal navigation link and client handlers in `files/config/web/index.html:54,77,163-168,194-199` while keeping `/` and `/agents` intact; update repo-root `remote-sessions.md` and `ARCHITECTURE.md:165`.

## 3. Negative Route Matrix and Suite Verification

- [ ] 3.1 Delete relay-only `files/scripts/lib/test_web.py`, keep `test_agent_explorer.py` wired at `files/scripts/test-web:397-401`, and remove stale ttyd mocks, traps, env, and `${SID}` assertions in `files/scripts/test-web:87-108,130,264-310,365-377,392-398`.
- [ ] 3.2 Add the negative route matrix in `files/scripts/test-web` covering: invalid Host (`421`), GET/POST/WS-upgrade/query/stale-cookie `/terminal*` (`404`, no `101`, no `Set-Cookie`), unauthenticated `POST /api/terminal` and stale-cookie-only (`401`), authenticated `POST /api/terminal` valid JSON (`404`) vs malformed (`400`), CLI rejection of `--terminal-socket`, inert legacy `FLAKELAB_WEB_TERMINAL_SOCKET`, and retained `/`, `/agents`, `/logo`, `/api/health`, `/api/state`, `/api/agents`, switch, launch, and `--rotate-token` secrecy tests.
- [ ] 3.3 Run `test-web`, `test-flakelab-cli`, `test-nix-doctor`, `make lint`, `nix fmt`, `nix flake check`, `gitleaks dir openspec/`, and `openspec validate remove-browser-terminal --strict`.
