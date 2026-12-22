# Design

## Context

- `nix/home/packages.nix` sets `TYCSWAP_PLACEMENT_BROKER` in the login environment to the store
  path of `flakelab-questions`; `nix/scripts.nix` gives the sessions command the same store path
  where the caller has none (`${TYCSWAP_PLACEMENT_BROKER:-…}`), which the dashboard's service
  needs. `files/scripts/claude-sessions` (`start_session`) hands the value to a Claude window and,
  for a detached one, sets `TYCSWAP_NO_PROMPT=1`.
- tycswap reads the variable in `tycswap start` and in the session it starts; the Claude process
  inherits it from the launcher.
- An environment value lives as long as its process, and the sessions command hands it to each
  lane. Read 2026-12-22: a session from 00:24 still named the helper by the store path of its
  start after several updates. That path was the installed helper's too, since the helper had not
  changed since 2026-12-19; so the fault had no effect there yet.
- `nix-store --gc --print-roots` lists such a path as a root while a process names it, so the
  garbage collector does not remove it under a running session.
- `sessions-follow-installed-tycswap` solved the same for tycswap itself: the launcher runs the
  installed tycswap, and `~/.local/share/flakelab/tycswap/bin` holds a link that follows updates.

## Goals / Non-Goals

**Goals:**

- A start's question goes through the installed helper: at once for every `claude` call, also in
  a session from before this change and in a lane it opens, and after every later update for a
  session started after this change.

**Non-Goals:**

- `tycswap start` typed directly in a shell that already runs, or in a shell that is not zsh in a
  session or on a tmux or Codex server from before this change: `hm-session-vars.sh` returns
  early where `__HM_SESS_VARS_SOURCED` is inherited, so a new login shell does not read the new
  value. It keeps the old value until the session or the server restarts.
- A Claude Code session that already runs: a question tycswap asks from inside it reads that
  process's value (tycswap `internal/cli/sessionask_linux.go`).
- A doctor finding for an old value.
- The helper as MCP server or as hook, which settings files name by store path.

## Decisions

1. **A folder with one link, as for tycswap.** `~/.local/share/flakelab/questions/bin/flakelab-questions`,
   rendered by home-manager where tycswap is installed and the questions are on. The variable then
   holds a path that stays right across updates, which a store path cannot.
2. **The login environment and the sessions command name the folder's entry.** The sessions
   command keeps giving it only where the caller has none.
3. **The launcher corrects an earlier generation's value.** It is rendered by every update and
   every `claude` call runs it, so it reaches every `claude` call in a session from before this
   change. It replaces a value of the form `/nix/store/<hash>-flakelab-questions/bin/flakelab-questions`
   with the folder's entry and exports it, so that tycswap and the Claude process get it. A lane's
   `claude` is the launcher too, so the value the sessions command hands on is corrected there.
4. **The launcher hands the folder's entry, not its own generation's store path.** The value lives
   on in the Claude session, which outlasts later updates.
5. **Only a helper in the store is replaced.** No value stays none: tycswap asks at a terminal
   with or without a helper, and without a terminal and a helper it refuses the start, which a
   caller may want. Another program stays, since a test or a caller may bring its own helper.
6. **`.zshenv` does the same replacement.** Every update renders it and every zsh that starts
   reads it, also in a session and on a tmux server from before this change, as for tycswap's
   folder on PATH. It reaches a `tycswap start` typed in a new shell there, which the launcher
   does not see.

## Risks / Trade-offs

- [The folder's link is missing: between two activation steps, after a failed home activation at
  the first rollout, after a rollback to a generation from before this change, or after the
  questions or tycswap are turned off while a session runs] → a start without a terminal that
  needs an answer is refused ("could not start the placement broker"), as without a helper; a
  start at a terminal asks there. A session restart clears it. A store path stayed runnable in
  these cases, since the running process kept it from the garbage collector.
- [A helper in the store that the caller chose on purpose] → it is replaced by the installed one;
  nothing in the repository sets one.
