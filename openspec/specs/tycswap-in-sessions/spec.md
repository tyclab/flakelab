# tycswap-in-sessions Specification

## Purpose

Which tycswap a session's `claude` and `tycswap` calls, the dashboard and the doctor run, so that
one account store is not read and written by two versions after an update.

## Requirements

### Requirement: The start launcher runs the installed tycswap

Where tycswap is installed, the `claude` start launcher SHALL run the tycswap that the same
generation installed, named by its path, for the start, for a Mythos start and for the read of
the next-start request. It SHALL NOT look tycswap up through PATH.
Source: owner, 2026-12-22: choice "Build it" for sessions and tmux windows that keep an old tycswap.

#### Scenario: Another tycswap is first on PATH

- **WHEN** `claude` runs through the launcher in a session whose PATH names an older tycswap first
- **THEN** the installed tycswap runs the start, and the older one is not run

#### Scenario: No tycswap on PATH

- **WHEN** `claude` runs through the launcher with a PATH that names no tycswap
- **THEN** the installed tycswap runs the start

#### Scenario: The model question reads the next start

- **WHEN** the launcher asks for the model in a session whose PATH names an older tycswap first
- **THEN** the next-start request is read with the installed tycswap

#### Scenario: tycswap is not installed

- **WHEN** the flake installs no tycswap and `claude` runs through the launcher
- **THEN** Claude Code is launched directly, as before, also where PATH names a tycswap

#### Scenario: The installed tycswap cannot be run

- **WHEN** tycswap is installed, its program is missing, and `claude` runs through the launcher
- **THEN** the call fails with a nonzero exit code, and Claude Code is not started

### Requirement: A session window resolves tycswap through a folder that follows updates

Where tycswap is installed, the PATH that the sessions command hands to a window, and to the tmux
server it starts, SHALL name tycswap through a folder under the user's home whose `tycswap` is
the installed one after every update. The sessions command SHALL put no store path of tycswap on
that PATH, and the folder SHALL stand before the entries of the caller's own PATH.
Source: owner, 2026-12-22: choice "Build it"; the folder is the lead's design.

#### Scenario: A window started by the sessions command

- **WHEN** the sessions command starts a window, from a terminal or from a service whose PATH names no tycswap
- **THEN** `tycswap` resolves in that window to the folder's entry, and the sessions command added no store path of tycswap to the window's PATH

#### Scenario: The caller's PATH names an older tycswap

- **WHEN** the sessions command starts a window from a session whose PATH names the store path of an older tycswap
- **THEN** `tycswap` resolves in that window to the folder's entry

#### Scenario: A further window on a server with an older PATH

- **WHEN** the sessions command starts a window on a tmux server whose own PATH names the store path of an older tycswap
- **THEN** `tycswap` resolves in that window to the folder's entry

#### Scenario: An update while the session runs

- **WHEN** a newer tycswap is installed while a session started after this change runs
- **THEN** `tycswap` typed in that session runs the newer one, without a restart of the session

#### Scenario: tycswap is not installed

- **WHEN** the flake installs no tycswap
- **THEN** the folder holds no `tycswap`, and the window's PATH is as before without the tycswap entry

### Requirement: A new shell finds the installed tycswap

Where tycswap is installed, every zsh that starts SHALL have the folder before every entry of the
PATH it inherited, and the folder of the `claude` launcher before the folder.
Source: lead, 2026-12-22, from the review of this change; owner's choice "Build it" for running sessions.

#### Scenario: A new shell in a session from before an update

- **WHEN** a zsh starts in a session or on a tmux server whose PATH names the store path of an older tycswap first
- **THEN** `tycswap` resolves in it to the folder's entry, and `claude` to the launcher

#### Scenario: tycswap is not installed

- **WHEN** the flake installs no tycswap and a zsh starts
- **THEN** its PATH gets no entry for the folder

### Requirement: The dashboard runs the installed tycswap

Where tycswap is installed, the dashboard SHALL run tycswap through the folder's entry, for the
account list and for a switch, and SHALL be given no store path of tycswap.
Source: lead, 2026-12-22, from the verification of this change: a dashboard ran a tycswap five releases old.

#### Scenario: An update while the dashboard runs

- **WHEN** a newer tycswap is installed while a dashboard started after this change runs
- **THEN** its account list and its switch run the newer one, without a restart of the dashboard

### Requirement: The doctor checks with the installed tycswap

Where tycswap is installed, `flakelab doctor` SHALL run the tycswap of its own generation for the
version it prints and for its checks of the account store, and SHALL warn where the caller's
PATH resolves another tycswap than that one.
Source: lead, 2026-12-22, from the review of this change: the doctor ran the session's old tycswap.

#### Scenario: The doctor in a shell from before an update

- **WHEN** `flakelab doctor` runs in a shell whose PATH names an older tycswap first
- **THEN** the version line and the store checks come from the installed tycswap, and a warning names the version the shell resolves and says that a new terminal shell finds the installed one

#### Scenario: The caller's PATH resolves the installed one

- **WHEN** `flakelab doctor` runs in a shell whose `tycswap` is the folder's entry or the installed program
- **THEN** it prints the version line and no such warning

#### Scenario: The caller's PATH names no tycswap

- **WHEN** `flakelab doctor` runs with tycswap installed and a caller's PATH that names none
- **THEN** it reports that tycswap is not on PATH, as before

### Requirement: A start asks through the installed question helper

Where tycswap and the question helper are installed, the login environment and the sessions
command SHALL name the helper, in `TYCSWAP_PLACEMENT_BROKER`, through a folder whose entry follows
every update. The `claude` start launcher and `.zshenv` SHALL replace a value that names a
`flakelab-questions` in the store with that entry, and SHALL leave any other value, or none.
Source: owner, 2026-12-22: choice "Build it" for the question helper that older sessions keep.

#### Scenario: An update while a session runs

- **WHEN** a session started after this change names the helper through the folder, and a later update installs another helper
- **THEN** the folder's entry is the newer helper, without a restart of the session

#### Scenario: A session from before an update

- **WHEN** `claude` runs through the launcher in a session whose `TYCSWAP_PLACEMENT_BROKER` names an earlier `flakelab-questions` in the store
- **THEN** tycswap is started with the folder's entry in that variable

#### Scenario: A lane opened from such a session

- **WHEN** `flakelab sessions --start claude` runs in a session whose `TYCSWAP_PLACEMENT_BROKER` names an earlier `flakelab-questions` in the store
- **THEN** the window's `claude` starts tycswap with the folder's entry in that variable

#### Scenario: The model question and a Mythos start

- **WHEN** a typed `claude` asks for the model in a session whose `TYCSWAP_PLACEMENT_BROKER` names an earlier `flakelab-questions` in the store, for the answer Mythos and for another answer
- **THEN** each tycswap call of the launcher gets the folder's entry in that variable

#### Scenario: A new shell in a session from before an update

- **WHEN** a zsh starts in a session, or in a window of a tmux server, whose `TYCSWAP_PLACEMENT_BROKER` names an earlier `flakelab-questions` in the store
- **THEN** the variable names the folder's entry in that shell, and another value or none stays as it is

#### Scenario: A caller's own helper

- **WHEN** `claude` runs through the launcher with a `TYCSWAP_PLACEMENT_BROKER` that names another program
- **THEN** tycswap is started with that value

#### Scenario: No helper named

- **WHEN** `claude` runs through the launcher without `TYCSWAP_PLACEMENT_BROKER`
- **THEN** tycswap is started without it

#### Scenario: The helper is not installed

- **WHEN** a configuration installs no tycswap or has the questions off
- **THEN** no folder entry is rendered, the login environment and the sessions command set no helper, and the launcher and `.zshenv` change no value
