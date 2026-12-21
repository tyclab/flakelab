# Design

## Context

`files/scripts/lib/state-gate.zsh` performs transcript redaction in two stages:

1. An `awk` literal pass (`state-gate.zsh:733-788`) that loads all `n` findings, deduplicates by
   `(start, end, needle)` preserving the first rule, runs a stable descending-length insertion sort,
   and then loops `0..n-1` twice per input line (`NR`) plus a third scan on misses — `O(lines * n)`.
   Note that `state-gate.zsh` currently ignores all non-zero exit codes from this `awk` invocation
   (treating both soft literal misses and hard errors identically).
2. A post-pass (`state-gate.zsh:790-849`) that inspects every unique line in `checked[]`, runs
   `jq -e .` **in a separate subprocess per checked line** (`state-gate.zsh:809-825`), and invokes
   `gate_redact_line_strings` on the original line for any entry placed in `redo[]`.

Additionally, `state-gate.zsh:649-653` performs a whole-file literal search per distinct
fingerprint, and `state-sync.zsh:804-887,909-1006,1125-1176,1222-1279` already caches line counts,
skips unchanged copies, handles divergence, and applies pull freshness checks.

## Goals / Non-Goals

**Goals:**

- Measure exact per-phase CPU and memory (selection, staging, `gitleaks` scan, literal/carrier
  expansion, sorting, replacement, JSON validation, placement) after `protect-transcript-metadata`
  lands, and stop with evidence if the bottleneck has already vanished.
- Eliminate irrelevant per-line probes in the `awk` pass and per-line `jq` process forks in
  `checked[]` validation while maintaining strict behavioral parity with the post-`protect-transcript-metadata`
  reference gate (bytes, holds, failures, counters, `.message.model` protection).
- Fail closed on hard `awk` errors or output truncation while keeping the soft-miss -> string-pass
  contract intact.

**Non-Goals:**

- Adding a push-side freshness window skip (risks losing `SessionEnd` tails or letting older remote
  copies win).
- Introducing a speculative incremental tail-only scanner when full-gate latency is already bounded.

## Decisions

1. **Profile every phase after `protect-transcript-metadata` before optimizing.**
   Removing thousands of false-positive findings in `protect-transcript-metadata` may drastically
   reduce sync CPU on its own. Instrument/profile each phase separately so we optimize only measured
   bottlenecks and record before/after CPU, memory, and deterministic operation counts.

2. **Line-indexed `awk` pass with stable global rank merging.**
   After deduplicating `(lo, hi, needle)` keeping first rule and sorting in stable descending length
   order (yielding global rank `0..n-1`), assign narrow spans (`hi - lo < 32`, i.e., `<= 32` lines)
   into `bucket[ln, k] = rank` and rare wider spans (`hi - lo >= 32`) into `wide[]` (also in global
   rank order). On each line `NR`:
   - Fast-path `print; next` in O(1) when `!(NR in count)` and no wide span covers `NR`.
   - When both `bucket[NR, *]` and active `wide[]` cover `NR`, merge the two sorted rank lists in
     ascending global rank order `rank` so a longer wide-span needle ALWAYS runs before a shorter
     single-line needle (and equal-length needles keep exact first-rule priority!).
   - Clear `applied` only for the active candidate ranks on `NR`.
   - Distinguish soft literal-miss status (e.g., exit `3`) from hard awk errors (any other non-zero
     exit or output line count != input line count), failing closed on hard errors!

3. **Batch `checked[]` JSON validation into a single `jq` pass.**
   Replace the per-line `for ln in "${(@u)checked}"; do ... jq -e .` fork loop at
   `state-gate.zsh:809-825` with a single `jq` (or lightweight batched) validation pass over the
   staged checked lines, feeding only failing/residual/bare-quote lines into
   `gate_redact_line_strings` while guaranteeing `.message.model` protection cannot be undone.

4. **Safe concurrent-writer handling in `state-sync.zsh`.**
   Verify consistent complete-prefix copying/retry on growing or replaced sources (never regressing
   a concurrently advanced destination, preserving `diverged` branches and same-line-count
   replacement guards, and handling a `claudeStatePushCmd` trigger while a sync is already running).

## Risks / Trade-offs

- **Subtle rank-order regressions on wide/overlapping spans:** _Mitigation:_ differential unit tests
  specifically covering `32`/`33`/`34`-line spans, long-wide-vs-short-narrow overlap, equal-length
  different rules, duplicates, and dense overlap against the post-`protect-transcript-metadata`
  reference implementation.
- **Unresolved findings with bogus/missing literals:** Preserve explicit unresolved-finding checks
  (from `protect-transcript-metadata`) so a scanner report naming an unredactable/nonexistent token
  cannot silently pass with byte-identical output.
