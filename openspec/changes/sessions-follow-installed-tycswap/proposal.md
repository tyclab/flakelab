# Proposal

## Why

A session keeps the tycswap of the moment it started. The sessions command puts tycswap's store
path on the PATH it hands to every window, and the tmux server keeps that PATH. After
`flakelab update` installs a newer tycswap, a session that was already running, and every window
opened in the running tmux server without the sessions command, still resolve the old binary: for
`tycswap` typed there, and for every `claude` call, because the start launcher finds `tycswap`
through PATH. The session hooks run the installed tycswap, so one account store is then read and
written by two versions. Measured on a WSL workstation: five releases after the tmux server
started, a new window still ran the launcher's `tycswap start` from the old release.

## What Changes

- The start launcher runs the tycswap that the flake installed with it, by its path and not
  through PATH, as the session hooks already do. So every `claude` call uses the installed
  tycswap right after an update, in any session, old or new.
- The sessions command hands its windows, and the tmux server it starts, a PATH that names
  tycswap through a folder which follows updates, where it named the store path until now. A
  session started after this change resolves `tycswap` to the installed version after every later
  update, without a restart. What the caller's own PATH names stays behind that folder, also an
  old store path of tycswap where the caller is a session from before this change.
- `.zshenv` puts the same folder before the PATH a zsh inherits. So a new zsh finds the
  installed tycswap in a session or on a tmux server from before an update. Claude Code's shell
  tool does not: every call sets the PATH recorded at its session's start after `.zshenv` ran.
- flakelab's dashboard (`flakelab-web`) runs tycswap through the folder, where it kept the store
  path of its start. Measured on the same workstation: a dashboard that ran since before five
  tycswap releases read the account list and switched with the old one, and `flakelab doctor`
  reported nothing, because it compares the dashboard's own code only.
- `flakelab doctor` checks with the installed tycswap, where it ran the one on the caller's PATH,
  and warns where that is another one.

## Capabilities

### New Capabilities

- `tycswap-in-sessions`: which tycswap a session's `claude` and `tycswap` calls, the dashboard and
  the doctor run.

### Modified Capabilities

None.

## Impact

- `files/scripts/claude-start-launcher`, `files/scripts/lib/claude-model-picker.py`,
  `nix/home/claude.nix`, `nix/home/tycswap.nix` (the folder and `.zshenv`), `nix/scripts.nix` (the
  wrappers of the sessions command, the dashboard and the doctor), `nix/cli.nix` and
  `files/scripts/nix-doctor`, their suites and checks, `CHANGELOG.md`, `known-issues.md`, the docs
  that describe the launcher and the wrapper's PATH.
- Stays old until it ends, each from before this change: `tycswap` typed in a shell that already
  runs, in a shell that is not zsh in a running session, or in the shell tool of a running Claude
  Code session; what a tmux server or Codex's shared server starts without a zsh; the dashboard.
- Not changed: the sessions command that the dashboard runs, which is its own generation's until it
  restarts (`flakelab doctor` reports a dashboard that runs older code); tycswap's own dashboard
  service, which activation restarts when its tycswap changes; the wrappers that run anew each time
  (the wake after an auto-switch tick, the clone step); the hooks.
