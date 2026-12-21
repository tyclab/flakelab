# Design

## Context

Read from the pinned 0.1.17 payloads (`resources/app.asar`, `resources/server.asar` of
`t3codeWindows`; the Linux `t3` is the same server):

- `managedPolicyPath`: win32 `C:\Program Files\T3Code\policy.json`, other platforms
  `/etc/t3code/policy.json`. Windows also reads `HKLM\SOFTWARE\Policies\T3Tools\T3Code`, and a
  registry policy beside a policy file is refused.
- `ManagedPolicyDocument` is decoded with `onExcessProperty: "error"`: `schemaVersion` literal 1,
  `organization` a non-blank string, optional `supportUrl`, `settings`, `limits`. Within
  `limits`: `telemetry` boolean and `updates = { mode: "auto" | "off", feedUrl?, allowNightly? }`
  among others. An unreadable or invalid policy stops the app ("It will not start until an
  administrator fixes this").
- `limits.telemetry === false` turns off the server's analytics (`AnalyticsService`, host
  `ingest.t3.codes`), the server's relay tracing (`relayLayer`, `allowedFor`) and the desktop main
  process's relay tracing (`installRelayTelemetryEnabled`). `updates.mode = "off"` turns the
  desktop's auto-update off (`resolveUpdatePolicy`).
- The Windows app's WSL backend runs the Linux server inside the distro (`wsl.exe -d <distro>`);
  it forwards `T3CODE_TELEMETRY_ENABLED` among its environment (`WSL_FORWARDED_ENV_NAMES`) but not
  the Windows policy, so that server reads the distro's `/etc/t3code/policy.json`.
- `flakelab update` runs `flakelab t3code-windows` after every switch on the wsl target and turns
  its non-zero exit into a warning; `flakelab doctor` runs it with `--dry-run`.

## Goals / Non-Goals

**Goals:**

- Every start of the pinned app, and every T3 Code server in the distro, reads the policy.
- The UAC prompt appears only when the policy file must change and a person is at the terminal.

**Non-Goals:**

- Removing the launcher's and the shells' variables: they still cover a box whose policy was not
  written yet.

## Decisions

1. **One Nix file defines the document** (`nix/t3code-policy.nix`, a `pkgs.writeText` of
   `builtins.toJSON`). NixOS links it as `/etc/t3code/policy.json`, and the Windows wrapper passes
   the same store path as `FLAKELAB_T3CODE_POLICY` ('' while the Windows app is off, like
   `FLAKELAB_T3CODE_WINDOWS_PACKAGE`). Same derivation on both sides, so `checks.t3code-options`
   compares store paths and holds the parsed document to the schema's keys at evaluation, for
   telemetry on and off. Alternative: build the JSON again in the Python script from
   `FLAKELAB_T3CODE_TELEMETRY` — two definitions that could drift.
2. **`/etc` when either option is on**, not only `installT3Code`: the Windows app's WSL backend
   reads the distro's policy (Context). `environment.etc` in `nix/configuration.nix`, shared by
   both targets.
3. **The policy step runs after the app sync** in the same locked run and the same ownership
   record (`policy: {sha256}`), so a declined prompt never blocks the app. It runs only when the
   app step returned 0 or in a dry run: an unreachable Windows profile, a running app or a refused
   file stop before it, and the record stays for a retry. The app step carries the `policy` entry
   through its own writes and clears the record only once no policy entry is left.
4. **Compare first, elevate rarely.** The file is read without rights (Program Files is readable
   by users). Equal bytes: nothing to do and no prompt, whoever wrote it. Absent, or holding the
   recorded digest: write. Anything else: refuse (on) or keep and forget (off).
5. **One elevated PowerShell step** (`files/scripts/t3code-windows-policy.ps1`): run from a copy
   in `%LOCALAPPDATA%\Temp`, as the shortcut script is, it starts itself again with
   `Start-Process -Verb RunAs -Wait -PassThru` and returns that process's exit code; the elevated
   copy creates the folder and `Copy-Item`s a staged file (also in `%LOCALAPPDATA%\Temp`, so the
   document never passes a command line and no BOM or encoding is added), or removes the file and
   the folder once empty. The script then reads the file again: the result counts, not the exit
   code. Before the prompt the record notes the digest to come (`pending`), as the app files do,
   so a run killed after the write still owns it.
6. **Prompt gate = `lib/prompt.zsh`'s `prompt_tty`**: stdin and stderr are terminals, `TERM` is
   not `dumb`, `FLAKELAB_NO_PROMPT` is empty and no agent-shell marker (`CLAUDECODE`,
   `CODEX_THREAD_ID`, `ANTIGRAVITY_CONVERSATION_ID`) is set. Otherwise the run prints what it
   would do to the policy and exits 1. Alternative: only `FLAKELAB_NO_PROMPT`, as first briefed —
   then `flakelab update` from an agent or a timer would open a UAC prompt nobody may be there to
   answer.
7. **The elevated step gets five minutes** instead of the sync's 30 s per Windows command; past
   that the run reports the policy as not written.
8. **Tests** extend `test-nix-t3code-windows`: the stub PowerShell copies or removes as the
   elevated step would (or exits 1 for a declined prompt), and the stub `wslpath` maps `C:\` into
   the test tree. Runs that may prompt use a pty for stdin and stderr. The existing cases start
   with a matching policy that flakelab did not write, so they never prompt and keep their
   output. Under `pwsh` (in the suite's check), the `.ps1`'s elevated part writes and removes in
   a temporary folder.

## Risks / Trade-offs

- [An agent's `flakelab update` warns until someone runs `flakelab t3code-windows` at a terminal]
  → The warning names that command; the launcher keeps telemetry off for Start menu starts.
- [An invalid policy stops T3 Code from starting] → The document is checked against the schema's
  keys at evaluation, and written byte for byte from the store.
- [A prompt left unanswered past five minutes] → The run reports the policy as not written; a
  later yes to a write finds the staged file gone and writes nothing; to a removal it removes
  the file, which the next run, comparing again, finds gone and forgets.

## Migration Plan

Boxes pick the policy up at their next `flakelab update`: `/etc` at the switch; on Windows the
update's own `flakelab t3code-windows`, at a terminal, asks once. Rollback: a generation without
this change leaves `C:\Program Files\T3Code\policy.json` in place; turning the Windows app off
under this change removes it.
