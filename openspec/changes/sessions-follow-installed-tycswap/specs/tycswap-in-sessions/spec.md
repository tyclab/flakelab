# Spec Delta

## Purpose

Which tycswap the `claude` and `tycswap` calls of a session run, so that one account store is not
read and written by two versions after an update.

## ADDED Requirements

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

#### Scenario: An update while the session runs

- **WHEN** a newer tycswap is installed while a session started after this change runs
- **THEN** `tycswap` typed in that session runs the newer one, without a restart of the session

#### Scenario: tycswap is not installed

- **WHEN** the flake installs no tycswap
- **THEN** the folder holds no `tycswap`, and the window's PATH is as before without the tycswap entry
