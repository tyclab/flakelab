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

## Capabilities

### New Capabilities

- `tycswap-in-sessions`: which tycswap a session's `claude` and `tycswap` calls run.

### Modified Capabilities

None.

## Impact

- `files/scripts/claude-start-launcher`, `files/scripts/lib/claude-model-picker.py`,
  `nix/home/claude.nix`, `nix/home/tycswap.nix` (the folder), `nix/scripts.nix` (the sessions
  wrapper), their suites and checks, `CHANGELOG.md`, `known-issues.md`, the docs that describe the
  launcher and the wrapper's PATH.
- Not changed: sessions that run when this change is installed keep their PATH, so `tycswap`
  typed in them stays the old one until they restart (their `claude` calls are right at once); a
  tmux server that runs keeps its PATH for windows opened without the sessions command; flakelab's
  dashboard service (`flakelab-web`), which activation never restarts and `flakelab doctor`
  reports: it runs the tycswap and the sessions command of its own generation until it restarts;
  tycswap's own dashboard service, which activation restarts when its tycswap changes; the wrappers
  that run anew each time (the wake after an auto-switch tick, the clone step); the hooks.
