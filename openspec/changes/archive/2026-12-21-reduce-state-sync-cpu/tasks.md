# Tasks

## 1. Post-Gate Phase Profiling

- [x] 1.1 Profile the state sync and record the baseline. Done before this change on real transcripts (design.md, Context); the before/after on synthetic data compares `protect-transcript-metadata` round 2 (`1978271`), which the real profile predates.

## 2. Line-Indexed Redaction and Batched Validation in `state-gate.zsh`

- [x] 2.1 Index the awk literal pass by line (`gate_literal_redact`), keeping deduplication, the stable longest-first order and exit 3 for an uncovered miss. Correction: the gate writes single-line spec entries only, so no wide-span merge is needed; the soft/hard status split and the line-count check (`gate_same_records`) were already in place.
- [x] 2.2 Validate the changed lines with one jq (`gate_json_objects`) and one awk (`gate_lines_holding`), `jq -e .` alone only for a line the jq does not list, the original read only for lines to redo. Under the same intent: fingerprints once per rule and secret (`gate_fingerprint_memo`), rulings from the loaded table, and one classifier call per kept ID in the re-scan.
- [x] 2.3 Verify the push leg of `state-sync.zsh` on the code and the tests: no freshness skip, snapshot staging with the half-written last line kept, grow-only placement by newline count, parked forks, `flock`; a session-end start during a run joins the running oneshot job and its tail comes with the next timer run.

## 3. Differential Equivalence and Performance Verification

- [x] 3.1 Differential tests in `test-nix-backup`: the indexed literal pass against the round-2 program on unaffected lines, duplicates, 32/33/34-line spans with and without a miss, a short needle inside a long span, equal-length rules, repeated literals and 120 pseudo-random specs; the batched validation against `jq -e .`. The whole gate was compared once against `1978271` on 33 synthetic cases with the real scanner (design.md, Results). The existing suites cover escaped quotes, trailing backslashes, invalid JSON, hard awk errors and unresolved findings.
- [x] 3.2 Synthetic sparse, dense and large-line transcripts built at runtime, before/after CPU and memory (design.md, Results); tool-call counts that do not grow with finding lines, growth during a scan and a run waiting for the lock in `test-state-gate`. Same-line-count copies stay as they are (existing test).
- [x] 3.3 Run `test-state-gate`, `test-nix-backup`, their flake checks (`state-gate`, `nix-backup`), `make lint`, `nix fmt`, `gitleaks dir openspec/` and `openspec validate reduce-state-sync-cpu --strict`; the full `make test` and `nix flake check` run in CI.

## 4. Claude's beta names

- [x] 4.1 Keep `interleaved-thinking-2025-05-14`, the one of the 22 beta names the pinned scanner reports, in `api-request` records' `.params.betas` of Claude transcripts (sync, full backup, review scrub), redacted everywhere else and in Codex and agy transcripts; `transcript-model-repair` leaves it off. Tests with the real scanner in `test-state-gate`, with the fake one in `test-nix-backup`. Correction: the brief expected `thinking-token-count-2026-05-13`, which is the keyword neighbour, not the name reported.

## Review

- A kept ID written with escapes in its verified field balanced a raw copy in a duplicate key that
  the parse drops, so the line was spared whole (model IDs too, before this change). Spare now also
  counts the decoded raw string tokens, and the structured pass picks such a line; test `dup-keys`.
- A failed listing or check of the changed lines records its reason and holds the file; the awk
  fault `holding` covers the check.
- The tool-call count test fails when the spies count nothing.
