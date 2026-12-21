# Tasks

## 1. Fail-Closed Metadata Preservation and Encoded-Carrier Fix in `state-gate.zsh`

- [x] 1.1 Keep `files/config/gitleaks-state.toml` free of model-ID allowlists and verify `nix/scripts.nix` (`FLAKELAB_STATE_GATE_CONFIG`) fails closed rather than silently falling back when the configured gate file is missing or unreadable.
- [x] 1.2 Update `files/scripts/lib/state-gate.zsh` (`gate_redact_transcript`) so an exact allowlisted model ID (`claude-mythos-5-2`) flagged solely by `generic-api-key` is preserved ONLY at verified Claude assistant `.message.model` JSON paths (no overlapping non-exempt finding), while all other positions (non-model assignments, same-line content/tool occurrences, other JSON keys, and `gate_history_candidate` shell history) remain redacted and explicit prior decisions (`allow`/`keep`/`delete`) are honored.
- [x] 1.3 Fix the mixed literal+encoded bypass in `files/scripts/lib/state-gate.zsh` (`gate_redact_transcript`) so every reported location—both literal and encoded (Base64/hex/percent)—is resolved and verified against residual non-exempt findings, and tighten `gate_scan` (a complete report whose every file is exactly a staged file) and `gate_fingerprint` error handling to fail closed.
- [x] 1.4 Verify both `files/scripts/nix-backup` invocation paths (full backup and state-only `flakelab-state-sync.service` triggered by timer and `nix/home/claude.nix` `claudeStatePushCmd`, including batched staging, push-before-pull, and `agy` sidecar paths) route through the corrected gate.

## 2. Fail-Closed One-Shot Archive Repair Helper

- [x] 2.1 Implement a standalone one-shot repair helper (never invoked by normal `state-sync.zsh`) that acquires the exclusive `nix-backup` lock fatally, supports `--dry-run` preview with counts, keeps all staging/preimage files outside `stateRoot`, and rejects symlinks, conflict copies, divergent IDs, partial lines, concurrent growth, or unmapped findings.
- [x] 2.2 Patch ONLY verified assistant `.message.model` positions in the existing gated archive copy, compare against an independently re-gated local original, verify all other redactions (refusing `requestedModel`, `params.model`, `toolUseResult.resolvedModel`, `attachment.identity.modelId`, or any other delta), run a residual `gitleaks` scan, verify destination preimage is unchanged right before same-FS atomic rename, and confirm idempotency on a second run plus rollback from preimage.

## 3. Pinned-`gitleaks` Integration Checks and Regression Suite

- [x] 3.1 Add a dedicated pinned-`pkgs.gitleaks` integration check in `nix/checks.nix` (bypassing `test-nix-backup`'s fake stub on PATH) constructing all synthetic fixtures dynamically at runtime so `gitleaks dir` stays green on the repo itself.
- [x] 3.2 Cover all cases in tests (`nix/checks.nix` real-binary suite + `files/scripts/test-nix-backup`): plain assistant model, non-model trigger + assistant model, same-line model + second secret, nested/escaped JSON, runtime-constructed suffixed credential, mixed literal + Base64/hex/percent in both orders, `github-pat` other rule, `gate_history_candidate`, prior delete decision, partial unmapped `gate_scan` refusal, repair `--dry-run`/idempotency/`requestedModel` refusal/concurrent-destination-change refusal.
- [x] 3.3 Run `test-nix-backup`, `test-state-gate`, `make lint`, `nix fmt`, the single new check (`nix build .#checks.x86_64-linux.state-gate`; the pull request's CI runs `nix flake check`), `gitleaks dir openspec/`, and `openspec validate protect-transcript-metadata --strict`.

## 4. Review Round 1 (Codex review of a7247cc)

- [x] 4.1 Gate: validate the scanner report's schema and map every reported file exactly; count occurrences only in non-empty strings and keys; apply queued redactions whatever the review count; send `decoded:unicode` findings and escaped copies through one structured JSON pass that fails on colliding keys; redact the Base64/hex/percent encodings of every known literal secret across the file and mask them in previews; keep the field in Claude transcripts only; reset the per-file counters on entry.
- [x] 4.2 Sync: check the gate config before any state-root write; gate agy `.meta.json` sidecars before writing them; check the literal pass's `awk` status and the redacted copy's records before it replaces or is placed.
- [x] 4.3 Repair: open the existing lock read-only without links; reject empty option values; resolve paths physically and bind absolute link-free paths in the manifest; write and sync the preimage and manifest record before an `mv --exchange` that verifies the swapped-out file, for repair and rollback; refuse incomplete manifests, conflict copies beside the original, a partial original, an original that changes while gated, invalid UTF-8 and unreadable archives; discover candidates in any JSON spacing; make only the new run folder private; dedupe paths and report each outcome.
- [x] 4.4 Tests and docs: deterministic fixtures; the real-scanner suite fails without gitleaks unless `TEST_STATE_GATE_SKIP=1` and the dev shell provides gitleaks; mixed-encoding cases assert the copy, its records and its redactions; a regression case for every finding above that fails on a7247cc; the runbook works from either backup unit; the retention wording names the module default.

## 5. Review Round 2 (Astra review of 9650590)

- [x] 5.1 G1 encoded forms: forms matched in any letter case with no length floor, and the verify scan carries one literal rule per known secret so gitleaks' decoders find partial percent, mixed-case hex and Base64 of an escaped form; decoded spans are replaced and the copy scanned again; side files rescanned the same way.
- [x] 5.2 G2 a failing tool while forms or carriers are built or searched fails the file.
- [x] 5.3 G3 previews are cut from the verified copy after the verdict, none for a failed file.
- [x] 5.4 G4 the report must be one JSON document and no `File` may hold a NUL.
- [x] 5.5 G5 `Tags` (a list of strings) and `Description` are required, no defaults.
- [x] 5.6 G6 values reach `jq`, `grep` and `awk` through stdin or private files, never argv (gate, history, side files, agy metadata merge).
- [x] 5.7 G7 record ids carry each record's value count, so a literal redaction that merges two keys fails the file.
- [x] 5.8 G8 a last line without a newline stays without one in the redacted copy.
- [x] 5.9 G9 a line already queued by another finding is never model-exempt, and the scrub is decided by the copy differing.
- [x] 5.10 G10 a review delete replaces the local file by `exchange_swap` against the scanned copy; the swapped-out file is the pre-scrub copy, a changed file is left and offered again.
- [x] 5.11 G11 agy-cleanup keeps a conversation whose sidecar lacks what agy's list gives now; a dry run names only sidecars the gate passes.
- [x] 5.12 R1 an option value starting with `-` is a usage error.
- [x] 5.13 R2 `--rollback` with any other option or path is a usage error.
- [x] 5.14 R3 the repaired copy beside the archived one is written before, and named in, the manifest record (`manifest 2`); rollback removes it.
- [x] 5.15 R4 no file the exchange took out is deleted: a double write keeps both, a failed swap back keeps the write, rollback puts a recorded write back over the repaired copy.
- [x] 5.16 R5 links, conflict copies, the original's newline, line count and gated prefix are checked again right before the exchange.
- [x] 5.17 R6 an archive folder that cannot be listed stops the discovery.
- [x] 5.18 R7 a copy changed at the exchange keeps its repaired copy in `rejected/`, checked by the race test.
- [x] 5.19 B1 the 12-character cutoff on encoded forms is removed: the literal search has no floor and a short secret's forms are searched too.
- [x] 5.20 N1 a copy with no placeholder in an assistant `.message.model` is counted as nothing to repair before its original is required.
- [x] 5.21 known-issues.md keeps the files beside a copy and points to `--rollback` instead of deleting them.
