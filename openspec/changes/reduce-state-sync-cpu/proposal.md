# Proposal

## Why

`flakelab-state-sync.service` took 41.6 CPU-hours in 470 runs from 2026-12-11 to 2026-12-21 on a
WSL workstation, up to 15–16 minutes per run. A profile of one state-only push of 285 MB of Claude
transcripts put 850 s in gitleaks and about 800 s in the gate around it: 35,660 jq calls (one per
changed line), the awk literal pass holding every line against every finding, and zsh forking per
finding. Of 104,701 generic-api-key redactions in the copies since 2026-12-14, 79,510 were one
Claude beta name in `api-request` records' `.params.betas`: a false finding per API call, each one
work for every pass.

Skipping recently modified files on push is unsafe: it can lose a just-ended session's tail or let
an older copy win.

## What Changes

Operator decisions of 2026-12-21: "Plan as written" (the awk and jq work below; no tail-only
scanner) and "Keep beta names" (as the assistant `.message.model` is kept).

- The awk literal pass holds each line only against the needles reported for it, in the same
  order, with the same exit status (`gate_literal_redact`).
- The changed lines are validated with one jq and one awk instead of a jq per line; the shell no
  longer holds their text.
- A finding's fingerprint is worked out once per rule and secret in a run, rulings come from the
  loaded table, and the re-scan classifies the lines of each kept ID in one jq.
- `interleaved-thinking-2025-05-14`, the one beta name Claude Code sends that the pinned scanner
  reports, is kept as an element of `.params.betas` of an `api-request` record in Claude
  transcripts and redacted everywhere else; the scanner config is unchanged.
- The state sync's push leg is verified, not changed: no freshness skip, complete-prefix staging,
  grow-only placement, parked forks, one run at a time.
- Tests: the indexed literal pass against the one it replaced, the batched validation against
  `jq -e .`, tool-call counts that do not grow with finding lines, the beta names with the real
  scanner, growth during a scan and a run waiting for the lock.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `transcript-secret-gate`: adds the cost requirement, the kept beta names and the push leg's
  tail requirement; the metadata requirements of `protect-transcript-metadata` are unchanged.

## Impact

- Scripts: `files/scripts/lib/state-gate.zsh`; `files/scripts/lib/state-sync.zsh` and
  `files/scripts/transcript-model-repair` only for the beta-name switch.
- Tests: `files/scripts/test-state-gate` (real gitleaks) and `files/scripts/test-nix-backup`.
- Copies pushed before this change keep their beta placeholders until their transcript grows.
