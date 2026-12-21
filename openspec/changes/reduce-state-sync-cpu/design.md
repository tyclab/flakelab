# Design

## Context

`files/scripts/lib/state-gate.zsh` gates each transcript a sync pushes. After the scanner has
reported its findings, `gate_redact_body` walks them one by one (fingerprint, ruling, carrier
lines, classes of a kept ID), writes a spec of `(line, line, rule, needle)` entries, runs the awk
literal pass over the whole file, validates every changed line, runs the structured pass over the
lines whose parsed strings still hold a needle, and `gate_verify_redacted` scans the result again.

Baseline (task 1.1), measured before this change on a WSL workstation:

- Journal 2026-12-11 to 2026-12-21: 470 sync runs took 41.6 CPU-hours. A run costs about 58 s plus
  3.41 s per MB of whole transcripts staged (r = 0.92): every grown transcript is gated whole.
- One state-only push of 7 large Claude transcripts (285 MB) into an empty state root: main
  `af468c8` 1117 s user + 351 s sys (1024 s wall); `protect-transcript-metadata` round 1 (`9650590`)
  1283 s user + 374 s sys (1260 s wall). Per tool in round 1: gitleaks 850 s over 8 calls, jq 140 s
  over 35,660 calls, awk 64 s over 42 calls, sha256sum 5,752 calls (about 0 s), everything else
  under 3 s; zsh itself and its forks about 600 s.
- 104,701 generic-api-key redactions in state copies changed since 2026-12-14, 79,510 of them in
  an `api-request` record's `.params.betas`: one false finding per API call.

The real-transcript profile predates round 2 of `protect-transcript-metadata` (`1978271`), which
changed the gate again; the before/after figures below compare `1978271` with this change on
synthetic data built at runtime.

## Operator decisions (2026-12-21)

1. "Plan as written": build the planned awk and jq work (tasks 2.1–2.3, 3.1–3.3). A scanner that
   reads only the lines a transcript gained stays a non-goal.
2. "Keep beta names": exact known beta names in a Claude transcript's `api-request` records at
   `.params.betas[]` stay unredacted, as `protect-transcript-metadata` keeps the assistant
   `.message.model`: the structured, verified field only, Claude transcripts only, every other
   occurrence redacted, the scanner config unchanged.

## Goals / Non-Goals

**Goals:**

- Remove the per-line and per-finding work that does not depend on what a line holds, with the
  same bytes, holds, review records, counters and refusals as the round-2 gate.
- Keep every round-2 guarantee: no secret on a command line, and a tool that fails holds the file.
- Keep Claude's beta names where Claude Code writes them.

**Non-Goals:**

- A push-side freshness skip (it would lose a just-ended session's tail or let an older copy win).
- A tail-only scanner (decision 1).

## Decisions

1. **Indexed literal pass (task 2.1).** `gate_literal_redact` keeps the old program's
   deduplication (`lo, hi, needle`, first rule wins) and its stable longest-first order, groups the
   entries by line once, and holds each line only against its own candidates in that order; a line
   without one is printed as it is. Exit 3 still means a needle neither found nor covered, any other
   failure still holds the file, and `gate_same_records` already refuses a short or reordered copy
   (since `protect-transcript-metadata`). Correction to the plan: `gate_redact_body` writes only
   single-line entries, so there is no wide span to merge; a range is expanded line by line, which
   keeps the global order on every line. The 32/33/34-line cases are tested at unit level anyway.

2. **Batched validation of the changed lines (task 2.2).** One jq lists the changed lines that
   parse as one JSON object or array (`gate_json_objects`), one awk lists those that still hold one
   of their needles (`gate_lines_holding`); only a line the jq does not list is put to `jq -e .`
   alone, as every line was, and only the lines to redo are read from the original. The shell no
   longer holds the text of the changed lines: zsh's `read` takes one byte per system call
   (11 s of CPU for one 20 MB line, measured), and a fork costs more the more memory the shell
   holds.

3. **Per-finding forks batched (task 2.2's intent).** The finding loops forked a fingerprint
   (`sha256sum`) and a decision lookup per finding: once per line that holds a secret, so a
   transcript with one secret on 200 lines forked 200 times. A fingerprint is now worked out once
   per rule and secret in a run (`gate_fingerprint_memo`), decisions are read from the table
   `gate_decisions_load` filled, and the re-scan classifies the lines of each kept ID in one jq
   instead of a `sed` and a `jq` per finding line. The review and history paths are unchanged.

4. **Beta names (decision 2).** Of the 22 beta names Claude Code sends, the pinned gitleaks 8.30.1
   reports exactly one, `interleaved-thinking-2025-05-14`, under `generic-api-key`: as the element
   after a keyword-shaped neighbour (`thinking-token-count-2026-05-13`, `oauth-2025-04-20`), tested
   alone, in all 462 ordered pairs and in the full list both ways. Correction to the brief: the
   name flagged is that neighbour's successor, not `thinking-token-count-2026-05-13`.
   `GATE_KEPT_BETA_NAMES` holds that one name. The model ID's mechanism takes a kind: a kept beta
   name's verified field is an element of an array `.params.betas` of an `api-request` record; a
   line holding it there only is left alone, one holding it elsewhere too goes to the structured
   pass, which restores the elements by index; every other line is cleared as before. Set only for
   Claude transcripts (sync, full backup, review scrub); `transcript-model-repair` keeps it off,
   since the archive copies it compares with have their beta names redacted.

5. **State sync verified, not changed (task 2.3).** The push leg has no freshness skip; it gates a
   snapshot of each transcript, counts lines by newline (a half-written last line is kept as it is
   and counted once it is complete), writes only a copy with more lines (an advanced destination
   is never replaced), parks a fork before replacing it, and serialises runs with `flock`. A
   session-end hook that starts the unit during a run joins the running oneshot job; its tail
   arrives with the next timer run.

## Results (task 3.2)

One state-only push of one synthetic 20 MB Claude transcript, built at runtime, into an empty
state root with the real scanner: CPU seconds of the whole run, two runs each; "outside the
scanner" is the run's CPU minus gitleaks' own, from a third run with every tool timed. Peak memory
is gitleaks' (about 70 MB) on both sides.

| Data set                                                          | Before (`1978271`) | After      | Outside the scanner | jq calls |
| ----------------------------------------------------------------- | ------------------ | ---------- | ------------------- | -------- |
| sparse: 2,002 lines, one secret, the model ID set as a token      | 57.1, 51.7         | 43.6, 44.5 | 17.2 → 4.4          | 527 → 26 |
| dense: 2,151 lines, a secret every fifth turn                     | 48.9, 52.4         | 45.8, 45.7 | 22.8 → 8.4          | 688 → 39 |
| long lines: 402 lines, a secret in every fifth 200 KB tool result | 47.6, 46.3         | 43.4, 40.2 | 16.0 → 9.0          | 159 → 39 |

The scanner's own CPU varies by about 15 % between runs on the same data; it is untouched and is
now most of a run (850 s of the real profile). What remains outside it is the whole-file jq passes
of the round-2 checks and, under the `review` policy, the previews of held entries on long lines.

The whole gate was compared once with `1978271` on 33 synthetic cases with the real scanner
(models, literal and encoded secrets, escapes, invalid JSON, CRLF, half-written last lines, key
collisions, rulings from another box, a review). With the beta list emptied, exit codes, state-root
copies and local files are identical, logs differ only in paths and durations, and held entries
and rulings only in times, paths and order, which differs between two runs of `1978271` too.
With the list, the three cases holding the beta name differ only in the kept `.params.betas`
elements and their held entries.

## Risks / Open

- A beta name Claude Code adds later, and the scanner flags, stays redacted until it is listed.
- Copies pushed before this change keep their beta placeholders until their transcript grows and
  is gated again; `transcript-model-repair` restores `.message.model` only.
- The bare-quote check in the changed-line validation tests `(#s)\"*` without `extended_glob`, so
  a needle starting with a quote is caught only by its other clause; kept as it was.
- The structured pass still forks one jq per residue line (a line holding a kept ID both in and
  outside its verified field).
- Held entries follow the scanner's report order, which varies between runs.
- Under the `review` policy, the preview of a held entry on a long line is still masked in zsh,
  about 0.3 s per entry on a 200 KB line.
- Task 3.3's full gate (`make test`, `nix flake check`) runs in CI.
