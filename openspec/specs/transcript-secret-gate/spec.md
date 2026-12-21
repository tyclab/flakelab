# transcript-secret-gate Specification

## Purpose

Defines how the transcript secret gate preserves verified exact assistant `message.model` metadata,
redacts every non-exempt literal and encoded occurrence without bypasses, and governs fail-closed
one-shot archive repair.

## Requirements

### Requirement: Verified assistant model metadata is preserved without relaxing scanner rules

`files/config/gitleaks-state.toml` SHALL stay free of model-ID allowlists. `state-gate.zsh` SHALL
keep an exact allowlisted model ID (`claude-mythos-5-2`) flagged solely by `generic-api-key` ONLY
at the verified assistant `.message.model` of a Claude transcript with no overlapping non-exempt
finding, and SHALL redact every other occurrence, honoring prior explicit decisions.

#### Scenario: Trigger assignment redacts while assistant message.model survives intact

- **WHEN** a synthetic Claude JSONL transcript contains both a non-model assignment triggering
  `generic-api-key` on `claude-mythos-5-2` and assistant turns carrying `"model":"claude-mythos-5-2"`
  at `.message.model`
- **THEN** the non-model assignment is redacted with `[REDACTED:generic-api-key]` while every
  verified assistant `.message.model` value remains `"claude-mythos-5-2"` and valid JSON

#### Scenario: Same line holds verified assistant model and a second non-exempt finding

- **WHEN** one assistant JSONL line holds `"model":"claude-mythos-5-2"` at `.message.model` AND an
  identical non-metadata assignment, an independent secret, or overlapping non-exempt findings
  inside message content or tool output
- **THEN** every non-metadata secret is redacted, `.message.model` stays `"claude-mythos-5-2"`, and
  the resulting line parses as valid JSON

#### Scenario: Escaped occurrences are redacted through the parsed JSON

- **WHEN** the trigger assignment, the `.message.model` field or another field such as
  `requestedModel` writes the model ID with a JSON `\u` escape, or a record also holds empty
  strings or keys
- **THEN** every occurrence outside the verified field is redacted in its parsed string or key, the
  verified field keeps the ID, and an independent rescan reports nothing

#### Scenario: A redaction that would merge two keys holds the file

- **WHEN** redacting a key that holds the model ID would give it the same name as another key of
  that object
- **THEN** the transcript is held back whole instead of losing either value

#### Scenario: Codex and agy transcripts keep no exemption

- **WHEN** a Codex or agy transcript holds an assistant-shaped record with the model ID at
  `.message.model` and a trigger elsewhere
- **THEN** every occurrence of the model ID is redacted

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
  sole occurrence is the verified `.message.model` is neither redacted nor held, while the
  redactions queued for other findings still apply

### Requirement: Every reported literal and encoded finding fails closed

`gate_redact_transcript` SHALL redact every reported location and every Base64, hex or percent
encoding of a secret it knows, SHALL fail closed when `gate_fingerprint` or its redaction pass
fails or the redacted copy does not hold the original's records, and SHALL verify that no
non-exempt finding remains.

#### Scenario: Mixed literal and Base64-encoded secret redacts both locations

- **WHEN** a transcript contains a synthetic secret literally on one line and a Base64-encoded copy
  of the same secret on another line (in either line order)
- **THEN** `gate_redact_transcript` redacts both lines, the copy holds every record, and an
  independent `gitleaks` rescan reports zero remaining non-exempt findings

#### Scenario: Encoded copies the scanner does not report are redacted

- **WHEN** a transcript holds a secret literally and, on other lines, an encoding of the secret
  alone or of a longer text holding it that the scanner does not report
- **THEN** those encoded runs are redacted too, review previews mask them, and a session side file
  holding such an encoding stays on this box

#### Scenario: Session side file with a decoded finding stays local

- **WHEN** a session side file holds a synthetic secret literally and a Base64-encoded copy of it
- **THEN** the side file is held back on this box and never written to the state root

#### Scenario: A failed or truncated redaction pass never replaces a transcript

- **WHEN** the literal redaction pass exits with an error, or stops early and leaves fewer records
  or other record ids than the original
- **THEN** the transcript is held back whole and neither the synced copy nor, in review, the local
  file is replaced

### Requirement: The scanner report is checked before it is used

`gate_scan` SHALL refuse a scanner report that is not a list of complete findings (a `Tags` list,
a non-empty `Secret` and `Match`) or that names any file other than exactly a staged regular file.

#### Scenario: Unmapped or malformed reports refuse publication

- **WHEN** `gitleaks` reports a file that is not exactly one of the staged files (such as a name
  the scanner and `jq` decode differently), or its report is missing or empty, holds a `Tags`
  value that is not a list, or has a finding with an empty `Secret` or `Match`
- **THEN** `gate_scan` fails closed and nothing of the batch is published

### Requirement: Nothing reaches the state root past the gate

`nix-backup` SHALL check the gate config before it writes anything to the state root, and agy
conversation metadata SHALL pass the gate before it is written there.

#### Scenario: Missing gate config writes nothing to the state root

- **WHEN** `FLAKELAB_STATE_GATE_CONFIG` (or, unset, the checkout's `gitleaks-state.toml`) is
  missing or unreadable
- **THEN** the run fails without falling back to gitleaks' built-in rules and nothing is written to
  the state root, memory and its manifest included

#### Scenario: agy conversation metadata with a finding is not written

- **WHEN** agy's conversation list gives a transcript metadata that holds a finding not ruled
  `allow`
- **THEN** its `.meta.json` is not written to the state root and the run says so

### Requirement: Archive repair is explicit, locked, preimage-checked, and restricted to assistant message.model

Normal sync SHALL keep rejecting equal-line overwrites. A separate one-shot repair helper SHALL
hold the exclusive `nix-backup` lock fatally, keep its stage and private preimages in a run folder
that resolves outside `stateRoot`, support `--dry-run`, patch ONLY verified assistant
`.message.model` positions matching an independently re-gated original plus residual rescan, and
refuse any other delta.

#### Scenario: Controlled repair restores only verified assistant message.model fields and is idempotent

- **WHEN** the one-shot repair helper runs against an intact local transcript and a previously
  redacted archive copy whose only eligible diffs are verified assistant `.message.model` fields,
  in any JSON spacing
- **THEN** `--dry-run` reports exact counts without writing, the live run saves a private preimage
  outside `stateRoot` and atomically replaces only the verified `.message.model` fields, and a
  second run is a clean no-op

#### Scenario: Controlled repair refuses unrelated model fields or concurrent destination changes

- **WHEN** the local original and archive copy differ on `requestedModel` (or any field outside
  verified `.message.model`), or the destination archive changes before or at the exchange
- **THEN** the repair helper leaves the changed archive copy in place, keeps the preimage and the
  repaired copy in its run folder, and exits non-zero

#### Scenario: Repair refuses unstable or ambiguous inputs

- **WHEN** conflict copies lie beside the archived copy or the original, either ends in a partial
  line, an id holds invalid UTF-8, the original changes while it is gated, a link is on the archive
  path or the work path resolves into the state root, the lock is missing or a link, an option
  value is empty, or the archive cannot be read
- **THEN** the helper replaces nothing and exits non-zero (2 for a usage error)

### Requirement: Repair replacement is recoverable

Before each replacement the repair helper SHALL write and sync the preimage and an absolute,
link-free manifest record, and SHALL replace by an atomic exchange whose swapped-out file must be
the expected preimage, swapping back otherwise; `--rollback` SHALL replace the same way.

#### Scenario: An interrupted repair can be rolled back

- **WHEN** a live repair is stopped right after it replaced a copy
- **THEN** its manifest already names that copy with both digests and its preimage, and
  `--rollback` puts the preimage back

#### Scenario: Rollback restores the preimage only over the copy the repair wrote

- **WHEN** `--rollback <run folder>` runs after a repair, from any directory
- **THEN** each preimage is put back only where the archive copy, reached without links, still has
  the digest that run wrote, a copy changed since is left alone and reported, a copy already back
  to its preimage counts as done, and an incomplete manifest is refused
