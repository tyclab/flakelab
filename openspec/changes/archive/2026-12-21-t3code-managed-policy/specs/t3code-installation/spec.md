# Spec Delta

## ADDED Requirements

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
