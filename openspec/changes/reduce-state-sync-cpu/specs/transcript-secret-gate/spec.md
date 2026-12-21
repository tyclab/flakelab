# Spec Delta

## ADDED Requirements

### Requirement: Transcript redaction avoids irrelevant per-line probes and per-line jq forks

`files/scripts/lib/state-gate.zsh` SHALL bound redaction and JSON validation by affected
`(line, needle)` pairs and bytes rather than probing all findings per line or forking one `jq` per
checked line. Merging narrow buckets and active wide spans SHALL preserve exact global
longest-needle-first and first-rule tie order, matching the corrected `protect-transcript-metadata`
gate on bytes, holds, counters, and refusals.

#### Scenario: Differential equivalence across narrow, boundary, wide, and overlapping spans

- **WHEN** synthetic transcripts containing unaffected lines, duplicate findings, overlapping
  needles across narrow and wide (`32`/`33`/`34`-line) spans, equal-length needles with different
  rules, repeated literals, escaped quotes, trailing backslashes, and invalid JSON lines are gated
- **THEN** the indexed redactor and batched JSON validator produce identical gated bytes, review
  counters, and hold/failure results to the reference gate while keeping unaffected lines O(1)

#### Scenario: Two-stage fallback distinguishes soft literal misses from hard awk errors

- **WHEN** a literal pass encounters a hard awk failure or truncated output (versus a soft literal
  miss handled by `gate_redact_line_strings` on `checked` lines)
- **THEN** hard awk failures or line-count mismatches fail closed and hold the candidate rather
  than silently proceeding, while soft literal misses route through `gate_redact_line_strings`
  without undoing verified assistant `.message.model` protection

### Requirement: Sync preserves tail completeness and concurrent-writer safety without push freshness skips

`files/scripts/lib/state-sync.zsh` and `files/scripts/nix-backup` SHALL NOT introduce a push-side
freshness skip that omits recently modified transcripts. When a source file grows or is replaced
concurrently during staging, sync SHALL stage a consistent complete prefix or retry without
regressing a concurrently advanced destination, while preserving existing unchanged-copy skip
semantics, parked/diverged branch handling, and bounded catch-up once the writer quiesces.

#### Scenario: Recently finished or concurrently growing transcript retains its tail

- **WHEN** a transcript is updated immediately before `flakelab-state-sync.service` runs (such as
  via `claudeStatePushCmd` while a run is active) or grows during copy
- **THEN** no push freshness skip drops the file, a consistent complete prefix is staged or
  retried cleanly, and the next quiescent pass converges without losing trailing lines or parked
  branches
