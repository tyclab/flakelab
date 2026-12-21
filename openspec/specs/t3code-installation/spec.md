# t3code-installation Specification

## Purpose

Defines declarative, pinned installation of T3 Code (`t3` Linux x64 CLI runtime and extracted
Windows x64 desktop build on WSL hosts) with telemetry and auto-update disabled by default and clean
isolation from `flakelab sessions` and `tycswap`.

## Requirements

### Requirement: Pinned T3 Code Linux runtime installs and runs cleanly on NixOS when opted in

When `flakelab.installT3Code = true`, `flakelab` SHALL install the pinned upstream Linux x64
runtime (`t3-<version>-linux-x64.tar.gz`, `v0.1.17+`) under `$out/libexec/t3code` with
`$out/bin/t3`, passing offline isolated-HOME version, loopback serve, and PTY checks without host
Node downloads. When `t3codeTelemetry = false` (default), `T3CODE_TELEMETRY_ENABLED=false` SHALL
export in `home.sessionVariables` and `programs.zsh.envExtra` (`nix/home/t3code.nix`); when `true`,
neither SHALL set it.

#### Scenario: Enabling installT3Code provides working t3 CLI and disables telemetry

- **WHEN** a host enables `flakelab.installT3Code = true` with default `t3codeTelemetry = false`
- **THEN** `t3 --version`, isolated loopback `t3 serve` readiness, and a PTY check succeed from the
  Nix store, `T3CODE_TELEMETRY_ENABLED=false` is set in both login and non-login zsh shells,
  `flakelab doctor` warns if a user-installed `~/.local/bin/t3` shadows it, and no `t3 serve`
  daemon is auto-started

#### Scenario: Default configuration keeps T3 Code out of system closures

- **WHEN** `installT3Code = false` and `installT3CodeWindowsApp = false`
- **THEN** neither `t3code` nor `t3codeWindows` appears in any realized system closure or wrapper

### Requirement: Windows desktop build extracts the real x64 payload and launches with scoped policy

On WSL with `flakelab.installT3CodeWindowsApp = true`, `t3codeWindows` SHALL fetch
`T3-Code-<version>-x64.exe` and reproducibly extract its validated x64 7z payload at build time
without executing NSIS. `flakelab t3code-windows` SHALL stream-sync it into
`%LOCALAPPDATA%\Programs\t3code-flakelab` with a tracked Start Menu launcher wrapper setting
`T3CODE_TELEMETRY_ENABLED=false` (unless opted in) and `T3CODE_DISABLE_AUTO_UPDATE=true` before
Electron starts.

#### Scenario: Syncing T3 Code Windows app from WSL is idempotent and does not auto-start

- **WHEN** `flakelab t3code-windows` runs with `installT3CodeWindowsApp = true` and a reachable
  Windows profile
- **THEN** the extracted x64 application tree installs cleanly via streaming copy under
  `%LOCALAPPDATA%\Programs\t3code-flakelab`, the Start Menu shortcut invokes the tracked scoped
  launcher wrapper without setting global Windows env vars, `--dry-run` exits 0 with fast manifest
  checking, and T3 Code is not auto-started

### Requirement: Windows T3 Code sync handles drift, disable cleanup, errors, and non-WSL rejection

`flakelab t3code-windows` SHALL integrate with `flakelab update` and `flakelab doctor`, SHALL guard
unconfigured checkout invocations against interpreting a missing env var as uninstall permission,
SHALL clean up only manifest-owned files on `true -> false` transitions (preserving user data and
any pre-existing unowned files, retrying cleanly after locked files or unreachable mounts), and
`nix/home/t3code.nix` SHALL assert `target == "wsl"` when `installT3CodeWindowsApp = true`.

#### Scenario: Turning installT3CodeWindowsApp off cleans up owned artifacts safely

- **WHEN** `installT3CodeWindowsApp` changes from `true` to `false` and `flakelab t3code-windows`
  runs with a reachable Windows profile
- **THEN** only manifest-owned files under `%LOCALAPPDATA%\Programs\t3code-flakelab` and the Start
  Menu shortcut/wrapper whose content matches the recorded digest are removed, user data, edited
  copies and unowned files remain untouched, and the manifest is cleared only after removal succeeds

#### Scenario: Unreachable mount, locked executable, or non-WSL target fails safely

- **WHEN** the Windows mount or an AppData folder is unreachable, the package tree cannot be read,
  `T3 Code (Beta).exe` is locked, or `proxmox-vm` sets `installT3CodeWindowsApp = true`
- **THEN** `flakelab t3code-windows` exits non-zero keeping the manifest intact for retry, and
  `proxmox-vm` fails Nix evaluation via module assertion

### Requirement: Windows T3 Code sync touches only what it wrote, one run at a time

`flakelab t3code-windows` SHALL remove a manifest-owned file only while it holds the bytes the
manifest records, SHALL never write or remove through a link nor overwrite or remove a file the
manifest does not name, SHALL run one sync at a time, and SHALL move its copy when a Windows AppData
folder moves.

#### Scenario: Interrupted and concurrent runs claim nothing they did not write

- **WHEN** a sync is killed part way, or a second sync starts while one runs
- **THEN** the next run removes only the staging copy its manifest names and owns a path only while
  it holds bytes the manifest records, a file that merely looks like a staging copy stays untouched,
  and the second run waits for the first (a dry run reports the run in progress instead)

#### Scenario: A moved AppData folder moves the managed copy

- **WHEN** `installT3CodeWindowsApp = true` and Windows reports an AppData folder other than the
  one the manifest records
- **THEN** the sync removes its copy at the recorded place as when turned off, writes it at the
  current one, and writes nothing more at the former place

### Requirement: T3 Code installation leaves existing wrappers, accounts, and sessions untouched

Installing T3 Code in `flakelab` and Windows SHALL NOT modify `flakelab sessions` (`tmux`), SHALL
NOT replace or shadow `claude`, `codex`, `agy`, or `tycswap` wrappers, and SHALL NOT mutate
`tycswap` account stores, login locks, or autostart entries.

#### Scenario: Existing wrappers and session host stay unchanged after install

- **WHEN** `installT3Code = true` and `installT3CodeWindowsApp = true` are activated
- **THEN** `command -v claude`, `command -v codex`, `command -v agy`, `command -v tycswap`, and
  `flakelab sessions --json` resolve to their unchanged `flakelab` / `tmux` implementations

### Requirement: One managed policy document turns T3 Code's telemetry and self-update off

`flakelab` SHALL define one T3 Code managed policy document: `schemaVersion` 1, `organization`
`flakelab`, `limits.updates.mode` `off`, and `limits.telemetry` `false` unless
`t3codeTelemetry = true`, with no key T3 Code 0.1.17's policy schema does not know. NixOS SHALL
install it as `/etc/t3code/policy.json` when `installT3Code` or `installT3CodeWindowsApp` is on.

#### Scenario: The distro's policy follows the options

- **WHEN** `installT3Code` or `installT3CodeWindowsApp` is on, with `t3codeTelemetry` off or on
- **THEN** `/etc/t3code/policy.json` holds the document, with `limits.telemetry = false` only
  while `t3codeTelemetry` is off and `limits.updates.mode = "off"` in both cases, and the Windows
  sync is handed the same document

#### Scenario: Both options off install no policy

- **WHEN** `installT3Code` and `installT3CodeWindowsApp` are both off
- **THEN** the system has no `/etc/t3code/policy.json`

### Requirement: The Windows sync keeps T3 Code's Windows policy file equal to the document

While `installT3CodeWindowsApp` is on, `flakelab t3code-windows` SHALL keep
`C:\Program Files\T3Code\policy.json` byte for byte equal to the document, and when it is turned
off SHALL remove the file it wrote and the then empty `T3Code` folder. It SHALL read the file
without administrator rights first and ask Windows for them in one prompt only when the file must
change, never putting the document on a command line.

#### Scenario: First install and a changed telemetry option ask once

- **WHEN** the policy file is absent, or holds the bytes flakelab wrote and `t3codeTelemetry`
  changed, and the run is at a terminal
- **THEN** one administrator prompt writes the document, the ownership record holds its digest,
  and a following run and `--dry-run` report nothing to do for the policy

#### Scenario: An unchanged policy never prompts

- **WHEN** the policy file already holds the document, as on every `flakelab update` after the
  first
- **THEN** the run asks for no administrator rights and starts no elevated process

#### Scenario: Turning the app off removes the policy flakelab wrote

- **WHEN** `installT3CodeWindowsApp` changes to off and the policy file holds the bytes flakelab
  wrote
- **THEN** one administrator prompt removes it and the empty `T3Code` folder, and the ownership
  record is cleared once the app files and the policy are gone

### Requirement: The Windows policy file is flakelab's only while it holds the bytes flakelab wrote

`flakelab t3code-windows` SHALL overwrite or remove `C:\Program Files\T3Code\policy.json` only
while it holds the digest its ownership record names. It SHALL refuse to replace any other policy
file and leave it untouched, and SHALL leave such a file in place when the app is turned off.

#### Scenario: A policy file flakelab did not write is refused

- **WHEN** the policy file differs from the document and is not the one flakelab wrote
- **THEN** the run and `--dry-run` exit 1 naming the file, and the file stays as it was

#### Scenario: A matching policy flakelab did not write stays someone else's

- **WHEN** the policy file already holds the document but flakelab did not write it
- **THEN** the run reports nothing to do for it, records no ownership, and turning the app off
  leaves it in place

### Requirement: The Windows policy is written only when a person at a terminal can answer the prompt

`flakelab t3code-windows` SHALL ask for administrator rights only with a terminal on stdin and
stderr, without `FLAKELAB_NO_PROMPT` and outside an agent's shell, and otherwise SHALL report the
policy as drift and exit 1. A declined or failed prompt SHALL leave the synced app in place, say
so, keep the earlier ownership record and exit 1.

#### Scenario: No prompt without a person at a terminal

- **WHEN** the policy file must change and the run has no terminal, has `FLAKELAB_NO_PROMPT=1`,
  or runs in an agent's shell, as `flakelab update` from an agent does
- **THEN** no elevated process starts, the app files are synced, and the run exits 1 naming the
  policy file and `flakelab t3code-windows` to write it, which `flakelab update` reports as a
  warning while it carries on

#### Scenario: A declined prompt leaves the app synced

- **WHEN** the administrator prompt is declined or fails
- **THEN** the app files and Start menu entry are synced, the policy file is unchanged, the run
  says the policy was not written and exits 1, and `--dry-run` and `flakelab doctor` report the
  policy as drift
