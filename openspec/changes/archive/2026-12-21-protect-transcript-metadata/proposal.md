# Proposal

## Why

When a Claude Code JSONL transcript contains a non-model assignment matching a model identifier
(such as `claude-mythos-5-2`), `gitleaks` (`generic-api-key`) flags that string and
`files/scripts/lib/state-gate.zsh` expands the single finding across every literal occurrence in
the file, replacing every assistant turn's `message.model` field with `[REDACTED:generic-api-key]`.
This destroys model attribution for downstream spend accounting and multiplies redaction work.
Separately, empirical audit reproduced a baseline defect in `state-gate.zsh`: when a finding
appears both literally on one line and encoded (e.g., Base64) on another line, literal expansion
short-circuits carrier search and returns exit 0 while leaving the encoded secret unredacted.
Because Claude deletes local transcripts after `claudeCleanupPeriodDays` (30 by default, a
deployment may set it lower), fixing the transcript gate and defining an audited one-shot repair
path is time-sensitive.

## What Changes

- Keep `files/config/gitleaks-state.toml` unchanged so the shared scanner (also used by zsh history
  gating) never suppresses real or non-metadata assignments.
- Update `files/scripts/lib/state-gate.zsh` (used by `files/scripts/nix-backup` and
  `files/scripts/lib/state-sync.zsh` across both scheduled full backup and state-only sync
  triggered by timer and `nix/home/claude.nix`'s `claudeStatePushCmd`) to:
  - Preserve ONLY verified exact allowlisted assistant `message.model` JSON path values (starting
    with `claude-mythos-5-2`) under exact rule `generic-api-key`, assistant record shape, JSON path
    `.message.model`, and zero overlapping non-exempt findings — while continuing to redact every
    other position (including non-model assignments, `requestedModel`, tool parameters, identical
    values elsewhere on the same line, and zsh history).
  - Fix the baseline mixed literal+encoded bypass in `gate_redact_transcript` so every reported
    location (literal AND encoded carriers) receives a verified disposition and passes residual
    `gitleaks` verification, failing closed on unmapped findings or a malformed scanner report
    (`gate_scan`), fingerprint errors, or absent gate config (`FLAKELAB_STATE_GATE_CONFIG`).
- Add a real pinned `pkgs.gitleaks` integration check in `nix/checks.nix` (alongside the stubbed
  `files/scripts/test-nix-backup` unit suite) exercising real scanning and redaction.
- Provide a separate, fail-closed one-shot repair helper for already-redacted archive files while
  intact local originals exist, operating under the exclusive `nix-backup` lock, staging outside
  `stateRoot`, patching ONLY verified assistant `message.model` positions, and verifying unchanged
  preimages before atomic same-filesystem replacement.

## Capabilities

### New Capabilities

- `transcript-secret-gate`: rules governing how transcript secret gating preserves verified exact
  assistant `message.model` metadata, closes literal+encoded and partial-mapping bypasses, and
  constrains audited archive repair.

### Modified Capabilities

None.

## Impact

- Scripts and config: `files/scripts/lib/state-gate.zsh`, `files/scripts/lib/state-sync.zsh`,
  `files/scripts/nix-backup`, new `files/scripts/transcript-model-repair`. `nix/scripts.nix`
  already exports `FLAKELAB_STATE_GATE_CONFIG` and stays unchanged;
  `files/config/gitleaks-state.toml` stays intact with no global allowlist bypass.
- Tests and checks: `files/scripts/test-nix-backup`, new real-gitleaks suite
  `files/scripts/test-state-gate` registered in `Makefile` and `nix/checks.nix` (`state-gate`).
- Docs: `known-issues.md` (the repair run and its rollback), `ARCHITECTURE.md` (held findings).
- Downstream: restores accurate model attribution for spend ingestion and establishes a sound,
  fail-closed reference oracle before `reduce-state-sync-cpu`.
