# Tasks

## 1. Fail-Closed Metadata Preservation and Encoded-Carrier Fix in `state-gate.zsh`

- [x] 1.1 Keep `files/config/gitleaks-state.toml` free of model-ID allowlists and verify `nix/scripts.nix` (`FLAKELAB_STATE_GATE_CONFIG`) fails closed rather than silently falling back when the configured gate file is missing or unreadable.
- [x] 1.2 Update `files/scripts/lib/state-gate.zsh` (`gate_redact_transcript`) so an exact allowlisted model ID (`claude-mythos-5-2`) flagged solely by `generic-api-key` is preserved ONLY at verified Claude assistant `.message.model` JSON paths (no overlapping non-exempt finding), while all other positions (non-model assignments, same-line content/tool occurrences, other JSON keys, and `gate_history_candidate` shell history) remain redacted and explicit prior decisions (`allow`/`keep`/`delete`) are honored.
- [x] 1.3 Fix the mixed literal+encoded bypass in `files/scripts/lib/state-gate.zsh` (`gate_redact_transcript`) so every reported location—both literal and encoded (Base64/hex/percent)—is resolved and verified against residual non-exempt findings, and tighten `gate_scan` (`matched != total`) and `gate_fingerprint` error handling to fail closed.
- [x] 1.4 Verify both `files/scripts/nix-backup` invocation paths (full backup and state-only `flakelab-state-sync.service` triggered by timer and `nix/home/claude.nix` `claudeStatePushCmd`, including batched staging, push-before-pull, and `agy` sidecar paths) route through the corrected gate.

## 2. Fail-Closed One-Shot Archive Repair Helper

- [x] 2.1 Implement a standalone one-shot repair helper (never invoked by normal `state-sync.zsh`) that acquires the exclusive `nix-backup` lock fatally, supports `--dry-run` preview with counts, keeps all staging/preimage files outside `stateRoot`, and rejects symlinks, conflict copies, divergent IDs, partial lines, concurrent growth, or unmapped findings.
- [x] 2.2 Patch ONLY verified assistant `.message.model` positions in the existing gated archive copy, compare against an independently re-gated local original, verify all other redactions (refusing `requestedModel`, `params.model`, `toolUseResult.resolvedModel`, `attachment.identity.modelId`, or any other delta), run a residual `gitleaks` scan, verify destination preimage is unchanged right before same-FS atomic rename, and confirm idempotency on a second run plus rollback from preimage.

## 3. Pinned-`gitleaks` Integration Checks and Regression Suite

- [x] 3.1 Add a dedicated pinned-`pkgs.gitleaks` integration check in `nix/checks.nix` (bypassing `test-nix-backup`'s fake stub on PATH) constructing all synthetic fixtures dynamically at runtime so `gitleaks dir` stays green on the repo itself.
- [x] 3.2 Cover all cases in tests (`nix/checks.nix` real-binary suite + `files/scripts/test-nix-backup`): plain assistant model, non-model trigger + assistant model, same-line model + second secret, nested/escaped JSON, runtime-constructed suffixed credential, mixed literal + Base64/hex/percent in both orders, `github-pat` other rule, `gate_history_candidate`, prior delete decision, partial unmapped `gate_scan` refusal, repair `--dry-run`/idempotency/`requestedModel` refusal/concurrent-destination-change refusal.
- [x] 3.3 Run `test-nix-backup`, `test-state-gate`, `make lint`, `nix fmt`, the single new check (`nix build .#checks.x86_64-linux.state-gate`; the pull request's CI runs `nix flake check`), `gitleaks dir openspec/`, and `openspec validate protect-transcript-metadata --strict`.
