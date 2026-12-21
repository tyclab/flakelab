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

`gate_redact_transcript` SHALL redact every reported location and every encoded copy of a secret
it knows that the scanner's decoders recover, with no length floor, SHALL fail closed when
`gate_fingerprint`, the encodings or its redaction pass fail or the redacted copy lacks the
original's records, and SHALL verify with one literal scanner rule per known secret that no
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

#### Scenario: Encodings the scanner's decoders recover are redacted

- **WHEN** a transcript holds a known secret literally and elsewhere its hex in mixed case, a
  percent encoding of only some of its characters, or Base64 of its JSON-escaped form
- **THEN** each encoded run is redacted, a rescan with one rule per known secret reports nothing,
  and a session side file holding such a copy stays on this box

#### Scenario: A failure while the encodings are built or searched holds the file

- **WHEN** a tool that builds or searches the encodings of a known secret fails
- **THEN** the transcript or side file is held back, never passed as clean

#### Scenario: Session side file with a decoded finding stays local

- **WHEN** a session side file holds a synthetic secret literally and a Base64-encoded copy of it
- **THEN** the side file is held back on this box and never written to the state root

#### Scenario: A failed or truncated redaction pass never replaces a transcript

- **WHEN** the literal redaction pass exits with an error, or stops early and leaves fewer records
  or other record ids than the original, or a record that lost a value (two keys that became one)
- **THEN** the transcript is held back whole and neither the synced copy nor, in review, the local
  file is replaced

#### Scenario: A last line without its newline keeps it that way

- **WHEN** a transcript's last line has no newline (a session still writing it)
- **THEN** the redacted copy ends the same way, so the grow-only copy matches later

#### Scenario: A review delete replaces only the file it scanned

- **WHEN** a review delete clears a secret whose finding the scanner placed on a kept-model line,
  or a session appends to the local file while it is scrubbed
- **THEN** the scrub is decided by whether the redacted copy differs from the scanned one, and the
  local file is replaced by one atomic exchange only while it is still that copy: what it took out
  becomes the pre-scrub copy, and a file that changed meanwhile is left as it is and its delete
  offered again

### Requirement: Secret values stay out of command lines and unverified previews

The gate SHALL hand a secret, a finding or an encoding of one to a tool only through stdin or a
private file, and SHALL cut a review preview only from a verified redacted copy.

#### Scenario: Previews come from the verified copy and no value is an argument

- **WHEN** a held finding is recorded for review, or any value of a secret is handed to a tool
- **THEN** its preview is cut from the redacted copy only after that copy is verified (a file that
  fails is recorded without one), and the value travels by stdin or a private file, never argv

### Requirement: The scanner report is checked before it is used

`gate_scan` SHALL refuse a scanner report that is not one JSON document holding a list of complete
findings (a `Tags` list of strings, a `Description` string, a non-empty `Secret` and `Match`) or
that names any file other than exactly a staged regular file.

#### Scenario: Unmapped or malformed reports refuse publication

- **WHEN** `gitleaks` reports a file that is not exactly one of the staged files (such as a name
  the scanner and `jq` decode differently, or one holding a NUL), or its report is missing, empty
  or more than one document, a finding lacks `Tags` or `Description` or holds a `Tags` value that
  is not a list of strings, or has an empty `Secret` or `Match`
- **THEN** `gate_scan` fails closed and nothing of the batch is published

### Requirement: Nothing reaches the state root past the gate

`nix-backup` SHALL check the gate config before it writes anything to the state root, and agy
conversation metadata SHALL pass the gate before it is written there, also in what a dry run says
it would write; agy's cleanup SHALL keep a conversation whose metadata beside its copy lacks what
agy's list gives now.

#### Scenario: Missing gate config writes nothing to the state root

- **WHEN** `FLAKELAB_STATE_GATE_CONFIG` (or, unset, the checkout's `gitleaks-state.toml`) is
  missing or unreadable
- **THEN** the run fails without falling back to gitleaks' built-in rules and nothing is written to
  the state root, memory and its manifest included

#### Scenario: agy conversation metadata with a finding is not written

- **WHEN** agy's conversation list gives a transcript metadata that holds a finding not ruled
  `allow`
- **THEN** its `.meta.json` is not written to the state root, a dry run does not name it as one it
  would write, and the run says so

#### Scenario: agy cleanup waits for the metadata the list gives now

- **WHEN** agy's list gives a conversation a workspace or parent its `.meta.json` beside the copy
  does not hold (the gate held the newer one back, or the backup has not run since)
- **THEN** agy-cleanup keeps the conversation and counts it unsynced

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
  value is empty or starts with `-`, `--rollback` comes with any other option or path, or a file or
  folder of the archive cannot be read
- **THEN** the helper replaces nothing (a requested dry run never writes) and exits non-zero (2 for
  a usage error)

#### Scenario: What it refuses is checked again right before the exchange

- **WHEN** the original gains conflict copies, loses its last newline, shrinks or changes in its
  gated lines after the scan but before the exchange
- **THEN** that copy is refused and left as it is, and its repaired copy kept in the run folder

#### Scenario: A copy with nothing to repair needs no original

- **WHEN** an archived copy holds the placeholder only outside an assistant `.message.model` and
  has no local original
- **THEN** it is counted as having nothing to repair, never refused; a copy with the placeholder
  there and no original is still refused

### Requirement: Repair replacement is recoverable

Before each replacement the repair helper SHALL write and sync the preimage, the repaired copy
beside the archived one and an absolute, link-free manifest record naming both, and SHALL replace
by an atomic exchange whose swapped-out file must be the expected preimage, swapping back
otherwise; no file the exchange took out is deleted unless a copy of it is kept elsewhere, and
`--rollback` SHALL replace the same way.

#### Scenario: An interrupted repair can be rolled back

- **WHEN** a live repair is stopped right after it replaced a copy
- **THEN** its manifest already names that copy with both digests, its preimage and the file
  beside it, and `--rollback` puts the preimage back and removes that file

#### Scenario: A write the exchange took out is never lost

- **WHEN** a writer changes the archived copy between the check and the exchange, once or twice,
  or the run stops or the swap back fails
- **THEN** the file holding that write stays where the manifest names it, the run fails or refuses
  the copy, and `--rollback` puts such a write back over the repaired copy

#### Scenario: Rollback restores the preimage only over the copy the repair wrote

- **WHEN** `--rollback <run folder>` runs after a repair, from any directory
- **THEN** each preimage is put back only where the archive copy, reached without links, still has
  the digest that run wrote, a copy changed since is left alone and reported, a copy already back
  to its preimage counts as done, and an incomplete manifest is refused

### Requirement: Transcript redaction does no per-line or per-finding work a line does not need

`files/scripts/lib/state-gate.zsh` SHALL hold each line of a transcript only against the needles
reported for that line, validate all changed lines with one jq and one awk, and work out each
finding's fingerprint once per rule and secret in a run, so the number of tool calls a sync makes
does not grow with the number of lines that hold a finding. It SHALL keep the gate's guarantees:
no secret value on a command line, and a tool that fails holds the file.

#### Scenario: The indexed literal pass matches the one it replaced

- **WHEN** specs with unaffected lines, duplicate entries, 32-, 33- and 34-line spans with and
  without a miss, a short needle inside a long one's span, equal-length needles with different
  rules, repeated and self-overlapping literals, and pseudo-random cases are applied by both passes
- **THEN** both print the same bytes and exit with the same status, 3 for a needle neither found
  nor covered

#### Scenario: Tool calls do not grow with the lines that hold a finding

- **WHEN** a transcript holds one secret on 20 lines and a kept beta name on 20 more, and then on
  200 and 200
- **THEN** the gate runs jq, awk, sed, grep and sha256sum as many times for both, and redacts or
  keeps every occurrence as before

#### Scenario: A literal pass that fails or stops early holds the file

- **WHEN** the literal pass exits with anything but 0 or 3, or its output loses a line
- **THEN** the transcript is held whole and no copy replaces a live or synced transcript, while a
  needle the pass could not place (exit 3) goes to the string-by-string pass

### Requirement: Claude's beta names are kept in api-request params.betas without relaxing scanner rules

`files/config/gitleaks-state.toml` SHALL stay free of beta-name allowlists. `state-gate.zsh` SHALL
keep an exact listed beta name (`interleaved-thinking-2025-05-14`, the one Claude Code sends that
the pinned scanner reports) flagged solely by `generic-api-key` ONLY as an element of the array
`.params.betas` of an `api-request` record in a Claude transcript, and SHALL redact every other
occurrence, honoring prior explicit decisions.

#### Scenario: The scanner reports one beta name and the gate keeps exactly that

- **WHEN** each of the 22 beta names Claude Code sends is scanned alone, in every ordered pair and
  in the full list both ways, inside synthetic `api-request` records
- **THEN** the pinned scanner reports only `interleaved-thinking-2025-05-14`, under
  `generic-api-key`, and that name is the gate's whole list

#### Scenario: A transcript whose beta names are only in params.betas is pushed unchanged

- **WHEN** a Claude transcript holds the reported beta name only in `api-request` records'
  `.params.betas`
- **THEN** the pushed copy is byte for byte the original and nothing is held

#### Scenario: Every other occurrence is redacted

- **WHEN** a Claude transcript holds the name in a prompt's assignment, beside `.params.betas` in
  the same record, in `.params.betas` of a record that is not an `api-request`, in a
  `.params.betas` that is no array, or in `betas` at another path
- **THEN** each of those is redacted, `.params.betas` of the `api-request` records keeps the name,
  every line stays valid JSON, and the scanner finds the name in those fields only

#### Scenario: A kept beta name beside other findings on one line

- **WHEN** an `api-request` line holds the kept name in `.params.betas`, a token of another rule
  and the model ID outside `.message.model`
- **THEN** the token and the model ID are redacted and `.params.betas` keeps the name

#### Scenario: Codex and agy transcripts keep no exemption

- **WHEN** a Codex or agy transcript holds an `api-request`-shaped record with the name in
  `.params.betas`
- **THEN** the name is redacted there

#### Scenario: A review delete keeps the verified field

- **WHEN** a delete ruled on another box for the name is applied by a review on this box
- **THEN** the local transcript loses the name everywhere but `.params.betas` of its `api-request`
  records, and the held entry is settled

### Requirement: Sync keeps every tail without push freshness skips

`files/scripts/lib/state-sync.zsh` and `files/scripts/nix-backup` SHALL NOT skip a recently
modified transcript on push. A transcript that grows while it is gated SHALL be pushed as the
prefix staged, half-written last line included, and caught up by the next run without parking a
branch; a run started while another holds the lock SHALL wait for it and then push what grew
meanwhile; a copy is replaced only by one with more lines.

#### Scenario: A transcript that grows during the scan

- **WHEN** a transcript whose last line is half written gains the rest of that line and one more
  while the scanner reads the staged copy
- **THEN** the pushed copy is the staged prefix, redacted, ending on the half line, and the next
  run pushes every line, redacted, with nothing parked

#### Scenario: A run waits for the lock

- **WHEN** a sync starts while another run holds the backup lock and the transcript grows meanwhile
- **THEN** the sync waits until the lock is free and pushes the grown transcript
