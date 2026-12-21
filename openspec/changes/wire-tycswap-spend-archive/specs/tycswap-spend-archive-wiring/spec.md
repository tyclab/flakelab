# Spec Delta

## Purpose

Defines the policy-gated export and clean withdrawal of `TYCSWAP_SPEND_ARCHIVE_DIR` from `flakelab`
to `tycswap` across systemd user services and login/non-login user shells.

## ADDED Requirements

### Requirement: Transcript archive path is exported to tycswap strictly under transcript sync policy

`flakelab` SHALL export `TYCSWAP_SPEND_ARCHIVE_DIR=<stateRoot>` to `home.sessionVariables`,
`programs.zsh.envExtra` (`nix/home/zsh.nix`), and (when `tycswapAppPort != null`)
`flakelab-tycswap-app.service`'s `Environment` list if and only if `installTycswap == true`,
`stateRoot != null` (non-empty usable path), and `stateTranscripts == true`, safely handling spaces,
systemd `%` specifiers, and explicit clearing of stale user-manager env on disable.

#### Scenario: Host with stateRoot, stateTranscripts, and tycswapAppPort enabled

- **WHEN** a host enables `installTycswap = true`, `tycswapAppPort = 7337`, a non-null `stateRoot`
  (including paths with spaces or `%`), and `stateTranscripts = true` (with timer on or off)
- **THEN** `flakelab-tycswap-app.service` receives the escaped `TYCSWAP_SPEND_ARCHIVE_DIR` list
  entry alongside any `TYCSWAP_AUTO_MANAGED_BY` entry, and both `home.sessionVariables` and
  `programs.zsh.envExtra` export `TYCSWAP_SPEND_ARCHIVE_DIR`

#### Scenario: Shell-only tycswap host with tycswapAppPort null

- **WHEN** a host sets `installTycswap = true`, `tycswapAppPort = null`, non-null `stateRoot`, and
  `stateTranscripts = true`
- **THEN** `flakelab-tycswap-app.service` is not created, while `home.sessionVariables` and
  `programs.zsh.envExtra` still export `TYCSWAP_SPEND_ARCHIVE_DIR` for CLI invocations

#### Scenario: Policy disabled or stateRoot null omits and clears the archive variable

- **WHEN** `stateTranscripts = false`, `stateRoot = null`, or `installTycswap = false`
- **THEN** `TYCSWAP_SPEND_ARCHIVE_DIR` is omitted from `flakelab-tycswap-app.service`,
  `home.sessionVariables`, and `programs.zsh.envExtra`, and activation does not leave a stale
  `TYCSWAP_SPEND_ARCHIVE_DIR` inherited in the systemd user manager environment
