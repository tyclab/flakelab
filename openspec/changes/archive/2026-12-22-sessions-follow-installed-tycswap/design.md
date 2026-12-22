# Design

## Context

See proposal.md for the motivation. Today:

- `nix/scripts.nix` builds the sessions wrapper with `${pkgs.tycswap}/bin` on its PATH. The
  sessions script calls no tycswap itself; `new_window` hands the wrapper's PATH to each window
  (`-e PATH=...`), because the tmux server may have been started by a service with a short PATH
  (commit b662be90f), and a server started by the wrapper inherits it. The same PATH reaches a
  tool that `--here` or `--resume` runs in the caller's terminal, and Codex's shared server where
  the sessions command is what starts it (`lib/codex_threads.py` `connect_or_start`). The wrapper
  appends the caller's PATH after its own entries.
- `files/scripts/claude-start-launcher` is rendered into a stable folder that is first on the
  session PATH and is rendered anew by every update. It tests `command -v tycswap` and runs
  `exec tycswap start ...`; its model picker runs `tycswap start --next show`. All three go
  through PATH.
- The hooks in the Claude settings name tycswap by its store path and are rendered anew by every
  update, so they always run the installed one.
- `.zshenv` is rendered by every update and read by every zsh that starts, also in an old session.
  It already puts the launcher's folder first. Claude Code's shell tool reads it too and then sets
  the PATH recorded at its session's start (`~/.claude/shell-snapshots/`), so `.zshenv` does not
  reach it (verification, 2026-12-22).
- The dashboard's wrapper names tycswap by its store path, and activation never restarts the
  dashboard. The doctor compares the path of the dashboard's `web.py`, which an update that moves
  tycswap alone does not change.
- The doctor finds tycswap through the caller's PATH.
- tycswap's package holds one program, `tycswap`.

## Goals / Non-Goals

**Goals:**

- A `claude` call runs the installed tycswap right after an update, whatever the session's PATH.
- A session started after this change follows later updates for `tycswap` typed in it, and so does
  every new zsh in an older session.
- The dashboard follows updates without a restart.
- The doctor checks with the installed tycswap and names a caller's older one.

**Non-Goals:**

- Changing the PATH of processes that already run: a shell, a tmux server, Codex's shared server, a
  dashboard from before this change, and the PATH a Claude Code session recorded for its shell
  tool. They follow once they restart.
- The sessions command of flakelab's dashboard service (`flakelab-web`). Activation does not restart
  that service on purpose, and until it restarts it starts sessions with the sessions wrapper of its
  own generation. tycswap's own dashboard (`flakelab-tycswap-app`) names a store path, and
  activation restarts it when that changes.
- The pinned PATH of wrappers that run anew each time.
- The placement broker, whose store path an old session hands on (`TYCSWAP_PLACEMENT_BROKER`).

## Decisions

1. **The launcher gets tycswap's path at render time.** The placeholder that is `true` or `false`
   today carries the installed program's path, or nothing where tycswap is not installed. The
   launcher tests and runs that path; the model picker gets it from the launcher and runs it for
   the next-start read. Alternative: a stable symlink also for the launcher; rejected, the
   launcher is itself rendered by every update, so the direct path is as fresh and has one
   moving part less. This is what the hooks do.
2. **A folder under the home that holds one entry, `tycswap`, linked to the installed program,**
   rendered by the same generation that installs tycswap, beside the launcher folders
   (`~/.local/share/flakelab/...`). The sessions wrapper puts this folder on its PATH where the
   store path stood, at the same position. The caller's entries behind it stay as they are, also an
   old store path of tycswap: the folder is found first. Alternatives: the user's profile folder;
   rejected, it holds every installed program and would change which `claude`, `git` and others a
   window finds. Dropping tycswap from the window's PATH; rejected, a window started from a service
   would find no `tycswap`.
3. **Nothing rewrites a running tmux server's environment.** A step of the update that edits the
   server's PATH would be a second mechanism for a state that ends with the server.
4. **`.zshenv` puts the folder before the inherited PATH, behind the launcher's folder.** This
   reaches the shells an old session or tmux server still starts. A shell that already runs and one
   that is not zsh do not read it.
5. **The dashboard gets the folder's entry instead of the store path.** Where tycswap is not
   installed it keeps the package's path. Alternative: the doctor compares the running dashboard's
   tycswap with the installed one; rejected, it would report what then needs a restart by hand.
6. **The doctor's wrapper names the installed tycswap by its store path, and the `flakelab` wrapper
   hands over what the caller's PATH resolves.** The doctor's own wrapper runs behind the router,
   a zsh, whose `.zshenv` has already put the folder first (decision 4); the caller's PATH is
   intact only in the `flakelab` wrapper. The doctor compares the two as resolved paths, so the
   folder's link and the profile's count as the installed one.

## Risks / Trade-offs

- [The folder's link is missing or dangling, for example between two activation steps] → the
  launcher does not depend on it (decision 1); a window then finds the `tycswap` of the caller's
  PATH, or none, and the dashboard's account list and switch fail, until the activation is done,
  as for any other managed file.
- [A shell from before this change, or one that is not zsh in a session from before it] → `tycswap`
  typed in it stays old; the doctor warns there, and `known-issues.md` names it.
- [`Preserve per-command pinned PATHs` in AGENTS.md] → the wrapper's other pinned tools stay.
  tycswap is the exception on purpose: it writes a store that newer versions also write.
