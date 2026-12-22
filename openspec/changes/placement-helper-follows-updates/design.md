# Design

## Context

- `nix/home/packages.nix` sets `TYCSWAP_PLACEMENT_BROKER` in the login environment to the store
  path of `flakelab-questions`; `nix/scripts.nix` gives the sessions command the same store path
  where the caller has none (`${TYCSWAP_PLACEMENT_BROKER:-…}`), which the dashboard's service
  needs. `files/scripts/claude-sessions` (`start_session`) hands the value to a Claude window and,
  for a detached one, sets `TYCSWAP_NO_PROMPT=1`.
- tycswap reads the variable in `tycswap start` and in the session it starts; the Claude process
  inherits it from the launcher.
- An environment value lives as long as its process. Measured 2026-12-22: a session from 00:24
  named a helper path of an earlier generation after two updates; the sessions command handed it
  to each lane.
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

- `tycswap start` typed directly in a session from before this change, also in a new shell
  there: `hm-session-vars.sh` returns early where `__HM_SESS_VARS_SOURCED` is inherited. It keeps
  the old value until the session restarts.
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
   every `claude` call runs it, so it is the one place that reaches a session from before this
   change. It replaces a value of the form `/nix/store/<hash>-flakelab-questions/bin/flakelab-questions`
   with the folder's entry and exports it, so that tycswap and the Claude process get it. A lane's
   `claude` is the launcher too, so the value the sessions command hands on is corrected there.
4. **The launcher hands the folder's entry, not its own generation's store path.** The value lives
   on in the Claude session, which outlasts later updates.
5. **Only a helper in the store is replaced.** No value stays none, since a caller without the
   variable asks at the terminal, and another program stays, since a test or a caller may bring
   its own helper.

## Risks / Trade-offs

- [The folder's link is missing between two activation steps] → tycswap finds no helper at that
  path for that one start; what tycswap does then is its own rule and unchanged by this.
- [A helper in the store that the caller chose on purpose] → it is replaced by the installed one;
  nothing in the repository sets one.
