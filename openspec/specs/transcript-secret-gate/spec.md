# transcript-secret-gate Specification

## Purpose

Defines how the transcript secret gate preserves verified exact assistant `message.model` metadata,
redacts every non-exempt literal and encoded occurrence without bypasses, and governs fail-closed
one-shot archive repair.

## Requirements

### Requirement: Verified assistant model metadata is preserved without relaxing scanner rules

`files/config/gitleaks-state.toml` SHALL stay free of model-ID allowlists. `state-gate.zsh` SHALL
preserve an exact allowlisted model ID (`claude-mythos-5-2`) ONLY at verified Claude assistant
`.message.model` JSON paths when flagged solely by `generic-api-key` with no overlapping
non-exempt finding. All other occurrences—including non-model assignments, other keys, same-line
duplicates, and shell history—SHALL remain redacted, honoring prior explicit decisions.

#### Scenario: Trigger assignment redacts while assistant message.model survives intact

- **WHEN** a synthetic Claude JSONL transcript contains both a non-model assignment triggering
  `generic-api-key` on `claude-mythos-5-2` and assistant turns carrying `"model":"claude-mythos-5-2"`
  at `.message.model`
- **THEN** the non-model assignment is redacted with `[REDACTED:generic-api-key]` while every
  verified assistant `.message.model` value remains `"claude-mythos-5-2"` and valid JSON

#### Scenario: Same line holds verified assistant model and a second non-exempt finding

- **WHEN** one assistant JSONL line holds `"model":"claude-mythos-5-2"` at `.message.model` AND an
  identical non-metadata assignment or another real secret inside message content or tool output
- **THEN** the non-metadata secret is redacted, `.message.model` stays `"claude-mythos-5-2"`, and
  the resulting line parses as valid JSON

#### Scenario: Suffixed model-shaped credential and other secret rules remain redacted

- **WHEN** a transcript line contains a synthetic credential extending `claude-mythos-5-2` with an
  extra high-entropy suffix (constructed at test runtime) or a non-`generic-api-key` token such as
  a GitHub PAT
- **THEN** `gitleaks` flags the credential and the gate redacts it before staging

#### Scenario: History gating and explicit prior decisions remain unaffected

- **WHEN** `gate_history_candidate` scans a shell command containing a `generic-api-key` assignment
  with `claude-mythos-5-2`, or an explicit prior delete/keep fingerprint decision exists
- **THEN** history holds the record back unchanged, prior explicit decisions are honored for
  every position outside the verified `.message.model`, and a finding reported only on lines whose
  sole occurrence is the verified `.message.model` is neither redacted nor held

### Requirement: Every reported literal and encoded finding fails closed

`gate_scan` and `gate_redact_transcript` SHALL account for every reported finding location,
including mixed literal and encoded (Base64, hex, percent-encoded) occurrences sharing a
fingerprint, SHALL fail closed when any finding is unmapped (`matched != total`), when
`gate_fingerprint` fails, or when `FLAKELAB_STATE_GATE_CONFIG` is missing, and SHALL verify that
no non-exempt finding remains after redaction.

#### Scenario: Mixed literal and Base64-encoded secret redacts both locations

- **WHEN** a transcript contains a synthetic secret literally on one line and a Base64-encoded copy
  of the same secret on another line (in either line order)
- **THEN** `gate_redact_transcript` redacts both lines and an independent `gitleaks` rescan reports
  zero remaining non-exempt findings

#### Scenario: Session side file with a decoded finding stays local

- **WHEN** a session side file holds a synthetic secret literally and a Base64-encoded copy of it
- **THEN** the side file is held back on this box and never written to the state root

#### Scenario: Partial unmapped findings refuse publication

- **WHEN** `gitleaks` emits findings where at least one finding does not map to a staged source
  file (`matched != total`)
- **THEN** `gate_scan` fails closed and refuses to stage or publish the batch

#### Scenario: Missing gate config refuses publication

- **WHEN** `FLAKELAB_STATE_GATE_CONFIG` (or, unset, the checkout's `gitleaks-state.toml`) is
  missing or unreadable
- **THEN** `gate_scan` fails without falling back to gitleaks' built-in rules and nothing is
  written to the state root

### Requirement: Archive repair is explicit, locked, preimage-checked, and restricted to assistant message.model

Normal sync SHALL keep rejecting equal-line overwrites. A separate one-shot repair helper SHALL
hold the exclusive `nix-backup` lock fatally, stage inputs and private preimages outside
`stateRoot`, support `--dry-run`, patch ONLY verified assistant `.message.model` positions matching
an independently re-gated original plus residual rescan, check the destination unchanged before
same-FS atomic rename, and refuse any other delta.

#### Scenario: Controlled repair restores only verified assistant message.model fields and is idempotent

- **WHEN** the one-shot repair helper runs against an intact local transcript and a previously
  redacted archive copy whose only eligible diffs are verified assistant `.message.model` fields
- **THEN** `--dry-run` reports exact counts without writing, the live run saves a private preimage
  outside `stateRoot` and atomically replaces only the verified `.message.model` fields, and a
  second run is a clean no-op

#### Scenario: Controlled repair refuses unrelated model fields or concurrent destination changes

- **WHEN** the local original and archive copy differ on `requestedModel` (or any field outside
  verified `.message.model`), or the destination archive changes before final rename
- **THEN** the repair helper aborts without overwriting the archive copy, leaves the preimage
  intact, and exits non-zero

#### Scenario: Rollback restores the preimage only over the copy the repair wrote

- **WHEN** `--rollback <run folder>` runs after a repair
- **THEN** each preimage is put back only where the archive copy still has the digest that run
  wrote, a copy changed since is left alone and reported, and a copy already back to its preimage
  counts as done
