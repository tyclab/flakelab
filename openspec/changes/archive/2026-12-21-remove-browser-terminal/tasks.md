# Tasks

## 1. Remove Nix Options, Service, and Package Dependency

- [x] 1.1 Remove `web.terminal` and `web.tmuxSession` from `nix/options.nix` and update the `web` section comment and the `web.bind` description (`web.enable`'s description never named the terminal).
- [x] 1.2 Remove `flakelab-ttyd`, `ttydStart`, `ttydTheme`, `pkgs.ttyd`, and `--terminal-socket` wiring from `nix/home/web.nix`; the `web` wrapper in `nix/scripts.nix` (zsh, coreutils, python3) keeps its dependencies unchanged.
- [x] 1.3 Add the flake check `web-no-terminal` to `nix/checks.nix`, which held no ttyd or terminal check to remove: `web.terminal` (`true`/`false`) and `web.tmuxSession` fail evaluation through `mkSystem`, and with `web.enable = true` the derivation graphs of `default` and `proxmox-vm` hold `flakelab-web.service` and no `ttyd` derivation. A graph is a superset of the realized closure and is walked from the `.drv` files, so neither system is built.

## 2. Strip Browser Terminal Code from `flakelab web`, CLI, Menu, Doctor, and Docs

- [x] 2.1 Remove `--terminal-socket` help/arg/env handoff from `files/scripts/web`, `files/scripts/flakelab-menu`, and `files/scripts/test-flakelab-cli`; the restart hint in `files/scripts/nix-doctor` (tested in `files/scripts/test-nix-doctor`) names the unit's cgroup check instead of browser terminals.
- [x] 2.2 Remove `FLAKELAB_WEB_TERMINAL_SOCKET`, `http.cookies`, `COOKIE`, `Token.sessions` with its clear, `open_session`/`has_session`, `POST /api/terminal`, the `/terminal*` tunnel with its upgrade and Origin checks, the unbuffered request stream and the `send_json` header hook only the tunnel and cookie used, and `"terminal"` from `/api/state` in `files/scripts/lib/web.py`, preserving Host (`421`), auth (`401`), restricted launch, switch refusal, and token-rotation logic.
- [x] 2.3 Remove the Terminal navigation link and client handlers from `files/config/web/index.html` while keeping `/` and `/agents` intact; update `remote-sessions.md` (including the cgroup check before a dashboard restart), `ARCHITECTURE.md`, and `CHANGELOG.md`.

## 3. Negative Route Matrix and Suite Verification

- [x] 3.1 Stop running relay-only `files/scripts/lib/test_web.py`, keep `test_agent_explorer.py` wired in `files/scripts/test-web`, and remove the ttyd stand-in, its trap and env, and the `${SID}` assertions.
- [x] 3.2 Add the negative route matrix in `files/scripts/test-web` covering: invalid Host (`421`), GET/POST/WS-upgrade/query/stale-cookie `/terminal*` (`404`, no `101`, no `Set-Cookie`), unauthenticated `POST /api/terminal` and stale-cookie-only (`401`), authenticated `POST /api/terminal` with a JSON object (`404`) vs a malformed body or non-object JSON (`400`), CLI rejection of `--terminal-socket`, inert legacy `FLAKELAB_WEB_TERMINAL_SOCKET` (a listener there is never dialled), and retained `/`, `/agents`, `/logo`, `/api/health`, `/api/state`, `/api/agents`, switch, launch, and `--rotate-token` secrecy tests.
- [x] 3.3 Run `test-web`, `test-flakelab-cli`, `test-nix-doctor`, `make lint`, `nix fmt`, the flake check `web-no-terminal`, `gitleaks dir openspec/`, and `openspec validate remove-browser-terminal --strict`; CI runs `nix flake check`.
- [x] 3.4 Delete `files/scripts/lib/test_web.py`, which no suite runs any more.

## Review round 2

- R2.1 Not a code defect, a rollout step: before the switch that removes ttyd and before a
  dashboard restart, check `systemd-cgls --user-unit flakelab-ttyd.service` and
  `--user-unit flakelab-web.service` for a `tmux` server; either service can hold one.
- [x] R2.2 The `web-no-terminal` graph walk passed on a `.drv` it could not read (reproduced on a
      synthetic graph with a missing input): `cat` reads the frontier, a read error fails the
      check, and only grep's no-match status is accepted.
- [x] R2.3 The spec said authenticated valid JSON gets `404` on `POST /api/terminal`; the body is
      parsed before the route, so JSON that is no object gets `400` (reproduced with `[]`, `[{}]`,
      `1`, a string, `null` and `true`). The spec was wrong and now says so; `test-web` holds it.
