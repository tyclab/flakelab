# Spec Delta

## ADDED Requirements

### Requirement: A start asks through the installed question helper

Where tycswap and the question helper are installed, the login environment and the sessions
command SHALL name the helper, in `TYCSWAP_PLACEMENT_BROKER`, through a folder whose entry follows
every update. The `claude` start launcher SHALL hand tycswap that entry where the caller's value
names a `flakelab-questions` in the store, and SHALL pass any other value, or none, as it is.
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

#### Scenario: A caller's own helper

- **WHEN** `claude` runs through the launcher with a `TYCSWAP_PLACEMENT_BROKER` that names another program
- **THEN** tycswap is started with that value

#### Scenario: No helper named

- **WHEN** `claude` runs through the launcher without `TYCSWAP_PLACEMENT_BROKER`
- **THEN** tycswap is started without it

#### Scenario: The helper is not installed

- **WHEN** a configuration installs no tycswap or has the questions off
- **THEN** no folder entry is rendered, the login environment and the sessions command set no helper, and the launcher changes no value
