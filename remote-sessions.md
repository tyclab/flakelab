# Remote sessions

How to keep an agent session (Claude Code, Codex, agy) running on this box and reach
it from another window, another machine or a phone.

| Need                              | Answer                                                                                                               |
| --------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| a session outlives its terminal   | `flakelab sessions --start <tool> [dir]`: a window of the `agents` tmux session, or a Herdr terminal on a Herdr host |
| a flaky link, a changing address  | mosh over SSH (`flakelab.mosh.enable` on the VM)                                                                     |
| a box without a public address    | the WireGuard tunnel                                                                                                 |
| know that a session waits for you | the question tool or `flakelab notify`, below                                                                        |
| logins and sessions in a browser  | `flakelab web`, below                                                                                                |

## Sessions

A box hosts sessions in tmux, or in Herdr with `sessionsBackend = "herdr"`.
`flakelab sessions --help` lists the commands that work on its host. The daily
ones, on either:

```bash
flakelab sessions                       # the running sessions
flakelab sessions --start claude ~/git/project
flakelab sessions --attach <id|window>  # join one
flakelab sessions --save                # before a restart
flakelab sessions --open                # afterwards
```

- On tmux, the server keeps the environment of the shell that started it, and
  every later window inherits it. A server started from a shell without
  `secrets.env` or the SSH agent lacks them until it is restarted.
- Sessions started with the plain aliases (`c`, `cc`, `codex`) run without tmux
  and end with their terminal.
- With a state root, `flakelab sessions --recent` also lists sessions another
  box synced; continue one after `flakelab backup --state-only`.

## Reaching the box

- VM: `flakelab.mosh.enable` adds a mosh server beside sshd (UDP 60000 to 61000).
- WSL: `files/config/windows/enable-openssh-host.ps1` turns on OpenSSH Server on
  the Windows host, port 22 from the WireGuard subnet only, keys only, with the
  login landing in a Windows shell. Nothing is opened inside the distro.
  `flakelab doctor` and `flakelab update` report a host whose `sshd_config`
  still accepts passwords, with the command that runs the script again elevated.

## Questions and notifications

`flakelab.questions.enable = true;` sends an agent's question to Home Assistant
(the `flakelab_questions` integration from hatyc), which pushes it to the phone
and the watch. The first answer wins. How it is asked depends on the client:

- **Claude Code** asks with its own AskUserQuestion dialog: up to four decisions
  as tabs, each shown whole. A PermissionRequest hook in `settings.json`
  (`flakelab-questions --hook`) sends each one to the inbox while the dialog is
  open. Answers to all of them on the phone answer the dialog; an answer in the
  terminal takes the pushes down. A phone answer to only some of them does not
  count. `flakelab notify` sends no second push for such a dialog.
- **Codex** asks with the `ask_question` tool of the `flakelab-questions`
  server and shows it as a terminal dialog as well. Claude Code has the tool
  too, for a session without a terminal dialog (`claude -p`); its dialog there
  shows three lines of a question.
- **agy** asks with its own `ask_question` dialog, which shows a question whole
  in the terminal. It does not reach the inbox, the phone push or the watch:
  agy has no hook beside an open dialog. With `flakelab.agy.remoteControl = true;`
  an agy lane of `flakelab sessions` has agy's Remote Control on (on tmux only
  a lane started without a first prompt), and a question or an approval prompt
  is answered at antigravity.google.com on another device, or in the terminal,
  whichever comes first. The
  `flakelab-questions` tool stays in agy's plugin (`ask_question` marked eager,
  registered as `mcp_flakelab_questions_ask_question`) for `agy -p`; agy shows no
  terminal dialog for it (`known-issues.md`).

- An answer is not an approval grant; tool permissions keep their own dialogs,
  agy's for MCP tools with `agy.approvals` aside (below).
- A push expires after 25 minutes without an answer. An expired or cancelled
  `ask_question` call returns no answer; Claude Code's own dialog stays open in
  the terminal.
- The webhook address (`NOTIFY_WEBHOOK_URL`) is a credential: it is read from
  the secrets at use time and never appears on a command line or in output.
  Keep `sopsKeyFiles.NOTIFY_WEBHOOK_URL = null;` so it stays out of the shell's
  environment.
- A running client keeps the server it started with: start a new client to load
  a newly deployed one.

With `flakelab.questions.nativeDialogs = true;`, interactive Claude and agy
skip the extra question server. Claude's phone hook and Codex keep working.
Use the `claude` and `agy` launchers on PATH for print mode. The former adds
`--mcp-config` unless `--bare` or `--strict-mcp-config` selects a minimal setup.
With `agy.enable`, the latter adds and trusts only the exact store workspace containing the
`flprint_questions` MCP plugin for `-p`, `--print` or `--prompt`. Invoking the
vendor binaries directly skips these additions. Claude also skips injection
for a private `CLAUDE_CONFIG_DIR` or simple mode. An agy `--settings` override
that replaces permissions must provide its own question grant.

`flakelab.agy.approvals = true;` (with `questions.enable`) does the same for an
MCP tool agy would ask about in its terminal: before agy prompts, the call
becomes a push with its arguments and **Allow once** and **Deny**. Allow once
runs it, Deny refuses it, and any other reply refuses it and is handed to the
agent. agy shows no prompt while the push is open; after 25 minutes without an
answer, or without a reachable inbox, it asks in the terminal as before. A tool
an allow rule covers never asks, and shell commands keep agy's own prompt:
allow the routine ones with `agy.permissions.allow`. A running agy keeps the
hooks it started with.

`flakelab notify` sends a plain push to an ntfy topic (`NTFY_URL`, `NTFY_TOKEN`)
or a JSON webhook when a session waits; `--dry-run` shows the request. A hook
run never fails its caller. With `flakelab.notify.enable`, Claude Code's
Notification hook calls it; agy's Stop hook does too once a turn has fully
ended, where the flakelab agy plugin is installed (`agy.instructions`,
`questions.enable` or `agy.enable`); Codex calls it from the `notify` hook you set in its
`config.toml`.

## The browser dashboard

`flakelab web` serves the logins, the running sessions, a switch button and a
form that starts a session as `flakelab sessions --start` does.

- It binds to 127.0.0.1:8321 unless told otherwise and refuses to bind to every
  interface. For a phone, name the box's WireGuard address in
  `flakelab.web.bind`. Keep it on the tunnel.
- The page, its logo and `/api/health` load without a token. Every other API
  call needs the token in `~/.local/state/flakelab/web/token`
  (`flakelab web --print-token` shows it, `--rotate-token` replaces it; a
  running server follows at once).
- The page has no terminal: join a session with `flakelab sessions --attach`
  in a terminal on the box or over SSH.
- Activation never restarts `flakelab-web.service`; `flakelab doctor` says when
  it runs a previous generation's code. A tmux server the page's start button
  began lives in the unit's cgroup and ends when the unit stops, so look at
  `systemd-cgls --user-unit flakelab-web.service` before a restart.

```nix
flakelab.web = {
  enable = true;
  bind   = "10.66.0.2";   # this box's WireGuard address
  port   = 8321;
};
```
