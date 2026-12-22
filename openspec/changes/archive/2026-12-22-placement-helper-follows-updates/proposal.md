# Proposal

## Why

A session keeps the question helper of the moment it started. `TYCSWAP_PLACEMENT_BROKER` names
the helper (`flakelab-questions`) that tycswap asks a start's one-time question through, and both
the login environment and the sessions command set it to the helper's store path. A running
process keeps its environment, and the sessions command hands the caller's value on to every
window. So after `flakelab update` a session from before it, and every lane it opens, still asks
through the helper of its start. This is the fault of `sessions-follow-installed-tycswap`, one
variable further; that change's review named it. It shows at the first update that changes the
helper. On the WSL workstation it was read on, every generation from 2026-12-19 to 2026-12-22
installed the same helper, so no session there asked through an earlier one in those days. The
garbage collector keeps such a path while a process names it (`nix-store --gc --print-roots`
lists it), so nothing fails then; the helper is only old.

## What Changes

- The helper gets a folder beside tycswap's, `~/.local/share/flakelab/questions/bin`, whose one
  entry is a link that every update moves to the installed helper.
- The login environment and the sessions command name the helper through that folder, where they
  named the store path. A session started after this change asks through the installed helper
  after every later update, without a restart.
- The `claude` start launcher hands tycswap the folder's entry where the caller's value names a
  `flakelab-questions` in the store, which is an earlier generation's. So every `claude` call is
  right at once in a session from before this change, and so is the `claude` of a lane it opens.
  No value, and a value that names another program, pass as they are.
- `.zshenv` does the same replacement, so a new zsh in such a session, or in a window of a tmux
  server from before this change, names the folder's entry too.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `tycswap-in-sessions`: one requirement added, for the question helper of a start.

## Impact

- `nix/mcp-clients.nix` (the entry's path), `nix/home` (the folder's entry, the login
  environment, `.zshenv`), `nix/scripts.nix` (the sessions command's wrapper),
  `files/scripts/claude-start-launcher` with its rendering in `nix/home/claude.nix`,
  `files/scripts/lib/placement-helper.sh` (the replacement, for both), their suites and
  flake checks, `CHANGELOG.md`, `known-issues.md`, `docs/agents/cli-development.md`.
- Stays old, each from before this change: `tycswap start` typed directly in a shell that already
  runs, or in a shell that is not zsh in a session or on a tmux or Codex server (home-manager's
  session variables are read once per session), until the session or the server restarts; and a
  question that tycswap asks from inside a Claude Code session that already runs, which reads
  that process's value, until that session restarts.
- Not changed: the helper as MCP server and as hook, which the Claude, Codex and agy settings name
  by store path and every update renders anew; what the helper does.
