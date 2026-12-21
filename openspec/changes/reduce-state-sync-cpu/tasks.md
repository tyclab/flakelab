# Tasks

## 1. Post-Gate Phase Profiling

- [ ] 1.1 After `protect-transcript-metadata` lands, profile `flakelab-state-sync.service` separating selection, staging, `gitleaks` scan, literal/carrier expansion, sort, `awk` replacement, `checked[]` JSON validation, and placement CPU/memory; record baseline metrics and stop without speculative caching if latency is already bounded.

## 2. Line-Indexed Redaction and Batched Validation in `state-gate.zsh`

- [ ] 2.1 Refactor the `awk` pass in `files/scripts/lib/state-gate.zsh` to fast-path unaffected lines in O(1), merge per-line narrow buckets and active wide spans in stable global rank order (longest-needle-first, equal-length first-rule), clear `applied` per active line only, and distinguish soft literal misses (exit 3) from hard `awk` errors or line-count truncation (failing closed on hard errors).
- [ ] 2.2 Replace the per-line `jq -e .` fork loop over `checked[]` (`state-gate.zsh:809-825`) with a single batched JSON validation pass, preserving `gate_redact_line_strings` fallback semantics for escaped quotes, trailing backslashes, structural keys, and invalid JSON without undoing verified assistant `.message.model` protection.
- [ ] 2.3 Verify `files/scripts/lib/state-sync.zsh` preserves zero push-side freshness skips, consistent complete-prefix copy/retry on growing or concurrently replaced sources, no regression of concurrently advanced destinations, parked/diverged branch handling, and bounded catch-up when a `claudeStatePushCmd` fires during an active run.

## 3. Differential Equivalence and Performance Verification

- [ ] 3.1 Add differential equivalence tests in `files/scripts/test-nix-backup` comparing the optimized path against the post-`protect-transcript-metadata` reference on: unaffected lines, duplicates, `32`/`33`/`34`-line spans, short narrow inside long wide span, equal-length different rules, repeated literals, escaped quotes, trailing backslashes, invalid JSON, hard awk error refusal, unresolved-finding refusal, and identical review counters/holds.
- [ ] 3.2 Add synthetic large sparse and dense transcript benchmarks measuring deterministic operation counts, before/after CPU time, and peak memory, plus concurrent-growth / same-line-count-replacement / active-hook tests.
- [ ] 3.3 Run `test-nix-backup`, `make lint`, `nix fmt`, `nix flake check`, `gitleaks dir openspec/`, and `openspec validate reduce-state-sync-cpu --strict`.
