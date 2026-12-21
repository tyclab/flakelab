# web-dashboard Specification

## Purpose

Defines the simplified `flakelab web` dashboard and systemd unit surface after removing the `ttyd`
browser terminal, its cookie-session proxy, and its Nix options.

## Requirements

### Requirement: Browser terminal unit, package, and Nix options are absent

`flakelab` SHALL NOT declare `flakelab.web.terminal` or `flakelab.web.tmuxSession`, SHALL NOT
generate `flakelab-ttyd.service`, and SHALL NOT depend on `pkgs.ttyd` in the realized closure of
either the WSL (`default`) or headless VM (`proxmox-vm`) target when `flakelab.web.enable = true`.

#### Scenario: Evaluating and checking realized closures without terminal options

- **WHEN** `default` and `proxmox-vm` outputs are evaluated with `flakelab.web.enable = true`
- **THEN** `flakelab-web.service` is generated without `--terminal-socket`, `flakelab-ttyd.service`
  is absent, and the derivation graph each closure comes from holds no `ttyd` derivation; a `.drv`
  of that graph that cannot be read fails the check

#### Scenario: Legacy terminal options fail Nix evaluation

- **WHEN** an overlay assigns `web.terminal = true`, `web.terminal = false`, or `web.tmuxSession`
  against this generation
- **THEN** Nix evaluation fails explicitly on the removed option names

### Requirement: Removed terminal routes, cookies, and socket flags are rejected cleanly

`flakelab web` SHALL NOT accept `--terminal-socket`, SHALL ignore legacy
`FLAKELAB_WEB_TERMINAL_SOCKET`, SHALL NOT issue `flakelab_terminal` cookies, and SHALL enforce
Host -> bearer-auth -> JSON body -> routing rejection on removed terminal paths without auth
regressions.

#### Scenario: Negative route matrix matches Host, auth, and routing order

- **WHEN** requests arrive for invalid `Host` (`421`), `/terminal` or `/terminal/*` including WS
  upgrade, query params, and stale cookies (`404`, no `101`, no `Set-Cookie`), unauthenticated
  `POST /api/terminal` or old cookie alone (`401`), or authenticated `POST /api/terminal` with a
  JSON object body (`404`) vs a malformed body or valid JSON that is no object, such as an array, a
  number, a string or `null` (`400`), because the body is parsed before the route
- **THEN** every request returns its exact status code with zero proxying or cookie issuance

#### Scenario: Launching flakelab web with removed CLI flag or legacy env

- **WHEN** `files/scripts/web` runs with `--terminal-socket` or with legacy
  `FLAKELAB_WEB_TERMINAL_SOCKET` set
- **THEN** `--terminal-socket` exits non-zero on argument parsing and the legacy environment
  variable enables no terminal listener or proxy

### Requirement: Dashboard root, agents explorer, account actions, and token rotation remain intact

`flakelab web` SHALL continue serving `GET /`, `GET /agents` (`/agents.html`, `/agents.js`),
`GET /api/health`, and configured `/logo` without bearer auth, and `GET /api/state` (omitting
`"terminal"`), `GET /api/agents`, login switching, restricted `tmux` session launch, and
`flakelab web --rotate-token` behind bearer auth on loopback or a single configured interface.

#### Scenario: Authenticated dashboard operations succeed without browser terminal

- **WHEN** an authenticated client queries `/api/state`, `/api/agents`, triggers a switch, launches
  a validated session, and rotates the token via CLI
- **THEN** all retained routes work, the UI shows no Terminal link, rejected launch args and switch
  refusals behave as before, and previous bearer tokens are rejected immediately after rotation

#### Scenario: The restart hint names the cgroup check

- **WHEN** `flakelab doctor` finds `flakelab-web.service` running a previous generation's code
- **THEN** it names `systemd-cgls --user-unit flakelab-web.service` before
  `systemctl --user restart flakelab-web.service`, because a `tmux` server the dashboard started
  lives in that unit's cgroup and ends with the restart
