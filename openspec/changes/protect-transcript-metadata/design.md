# Design

## Context

Empirical testing against the pinned `gitleaks 8.30.1` binary established three crucial facts:

1. A bare assistant line `{"type":"assistant","message":{"model":"claude-mythos-5-2",...}}` does
   NOT trigger `gitleaks` by itself; `generic-api-key` fires when `claude-mythos-5-2` appears in a
   non-model assignment (e.g., an API key or token assignment in conversation text/tool output),
   and `files/scripts/lib/state-gate.zsh:649-677` (`gate_literal_lines`) then replaces every literal
   occurrence of that string across the entire transcript, clobbering every assistant
   `.message.model` field.
2. Top-level `[[allowlists]]` `rules = [...]` is silently ignored by `gitleaks 8.30.1` (creating a
   global bypass across all rules). Even `targetRules = ["generic-api-key"]` or per-rule
   `[[rules.allowlists]]` exempts non-model assignments and zsh history (`gate_history_candidate`),
   bypassing fingerprint decisions before `state-gate.zsh:634-640`.
3. `files/scripts/lib/state-gate.zsh:649-675` has a baseline defect: when one secret appears both
   literally and Base64-encoded in the same file, `literal_done[${fp}]=1` skips
   `gate_encoded_carriers` and returns 0 while leaving the Base64 line unredacted. Additionally,
   `state-gate.zsh:109-123` (`gate_scan`) checks `matched == 0` instead of `matched != total`, and
   `state-gate.zsh:634` continues on fingerprint failure.
4. Both full backup and state-only sync run through `files/scripts/nix-backup` sourcing
   `files/scripts/lib/state-sync.zsh` and `files/scripts/lib/state-gate.zsh` (invoked by
   `flakelab-backup.service`, `flakelab-state-sync.service`, timer, and
   `nix/home/claude.nix:118-131` `claudeStatePushCmd`), with config injected via
   `nix/scripts.nix:497-528` (`FLAKELAB_STATE_GATE_CONFIG`). `files/scripts/test-nix-backup`
   shadows `gitleaks` on PATH with a stub, so real `gitleaks` config/behavior requires a dedicated
   pinned-binary check in `nix/checks.nix`.

## Goals / Non-Goals

**Goals:**

- Preserve ONLY verified exact assistant `.message.model` values (`claude-mythos-5-2`) during
  transcript transformation while keeping `files/config/gitleaks-state.toml` untouched so scanner
  coverage over non-metadata assignments and shell history stays 100% intact.
- Fix the mixed literal+encoded bypass, partial unmapped-finding check (`matched != total`),
  fingerprint failure handling, and missing-config fallback so the gate fails closed everywhere.
- Ship an audited, lock-protected, preimage-verified one-shot repair helper for previously redacted
  archive transcripts before 7-day local retention expires.
- Test with the REAL pinned `pkgs.gitleaks` binary in `nix/checks.nix` without committing any
  synthetic credential strings that trip repository secret scanning.

**Non-Goals:**

- Rewriting `state-gate.zsh` redaction performance (handled in `reduce-state-sync-cpu` after this
  corrected gate establishes the reference oracle and post-fix CPU is profiled).
- Weakening `gitleaks-state.toml` or exempting `requestedModel`, `params.model`, or arbitrary JSON
  keys.

## Decisions

1. **Protect `.message.model` in `state-gate.zsh` transformation rather than `gitleaks-state.toml`.**
   Leave `files/config/gitleaks-state.toml` strictly default (`useDefault = true`). When
   `gate_redact_transcript` processes a `generic-api-key` finding whose exact secret is in a small
   explicitly allowlisted model-ID set (`claude-mythos-5-2`), apply redaction to every non-exempt
   position while sparing ONLY the verified `.message.model` string on Claude assistant JSONL
   records (`type == "assistant"` and `.message.model == <exact id>`), provided no other non-exempt
   finding overlaps that position. If the same line ALSO contains that value in content/tool text
   or holds another secret, redact the non-exempt fields via structured JSON string transformation
   and validate JSON + residual `gitleaks` scan before returning success.
   _Alternative rejected:_ `gitleaks-state.toml` `[[allowlists]]` / `[[rules.allowlists]]` — proven
   to suppress non-model assignments and history matches and bypass prior fingerprint decisions.

2. **Fix mixed literal+encoded redaction and fail-closed checks now.**
   In `gate_redact_transcript`, do NOT suppress `gate_encoded_carriers` for a finding line simply
   because another line held the secret literally (`literal_done[${fp}]` may only deduplicate
   repeated whole-file literal scans, never skip encoded carrier resolution on lines where the
   needle does not appear literally). Fail closed when `gate_scan` finds `matched != total`, when
   `gate_fingerprint` fails, or when `FLAKELAB_STATE_GATE_CONFIG` is configured but unreadable.
   Verify non-exempt findings do not survive redaction.

3. **Strict one-shot repair helper outside normal sync.**
   - Acquires the exact `nix-backup` exclusive lock (`files/scripts/nix-backup:553-575`) with lock
     acquisition failure treated as fatal (never warn-and-proceed).
   - Stores raw staging, reports, and gated preimage backup strictly outside `stateRoot` (so
     Syncthing never replicates temp files or preimages).
   - Takes stable snapshots of source and destination, refuses symlinks, Syncthing conflict files,
     divergent line/message/request IDs, duplicate/unknown JSON keys, partial lines, concurrent
     growth, or unmapped findings.
   - Patches ONLY verified assistant `.message.model` positions in the existing gated copy, verifies
     exact agreement with an independently re-gated local original, confirms every remaining
     redaction and runs a residual `gitleaks` scan, re-verifies the destination preimage digest is
     unchanged right before atomic same-filesystem rename, and requires a clean no-op second run.

4. **Construct test secret strings dynamically at runtime.**
   Never embed literal `key=secret` assignments in OpenSpec docs or test source files that could
   trip `.pre-commit-config.yaml` or CI's `gitleaks` scan; concatenate synthetic fixtures at
   runtime and verify `gitleaks dir` passes on all added files.

## Risks / Trade-offs

- **Extra JSON inspection on lines holding an allowlisted model ID:** Only runs when a transcript
  actually has a `generic-api-key` finding matching an exact allowlisted model ID, so normal
  transcripts pay zero extra cost.
- **Residual archive repair scope:** Other keys like `requestedModel` or `params.model` that were
  redacted in past runs stay redacted by design rather than risking unverified broad restoration;
  downstream spend accounting reads assistant `message.model` only.
- **7-day local retention window:** Land this PR and run the audited repair promptly so intact
  local originals are still available.
