# Proposal

## Why

`flakelab-state-sync.service` was observed burning 15–16 minutes of CPU per run on large transcript
archives. Code inspection of `files/scripts/lib/state-gate.zsh` shows multiple compounding hotspots:

1. The awk literal pass (`state-gate.zsh:733-781`) runs two `0..n-1` loops over every finding for
   every input line (`O(lines * findings)`), plus repeated overlap scans on misses.
2. Whole-file literal expansion (`state-gate.zsh:649-653`) searches the full file per distinct
   fingerprint.
3. Post-redaction JSON validation (`state-gate.zsh:809-825`) forks one `jq` subprocess per unique
   checked line, turning hundreds or thousands of redacted lines into a process-fork storm.

Skipping recently modified files on push is unsafe because it can lose the final tail of a
just-ended session (`SessionEnd`) or allow a stale remote copy to win. Optimization must therefore
measure each phase after `protect-transcript-metadata` lands, target only demonstrated bottlenecks,
and preserve byte-for-byte behavioral parity with the corrected fail-closed gate.

## What Changes

- Profile `flakelab-state-sync.service` phase by phase (selection, staging, `gitleaks` scan,
  carrier expansion, sorting, literal replacement, JSON validation, and placement) after
  `protect-transcript-metadata` deploys; stop and close with evidence if sync CPU is already
  bounded.
- Where measured redaction/validation CPU remains significant, optimize `files/scripts/lib/state-gate.zsh`:
  - Replace the per-line `0..n-1` loops in the awk redaction pass with line-indexed buckets merged
    with active wide spans in **stable global rank order** (preserving longest-needle-first and
    first-rule tie ordering across every span boundary) while clearing `applied` state per affected
    line only.
  - Batch JSON validation of `checked[]` lines (`state-gate.zsh:809-825`) instead of forking one
    `jq` process per line.
  - Distinguish soft literal misses from hard awk/truncation errors (never silently ignoring hard
    awk failures) and preserve the full two-stage string fallback (`gate_redact_line_strings`),
    without undoing verified assistant `.message.model` protection.
- Preserve consistent complete-prefix staging / retry on growing or concurrently replaced
  transcripts, existing unchanged-copy skip semantics, parked branches, and zero push freshness
  skips.
- Add differential equivalence tests (comparing successful bytes, holds, failures, and review
  counters against the post-`protect-transcript-metadata` reference) plus deterministic operation
  and CPU/memory bounds.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `transcript-secret-gate`: adds performance, two-stage error-handling, and concurrent-writer
  consistency requirements for transcript redaction without modifying the metadata-preservation
  requirements from `protect-transcript-metadata`.

## Impact

- Scripts: `files/scripts/lib/state-gate.zsh` (and `files/scripts/lib/state-sync.zsh` only if
  profiling demonstrates a selection/staging bottleneck).
- Tests: `files/scripts/test-nix-backup` and the pinned-`pkgs.gitleaks` check in `nix/checks.nix`.
- Dependency: MUST archive and deploy AFTER `protect-transcript-metadata` so the equivalence oracle
  includes the mixed literal+encoded fix and metadata protection, and profiling reflects post-fix
  workloads.
