# tycswap-spend-archive-wiring Specification

## Purpose

Defines the policy-gated export and clean withdrawal of `TYCSWAP_SPEND_ARCHIVE_DIR` from `flakelab`
to `tycswap` across systemd user services and login/non-login user shells.

## Requirements

### Requirement: Transcript archive path is exported to tycswap strictly under transcript sync policy

`flakelab` SHALL export `TYCSWAP_SPEND_ARCHIVE_DIR=<stateRoot>` to `home.sessionVariables`,
`programs.zsh.envExtra` and (when `tycswapAppPort != null`) `flakelab-tycswap-app.service`'s
`Environment` list if and only if `installTycswap == true`, `stateRoot` is an absolute path and
`stateTranscripts == true`.

#### Scenario: Host with stateRoot, stateTranscripts, and tycswapAppPort enabled

- **WHEN** a host enables `installTycswap = true`, `tycswapAppPort = 7337`, an absolute `stateRoot`,
  and `stateTranscripts = true` (with timer on or off)
- **THEN** `flakelab-tycswap-app.service` receives the `TYCSWAP_SPEND_ARCHIVE_DIR` list entry
  alongside any `TYCSWAP_AUTO_MANAGED_BY` entry, and both `home.sessionVariables` and
  `programs.zsh.envExtra` export `TYCSWAP_SPEND_ARCHIVE_DIR`

#### Scenario: Shell-only tycswap host with tycswapAppPort null

- **WHEN** a host sets `installTycswap = true`, `tycswapAppPort = null`, an absolute `stateRoot`, and
  `stateTranscripts = true`
- **THEN** `flakelab-tycswap-app.service` is not created, while `home.sessionVariables` and
  `programs.zsh.envExtra` still export `TYCSWAP_SPEND_ARCHIVE_DIR` for CLI invocations

#### Scenario: Policy disabled or stateRoot unusable omits the archive variable

- **WHEN** `stateTranscripts = false`, `stateRoot` is null or not an absolute path, or
  `installTycswap = false`
- **THEN** `TYCSWAP_SPEND_ARCHIVE_DIR` is omitted from `flakelab-tycswap-app.service` and
  `home.sessionVariables`, and `programs.zsh.envExtra` unsets it instead of exporting it

#### Scenario: A new shell inherits the archive where the policy is off

- **WHEN** the policy is off and a zsh starts with `TYCSWAP_SPEND_ARCHIVE_DIR` inherited from an old
  `tmux` server or parent shell
- **THEN** its `.zshenv` unsets the variable, so neither the shell nor a `tycswap` it runs sees
  the old archive

### Requirement: The app unit carries the path unchanged and drops an inherited one

The `TYCSWAP_SPEND_ARCHIVE_DIR` entry of `flakelab-tycswap-app.service` SHALL be quoted with `%`
doubled. Where the policy does not export it, the unit SHALL carry
`UnsetEnvironment=TYCSWAP_SPEND_ARCHIVE_DIR`.

#### Scenario: A state root with spaces and percent signs

- **WHEN** the archive is exported and `stateRoot` contains spaces and `%`
- **THEN** systemd accepts the entry as one assignment, and the session-variable and `envExtra`
  forms read back as the same path in zsh

#### Scenario: Transcript sync turned off on a host with the app

- **WHEN** a host with `tycswapAppPort` set has `stateTranscripts = false`
- **THEN** the app unit carries `UnsetEnvironment=TYCSWAP_SPEND_ARCHIVE_DIR`, so a value left in the
  systemd user manager environment never reaches it

### Requirement: The archive variable is flakelab's own

`flakelab` SHALL refuse `flakelab.sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR` with an assertion.

#### Scenario: Overlay sets the variable itself

- **WHEN** an overlay sets `flakelab.sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR`
- **THEN** evaluation fails with an assertion that names `TYCSWAP_SPEND_ARCHIVE_DIR`
