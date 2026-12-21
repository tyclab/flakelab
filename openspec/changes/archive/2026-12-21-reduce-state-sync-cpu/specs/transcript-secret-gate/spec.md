# Spec Delta

## ADDED Requirements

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
