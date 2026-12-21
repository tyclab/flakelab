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
- Fix the mixed literal+encoded bypass, the unmapped-finding check, fingerprint failure handling,
  and missing-config fallback so the gate fails closed everywhere.
- Ship an audited, lock-protected, preimage-verified one-shot repair helper for previously redacted
  archive transcripts while their local originals still exist.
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
   needle does not appear literally). Fail closed when `gate_scan`'s report is not a list of
   complete findings (a `Tags` list, a non-empty `Secret` and `Match`) or names any file that is
   not exactly one of the staged regular files (a prefix count let a name the scanner and `jq`
   decode differently through), when `gate_fingerprint` fails, or when the gate config is missing
   or unreadable. Verify non-exempt findings do not survive redaction.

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

4. **Kept-field rules as built.** Only Claude transcripts keep the field (`backup_transcript_copies`
   with kind `claude`, and a review delete under `~/.claude/projects`); Codex and agy transcripts
   redact every occurrence. A carrier line of a kept model ID is classified once per
   finding by one `jq` pass (a line another finding's literal or encoded pass already queued is
   never exempt): `spare` (its only occurrence of the ID is the verified
   `.message.model`), `struct` (the verified field plus other occurrences: every string and key
   holding the ID is redacted, then `.message.model` set back, and the line must hold the ID exactly
   once; two keys that would become one fail the line), or `plain` (no verified field: literal
   redaction as before). Occurrences are counted only in non-empty strings and keys (jq splits an
   empty string into no parts). Whether a file is transformed follows from the queued edits, never
   from the review count. A finding reported only on
   `spare` lines is the scanner flagging the metadata itself: nothing is redacted, counted or held
   for it. Rulings on the model ID's fingerprint govern every other position: `allow` leaves them
   all, `keep` and an undecided finding redact them in the synced copy, a `delete` scrubs them in
   the local file and spares the verified field there too. Other secrets on the same line are
   redacted by their own findings first.

5. **Residual re-scan for every caller.** `gate_redact_transcript` ends with `gate_verify_redacted`:
   the redacted copy is scanned again (one `gitleaks` run per transcript that had findings, about
   40 ms) and any finding that had to go, other than a kept ID on `spare` lines, fails the file.
   `gate_scrub_transcript`'s own re-scan moved there; it scrubs when the redacted copy differs
   from the scanned one (not by the count of held findings, which a kept-model line can leave at
   zero) and replaces the local file by `exchange_swap` against the scanned copy's digest, so a
   session that appended meanwhile keeps its file; the file the exchange took out becomes the
   pre-scrub copy. A finding tagged only `decoded:unicode` (a
   JSON `\u` escape) goes to the structured pass below, never to a raw span replacement that could
   clobber the verified field. Any other decoded finding resolves the encoded runs on its reported
   lines, beside the once-per-fingerprint literal pass. For every literal secret the gate knows,
   its deterministic encodings (Base64 at the three alignments with the edge characters trimmed,
   hex, percent-encoded and `@uri`; no length floor, as the literal search has none) are searched
   as fixed strings in any letter case (`grep -i -F`, the matched bytes taken from the file) in
   the whole file and their lines handled as encoded carriers; a tool that fails while the forms
   are built or searched fails the file. Then one structured pass redacts, in parsed strings and
   keys, every needle the raw text does not show (escaped copies), and must leave none. The
   literal pass's `awk` status is checked (3 means no change, anything else but 0 fails), and the
   redacted copy must hold the same records as the original (line count, per-line `type`, `uuid`,
   `requestId`, `message.id` and its number of values, so two keys that became one fail) and end
   like it (a last line without a newline stays so) before it replaces or is placed.
   `gate_verify_redacted` scans the copy with the gate config extended by one literal rule per
   known secret (`flakelab-known-<n>`, the secret escaped as a regular expression), so gitleaks'
   own decoders (Base64, hex, percent, `\u`, nested to depth 5) find forms no fixed string lists:
   partial percent, Base64 of a JSON-escaped form. A decoded known-rule finding is replaced by its
   reported span (columns are byte offsets, one too high after line 1 in gitleaks 8.30.1) and the
   copy scanned again; anything still found fails the file. Review previews are cut from the
   verified copy, after the verdict; a file that fails is recorded without one. A value of a
   secret, a finding or an encoding reaches `jq`, `grep` and `awk` through stdin or a private
   0600 file, never argv. Session side files (`backup_side_files`, plain text, literal
   replacement) had the same bypass; a decoded finding, any encoding of a known secret, a failed
   form search or a finding in the redacted copy's known-rule scan holds the side file back under
   that path's existing rule that a secret not matched literally keeps the file on this box.
   agy's `.meta.json` sidecars are staged and scanned in one batch, and one with a finding not
   ruled `allow` is not written; a dry run says it would write only those the gate passes.
   agy-cleanup keeps a conversation whose sidecar lacks what agy's list gives now (`agy_meta_rows`
   and `agy_meta_merge` are shared with the backup).

6. **Config.** `gate_config` takes `FLAKELAB_STATE_GATE_CONFIG`, else the checkout's
   `files/config/gitleaks-state.toml` resolved when the library is sourced (the old in-function
   `$0` fallback named the function under zsh and never resolved); either one missing or
   unreadable fails the scan, never gitleaks' built-in rules. `nix-backup`'s `check_state_root`
   checks it before any state-root write, so a missing config writes nothing there (memory and its
   manifest included). `nix/scripts.nix` already exports the store path and is unchanged.

7. **Repair helper as built: `files/scripts/transcript-model-repair`.** Not a `flakelab` command
   and not wrapped in `nix/scripts.nix`: it is a one-shot tool, and the deployed store copy of
   `files/scripts` holds it beside `nix-backup`, run under that wrapper's environment.
   - Lock: `nix-backup`'s `${FLAKELAB_BACKUP_ROOT}/.backup.lock` with `flock -n`, opened read-only
     as an existing regular file that is not a link (its inode checked after the open), never
     created or truncated; no `flock`, no lock file or a held lock stops it before anything is
     read. `SYNC_ARTIFACT_GLOBS` and
     `is_sync_artifact` moved from `nix-backup` into `lib/state-sync.zsh` for it.
   - Paths and options: the archive root must be link-free (`:a` equal to `:P`); the work,
     originals and rollback folders are used as the filesystem resolves them (`:P`), so the
     containment check sees the path that is written. An option value that is empty or starts
     with `-` is a usage error, and `--rollback` with any other option or path is one.
   - Work folder: `~/.local/state/flakelab/transcript-model-repair/run-<UTC>-<pid>`; only the new
     run folder is made 0700. It is refused inside the state root or the archive root; the stage of
     raw originals
     is removed on exit, `report.tsv` (counts and reasons, no content), `manifest.tsv` and the
     preimages stay for rollback.
   - Candidates: archived copies holding the placeholder (a fixed-string search, then parsed per
     file, so any JSON spacing counts) with an assistant `.message.model` placeholder; a folder of
     the archive it cannot list, a search or read error exits 1, and a line that is not a JSON
     object refuses its file. Whether the archived copy has such a placeholder is decided before
     the original is looked for: one without has nothing to repair and needs no original. Repeated paths are
     one candidate. Conflict copies beside the archived copy or the original, a partial last line
     in either, invalid UTF-8 and duplicate keys refuse the file. The original's first N lines (N = the copy's lines; the session
     may have grown) are scanned and gated with the current gate and decisions. Each line must
     carry the same `uuid`, `message.id` and `requestId` and parse to the same value as the gated
     line, except an assistant `.message.model` placeholder where the gate keeps a model ID and the
     lines are otherwise equal; that field is replaced in the copy's own bytes (the one placeholder
     occurrence whose replacement yields the gated value). Duplicate keys are found by comparing
     `jq --stream` leaf counts with the parsed ones; an unknown-key list is not needed, as every key
     must agree with the gated original.
   - Before the replacement: changed lines must equal the planned ones, every other placeholder
     must remain, the result must parse equal to the gated original and the residual scan must
     pass. The preimage is saved, checked and synced, the repaired copy is put beside the archived
     one (`exchange_prepare`, `.<name>.flakelab-tmp.*`, synced), then the manifest record
     (`manifest 2`: absolute destination, both digests, absolute preimage and that file) is
     appended and synced. Right before the exchange, links, conflict copies, the original's last
     newline, its line count and its gated prefix digest are checked again. `exchange_swap`
     (`lib/state-sync.zsh`, `mv --exchange`, coreutils 9.5 or later) swaps the repaired copy in;
     the file swapped out must be the preimage, otherwise it is swapped back and the repaired copy
     kept in the run's `rejected/`. A second write that lands before the swap back leaves both
     files where the manifest names them and fails the run; nothing the exchange took out is
     deleted unless it is the preimage or the repaired copy. A copy left as it was gets a `kept`
     record. `report.tsv` records each file's outcome.
   - `--rollback <run>` refuses a manifest without its head line, with a malformed record or
     without a final newline, and puts each preimage back by the same exchange only where the copy,
     reached without links, still has the digest that run wrote; a copy already back to its
     preimage counts as done. A recorded file beside the copy that holds neither digest is a write
     a stopped run took out: over the repaired copy it is swapped back in, otherwise both stay and
     are reported; one that holds either digest is removed.

8. **Construct test secret strings dynamically at runtime.**
   Never embed literal `key=secret` assignments in OpenSpec docs or test source files that could
   trip `.pre-commit-config.yaml` or CI's `gitleaks` scan; concatenate synthetic fixtures at
   runtime and verify `gitleaks dir` passes on all added files. The real-scanner suite derives its
   values from fixed seeds (each with a digit and both letter cases, so the scanner reports them on
   every run) and fails, not skips, without gitleaks unless `TEST_STATE_GATE_SKIP=1`; `nix develop`
   provides gitleaks.

## Risks / Trade-offs

- **Extra JSON inspection on lines holding an allowlisted model ID:** Only runs when a transcript
  actually has a `generic-api-key` finding matching an exact allowlisted model ID, so normal
  transcripts pay zero extra cost.
- **Residual archive repair scope:** Other keys like `requestedModel` or `params.model` that were
  redacted in past runs stay redacted by design rather than risking unverified broad restoration;
  downstream spend accounting reads assistant `message.model` only.
- **Residual re-scan cost:** one extra `gitleaks` run per transcript with findings, measured at
  about 40 ms each; a transcript without findings is not re-scanned.
- **Local retention window:** Claude deletes local transcripts after `claudeCleanupPeriodDays`
  (30 by default, `nix/options.nix`; a deployment may set it lower). Run the audited repair while
  intact local originals are still available.
