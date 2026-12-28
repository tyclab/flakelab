# state-gate.zsh — the secret gate in front of every write to the state root,
# and the review of what it held back. Sourced by nix-backup, which defines
# every global and helper it reads.
#
# The gate sits in FRONT of the first write because sync clients keep version
# history: a token that reaches the synced copy once stays recoverable there.
# gitleaks detects, jq reads. History is held back a whole record at a time,
# transcripts are redacted per line. Nothing here stores a secret: a finding is
# its FINGERPRINT, rule:sha256(secret), which is what makes the held list and
# the decisions file safe to keep and to sync — though a low-entropy secret is
# guessable from a plain sha256, so the decisions file stays sensitive like the
# rest of the state root. Held is not a failure; a scanner that cannot RUN is.

# Local, per-machine: review scratch that names local paths, so neither payload
# nor state root. Created on demand.
GATE_LOCAL_DIR="${HOME_DIR}/.local/state/flakelab/state-gate"
GATE_HELD_FILE="${GATE_LOCAL_DIR}/held.jsonl"
GATE_DECISIONS_LOCAL="${GATE_LOCAL_DIR}/decisions.local.jsonl"
GATE_PRE_SCRUB_DIR="${GATE_LOCAL_DIR}/pre-scrub"
# Days a pre-scrub copy is kept; see gate_prune_pre_scrub.
GATE_PRE_SCRUB_DAYS="${FLAKELAB_STATE_GATE_PRE_SCRUB_DAYS:-7}"

GATE_HELD_COUNT=0
GATE_FILTER_HELD=0
# ... of which the review will actually offer: a record settled by `keep` is
# held for good and on no list, so counting it points at a review with nothing to show.
GATE_FILTER_COUNTABLE=0
GATE_REDACT_HELD=0
GATE_REDACT_COUNTABLE=0
# Transcripts held back whole this run: the redaction could not be verified.
GATE_HELD_WHOLE=0
GATE_STATUS=""
GATE_UNAVAILABLE_REPORTED=false
GATE_DECISIONS_LOADED=false
# A digest of the rulings files as gate_decisions_load read them; empty when it
# could not be taken. GATE_INPUTS_STAMP: gate_inputs_stamp, once a caller took it.
GATE_RULINGS_DIGEST=""
typeset -ga GATE_RULING_FILES=()
GATE_INPUTS_STAMP=""
# Failures that are the gate's judgement of a redacted copy, not a fault of the run.
GATE_VERDICT_FAILURES=0
typeset -gA GATE_DECISIONS=()
# The winning decision's epoch, so a later ruling can be written to beat it
# even when the other box's clock runs ahead.
typeset -gA GATE_DECISION_EPOCH=()
# Fingerprints THIS box has a decision record of its own for — see gate_decided_here.
typeset -gA GATE_HOST_DECIDED=()
GATE_THIS_HOST=""
# Set by gate_scrub_transcript: the finding is provably gone from the local file /
# the file itself is gone (nothing to scrub, which is not a failed scrub).
GATE_SCRUB_OK=false
GATE_SCRUB_MISSING=false
# Held entry ids this review applied or settled with `k` — see gate_prune_held.
typeset -gA GATE_SETTLED_IDS=()

gate_now() { date +%s }

# The ledger's name for this box: flakelab.boxName where one is configured
# (two boxes from one overlay share the hostname), else the hostname.
gate_host() { print -r -- "${FLAKELAB_BOX_NAME:-${HOST:-$(hostname)}}" }

gate_decisions_shared() { print -r -- "${STATE_ROOT}/.flakelab-state-gate/decisions.jsonl" }

# The repo file in a checkout, resolved now: inside a function $0 names the function.
GATE_CHECKOUT_CONFIG="${0:A:h:h:h}/config/gitleaks-state.toml"
# The folder of nix-backup and lib/, resolved now for the same reason.
GATE_SCRIPTS_DIR="${0:A:h:h}"

# Store path from the wrapper, else the repo file in a checkout. Non-zero when
# that file is missing or unreadable: the gate never scans with gitleaks'
# built-in rules in place of the configured ones.
gate_config_path() { print -r -- "${FLAKELAB_STATE_GATE_CONFIG:-${GATE_CHECKOUT_CONFIG}}" }
gate_config() {
  local cfg
  cfg="$(gate_config_path)"
  [[ -f "${cfg}" && -r "${cfg}" ]] || return 1
  print -r -- "${cfg}"
}

# REPLY: a digest of everything but the transcript itself that decides what
# the gate does with one: its rules, the scanner, these scripts, the policy
# and every ruling as this run read them (gate_decisions_load, called first).
# Non-zero when a part cannot be read; the caller then remembers nothing.
gate_inputs_stamp() {
  local cfg ver sum
  [[ -n "${GATE_RULINGS_DIGEST}" ]] || return 1
  cfg="$(gate_config)" || return 1
  ver="$(gitleaks version 2> /dev/null)" || return 1
  sum="$({
    print -r -- "${ver}" "${TRANSCRIPT_SECRETS}" "${REVISIT_KEEPS}" "${GATE_RULINGS_DIGEST}"
    sha256sum -- "${cfg}" "${GATE_SCRIPTS_DIR}/nix-backup" "${GATE_SCRIPTS_DIR}"/lib/*.zsh(N.)
  } 2> /dev/null | sha256sum)" || return 1
  REPLY="${sum%% *}"
  [[ -n "${REPLY}" ]]
}

gate_available() {
  if [[ -z "${GATE_STATUS}" ]]; then
    if command -v gitleaks > /dev/null 2>&1 && command -v jq > /dev/null 2>&1; then
      GATE_STATUS=ok
    else
      GATE_STATUS=unavailable
    fi
  fi
  [[ "${GATE_STATUS}" == ok ]]
}

# `gate_guard || return 0`: no scanner means no write; recorded once per run.
gate_guard() {
  if gate_available; then
    return 0
  fi
  if ! ${GATE_UNAVAILABLE_REPORTED}; then
    GATE_UNAVAILABLE_REPORTED=true
    record_failure "Secret gate unavailable (gitleaks/jq not on PATH); history and transcripts NOT written to the state root this run"
  fi
  return 1
}

# One scan over a staging directory, with the gate's config or <config> (one
# gate_known_config wrote). Findings are not an error (--exit-code 0);
# non-zero means the SCANNER failed and the caller must write nothing.
gate_scan() {
  local dir="$1" out="$2" cfg="${3:-}"
  local -a args=(
    dir "${dir}"
    --report-format json --report-path "${out}"
    --no-banner --log-level error --exit-code 0
  )
  if [[ -z "${cfg}" ]] && ! cfg="$(gate_config)"; then
    log_warn "Secret gate: its gitleaks config $(gate_config_path) is missing or unreadable, and the gate never scans without it"
    return 1
  fi
  args+=(--config "${cfg}")
  if ! gitleaks "${args[@]}" > /dev/null 2>&1; then
    return 1
  fi
  # Every finding is read before any file is passed as clean, so the report
  # must be one: ONE array (a second would let `jq -e` judge only the last) of
  # findings that each name a line span, a rule, the match and its secret, a
  # description and a list of tags, all as gitleaks 8.30 always writes them.
  # A file name with a NUL in it names two files to the split below. An empty
  # or missing report is no report (gitleaks writes [] when it finds nothing).
  if ! jq -e -n '[inputs] | length == 1 and (.[0] | type == "array" and all(.[];
      type == "object"
      and (.File | type == "string" and length > 0 and (explode | all(. != 0)))
      and (.StartLine | type == "number" and . >= 1 and . == floor)
      and (.EndLine | type == "number" and . >= 1 and . == floor)
      and .EndLine >= .StartLine
      and (.RuleID | type == "string" and length > 0)
      and (.Match | type == "string" and length > 0)
      and (.Secret | type == "string" and length > 0)
      and (.Description | type == "string")
      and (.Tags | type == "array" and all(.[]; type == "string"))))' \
      "${out}" > /dev/null 2>&1; then
    log_warn "Secret gate: the scanner's report is missing or not a list of complete findings"
    return 1
  fi

  # gate_findings_for_file matches `.File` exactly, so a finding in any file
  # but a staged one would be read by nobody and its file published as clean:
  # every file the report names must be a regular file staged under <dir>, by
  # the exact name (a name the scanner re-encoded names nothing on disk).
  local listing f
  local -i bad=0
  listing="$(jq -j '[.[].File] | unique[] | ., "\u0000"' "${out}" 2> /dev/null)" || return 1
  for f in "${(@0)listing}"; do
    [[ -n "${f}" ]] || continue
    if [[ "${f}" != "${dir}/"* || "${f:a}" != "${f}" || ! -f "${f}" || -L "${f}" ]]; then
      bad=$(( bad + 1 ))
    fi
  done
  if (( bad > 0 )); then
    log_warn "Secret gate: the scanner's report names ${bad} file(s) that are not staged in ${dir} — its report cannot be mapped onto the staged files"
    return 1
  fi
  return 0
}

# <file> holding <value>..., each ended by a NUL: how a secret, a finding or an
# encoding of one reaches jq (--rawfile, read by GATE_NUL_JQ's nul_list) and
# never as a command argument, which every user of the box can read. <file>
# is a mktemp file (0600) or lies in a private mktemp folder.
gate_put_values() {
  local file="$1"
  shift
  if (( $# )); then
    print -rN -- "$@" > "${file}"
  else
    : > "${file}"
  fi
}
GATE_NUL_JQ='def nul_list($raw): $raw | split("\u0000") | .[:-1];'

# <config>: the gate's config extended by one literal rule per needle of
# <pairs> (gate_put_values of <needle> <rule>...), `flakelab-known-<i>` for
# the i-th pair. The scanner's own decoders (base64, hex, percent, \u escapes,
# nested) then find an encoded copy of a secret the gate already knows in any
# case or partial escaping, which no fixed list of forms and no keyword rule
# reports. Non-zero when it cannot be written.
gate_known_config() {
  local pairs="$1" cfg="$2" base
  base="$(gate_config)" || return 1
  jq -r -n --rawfile p "${pairs}" --arg base "${base:A}" "${GATE_NUL_JQ}"'
    nul_list($p) as $v
    | "[extend]", "path = \($base | tojson)",
      (range(0; $v | length; 2) as $i
        | "", "[[rules]]", "id = \("flakelab-known-\($i / 2 + 1)" | tojson)",
          "description = \("A secret the gate already found (\($v[$i + 1]))" | tojson)",
          "regex = \($v[$i] | gsub("(?<c>[!-/:-@\\[-`{-~])"; "\\" + .c) | tojson)")' \
    > "${cfg}" 2> /dev/null
}

gate_fingerprint() {
  local rule="$1" secret="$2" sum
  sum="$(print -rn -- "${secret}" | sha256sum)" || return 1
  print -r -- "${rule}:${sum%% *}"
}

# gate_fingerprint into REPLY, worked out once per rule and secret in a run:
# the scanner reports a secret once per line that holds it, thousands of times
# in a long transcript, and each `$(gate_fingerprint)` forks the shell and
# sha256sum. Non-zero, and nothing kept, when it cannot be taken.
typeset -gA GATE_FP_MEMO=()
gate_fingerprint_memo() {
  local key="$1"$'\x01'"$2" fp
  if [[ -z "${GATE_FP_MEMO[${key}]:-}" ]]; then
    fp="$(gate_fingerprint "$1" "$2")" || return 1
    GATE_FP_MEMO[${key}]="${fp}"
  fi
  REPLY="${GATE_FP_MEMO[${key}]}"
}

# A stable id for one held finding, so a record held on every run is listed once.
gate_id() {
  local sum
  sum="$(print -r -- "$*" | sha256sum)" || return 1
  print -r -- "${sum%% *}"
}

# <text> with EVERY listed secret replaced by ***. All of them, not just the
# finding's own: one record can carry two, and masking one would print the
# other. Repeated per secret because a replacement can leave an overlapping
# occurrence behind; bounded, and skipped outright for a secret the mask itself
# contains, which no replacement could ever remove.
gate_mask() {
  local text="$1" s
  local -i guard
  shift
  for s in "$@"; do
    [[ -n "${s}" ]] || continue
    [[ "***" == *"${s}"* ]] && continue
    guard=0
    while [[ "${text}" == *"${s}"* ]] && (( guard < 16 )); do
      text="${text//"${s}"/***}"
      guard=$(( guard + 1 ))
    done
  done
  print -r -- "${text}"
  return 0
}

# One display line for a held record: every secret masked, newlines shown as ⏎,
# control characters dropped, 160 characters. EMPTY when any secret survives —
# flattened the way gate_findings_for_file flattens the scanner's own findings
# (so a match reported across a line break is caught, CRLF included), or
# reassembled by the control strip. The reader then falls back to the redacted
# match rather than print a literal.
gate_preview() {
  local text="$1" masked flat pv s
  shift
  masked="$(gate_mask "${text}" "$@")"
  flat="${masked//[$'\n\r']/ }"
  pv="${masked//$'\n'/ ⏎ }"
  pv="${pv//[[:cntrl:]]/}"
  for s in "$@"; do
    [[ -n "${s}" ]] || continue
    if [[ "${flat}" == *"${s}"* ]] || [[ "${pv}" == *"${s}"* ]]; then
      return 0
    fi
  done
  (( ${#pv} > 160 )) && pv="${pv[1,160]}…"
  print -r -- "${pv}"
  return 0
}

# When a held record was written: the zsh history key's epoch, or the
# transcript's mtime — the only timestamps that outlive the scan.
# `live`, not `path`: zsh ties a local `path` to PATH and would empty it here.
gate_entry_date() {
  local kind="$1" key="$2" live="$3" epoch out
  if [[ "${kind}" == history ]]; then
    epoch="${key%%:*}"
    if [[ "${epoch}" == <-> ]] && out="$(date -d "@${epoch}" '+%Y-%m-%d %H:%M' 2> /dev/null)"; then
      print -r -- "${out}"
      return 0
    fi
  elif [[ -f "${live}" ]] && out="$(date -r "${live}" '+%Y-%m-%d %H:%M' 2> /dev/null)"; then
    print -r -- "${out}"
    return 0
  fi
  print -r -- "unknown"
  return 0
}

# One \x01-joined line per finding for <path>: start, end, rule, description,
# match, secret, decoded. \x01, not a tab: zsh collapses consecutive tabs and an
# empty description would shift the fields. Newlines are flattened to spaces, so
# a multi-line secret cannot be found literally by the redactor and fails closed.
# decoded is 1 when the scanner found the secret inside a base64, percent or hex
# run (its `decoded:` tag) and reports the decoded text, which the line never
# holds; u when it decoded only JSON \u escapes (`decoded:unicode`), whose text
# the parsed record holds; 0 otherwise.
gate_findings_for_file() {
  local json="$1" file_path="$2"
  jq -r --arg f "${file_path}" '
    def flat: tostring | gsub("[\n\r]"; " ");
    .[] | select(.File == $f)
    | [ (.StartLine | tostring), (.EndLine | tostring),
        (.RuleID // "unknown"), (.Description // ""),
        (.Match // "" | flat), (.Secret // "" | flat),
        ([(.Tags // [])[] | select(startswith("decoded:"))] as $d
          | if ($d | length) == 0 then "0"
            elif all($d[]; . == "decoded:unicode") then "u" else "1" end) ]
    | join("\u0001")' "${json}"
}

# GATE_RECS: gate_findings_for_file's records for <json> <path>, read whole
# before any is used. Non-zero when they cannot be read: the caller writes
# nothing, as for a scanner that failed.
typeset -ga GATE_RECS=()
gate_findings_load() {
  local out
  GATE_RECS=()
  out="$(gate_findings_for_file "$1" "$2")" || return 1
  GATE_RECS=(${(f)out})
  return 0
}

# Union of the shared file, its conflict copies and the local log, all
# append-only: last decision per fingerprint wins by epoch.
gate_decisions_load() {
  ${GATE_DECISIONS_LOADED} && return 0
  GATE_DECISIONS_LOADED=true
  [[ -n "${GATE_THIS_HOST}" ]] || GATE_THIS_HOST="$(gate_host)"
  gate_available || return 0

  local -a files=()
  local shared
  if state_enabled; then
    shared="$(gate_decisions_shared)"
    files+=("${shared}")
    sync_conflict_copies "${shared}"
    files+=("${reply[@]}")
  fi
  files+=("${GATE_DECISIONS_LOCAL}")

  # What the rulings were as this run read them, for gate_inputs_stamp: taken
  # before they are read, so one that lands after is a change the next run sees.
  local -a present=()
  local f fp dec ep host parsed
  for f in "${files[@]}"; do
    if [[ -f "${f}" ]]; then
      present+=("${f}")
    fi
  done
  if parsed="$({ print -r -- "${#present}"; (( ${#present} == 0 )) || sha256sum -- "${present[@]}" } 2> /dev/null | sha256sum)"; then
    GATE_RULINGS_DIGEST="${parsed%% *}"
  fi
  local unknown=false
  for f in "${files[@]}"; do
    [[ -f "${f}" ]] || continue
    # Fail CLOSED on a file jq cannot read (a half-written append a sync client
    # captured): with one input unreadable nothing can say which ruling is the
    # latest, so the WHOLE set is unknown and everything is held — after every
    # file was tried, so the failure names each unreadable one.
    if ! parsed="$(jq -r 'select(type == "object")
      | [(.fingerprint // ""), (.decision // ""), ((.epoch // 0) | tostring),
         (.host // "")]
      | join("\u0001")' "${f}" 2> /dev/null)"; then
      record_failure "Could not read the decisions in ${f}; every finding is held back this run"
      unknown=true
      continue
    fi
    while IFS=$'\x01' read -r fp dec ep host; do
      [[ -n "${fp}" && -n "${dec}" ]] || continue
      [[ "${ep}" == <-> ]] || ep=0
      [[ "${host}" == "${GATE_THIS_HOST}" ]] && GATE_HOST_DECIDED[${fp}]=1
      if [[ -z "${GATE_DECISION_EPOCH[${fp}]:-}" ]] || (( ep >= GATE_DECISION_EPOCH[${fp}] )); then
        GATE_DECISION_EPOCH[${fp}]="${ep}"
        GATE_DECISIONS[${fp}]="${dec}"
      fi
    done <<< "${parsed}"
  done
  if ${unknown}; then
    GATE_DECISIONS=()
    GATE_DECISION_EPOCH=()
    GATE_HOST_DECIDED=()
    GATE_RULINGS_DIGEST=""
  else
    GATE_RULING_FILES=("${present[@]}")
  fi
  return 0
}

# allow | keep | delete | "" (undecided). Does NOT load: callers read it in a
# `$(…)` subshell, where a load would be thrown away — they load once, before their loop.
gate_decision() {
  print -r -- "${GATE_DECISIONS[$1]:-}"
}

# THIS box has answered for <fingerprint> in its own files (applied, or `k`):
# the winning decision says what every box syncs; this keeps a delete from
# being held again here while a box that never answered is still offered it.
gate_decided_here() {
  [[ -n "${GATE_HOST_DECIDED[$1]:-}" ]]
}

# Readable end to end. Empty is fine; a truncated last line must never be unioned.
gate_decisions_parseable() {
  jq -n 'inputs' "$1" > /dev/null 2>&1
}

gate_local_dir_ready() {
  [[ -d "${GATE_LOCAL_DIR}" ]] && return 0
  mkdir -p "${GATE_LOCAL_DIR}" || return 1
  chmod 700 "${GATE_LOCAL_DIR}" 2> /dev/null || true
  return 0
}

# Append one held finding, deduped by id. An empty <held-file> counts without
# writing — what --dry-run passes.
gate_hold() {
  local held_file="$1" entry="$2" id="$3"
  [[ -n "${held_file}" ]] || return 0
  if ! gate_local_dir_ready; then
    log_warn "Could not create ${GATE_LOCAL_DIR}; held finding not recorded for review"
    return 0
  fi
  if [[ -f "${held_file}" ]] && LC_ALL=C grep -F -q -- "\"id\":\"${id}\"" "${held_file}"; then
    # A legacy entry written before the gate stored previews stays blind at
    # review time; a re-hold that carries one upgrades it in place.
    local stored new_pv
    stored="$(LC_ALL=C grep -F -- "\"id\":\"${id}\"" "${held_file}" | head -n 1)" || stored=""
    new_pv="$(print -r -- "${entry}" | jq -r '.preview // ""' 2> /dev/null)" || new_pv=""
    if [[ -n "${new_pv}" && -n "${stored}" ]] && \
      [[ -z "$(print -r -- "${stored}" | jq -r '.preview // ""' 2> /dev/null)" ]]; then
      local tmp
      if tmp="$(mktemp "${held_file:h}/.${held_file:t}.flakelab-tmp.XXXXXX")"; then
        if ENTRY="${entry}" awk -v id="${id}" 'index($0, "\"id\":\"" id "\"") { print ENVIRON["ENTRY"]; next } { print }' "${held_file}" > "${tmp}" \
          && mv "${tmp}" "${held_file}"; then
          chmod 600 "${held_file}" 2> /dev/null || true
        else
          rm -f "${tmp}" 2> /dev/null || true
        fi
      fi
    fi
    return 0
  fi
  print -r -- "${entry}" >> "${held_file}" || log_warn "Could not record held finding in ${held_file}"
  chmod 600 "${held_file}" 2> /dev/null || true
  return 0
}

# Unpack one held entry into the caller's kind fp rule desc redacted key
# record_sha file live_path entry_id preview — zsh scopes locals dynamically.
# `preview` is last and empty for an entry written before the gate stored one.
gate_read_held() {
  IFS=$'\x01' read -r kind fp rule desc redacted key record_sha file live_path entry_id preview <<< \
    "$(print -r -- "$1" | jq -r '[(.kind // ""), (.fingerprint // ""), (.rule // ""),
      (.desc // ""), (.redacted // ""), (.key // ""), (.record_sha // ""),
      (.file // ""), (.path // ""), (.id // ""), (.preview // "")] | join("\u0001")' 2> /dev/null)" || true
  return 0
}

# `start end key` per record of a history file; same header regex as merge_history_records.
gate_history_index() {
  LC_ALL=C awk '
    /^: [0-9]+:[0-9]+;/ {
      if (start > 0) print start, NR - 1, key
      start = NR
      key = $0
      sub(/^: /, "", key)
      sub(/;.*/, "", key)
      next
    }
    END { if (start > 0) print start, NR, key }
  ' "$1"
}

# <src> minus every WHOLE record overlapping a "start end" line range in
# <ranges>. Everything before the first header passes through: a local
# ~/.zsh_history written before EXTENDED_HISTORY has headerless lines there.
gate_history_drop() {
  local src="$1" ranges="$2" out="$3"
  LC_ALL=C awk -v ranges="${ranges}" '
    BEGIN {
      n = 0
      while ((getline line < ranges) > 0) {
        split(line, a, " ")
        lo[n] = a[1] + 0; hi[n] = a[2] + 0; n++
      }
      close(ranges)
      buf = ""; started = 0; drop = 0
    }
    function flagged(ln,   i) {
      for (i = 0; i < n; i++) if (ln >= lo[i] && ln <= hi[i]) return 1
      return 0
    }
    function flush() {
      if (!started || !drop) printf "%s", buf
      buf = ""; drop = 0
    }
    /^: [0-9]+:[0-9]+;/ { flush(); started = 1 }
    { buf = buf $0 "\n"; if (flagged(NR)) drop = 1 }
    END { flush() }
  ' "${src}" > "${out}"
}

# <candidate> to <out> without the records a finding lands in, each recorded in
# <held-file> for review. `allow` keeps a record; `keep`, `delete` and undecided
# drop it — undecided means nobody has looked yet. Sets GATE_FILTER_HELD and
# GATE_FILTER_COUNTABLE (both zero first).
gate_filter_history() {
  local candidate="$1" findings="$2" out="$3" held_file="$4"
  GATE_FILTER_HELD=0
  GATE_FILTER_COUNTABLE=0

  local index ranges
  if ! index="$(mktemp)" || ! ranges="$(mktemp)"; then
    rm -f "${index}" "${ranges}"
    record_failure "Secret gate: could not create work files for the history filter"
    return 1
  fi
  if ! gate_history_index "${candidate}" > "${index}"; then
    rm -f "${index}" "${ranges}"
    record_failure "Secret gate: could not index the merged history"
    return 1
  fi

  local start end rule desc match secret decoded fp decision rec carrier forms carriers
  local rs re key text sha red pv id entry now
  local -a secrets=()
  local -i held=0 countable=0
  now="$(gate_now)"
  gate_decisions_load
  if ! gate_findings_load "${findings}" "${candidate}"; then
    rm -f "${index}" "${ranges}"
    record_failure "Secret gate: could not read the scanner's findings for the merged history"
    return 1
  fi
  local -a recs=("${GATE_RECS[@]}")
  # Every secret the scanner found in this file, its encoded forms and the
  # encoded runs that carry it, before anything is written down: a record
  # carrying two of them must show neither. One that cannot be worked out
  # writes nothing.
  for rec in "${recs[@]}"; do
    IFS=$'\x01' read -r start end rule desc match secret decoded <<< "${rec}"
    [[ -n "${start}" ]] || continue
    [[ -n "${secret}" ]] || secret="${match}"
    [[ -n "${secret}" ]] || continue
    if (( ! ${secrets[(Ie)${secret}]} )); then
      if ! forms="$(gate_encoded_forms "${secret}")"; then
        rm -f "${index}" "${ranges}"
        record_failure "Secret gate: could not work out the encodings of a history finding; the merged history is NOT written this run"
        return 1
      fi
      secrets+=("${secret}" ${(f)forms})
    fi
    if [[ "${decoded}" == 1 ]]; then
      if ! carriers="$(gate_encoded_carriers "${candidate}" "${start}" "${end}" "${secret}")"; then
        rm -f "${index}" "${ranges}"
        record_failure "Secret gate: could not read the merged history for its encoded runs; it is NOT written this run"
        return 1
      fi
      for carrier in ${(f)carriers}; do
        secrets+=("${carrier#*$'\x01'}")
      done
    fi
  done
  for rec in "${recs[@]}"; do
    IFS=$'\x01' read -r start end rule desc match secret decoded <<< "${rec}"
    [[ -n "${start}" ]] || continue
    [[ -n "${secret}" ]] || secret="${match}"
    [[ -n "${secret}" ]] || continue
    # A finding without its fingerprint cannot be matched to a ruling: nothing is written.
    if ! fp="$(gate_fingerprint "${rule}" "${secret}")"; then
      rm -f "${index}" "${ranges}"
      record_failure "Secret gate: could not fingerprint a history finding; the merged history is NOT written this run"
      return 1
    fi
    decision="$(gate_decision "${fp}")"
    [[ "${decision}" == allow ]] && continue
    # Every record the finding's lines fall in; a multi-line match can straddle two.
    while read -r rs re key; do
      (( start > re || end < rs )) && continue
      # The range is written FIRST: a failure below costs the review entry, never the hold.
      print -r -- "${rs} ${re}" >> "${ranges}"
      held=$(( held + 1 ))
      if ! text="$(sed -n "${rs},${re}p" "${candidate}")" \
        || ! sha="$(print -r -- "${text}" | sha256sum)"; then
        record_failure "Secret gate: could not identify a held history record; it is held back but not listed for review"
        continue
      fi
      sha="${sha%% *}"
      red="$(gate_mask "${match}" "${secrets[@]}")"
      (( ${#red} > 200 )) && red="${red[1,200]}…"
      id="$(gate_id history "${fp}" "${key}" "${sha}")"
      # `keep` is settled outright — unless the operator asked to revisit those
      # rulings, which re-holds the record (still excluded from the sync) so the
      # next --review-secrets can re-decide it; `delete` per BOX — ruled
      # elsewhere and never answered here, the record is still in this box's
      # files and must be offered.
      if [[ "${decision}" == keep ]]; then
        ${REVISIT_KEEPS} || continue
      fi
      [[ "${decision}" == delete ]] && gate_decided_here "${fp}" && continue
      countable=$(( countable + 1 ))
      if [[ -z "${decision}" || "${decision}" == delete ]] \
        || { [[ "${decision}" == keep ]] && ${REVISIT_KEEPS} }; then
        # HOLD time is the only moment the secret literal is known, so the
        # preview is masked here and never rebuilt. Only when the WHOLE finding
        # sits inside this record: one that straddles two records leaves half
        # the secret in each, and neither half can be masked out of its own.
        pv=""
        (( start >= rs && end <= re )) \
          && pv="$(gate_preview "${text#": ${key};"}" "${secrets[@]}")"
        entry="$(print -rN -- "${id}" "${fp}" "${rule}" "${desc}" "${red}" "${pv}" \
          "${key}" "${sha}" "${now}" | jq -R -s -c 'split("\u0000") as $f
          | {id:$f[0],kind:"history",fingerprint:$f[1],rule:$f[2],desc:$f[3],
             redacted:$f[4],preview:$f[5],key:$f[6],record_sha:$f[7],
             first_seen:($f[8] | tonumber)}')" \
          && gate_hold "${held_file}" "${entry}" "${id}"
      fi
    done < "${index}"
  done

  GATE_FILTER_HELD=${held}
  GATE_FILTER_COUNTABLE=${countable}
  if (( held == 0 )); then
    rm -f "${index}" "${ranges}"
    if ! cp "${candidate}" "${out}"; then
      record_failure "Secret gate: could not stage the merged history"
      return 1
    fi
    return 0
  fi
  if ! gate_history_drop "${candidate}" "${ranges}" "${out}"; then
    rm -f "${index}" "${ranges}"
    record_failure "Secret gate: could not filter the merged history"
    return 1
  fi
  rm -f "${index}" "${ranges}"
  return 0
}

# One JSON line with every string value that carries a piece of <needles>
# replaced whole by [REDACTED:<rule>], on stdout. The fallback for a match the
# literal replacement tears: gitleaks' private-key rule spans `[\s\S-]*`
# between its markers, so on a JSON line it runs through the `\"` closing a
# string and on into the next token, and cutting that span out leaves no JSON.
# The needle is split at every quote into the fragments that lie inside string
# values (decoded, since a value holds `\n` where the line holds `\\n`); a
# fragment too short to name a secret, or that does not decode, is skipped.
# The fragments reach jq through <frag-file> (gate_put_values). Returns 1 when
# no fragment could be used or a fragment survives.
GATE_FRAGMENT_MIN=12
gate_redact_line_strings() {
  local line="$1" rule="$2" fragfile="$3" needle frag out
  shift 3
  local -a frags=()
  local q=$'\x01' bs=$'\x02' eq=$'\x03'
  for needle in "$@"; do
    # Split at the BARE quotes only — the ones that open and close string
    # values; an escaped quote (`\"`, but not the `\\` before a bare one) is
    # text inside a value and stays in its fragment.
    needle="${needle//\\\\/${bs}}"
    needle="${needle//\\\"/${eq}}"
    needle="${needle//\"/${q}}"
    # The pieces alternate: string contents, then the structure between two
    # strings, then contents again — the span starts inside a value, so the
    # odd ones are contents. Contents that the structure after them opens
    # with `:` are a KEY, not a value: matching a key's name against every
    # value redacts a tool_use `id` for its `wireToolInputs` key.
    local -a parts=("${(@ps:\x01:)needle}")
    local -i i
    for (( i = 1; i <= ${#parts}; i += 2 )); do
      [[ "${parts[i+1]:-}" == :* ]] && continue
      frag="${parts[i]}"
      frag="${frag//${eq}/\\\"}"
      frag="${frag//${bs}/\\\\}"
      # Cut mid-escape at the quote: a dangling backslash would not decode.
      local trail="${frag##*[^\\]}"
      (( ${#trail} % 2 )) && frag="${frag[1,-2]}"
      (( ${#frag} >= GATE_FRAGMENT_MIN )) || continue
      frags+=("${frag}")
    done
  done
  (( ${#frags} )) || return 1
  gate_put_values "${fragfile}" "${frags[@]}" || return 1
  out="$(print -r -- "${line}" | jq -c --arg r "${rule}" --rawfile f "${fragfile}" "${GATE_NUL_JQ}"'
    def pieces: [nul_list($f)[] | try ("\"" + . + "\"" | fromjson) catch empty | select(length > 0)];
    pieces as $p
    | if ($p | length) == 0 then error("no fragment decodes") else . end
    | walk(if type == "string" and (. as $s | any($p[]; . as $x | $s | contains($x)))
           then "[REDACTED:" + $r + "]" else . end)
    # Key names are structure, not values, and a fragment can be one (the
    # span ran over `"input_tokens":`): what must be gone is every VALUE
    # holding a piece, checked on the result rather than on the raw text.
    | if ([.. | strings | select(. as $s | any($p[]; . as $x | $s | contains($x)))] | length) > 0
      then error("a fragment survives") else . end
    ' 2> /dev/null)" || return 1
  [[ -n "${out}" ]] || return 1
  print -r -- "${out}"
  return 0
}

# "<n>\x01<text>" for each line number <n>... of <file>, in one read of it.
gate_numbered_lines() {
  local file="$1"
  shift
  (( $# )) || return 0
  print -rl -- "$@" | LC_ALL=C awk 'NR == FNR { want[$1 + 0] = 1; next } (FNR in want) { print FNR "\001" $0 }' - "${file}"
}

# Model IDs the gate keeps where Claude Code itself writes them. gitleaks'
# generic-api-key reports such an ID when a prompt or a tool output assigns it
# (`token=<id>`), and the literal pass would then clear it from every line —
# the `.message.model` of every assistant turn included. Kept is ONLY the
# exact ID, reported under generic-api-key, as the `.message.model` of an
# assistant record in a Claude transcript (GATE_KEEP_MODELS, which only the
# callers that handle those set); every other occurrence is redacted as
# before. The scanner config stays as it is: an allowlist there would also
# pass the assignment itself and shell history.
GATE_KEPT_MODEL_IDS=(claude-mythos-5-2)
GATE_KEPT_MODEL_RULE=generic-api-key
GATE_KEEP_MODELS=false
# Beta names Claude Code writes into the .params.betas list of every
# `api-request` record. generic-api-key reads a name that follows one holding
# a keyword of its own (`oauth-…`, `thinking-token-count-…`) as a secret
# assigned to that neighbour, so the literal pass cleared it from every API
# call. Kept is ONLY a name listed here, the ones the pinned scanner reports in
# such a list, reported under generic-api-key, as an element of .params.betas
# of an api-request record in a Claude transcript (GATE_KEEP_BETAS); every
# other occurrence is redacted, and so is a name not listed here.
GATE_KEPT_BETA_NAMES=(interleaved-thinking-2025-05-14)
GATE_KEPT_BETA_RULE=generic-api-key
GATE_KEEP_BETAS=false

# <rule> <secret> is a finding a kept-field rule applies to: REPLY its kind,
# `model` (an assistant .message.model) or `beta` (a .params.betas element).
gate_kept_kind() {
  if ${GATE_KEEP_MODELS} && [[ "$1" == "${GATE_KEPT_MODEL_RULE}" ]] \
    && (( ${GATE_KEPT_MODEL_IDS[(Ie)$2]} )); then
    REPLY=model
    return 0
  fi
  if ${GATE_KEEP_BETAS} && [[ "$1" == "${GATE_KEPT_BETA_RULE}" ]] \
    && (( ${GATE_KEPT_BETA_NAMES[(Ie)$2]} )); then
    REPLY=beta
    return 0
  fi
  return 1
}

# jq definitions for the kept-field rules. occ: occurrences of $s in a string;
# an empty one holds none (jq splits it into no pieces at all, which counted
# minus one). all_occ: in every string value and key of a parsed record.
# raw_occ: in every string token of the raw text, decoded, which counts the
# keys a parse drops as duplicates and the copies written with escapes.
# kept_n: how many verified fields of kind $k hold exactly $s — the
# .message.model of an assistant record (model, at most one), the elements of
# .params.betas of an api-request record (beta).
GATE_MODEL_JQ='
  def occ($s): if type == "string" and length > 0 and ($s | length) > 0
    then (split($s) | length - 1) else 0 end;
  def all_occ($s): ([.. | strings | occ($s)] + [.. | objects | keys_unsorted[] | occ($s)]) | add // 0;
  def raw_occ($s): [scan("\"(?:[^\"\\\\]|\\\\.)*\"") | fromjson | occ($s)] | add // 0;
  def kept_n($s; $k):
    if type != "object" then 0
    elif $k == "model" then
      (if .type == "assistant" and (.message | type) == "object" and .message.model == $s
       then 1 else 0 end)
    elif $k == "beta" then
      (if .type == "api-request" and (.params | type) == "object" and (.params.betas | type) == "array"
       then [.params.betas[] | select(. == $s)] | length else 0 end)
    else 0 end;
'

# "<n>\x01<class>" for each "<n>\x01<line>" on stdin, <id-file> holding one
# kept ID (its bytes alone) of kind <kind>: `spare` when the line's ONLY
# occurrences of it, raw, parsed and decoded, are its verified fields,
# `struct` when it holds those and more, `plain` otherwise. One jq for all the lines of a file.
gate_model_classify() {
  jq -R -r --rawfile id "$1" --arg kind "$2" "${GATE_MODEL_JQ}"'
    split("\u0001") as $f | $f[0] as $n | ($f[1:] | join("\u0001")) as $t
    | ($t | try fromjson catch null) as $o
    | ($o | kept_n($id; $kind)) as $c
    | if $c == 0 then "plain"
      elif ($t | occ($id)) == $c and ($o | all_occ($id)) == $c and ($t | raw_occ($id)) == $c
      then "spare"
      else "struct" end
    | $n + "\u0001" + .'
}

# The structured pass, for what the literal pass cannot see or must leave: an
# occurrence written with JSON escapes (`\u002d`), which the scanner decodes
# and the raw text never holds, and a kept ID beside its verified fields.
# The needles come as pairs, <needle> <rule>...; the kept ones as pairs
# <needle> <kind>, the needles kept in their verified fields in this file.
# redall replaces every occurrence in every string value and key, overlapping
# ones as one span named by the first rule, and fails when two keys become
# one. keeps: the kept needles the record holds in a verified field and that
# no other needle overlaps; allowed: how many occurrences of $s the record $o
# keeps; restore: those put back in their fields as the original $o has them.
# Both lists come from files (gate_put_values): <pairs> as $pairs, <kept> as
# $keptraw.
GATE_STRUCT_JQ="${GATE_NUL_JQ}"'
  def pairs: nul_list($pairs) as $v | [range(0; $v | length; 2) as $i
    | {s: $v[$i], r: $v[$i + 1]}];
  def kept_list: nul_list($keptraw) as $v | [range(0; $v | length; 2) as $i
    | {s: $v[$i], k: $v[$i + 1]}];
  def redstr($p):
    . as $t
    | [$p[] as $x | ($t | indices($x.s))[] | {a: ., b: (. + ($x.s | length)), r: $x.r}]
    | sort_by(.a)
    | reduce .[] as $v ([]; if length > 0 and $v.a <= .[-1].b
        then .[-1].b = ([.[-1].b, $v.b] | max) else . + [$v] end)
    | . as $m
    | reduce range(($m | length) - 1; -1; -1) as $k ($t;
        .[:$m[$k].a] + "[REDACTED:" + $m[$k].r + "]" + .[$m[$k].b:]);
  def redall($p):
    if type == "string" then redstr($p)
    elif type == "object" then
      (keys_unsorted | length) as $n
      | with_entries(.key |= redstr($p) | .value |= redall($p))
      | if (keys_unsorted | length) != $n then error("two keys collide") else . end
    elif type == "array" then map(redall($p))
    else . end;
  def keeps($p): . as $o
    | [kept_list[] | . as $e | select(($o | kept_n($e.s; $e.k)) > 0)
       | select(all($p[]; .s as $t | $t == $e.s or ($e.s | occ($t)) == 0))];
  def allowed($ks; $s; $o): [$ks[] | select(.s == $s) | . as $e | $o | kept_n($e.s; $e.k)] | add // 0;
  def restore($ks; $o):
    reduce $ks[] as $e (.;
      if $e.k == "model" then .message.model = $e.s
      else reduce ($o.params.betas | to_entries[] | select(.value == $e.s) | .key) as $i (.;
        .params.betas[$i] = $e.s) end);
'
# <line> with every needle of <pairs> cleared field by field and the needles
# of <kept> restored in their verified fields, on stdout. Non-zero when the
# line does not parse, two keys collide, or a needle survives.
gate_struct_line() {
  local line="$1" pairs="$2" kept="$3" res
  res="$(print -r -- "${line}" | jq -c --rawfile pairs "${pairs}" --rawfile keptraw "${kept}" \
    "${GATE_MODEL_JQ}${GATE_STRUCT_JQ}"'
    pairs as $p | . as $orig | keeps($p) as $ks
    | redall($p)
    | restore($ks; $orig)
    | . as $o
    | if all($p[]; . as $x | ($o | all_occ($x.s)) == allowed($ks; $x.s; $orig)) then . else error("survives") end
    ' 2> /dev/null)" || return 1
  [[ -n "${res}" ]] || return 1
  print -r -- "${res}"
  return 0
}

# The numbers of the lines of <file> whose parsed strings or keys, or whose
# raw string tokens (a key the parse drops as a duplicate included), hold a
# needle of <pairs> beyond a kept needle's verified fields, one per line; a
# line that is not JSON is the literal pass's. Non-zero when <file> cannot be
# read.
gate_struct_residue() {
  local file="$1" pairs="$2" kept="$3"
  # A plain identifier can only be hidden by a Unicode escape in JSON. Skip
  # expensive string tokenization on large tool results containing neither.
  jq -n -R -r --rawfile pairs "${pairs}" --rawfile keptraw "${kept}" \
    "${GATE_MODEL_JQ}${GATE_STRUCT_JQ}"'
    pairs as $p
    | all($p[]; .s | test("^[A-Za-z0-9._-]+$")) as $plain
    | foreach inputs as $l (0; . + 1;
        . as $n
        | select(($plain | not) or ($l | contains("\\u")) or any($p[]; .s as $s | $l | contains($s)))
        | ($l | try fromjson catch null) as $o
        | select($o != null)
        | ($o | keeps($p)) as $ks
        | select(any($p[]; . as $x
            | ([($o | all_occ($x.s)), ($l | raw_occ($x.s))] | max) > allowed($ks; $x.s; $o)))
        | $n)' < "${file}" 2> /dev/null
}

# Whether <file>, read as JSON (each line, or the whole file), holds one of
# the secrets in <secrets> (gate_put_values) in a string value or key: an
# escaped copy, once every literal one is gone. A file jq cannot read counts
# as holding one.
gate_json_holds() {
  local file="$1" secrets="$2" hit
  hit="$(jq -n -R -r --rawfile s "${secrets}" "${GATE_NUL_JQ}"'
    def holds: [(.. | strings), (.. | objects | keys_unsorted[])] as $v
      | any(nul_list($s)[]; . as $s | ($s | length) > 0 and any($v[]; contains($s)));
    [inputs] | (map(try fromjson catch null | select(. != null) | holds) | any)
      or (join("\n") | try (fromjson | holds) catch false)' < "${file}" 2> /dev/null)" || return 0
  [[ "${hit}" != false ]]
}

# The numbers of the "<n>\x01<line>" lines of <numbered> whose <line> parses
# as one JSON object or array, one per line: `jq -e .` passes each of those
# lines on its own (and a line it does not list may still pass it). One jq for
# all of them.
gate_json_objects() {
  jq -R -r 'split("\u0001") as $f | ($f[1:] | join("\u0001")) as $t
    | select(($t | try fromjson catch null | type) as $y | $y == "object" or $y == "array")
    | $f[0]' < "$1" 2> /dev/null
}

# The numbers of the "<n>\x01<line>" lines of <numbered> whose <line> still
# holds a needle <spec> names for line n, one per line. One awk for all of them.
gate_lines_holding() {
  LC_ALL=C awk -v spec="$1" '
    BEGIN {
      while ((getline line < spec) > 0) {
        split(line, a, "\001")
        p = index(line, "\001"); rest = substr(line, p + 1)
        p = index(rest, "\001"); rest = substr(rest, p + 1)
        p = index(rest, "\001"); rest = substr(rest, p + 1)
        # The rest of the line, split where the shell splits it.
        m = split(rest, part, "\001")
        for (ln = a[1] + 0; ln <= a[2] + 0; ln++)
          for (j = 1; j <= m; j++) if (part[j] != "") nd[ln, cnt[ln]++] = part[j]
      }
      close(spec)
    }
    {
      p = index($0, "\001"); ln = substr($0, 1, p - 1) + 0; text = substr($0, p + 1)
      for (k = 0; k < cnt[ln]; k++) {
        if (index(text, nd[ln, k]) > 0) { print ln; break }
      }
    }
  ' "$2"
}

# Each line of <file> replaced by the text <spec> gives for its number, one
# "<n>\x01<text>" per line of <spec>; the result replaces <file>.
gate_put_lines() {
  local file="$1" spec="$2"
  if ! LC_ALL=C awk -v spec="${spec}" '
    BEGIN { while ((getline line < spec) > 0) { i = index(line, "\001"); fix[substr(line, 1, i - 1) + 0] = substr(line, i + 1) } close(spec) }
    (NR in fix) { print fix[NR]; next }
    { print }
  ' "${file}" > "${file}.lines" || ! mv -f "${file}.lines" "${file}"; then
    rm -f "${file}.lines"
    return 1
  fi
  return 0
}

# One "<n>\x01<identity>" per line of <file>: its record's type, uuid,
# requestId and message.id, or what the line is when it is not an object, and
# how many values and keys it holds as parsed: a redaction that gave two keys
# of one object the same name parses to one value fewer. Two files holding the
# same records give the same list, line for line.
gate_record_ids() {
  jq -n -R -r 'foreach inputs as $l (0; . + 1;
      "\(.)\u0001" + ($l | try (fromjson
        | [(if type == "object"
            then [.type, .uuid, .requestId, (.message | if type == "object" then .id else null end)]
            else type end), reduce paths as $p (0; . + 1)]) catch "unparsed" | tojson))' < "$1" 2> /dev/null
}

# <out> ends like <src>: the passes that rewrite <out> line by line end its
# last line with a newline, and a partial last record (a session mid-append)
# must stay partial, or the copy counts it as a complete line and the record,
# once complete, is never copied.
gate_keep_partial_tail() {
  local src="$1" out="$2"
  [[ -s "${src}" && -n "$(tail -c 1 -- "${src}")" ]] || return 0
  [[ -s "${out}" && -z "$(tail -c 1 -- "${out}")" ]] || return 0
  truncate -s -1 -- "${out}"
}

# <out> holds the records of <src>, line for line: a redactor that failed or
# was cut short leaves fewer or other ones and must never replace anything.
#
# A record whose requestId or message.id the redaction replaced is still that
# record: the scanner reports such an id as a secret when a tool output
# assigns it (`token=<id>`), the literal pass clears it in the record's own
# field too, and the transcript was then held whole for good (2026-12-26, two
# records of 41,039). Its line, type, uuid and number of values must stand,
# and the id must have been one. As many records first: a copy that lost its
# last ones is refused by that, not by what jq makes of half a pair. Returns
# 1 when the records differ, whatever jq exits with on a line that no longer
# parses, and 2 only when a file could not be read: a fault, not a judgement
# of the copy.
gate_same_records() {
  setopt local_options pipe_fail
  local a b
  local -a ra rb
  a="$(gate_record_ids "$1")" || return 2
  b="$(gate_record_ids "$2")" || return 2
  [[ "${a}" == "${b}" ]] && return 0
  # Through arrays: the length of a nested ${(f)...} of one line is its characters.
  ra=(${(f)a})
  rb=(${(f)b})
  (( ${#ra} == ${#rb} )) || return 1
  paste -d $'\x02' <(print -r -- "${a}") <(print -r -- "${b}") \
    | LC_ALL=C awk -F'\002' '$1 != $2' \
    | jq -e -R -s '
      def rec: split("\u0001") | {n: .[0], v: (.[1:] | join("\u0001") | fromjson)};
      split("\n") | map(select(length > 0)) | length > 0 and all(.[];
        split("\u0002") as $p | ($p[0] | rec) as $s | ($p[1] | rec) as $o
        | $s.n == $o.n and $s.v[1] == $o.v[1]
          and ($s.v[0] | type) == "array" and ($o.v[0] | type) == "array"
          and $s.v[0][0] == $o.v[0][0] and $s.v[0][1] == $o.v[0][1]
          and all(2, 3; $s.v[0][.] == $o.v[0][.]
            or (($s.v[0][.] | type) == "string" and ($o.v[0][.] | type) == "string"
              and ($o.v[0][.] | contains("[REDACTED:")))))' \
      > /dev/null 2>&1 || return 1
}

# Deterministic encodings of <secret> that the scanner may leave unreported
# while it reports the secret literally elsewhere: base64 at the three byte
# alignments (only the characters the secret alone decides), hex, and
# percent-encoding (reserved characters only, and every byte), the hex digits
# in both cases for gate_mask; gate_form_matches finds them in any case. One
# per line, of any length (as the secret's own literal search); a form
# identical to the secret is left out. Non-zero when a form cannot be built:
# the caller then cannot know the file is clean and writes nothing.
gate_encoded_forms() {
  local s="$1" b hex pct uri form
  local -i n k full lead i
  local -a forms=() pads=("" "A" "AA")
  n="$(print -rn -- "${s}" | wc -c)" || return 1
  for (( k = 0; k <= 2; k++ )); do
    b="$(print -rn -- "${pads[k+1]}${s}" | base64 -w0)" && [[ -n "${b}" ]] || return 1
    full=$(( (k + n) / 3 * 4 ))
    lead=$(( k == 0 ? 0 : k + 1 ))
    (( full > lead )) && forms+=("${b[lead+1,full]}")
  done
  hex="$(print -rn -- "${s}" | od -An -tx1 -v | tr -d ' \n')" && [[ -n "${hex}" ]] || return 1
  pct=""
  for (( i = 1; i < ${#hex}; i += 2 )); do
    pct+="%${hex[i,i+1]}"
  done
  uri="$(print -rn -- "${s}" | jq -R -r -s '@uri')" && [[ -n "${uri}" ]] || return 1
  forms+=("${hex}" "${(U)hex}" "${pct}" "${(U)pct}" "${uri}")
  for form in "${(@u)forms}"; do
    [[ -n "${form}" && "${form}" != "${s}" ]] && print -r -- "${form}"
  done
  return 0
}

# "<n>\x01<text>" for each occurrence in <file> of a pattern of <patterns>
# (one per line), matched as fixed text without regard to case: hex digits
# and percent escapes are case-free, so `5A7137` and `5a7137` are one
# encoding. <text> is the occurrence in the file's own bytes. The patterns are
# a file: an encoding of a secret is never a command argument. Non-zero when
# grep fails.
gate_form_matches() {
  setopt local_options pipe_fail
  [[ -s "$2" ]] || return 0
  { LC_ALL=C grep -n -o -a -i -F -f "$2" -- "$1" || (( $? == 1 )) } | LC_ALL=C sed 's/:/\x01/'
}

# Lines of <file> that hold the needle in <needle-file> (its one line)
# literally, one number per line. Non-zero when grep fails.
gate_literal_lines() {
  setopt local_options pipe_fail
  { LC_ALL=C grep -n -a -F -f "$2" -- "$1" || (( $? == 1 )) } | cut -d: -f1
}

# Encoded carriers of <needle> on lines <start>..<end> of <file>: the base64
# blobs, percent-encoded runs and hex runs whose decoded text holds it. The
# scanner decodes those and reports the DECODED secret, which the file never
# holds literally; the whole run is what the redactor has to replace. One
# `<line>\x01<run>` per carrier.
gate_encoded_carriers() {
  setopt local_options pipe_fail
  local file="$1" start="$2" end="$3" needle="$4"
  local -i ln
  local text runs run dec esc
  for (( ln = start; ln <= end; ln++ )); do
    text="$(sed -n "${ln}p" "${file}")" || return 1
    # A run that does not decode is no carrier; a search that fails is no answer.
    runs="$(print -r -- "${text}" | { LC_ALL=C grep -oE '[A-Za-z0-9+/]{16,}={0,2}' || (( $? == 1 )) })" || return 1
    for run in ${(f)runs}; do
      dec="$(print -rn -- "${run}" | base64 -d 2> /dev/null | tr '\n\r' '  ')" || dec=""
      [[ "${dec}" == *"${needle}"* ]] && print -r -- "${ln}"$'\x01'"${run}"
    done
    runs="$(print -r -- "${text}" | { LC_ALL=C grep -oE '([A-Za-z0-9._~+-]|%[0-9A-Fa-f]{2})*%[0-9A-Fa-f]{2}([A-Za-z0-9._~+-]|%[0-9A-Fa-f]{2})*' || (( $? == 1 )) })" || return 1
    for run in ${(f)runs}; do
      dec="$(printf '%b' "${run//\%/\\x}" | tr '\n\r' '  ')" || return 1
      [[ "${dec}" == *"${needle}"* ]] && print -r -- "${ln}"$'\x01'"${run}"
    done
    runs="$(print -r -- "${text}" | { LC_ALL=C grep -oE '[0-9A-Fa-f]{32,}' || (( $? == 1 )) })" || return 1
    for run in ${(f)runs}; do
      (( ${#run} % 2 )) && continue
      esc="$(print -rn -- "${run}" | sed 's/../\\x&/g')" || return 1
      dec="$(printf '%b' "${esc}" | tr '\n\r' '  ')" || return 1
      [[ "${dec}" == *"${needle}"* ]] && print -r -- "${ln}"$'\x01'"${run}"
    done
  done
  return 0
}

# <src> on stdout with the needles of <spec> replaced, one
# "<lo>\x01<hi>\x01<rule>\x01<needle>" per line of <spec>: <needle> on lines
# <lo>..<hi> becomes [REDACTED:<rule>]. index()/substr(), not a regex: the
# secret is a literal. The scanner reports overlapping VARIANTS of one token
# (the same JWT at three lengths, each its own finding) and exact duplicates of
# one finding — a naive sequential pass replaces the first and then cannot find
# the rest, failing a line that is in fact fully redacted (issue #36). So:
# duplicates are dropped, needles apply longest-first (equal lengths in the
# order <spec> lists them), and a needle that is missing counts as redacted
# ONLY when it sits inside a longer needle already replaced on that line —
# every other miss exits 3 and must not pass for redacted; any other non-zero
# status is a pass that did not run to its end. Each line is held against the
# needles listed for it only, in that order: a line with none is printed as it
# is, never compared with every needle (that cost lines times needles, 64 s of
# awk in a profile of seven long transcripts).
gate_literal_redact() {
  LC_ALL=C awk -v spec="$1" '
    BEGIN {
      n = 0
      while ((getline line < spec) > 0) {
        split(line, a, "\001")
        key = a[1] "\001" a[2] "\001" a[4]
        if (key in seen) continue
        seen[key] = 1
        lo[n] = a[1] + 0; hi[n] = a[2] + 0; rule[n] = a[3]; sec[n] = a[4]
        # Grouped by length, each group in the order of <spec>.
        len = length(sec[n])
        if (!(len in glen)) { lens[nl++] = len; glen[len] = 0 }
        grp[len, glen[len]++] = n
        n++
      }
      close(spec)
      # Longest needle first: a long variant consumes the short ones nested
      # inside it, which the covered check below then accounts for. at[ln, k]
      # is the k-th needle of line ln in that order, cnt[ln] how many it has.
      for (i = 1; i < nl; i++) {
        t = lens[i]
        for (j = i - 1; j >= 0 && lens[j] < t; j--) lens[j+1] = lens[j]
        lens[j+1] = t
      }
      for (i = 0; i < nl; i++) {
        for (k = 0; k < glen[lens[i]]; k++) {
          r = grp[lens[i], k]
          for (ln = lo[r]; ln <= hi[r]; ln++) at[ln, cnt[ln]++] = r
        }
      }
      bad = 0
    }
    function redact(s, needle, repl,   p, acc) {
      acc = ""
      while ((p = index(s, needle)) > 0) {
        acc = acc substr(s, 1, p - 1) repl
        s = substr(s, p + length(needle))
      }
      return acc s
    }
    !(NR in cnt) { print; next }
    {
      line = $0
      m = cnt[NR]
      for (k = 0; k < m; k++) applied[k] = 0
      for (k = 0; k < m; k++) {
        i = at[NR, k]
        if (index(line, sec[i]) > 0) {
          line = redact(line, sec[i], "[REDACTED:" rule[i] "]")
          applied[k] = 1
          continue
        }
        covered = 0
        for (q = 0; q < k; q++) {
          if (applied[q] && index(sec[at[NR, q]], sec[i]) > 0) { covered = 1; break }
        }
        if (!covered) bad = 1
      }
      print line
    }
    END { exit (bad ? 3 : 0) }
  ' "$2"
}

# <src> to <out> with every flagged secret replaced by [REDACTED:<rule>]. Sets
# GATE_REDACT_HELD and GATE_REDACT_COUNTABLE (both zero first). Non-zero
# means the result cannot be trusted (the findings unreadable, a secret not
# found, a redacted line no longer valid JSON, a record lost) and the caller
# holds the whole file. <held-file> empty records nothing (dry run). <only-fp>
# redacts that one finding and ignores decisions — the review's `delete`,
# which re-scans rather than keeping the secret around. <live-path> is what
# the held entry names: <src> is a staging copy that is gone by the review.
# <name>, its file name by default, is what the entry calls it (agy's are all
# alike). The review entries are written once the outcome is known, each
# preview cut from the verified copy: <src> holds what no mask names, such as
# a copy of the secret written with escapes.
gate_redact_transcript() {
  local src="$1" findings="$2" out="$3" held_file="${4:-}" only_fp="${5:-}"
  local live_src="${6:-${src}}"
  local live_name="${7:-${live_src:t}}"
  GATE_REDACT_HELD=0
  GATE_REDACT_COUNTABLE=0
  local work hold start end rule desc match fp red pv ptext id entry now
  local -i rc=0
  # Filled by gate_redact_body: zsh scopes locals dynamically.
  local -a holds=() masks=()
  local -A hold_done=()
  if ! work="$(mktemp -d)"; then
    record_failure "Secret gate: could not create work files for the transcript redactor"
    return 1
  fi
  gate_redact_body "${src}" "${findings}" "${out}" "${held_file}" "${only_fp}" "${live_name}" "${work}" || rc=$?
  now="$(gate_now)"
  # gate_hold keeps one entry per fingerprint and file: the first with a preview stands.
  for hold in "${holds[@]}"; do
    IFS=$'\x01' read -r start end rule desc match fp <<< "${hold}"
    [[ -z "${hold_done[${fp}]:-}" ]] || continue
    red="$(gate_mask "${match}" "${masks[@]}")"
    (( ${#red} > 200 )) && red="${red[1,200]}…"
    id="$(gate_id transcript "${fp}" "${live_name}")"
    pv=""
    if (( rc == 0 )); then
      ptext="$(sed -n "${start},${end}p;${end}q" "${out}")" || ptext=""
      pv="$(gate_preview "${ptext}" "${masks[@]}")"
    fi
    entry="$(print -rN -- "${id}" "${fp}" "${rule}" "${desc}" "${red}" "${pv}" \
      "${live_name}" "${live_src}" "${now}" | jq -R -s -c 'split("\u0000") as $f
      | {id:$f[0],kind:"transcript",fingerprint:$f[1],rule:$f[2],desc:$f[3],
         redacted:$f[4],preview:$f[5],file:$f[6],path:$f[7],
         first_seen:($f[8] | tonumber)}')" \
      && gate_hold "${held_file}" "${entry}" "${id}"
    [[ -n "${pv}" ]] && hold_done[${fp}]=1
  done
  rm -rf -- "${work}"
  return "${rc}"
}

# gate_redact_transcript's work: <out> and its verdict, the caller's `holds`
# and `masks` filled. Every work file lies in <work>, a private folder, and
# every secret, finding or encoding reaches a tool through one of them.
gate_redact_body() {
  local src="$1" findings="$2" out="$3" held_file="$4" only_fp="$5" live_name="$6" work="$7"
  local spec="${work}/spec" pairs="${work}/pairs" kept="${work}/kept" known="${work}/known"
  if ! : > "${spec}"; then
    record_failure "Secret gate: could not create work file for the transcript redactor"
    return 1
  fi
  if ! gate_findings_load "${findings}" "${src}"; then
    record_failure "Secret gate: could not read the scanner's findings for ${live_name}"
    return 1
  fi
  local -a recs=("${GATE_RECS[@]}")

  local start end rule desc match secret decoded fp decision needle trail carrier rec form found runs kind
  local -i held=0 countable=0 ln exempt classified ni i
  local -a checked=() carriers=() n_needles=() n_rules=() n_plain=() n_kinds=() pair_list=() kept_ids=() known_list=()
  # Each secret's encoded forms, worked out once: f_forms[i] for f_secrets[i].
  local -a f_secrets=() f_forms=()
  # The scanner reports a secret once per line that holds it, and the literal
  # pass already clears every such line: grepping and recording them again per
  # finding grew the spec with the square of the count (403 findings of one
  # secret: 162,812 spec lines and a run past the timer).
  local -A literal_done=() literal_any=()
  # queued[<fp>]: the literal or the forms pass queued a line for it.
  local -A queued=()
  # model_class["<fp>\x01<n>"]: line n's class for a kept-field finding.
  local -A model_class=()
  gate_decisions_load
  # What a preview must not show: every secret of the file and its encoded
  # forms, and below every encoded run found to carry one.
  if [[ -n "${held_file}" ]]; then
    for rec in "${recs[@]}"; do
      IFS=$'\x01' read -r start end rule desc match secret decoded <<< "${rec}"
      [[ -n "${secret}" ]] || secret="${match}"
      [[ -n "${secret}" ]] || continue
      (( ${masks[(Ie)${secret}]} )) && continue
      i=${f_secrets[(Ie)${secret}]}
      if (( i == 0 )); then
        if ! found="$(gate_encoded_forms "${secret}")"; then
          record_failure "Secret gate: could not work out the encodings of a finding in ${live_name}"
          return 1
        fi
        f_secrets+=("${secret}")
        f_forms+=("${found}")
        i=${#f_secrets}
      fi
      masks+=("${secret}" ${(f)f_forms[i]})
    done
  fi
  for rec in "${recs[@]}"; do
    IFS=$'\x01' read -r start end rule desc match secret decoded <<< "${rec}"
    [[ -n "${start}" ]] || continue
    [[ -n "${secret}" ]] || secret="${match}"
    [[ -n "${secret}" ]] || continue
    # Without its fingerprint a finding cannot be matched to a ruling or
    # verified gone: the whole file is held.
    if ! gate_fingerprint_memo "${rule}" "${secret}"; then
      record_failure "Secret gate: could not fingerprint a finding in ${live_name}"
      return 1
    fi
    fp="${REPLY}"
    if [[ -n "${only_fp}" ]]; then
      [[ "${fp}" == "${only_fp}" ]] || continue
    else
      decision="${GATE_DECISIONS[${fp}]:-}"
      [[ "${decision}" == allow ]] && continue
    fi
    # The needle is the secret minus a dangling backslash: a rule that admits
    # `\` (gitleaks' jwt does) runs through the `\"` that closes a token quoted
    # inside a JSON string and reports the `\` as part of the secret. Replacing
    # that whole would leave a bare `"` behind and an invalid line; the
    # fingerprint still names the secret exactly as reported.
    needle="${secret}"
    trail="${secret##*[^\\]}"
    (( ${#trail} % 2 )) && needle="${secret[1,-2]}"
    if [[ -z "${needle}" ]]; then
      record_failure "Secret gate: a finding in ${live_name} names nothing to redact"
      return 1
    fi
    # Every needle goes to the structured pass too; it is kept in its verified
    # fields only while every finding naming it is a kept-field one.
    kind=""
    gate_kept_kind "${rule}" "${needle}" && kind="${REPLY}"
    ni=${n_needles[(Ie)${needle}]}
    if (( ni == 0 )); then
      n_needles+=("${needle}")
      n_rules+=("${rule}")
      n_plain+=(0)
      n_kinds+=("${kind}")
      ni=${#n_needles}
    fi
    [[ -n "${kind}" ]] || n_plain[ni]=1
    # The lines to clear: every line that holds the needle literally — the
    # scanner reports a match ending at a line break one line early, and one
    # finding where a line holds the token twice — and every line that holds
    # one of its deterministic encodings, which the scanner may leave
    # unreported once it has the literal. Once per fingerprint. A search that
    # fails holds the whole file.
    if [[ -z "${literal_done[${fp}]:-}" ]]; then
      literal_done[${fp}]=1
      if ! print -r -- "${needle}" > "${work}/needle" || ! print -rn -- "${needle}" > "${work}/id" \
        || ! found="$(gate_literal_lines "${src}" "${work}/needle")"; then
        record_failure "Secret gate: could not search ${live_name} for a finding"
        return 1
      fi
      carriers=(${(f)found})
      if (( ${#carriers} )); then
        literal_any[${fp}]=1
        if [[ -n "${kind}" ]]; then
          # A kept ID: the line whose only occurrences are its verified fields
          # is left alone, one that holds more goes to the structured pass,
          # every other line is cleared as usual. A carrier the classifier
          # did not answer for holds the whole file.
          classified=0
          while IFS=$'\x01' read -r ln rec; do
            [[ -n "${ln}" ]] || continue
            classified=$(( classified + 1 ))
            model_class["${fp}"$'\x01'"${ln}"]="${rec}"
            case "${rec}" in
              spare) ;;
              struct)
                checked+=("${ln}")
                queued[${fp}]=1
                ;;
              *)
                print -r -- "${ln}"$'\x01'"${ln}"$'\x01'"${rule}"$'\x01'"${needle}" >> "${spec}"
                checked+=("${ln}")
                queued[${fp}]=1
                ;;
            esac
          done < <(gate_numbered_lines "${src}" "${carriers[@]}" | gate_model_classify "${work}/id" "${kind}")
          if (( classified != ${#carriers} )); then
            record_failure "Secret gate: could not classify the kept ID lines of ${live_name}"
            return 1
          fi
        else
          for ln in "${carriers[@]}"; do
            print -r -- "${ln}"$'\x01'"${ln}"$'\x01'"${rule}"$'\x01'"${needle}" >> "${spec}"
            checked+=("${ln}")
          done
          queued[${fp}]=1
        fi
      fi
      # The form itself is replaced, as the file holds it, and the whole run
      # it sits in when one decodes to the needle; the form inside a replaced
      # run counts as cleared.
      i=${f_secrets[(Ie)${needle}]}
      if (( i == 0 )); then
        if ! found="$(gate_encoded_forms "${needle}")"; then
          record_failure "Secret gate: could not work out the encodings of a finding in ${live_name}"
          return 1
        fi
        f_secrets+=("${needle}")
        f_forms+=("${found}")
        i=${#f_secrets}
      fi
      if [[ -n "${f_forms[i]}" ]]; then
        print -r -- "${f_forms[i]}" > "${work}/forms"
      else
        : > "${work}/forms"
      fi
      if ! found="$(gate_form_matches "${src}" "${work}/forms")"; then
        record_failure "Secret gate: could not search ${live_name} for the encodings of a finding"
        return 1
      fi
      for carrier in ${(f)found}; do
        ln="${carrier%%$'\x01'*}"
        form="${carrier#*$'\x01'}"
        masks+=("${form}")
        print -r -- "${ln}"$'\x01'"${ln}"$'\x01'"${rule}"$'\x01'"${form}" >> "${spec}"
        checked+=("${ln}")
        queued[${fp}]=1
        if ! runs="$(gate_encoded_carriers "${src}" "${ln}" "${ln}" "${needle}")"; then
          record_failure "Secret gate: could not read ${live_name} for its encoded runs"
          return 1
        fi
        for rec in ${(f)runs}; do
          masks+=("${rec#*$'\x01'}")
          print -r -- "${ln}"$'\x01'"${ln}"$'\x01'"${rule}"$'\x01'"${rec#*$'\x01'}" >> "${spec}"
        done
      done
    fi
    if [[ "${decoded}" == u ]]; then
      # Decoded from JSON \u escapes: the record holds it escaped, never
      # literally, and the structured pass below finds and clears it by
      # parsing — a literal or span pass would clear the wrong field.
      :
    elif [[ "${decoded}" == 1 || -z "${literal_any[${fp}]:-}" ]]; then
      # A decoded finding names an encoded run on its own lines, which the
      # literal pass never touches, even when the secret is literal elsewhere
      # in the file: the encoded runs on the reported lines that decode to it.
      # So does a finding literal nowhere. Neither found: the reported span
      # itself, which the literal pass cannot clear and the re-scan then holds
      # the file for. A reported line whose occurrences are its verified kept
      # fields was settled by the literal pass and is left alone.
      if ! found="$(gate_encoded_carriers "${src}" "${start}" "${end}" "${needle}")"; then
        record_failure "Secret gate: could not read ${live_name} for its encoded runs"
        return 1
      fi
      carriers=(${(f)found})
      if (( ${#carriers} )); then
        for carrier in "${carriers[@]}"; do
          ln="${carrier%%$'\x01'*}"
          masks+=("${carrier#*$'\x01'}")
          print -r -- "${ln}"$'\x01'"${ln}"$'\x01'"${rule}"$'\x01'"${carrier#*$'\x01'}" >> "${spec}"
          checked+=("${ln}")
        done
      else
        for (( ln = start; ln <= end; ln++ )); do
          case "${model_class["${fp}"$'\x01'"${ln}"]:-}" in
            spare | struct) continue ;;
          esac
          print -r -- "${ln}"$'\x01'"${ln}"$'\x01'"${rule}"$'\x01'"${needle}" >> "${spec}"
          checked+=("${ln}")
        done
      fi
    elif [[ -n "${kind}" ]]; then
      # Reported on lines that each hold the ID only in their verified
      # fields: the scanner flagged the metadata itself, and nothing
      # is held for it — unless the literal or the forms pass cleared the
      # same finding elsewhere (a scanner that reports the assignment a line
      # early names the metadata line): that redaction is held for review.
      exempt=1
      [[ -n "${queued[${fp}]:-}" ]] && exempt=0
      for (( ln = start; ln <= end; ln++ )); do
        [[ "${model_class["${fp}"$'\x01'"${ln}"]:-}" == spare ]] || exempt=0
      done
      (( exempt )) && continue
    fi
    held=$(( held + 1 ))
    decision="${GATE_DECISIONS[${fp}]:-}"
    # Redacted either way; `keep` (unless the operator asked to revisit those
    # rulings), or a `delete` this box answered for, has nothing to review.
    if [[ "${decision}" == keep ]]; then
      ${REVISIT_KEEPS} || continue
    elif [[ "${decision}" == delete ]] && gate_decided_here "${fp}"; then
      continue
    fi
    # Policy `redact`: for a finding nobody has ruled on, the redaction IS the
    # ruling — the secret stays out of the synced copy, the local file is left
    # alone and nothing is held for a review. A delete ruled elsewhere is still
    # offered: this box owns the file it names.
    [[ "${TRANSCRIPT_SECRETS}" == redact && -z "${decision}" ]] && continue
    countable=$(( countable + 1 ))
    [[ -n "${held_file}" ]] \
      && holds+=("${start}"$'\x01'"${end}"$'\x01'"${rule}"$'\x01'"${desc}"$'\x01'"${match}"$'\x01'"${fp}")
  done

  GATE_REDACT_HELD=${held}
  GATE_REDACT_COUNTABLE=${countable}
  # The structured pass's needle and rule pairs and its kept needles with
  # their kinds; the scanner's own decoders look for every needle but a kept
  # ID, an identifier whose encodings the forms clear.
  for (( i = 1; i <= ${#n_needles}; i++ )); do
    pair_list+=("${n_needles[i]}" "${n_rules[i]}")
    if (( n_plain[i] )); then
      known_list+=("${n_needles[i]}" "${n_rules[i]}")
    else
      kept_ids+=("${n_needles[i]}" "${n_kinds[i]}")
    fi
  done
  if ! gate_put_values "${pairs}" "${pair_list[@]}" || ! gate_put_values "${kept}" "${kept_ids[@]}" \
    || ! gate_put_values "${known}" "${known_list[@]}"; then
    record_failure "Secret gate: could not create work file for the transcript redactor"
    return 1
  fi
  local residue=""
  if (( ${#pair_list} )) && ! residue="$(gate_struct_residue "${src}" "${pairs}" "${kept}")"; then
    record_failure "Secret gate: could not read ${live_name} for the structured pass"
    return 1
  fi
  # Whether anything changes is decided by what is queued, not by what is
  # held: a finding exempt as the verified field can still have queued the
  # lines that hold the same ID elsewhere.
  if (( held == 0 )) && [[ ! -s "${spec}" && -z "${residue}" ]]; then
    if ! cp "${src}" "${out}"; then
      record_failure "Secret gate: could not stage transcript ${src:t}"
      return 1
    fi
    return 0
  fi

  local -i lrc=0
  gate_literal_redact "${spec}" "${src}" > "${out}" || lrc=$?
  # 3 is a needle missing from its line, which the passes below take up; any
  # other status is a pass that did not run to its end.
  if (( lrc != 0 && lrc != 3 )); then
    record_failure "Secret gate: the literal redaction of ${live_name} failed (status ${lrc})"
    return 1
  fi

  # Only the changed lines are validated. A line the literal pass tore, or
  # still holds a needle, is redone string by string from the ORIGINAL line;
  # one that cannot be cleared that way either holds the whole file. One read
  # of the spec, one jq for all the checked lines (gate_json_objects) and one
  # awk for the needles still in them (gate_lines_holding): the shell holds no
  # line's text. Only a line the jq does not list is put to jq on its own, as
  # every checked line was: a fork per line, from a shell holding the lines,
  # cost more than the scan.
  local -A redo=() needles_at=() rule_at=() out_at=() src_at=() valid=() holding=()
  local -a line_needles again=() unlisted=()
  local fixed put="${work}/put"
  while IFS=$'\x01' read -r start end rule needle; do
    for (( ln = start; ln <= end; ln++ )); do
      [[ -n "${rule_at[${ln}]:-}" ]] || rule_at[${ln}]="${rule}"
      needles_at[${ln}]+="${needle}"$'\x01'
    done
  done < "${spec}"
  if ! gate_numbered_lines "${out}" "${(@u)checked}" > "${work}/checked"; then
    record_failure "Secret gate: could not list the changed lines of ${live_name}"
    return 1
  fi
  while IFS= read -r ln; do
    valid[${ln}]=1
  done < <(gate_json_objects "${work}/checked")
  # A check that cannot run must not pass a line; the JSON check above only
  # lists, so one that fails leaves the lines to jq one by one.
  if ! gate_lines_holding "${spec}" "${work}/checked" > "${work}/holding"; then
    record_failure "Secret gate: could not check the changed lines of ${live_name}"
    return 1
  fi
  while IFS= read -r ln; do
    holding[${ln}]=1
  done < "${work}/holding"
  for ln in "${(@u)checked}"; do
    [[ -n "${valid[${ln}]:-}" ]] || unlisted+=("${ln}")
  done
  if (( ${#unlisted} )); then
    while IFS= read -r rec; do
      print -r -- "${rec#*$'\x01'}" | jq -e . > /dev/null 2>&1 && valid[${rec%%$'\x01'*}]=1
    done < <(gate_numbered_lines "${out}" "${unlisted[@]}")
  fi
  for ln in "${(@u)checked}"; do
    if [[ -z "${valid[${ln}]:-}" || -n "${holding[${ln}]:-}" ]]; then
      again+=("${ln}")
      continue
    fi
    # A needle with a bare quote in it ran out of one string value and into
    # the next token: the literal cut left JSON, but a key or a value went
    # with it — losing a `role` or `uuid` breaks the session.
    for needle in ${(ps:\x01:)needles_at[${ln}]:-}; do
      [[ "${needle}" == (#s)\"* || "${needle}" == *[^\\]\"* ]] && { again+=("${ln}"); break }
    done
  done
  if (( ${#again} )); then
    while IFS= read -r rec; do
      src_at[${rec%%$'\x01'*}]="${rec#*$'\x01'}"
    done < <(gate_numbered_lines "${src}" "${again[@]}")
    for ln in "${again[@]}"; do
      line_needles=(${(ps:\x01:)needles_at[${ln}]:-})
      fixed="$(gate_redact_line_strings "${src_at[${ln}]:-}" "${rule_at[${ln}]:-}" "${work}/frags" "${line_needles[@]}")" || return 1
      redo[${ln}]="${fixed}"
    done
    src_at=()
  fi
  if (( ${#redo} )); then
    if ! { for ln in "${(@k)redo}"; do
        print -r -- "${ln}"$'\x01'"${redo[${ln}]}"
      done > "${put}" } || ! gate_put_lines "${out}" "${put}"; then
      record_failure "Secret gate: could not rewrite the redacted copy of ${live_name}"
      return 1
    fi
  fi

  # The structured pass: every line of the result whose parsed strings or keys
  # still hold a needle — escaped, or a kept ID beside its verified fields —
  # is cleared field by field, the verified fields kept. A line that cannot
  # be, or a needle that is still there after, holds the whole file.
  if (( ${#pair_list} )); then
    if ! residue="$(gate_struct_residue "${out}" "${pairs}" "${kept}")"; then
      record_failure "Secret gate: could not read the redacted copy of ${live_name}"
      return 1
    fi
    if [[ -n "${residue}" ]]; then
      out_at=()
      while IFS= read -r rec; do
        out_at[${rec%%$'\x01'*}]="${rec#*$'\x01'}"
      done < <(gate_numbered_lines "${out}" ${(f)residue})
      redo=()
      for ln in ${(f)residue}; do
        fixed="$(gate_struct_line "${out_at[${ln}]:-}" "${pairs}" "${kept}")" || return 1
        redo[${ln}]="${fixed}"
      done
      if ! { for ln in "${(@k)redo}"; do
          print -r -- "${ln}"$'\x01'"${redo[${ln}]}"
        done > "${put}" } || ! gate_put_lines "${out}" "${put}"; then
        record_failure "Secret gate: could not rewrite the redacted copy of ${live_name}"
        return 1
      fi
      if ! residue="$(gate_struct_residue "${out}" "${pairs}" "${kept}")"; then
        record_failure "Secret gate: could not read the redacted copy of ${live_name}"
        return 1
      fi
      [[ -z "${residue}" ]] || return 1
    fi
  fi
  if ! gate_keep_partial_tail "${src}" "${out}"; then
    record_failure "Secret gate: could not end the redacted copy of ${live_name} like the original"
    return 1
  fi
  # Every record of <src> is still there, line for line, under its own ids.
  local -i same=0
  gate_same_records "${src}" "${out}" || same=$?
  if (( same )); then
    if (( same == 1 )); then
      GATE_VERDICT_FAILURES=$(( GATE_VERDICT_FAILURES + 1 ))
    fi
    record_failure "Secret gate: the redacted copy of ${live_name} does not hold the records of the original; it is held whole"
    return 1
  fi
  # The scanner has the last word: the redacted copy is scanned again, an
  # encoded copy of a needle its decoders find is replaced, and what it still
  # reports that the redaction had to remove holds the file.
  gate_verify_redacted "${out}" "${src:t}" "${only_fp}" "${known}" "${src}"
}

# Scan the redacted <out> again, staged as <name>; non-zero when a finding
# that had to go is still there: with <only-fp> (the review's delete) that
# fingerprint, otherwise any finding not ruled `allow`. A kept ID on lines
# where it is only in its verified fields is no residue. With
# <known> (gate_put_values of <needle> <rule>..., the secrets the redaction
# cleared) the scan also runs one literal rule per needle through the
# scanner's decoders: an encoded copy of a needle it finds, in any case, half
# escaped or nested, is replaced where the scanner places it (its whole
# encoded run), and the copy, still holding the records of <src>, is scanned
# once more. A needle found literally is residue.
gate_verify_redacted() {
  local out="$1" name="$2" only_fp="${3:-}" known="${4:-}" src="${5:-}"
  local stage cfg="" spans rec start end rule desc match secret decoded fp sc ec k cls
  local -i pass ln residue exempt ki same
  local -a known_rules=() span_lines=() kept_ids=() kept_kinds=() kept_lines=() kept_recs=()
  local -A spare=()
  if ! stage="$(mktemp -d)"; then
    record_failure "Secret gate: could not create work files to verify the redaction of ${name}"
    return 1
  fi
  if [[ -n "${known}" && -s "${known}" && -n "${src}" ]]; then
    cfg="${stage}/known.toml"
    known_rules=(${(0)"$(< "${known}")"})
    if ! gate_known_config "${known}" "${cfg}"; then
      rm -rf -- "${stage}"
      record_failure "Secret gate: could not write the scanner rules for the secrets of ${name}"
      return 1
    fi
  fi
  for (( pass = 1; pass <= 2; pass++ )); do
    rm -rf -- "${stage}/in"
    if ! mkdir "${stage}/in" || ! cp "${out}" "${stage}/in/${name}" \
      || ! gate_scan "${stage}/in" "${stage}/findings.json" "${cfg}" \
      || ! gate_findings_load "${stage}/findings.json" "${stage}/in/${name}"; then
      rm -rf -- "${stage}"
      record_failure "Secret gate: could not re-scan the redacted copy of ${name}"
      return 1
    fi
    residue=0
    kept_ids=()
    kept_kinds=()
    kept_lines=()
    kept_recs=()
    spare=()
    for rec in "${GATE_RECS[@]}"; do
      IFS=$'\x01' read -r start end rule desc match secret decoded <<< "${rec}"
      [[ -n "${start}" ]] || continue
      if [[ "${rule}" == flakelab-known-<-> ]]; then
        # Encoded: replaced below on the first pass, residue on the second.
        [[ "${decoded}" != 0 ]] && (( pass == 1 )) && continue
        residue=$(( residue + 1 ))
        continue
      fi
      [[ -n "${secret}" ]] || secret="${match}"
      if [[ -z "${secret}" ]] || ! gate_fingerprint_memo "${rule}" "${secret}"; then
        residue=$(( residue + 1 ))
        continue
      fi
      fp="${REPLY}"
      if [[ -n "${only_fp}" ]]; then
        [[ "${fp}" == "${only_fp}" ]] || continue
      else
        [[ "${GATE_DECISIONS[${fp}]:-}" == allow ]] && continue
      fi
      if [[ "${decoded}" == 0 ]] && gate_kept_kind "${rule}" "${secret}"; then
        # Decided below, with every other finding of the same kept ID.
        ki=${kept_ids[(Ie)${secret}]}
        if (( ki == 0 )); then
          kept_ids+=("${secret}")
          kept_kinds+=("${REPLY}")
          kept_lines+=("")
          ki=${#kept_ids}
        fi
        for (( ln = start; ln <= end; ln++ )); do
          kept_lines[ki]+="${ln}"$'\n'
        done
        kept_recs+=("${start}"$'\x01'"${end}"$'\x01'"${ki}")
        continue
      fi
      residue=$(( residue + 1 ))
    done
    # A kept ID is no residue on lines that each hold it only in their
    # verified fields: the lines of all its findings classified at once, one
    # jq per ID, where each finding took one per line. An ID that cannot be
    # written down or classified leaves its lines unspared.
    for (( ki = 1; ki <= ${#kept_ids}; ki++ )); do
      print -rn -- "${kept_ids[ki]}" > "${stage}/id" || continue
      while IFS=$'\x01' read -r ln cls; do
        [[ "${cls}" == spare ]] && spare["${ki}"$'\x01'"${ln}"]=1
      done < <(gate_numbered_lines "${stage}/in/${name}" ${(f)kept_lines[ki]} \
        | gate_model_classify "${stage}/id" "${kept_kinds[ki]}")
    done
    for rec in "${kept_recs[@]}"; do
      IFS=$'\x01' read -r start end ki <<< "${rec}"
      exempt=1
      for (( ln = start; ln <= end; ln++ )); do
        [[ -n "${spare["${ki}"$'\x01'"${ln}"]:-}" ]] || exempt=0
      done
      (( exempt )) || residue=$(( residue + 1 ))
    done
    (( residue == 0 && pass == 1 )) && [[ -n "${cfg}" ]] || break
    # The encoded copies the scanner placed: one span per finding, on one
    # line, its columns 1-based byte offsets (counted one further on every
    # line after the first, as gitleaks 8.30 reports them).
    if ! spans="$(jq -r --arg f "${stage}/in/${name}" '.[]
        | select(.File == $f and (.RuleID | test("^flakelab-known-[0-9]+$"))
                 and any(.Tags[]; startswith("decoded:")))
        | [.StartLine, .EndLine, .StartColumn, .EndColumn, (.RuleID | ltrimstr("flakelab-known-"))]
        | map(tostring) | join("\t")' "${stage}/findings.json" 2> /dev/null)"; then
      residue=1
      break
    fi
    [[ -n "${spans}" ]] || break
    span_lines=()
    for rec in ${(f)spans}; do
      IFS=$'\t' read -r start end sc ec k <<< "${rec}"
      if [[ "${start}" != <1-> || "${end}" != "${start}" || "${sc}" != <1-> || "${ec}" != <1-> || "${k}" != <1-> ]] \
        || (( 2 * k > ${#known_rules} )); then
        residue=1
        break 2
      fi
      if (( start > 1 )); then
        sc=$(( sc - 1 ))
        ec=$(( ec - 1 ))
      fi
      if (( sc < 1 || ec < sc )); then
        residue=1
        break 2
      fi
      span_lines+=("${start}"$'\t'"${sc}"$'\t'"${ec}"$'\t'"${known_rules[2 * k]}")
    done
    if ! print -rl -- "${span_lines[@]}" > "${stage}/spans" \
      || ! gate_replace_spans "${out}" "${stage}/spans" \
      || ! gate_keep_partial_tail "${src}" "${out}"; then
      rm -rf -- "${stage}"
      record_failure "Secret gate: could not replace the encoded copies the scanner found in ${name}; it is held whole"
      return 1
    fi
    # The gate's judgement of the copy, like the one before the re-scan: a
    # refusal to remember, not a fault of the run.
    same=0
    gate_same_records "${src}" "${out}" || same=$?
    if (( same )); then
      rm -rf -- "${stage}"
      if (( same == 1 )); then
        GATE_VERDICT_FAILURES=$(( GATE_VERDICT_FAILURES + 1 ))
      fi
      record_failure "Secret gate: the copy of ${name} does not hold the records of the original once the encoded copies the scanner found are replaced; it is held whole"
      return 1
    fi
  done
  rm -rf -- "${stage}"
  if (( residue > 0 )); then
    log_warn "Secret gate: ${residue} finding(s) survive the redaction of ${name}"
    return 1
  fi
  return 0
}

# Each span "<line>\t<start>\t<end>\t<rule>" of <spans> (bytes, inclusive)
# replaced in <file> by [REDACTED:<rule>], overlapping spans as one. Non-zero
# when a span lies outside its line or the file cannot be rewritten.
gate_replace_spans() {
  local file="$1" spans="$2"
  if ! LC_ALL=C awk -v spans="${spans}" '
    BEGIN {
      while ((getline l < spans) > 0) {
        split(l, f, "\t"); ln = f[1] + 0; m = ++cnt[ln]
        S[ln, m] = f[2] + 0; E[ln, m] = f[3] + 0; R[ln, m] = f[4]
      }
      close(spans)
      bad = 0
    }
    (NR in cnt) {
      m = cnt[NR]
      for (i = 2; i <= m; i++) {
        s = S[NR, i]; e = E[NR, i]; r = R[NR, i]
        for (j = i - 1; j >= 1 && S[NR, j] > s; j--) {
          S[NR, j + 1] = S[NR, j]; E[NR, j + 1] = E[NR, j]; R[NR, j + 1] = R[NR, j]
        }
        S[NR, j + 1] = s; E[NR, j + 1] = e; R[NR, j + 1] = r
      }
      k = 0
      for (i = 1; i <= m; i++) {
        if (k > 0 && S[NR, i] <= ME[k]) { if (E[NR, i] > ME[k]) ME[k] = E[NR, i]; continue }
        k++; MS[k] = S[NR, i]; ME[k] = E[NR, i]; MR[k] = R[NR, i]
      }
      line = $0
      if (ME[k] > length(line)) bad = 1
      else for (i = k; i >= 1; i--) line = substr(line, 1, MS[i] - 1) "[REDACTED:" MR[i] "]" substr(line, ME[i] + 1)
      print line
      next
    }
    { print }
    END { exit (bad ? 3 : 0) }
  ' "${file}" > "${file}.spans" || ! mv -f -- "${file}.spans" "${file}"; then
    rm -f -- "${file}.spans"
    return 1
  fi
  return 0
}

# Stage the raw merged history, scan it, filter it. Sets GATE_CANDIDATE (the
# caller removes it) and GATE_FILTER_HELD; non-zero means NOTHING may be written.
# A staging directory of our own keeps the scan off both roots and gives the
# findings a File to match on.
GATE_CANDIDATE=""
gate_history_candidate() {
  local raw="$1"
  GATE_CANDIDATE=""
  GATE_FILTER_HELD=0
  GATE_FILTER_COUNTABLE=0

  local stage findings out
  if ! stage="$(mktemp -d)"; then
    record_failure "Secret gate: could not create a staging directory for the history scan"
    return 1
  fi
  if ! findings="$(mktemp)" || ! out="$(mktemp)"; then
    rm -rf "${stage}" "${findings}" "${out}"
    record_failure "Secret gate: could not create work files for the history scan"
    return 1
  fi
  GATE_CANDIDATE="${out}"

  local staged="${stage}/.zsh_history_merged"
  if ! cp "${raw}" "${staged}"; then
    rm -rf "${stage}" "${findings}"
    record_failure "Secret gate: could not stage the merged history for scanning"
    return 1
  fi
  if ! gate_scan "${stage}" "${findings}"; then
    rm -rf "${stage}" "${findings}"
    record_failure "Secret gate scan failed (gitleaks); merged history NOT written to ${STATE_ROOT} this run"
    return 1
  fi

  local held_file="${GATE_HELD_FILE}"
  ${DRY_RUN} && held_file=""
  if ! gate_filter_history "${staged}" "${findings}" "${out}" "${held_file}"; then
    rm -rf "${stage}" "${findings}"
    return 1
  fi
  rm -rf "${stage}" "${findings}"
  return 0
}

# --dry-run: scan and say what WOULD be held. A preview that cannot set itself
# up warns rather than failing; a SCANNER that cannot run fails the dry run,
# as backup_transcripts does on the same run — one rule for both paths.
gate_preview_history() {
  if ! gate_available; then
    log_dry "Secret gate: gitleaks/jq not on PATH — the merged history would NOT be written to ${STATE_ROOT}"
    return 0
  fi
  local raw
  if ! raw="$(mktemp)"; then
    log_warn "Secret gate: could not preview the scan (no work file)"
    return 0
  fi
  if ! cat "$@" | merge_history_records > "${raw}"; then
    rm -f "${raw}"
    log_warn "Secret gate: could not preview the scan (merge failed)"
    return 0
  fi
  local failures_before=${FAILURES}
  if gate_history_candidate "${raw}"; then
    log_dry "Secret gate: would hold back ${GATE_FILTER_HELD} history record(s)"
    FAILURES=${failures_before}
  else
    log_dry "Secret gate: the scan could not run, so the history would NOT be written"
  fi
  rm -f "${raw}" "${GATE_CANDIDATE}"
  return 0
}

# ---------------------------------------------------------------------------
# Reviewing what the gate held back
# ---------------------------------------------------------------------------

# Persist one decision: the local log first (it exists when the sync folder is
# not mounted), then the shared file. <epoch> is explicit only where the entry
# must beat one already there whatever the other box's clock says.
gate_decision_record() {
  local fp="$1" decision="$2" epoch="${3:-}" entry
  [[ -n "${fp}" ]] || return 0
  if [[ -z "${epoch}" ]]; then
    if ! epoch="$(gate_now)"; then
      record_failure "Could not timestamp the decision for ${fp}"
      return 0
    fi
  fi
  # `host` tells the OTHER machine this ruling is not its own: a `delete` only
  # ever rewrites the files of the box that answered for it.
  if ! entry="$(jq -c -n --arg f "${fp}" --arg d "${decision}" --argjson e "${epoch}" \
    --arg h "$(gate_host)" \
    '{fingerprint:$f,decision:$d,epoch:$e,host:$h}')"; then
    record_failure "Could not build the decision entry for ${fp}"
    return 0
  fi

  if gate_local_dir_ready; then
    print -r -- "${entry}" >> "${GATE_DECISIONS_LOCAL}" \
      || record_failure "Could not record the decision locally (${GATE_DECISIONS_LOCAL})"
    chmod 600 "${GATE_DECISIONS_LOCAL}" 2> /dev/null || true
  else
    record_failure "Could not create ${GATE_LOCAL_DIR}; the decision was not recorded locally"
  fi

  if state_enabled; then
    gate_decisions_sync "${entry}"
  else
    log_warn "No state root available; the decision is local only and will not reach the other machine."
  fi

  GATE_DECISIONS[${fp}]="${decision}"
  GATE_DECISION_EPOCH[${fp}]="${epoch}"
  GATE_HOST_DECIDED[${fp}]=1
  return 0
}

# Rebuild the shared decisions file as the deduped union of its own lines, the
# conflict copies beside it, the local log and, when given, one new <entry>.
# Not `>>`: an in-place append is what a sync client catches half-written.
# Every input is checked BEFORE any is unioned, so a truncated copy is never
# carried into the primary and then removed as folded — the corruption would
# move and the evidence go. One unreadable input: nothing rewritten, nothing removed.
gate_decisions_sync() {
  local entry="${1:-}" shared
  shared="$(gate_decisions_shared)"
  if ! mkdir -p "${shared:h}"; then
    record_failure "Could not create ${shared:h}; the decision was not shared"
    return 0
  fi
  sync_conflict_copies "${shared}"
  local -a copies=("${reply[@]}") inputs=()
  [[ -f "${shared}" ]] && inputs+=("${shared}")
  inputs+=("${copies[@]}")
  [[ -f "${GATE_DECISIONS_LOCAL}" ]] && inputs+=("${GATE_DECISIONS_LOCAL}")
  local f unreadable=false
  for f in "${inputs[@]}"; do
    gate_decisions_parseable "${f}" && continue
    record_failure "Decisions in ${f} cannot be parsed; ${shared:t} was NOT rewritten and nothing was folded or removed — repair or move that file by hand"
    unreadable=true
  done
  if ${unreadable}; then
    return 0
  fi

  local build
  if ! build="$(mktemp)"; then
    record_failure "Could not create a work file for ${shared}"
    return 0
  fi
  if ! {
      (( ${#inputs} > 0 )) && cat "${inputs[@]}"
      [[ -n "${entry}" ]] && print -r -- "${entry}"
      true
    } | LC_ALL=C awk '!seen[$0]++' > "${build}"; then
    rm -f "${build}"
    record_failure "Could not build the decisions file ${shared}"
    return 0
  fi
  if ! place_atomically "${build}" "${shared}"; then
    rm -f "${build}"
    record_failure "Could not write the decisions file ${shared}"
    return 0
  fi
  rm -f "${build}"
  fold_conflict_copies decisions "${copies[@]}"
  return 0
}

# Decisions taken while the sync folder was unmounted sit in the local log
# only; fold them into the shared file on the next backup with the root back,
# rather than on the next decision, which may never come. Only when there is
# something to fold — the shared file is rewritten wholesale.
gate_decisions_replay() {
  state_enabled || return 0
  ${DRY_RUN} && return 0
  [[ -s "${GATE_DECISIONS_LOCAL}" ]] || return 0
  gate_available || return 0
  local shared
  shared="$(gate_decisions_shared)"
  if [[ -f "${shared}" ]]; then
    LC_ALL=C awk 'FILENAME == ARGV[1] { seen[$0] = 1; next }
      !($0 in seen) { found = 1; exit }
      END { exit !found }' "${shared}" "${GATE_DECISIONS_LOCAL}" || return 0
  fi
  log_info "Folding decisions taken while the state root was unavailable into ${shared:t}"
  gate_decisions_sync ""
  return 0
}

# Keep a copy of a file about to be rewritten, named after its role: two of the
# three history files are both called .zsh_history. With `move`, <file> itself
# becomes the copy: the file an exchange took out of its place, which keeps
# what a writer still holding it open appends.
gate_pre_scrub_ready() {
  if ! gate_local_dir_ready || ! mkdir -p "${GATE_PRE_SCRUB_DIR}"; then
    record_failure "Could not create ${GATE_PRE_SCRUB_DIR}; refusing to rewrite $1"
    return 1
  fi
  chmod 700 "${GATE_PRE_SCRUB_DIR}" 2> /dev/null || true
  return 0
}
gate_pre_scrub() {
  local file="$1" label="$2" how="${3:-copy}"
  gate_pre_scrub_ready "${file}" || return 1
  local copy="${GATE_PRE_SCRUB_DIR}/${label}.$(gate_now)"
  if [[ "${how}" == move ]]; then
    if ! mv -T -- "${file}" "${copy}"; then
      record_failure "Could not move ${file} to the pre-scrub copies; it is left where it is"
      return 1
    fi
  elif ! cp "${file}" "${copy}"; then
    record_failure "Could not keep a pre-scrub copy of ${file}; refusing to rewrite it"
    return 1
  fi
  chmod 600 "${copy}" 2> /dev/null || true
  log_info "Pre-scrub copy: ${copy}"
  return 0
}

# A pre-scrub copy is the undo for a rewrite gone wrong, and it holds exactly
# what the delete took out of the live file: kept for good, a delete never takes
# the secret off the box. A bad rewrite shows the next time the file is used, so
# the copy only has to outlive that. The anchor is time, not the decision
# reaching the other boxes: each box rewrites its own files under its own copy.
# Every run (nix-backup, before its mode) drops the copies older than
# GATE_PRE_SCRUB_DAYS, by mtime: regular files named <label>.<epoch> directly in
# the folder. Never a symlink, a subfolder, or a folder that is a symlink itself.
gate_prune_pre_scrub() {
  local dir="${GATE_PRE_SCRUB_DIR}" days="${GATE_PRE_SCRUB_DAYS}"
  # Whole days up to a century: beyond it is a typo, and a large enough one
  # overflows the age in seconds.
  if [[ "${days}" != <0-36500> ]]; then
    record_failure "FLAKELAB_STATE_GATE_PRE_SCRUB_DAYS must be a whole number of days up to 36500, not '${days}'; no pre-scrub copy pruned"
    return 0
  fi
  if [[ "${dir}" != /?* || "${dir:a}" == / ]]; then
    record_failure "Refusing to prune pre-scrub copies in '${dir}': not an absolute folder below /"
    return 0
  fi
  if [[ -L "${dir}" ]]; then
    record_failure "Refusing to prune pre-scrub copies through a symlink: ${dir}"
    return 0
  fi
  [[ -d "${dir}" ]] || return 0
  # (.) and (m) read the entry itself (lstat): a symlink is no regular file.
  local -a old=("${dir}"/*.<->(N.ms+$(( days * 86400 ))))
  (( ${#old} > 0 )) || return 0
  local f noun=copies
  local -i n=${#old} failed=0
  if ! ${DRY_RUN}; then
    for f in "${old[@]}"; do
      rm -f -- "${f}" || failed=$(( failed + 1 ))
    done
    (( failed == 0 )) || record_failure "Could not prune ${failed} of ${n} old pre-scrub copies in ${dir}; they still hold what the review scrubbed"
    n=$(( n - failed ))
    (( n > 0 )) || return 0
  fi
  (( n == 1 )) && noun=copy
  if ${DRY_RUN}; then
    log_dry "Would prune ${n} pre-scrub ${noun} older than ${days} day(s) from ${dir}"
  else
    log_ok "Pruned ${n} pre-scrub ${noun} older than ${days} day(s) from ${dir}"
  fi
  return 0
}

# Drop one record from every LOCAL source that holds it (the state root never
# received it). Matched on the header key AND the record's sha256: a merge can
# carry two records with the same timestamp.
gate_delete_history_record() {
  local key="$1" want_sha="$2"
  local -a targets=("${HOME_DIR}/.zsh_history" "${BACKUP_SHELL}/.zsh_history" "${LEGACY_MERGED}")
  local -a labels=(home-zsh_history payload-instance-zsh_history payload-zsh_history_merged)
  local -i i removed=0
  local f index ranges tmp rs re k text sha

  for (( i = 1; i <= ${#targets}; i++ )); do
    f="${targets[i]}"
    [[ -f "${f}" ]] || continue
    if ! index="$(mktemp)" || ! ranges="$(mktemp)"; then
      rm -f "${index}" "${ranges}"
      record_failure "Could not create work files to rewrite ${f}"
      continue
    fi
    if ! gate_history_index "${f}" > "${index}"; then
      rm -f "${index}" "${ranges}"
      record_failure "Could not index ${f}"
      continue
    fi
    while read -r rs re k; do
      [[ "${k}" == "${key}" ]] || continue
      if ! text="$(sed -n "${rs},${re}p" "${f}")" \
        || ! sha="$(print -r -- "${text}" | sha256sum)"; then
        record_failure "Could not read the candidate record in ${f}; it was not deleted"
        continue
      fi
      sha="${sha%% *}"
      [[ "${sha}" == "${want_sha}" ]] || continue
      print -r -- "${rs} ${re}" >> "${ranges}"
    done < "${index}"
    if [[ ! -s "${ranges}" ]]; then
      rm -f "${index}" "${ranges}"
      continue
    fi
    if ! gate_pre_scrub "${f}" "${labels[i]}"; then
      rm -f "${index}" "${ranges}"
      continue
    fi
    if ! tmp="$(mktemp)"; then
      rm -f "${index}" "${ranges}"
      record_failure "Could not create a work file to rewrite ${f}"
      continue
    fi
    if ! gate_history_drop "${f}" "${ranges}" "${tmp}" || ! place_atomically "${tmp}" "${f}"; then
      rm -f "${index}" "${ranges}" "${tmp}"
      record_failure "Could not rewrite ${f}"
      continue
    fi
    chmod 600 "${f}" 2> /dev/null || true
    rm -f "${index}" "${ranges}" "${tmp}"
    removed=$(( removed + 1 ))
    log_ok "Removed the record from ${f}"
  done

  if (( removed == 0 )); then
    log_warn "The record was not found in any local history file — nothing to delete."
  fi
  return 0
}

# Redact one finding in a local transcript by re-scanning it (the secret was
# never written down). GATE_SCRUB_OK only when the finding is provably gone —
# redacted, or no longer found; a file that is GONE is not proof and stays held.
# <name> (the held entry's `file`, else the file name) labels its staging copy
# and its pre-scrub copy: two agy transcripts scrubbed in one second share a name.
gate_scrub_transcript() {
  local live_path="$1" fp="$2" name="${${3:-$1}:t}"
  # The verified .message.model and .params.betas names are Claude's: kept
  # only in its transcripts.
  local GATE_KEEP_MODELS=false GATE_KEEP_BETAS=false
  if [[ "${live_path}" == "${HOME_DIR}/.claude/projects/"* ]]; then
    GATE_KEEP_MODELS=true
    GATE_KEEP_BETAS=true
  fi
  GATE_SCRUB_OK=false
  GATE_SCRUB_MISSING=false
  if [[ ! -f "${live_path}" ]]; then
    GATE_SCRUB_MISSING=true
    log_warn "Transcript is gone, nothing to scrub: ${live_path}"
    return 0
  fi
  gate_guard || return 0

  local stage findings out
  if ! stage="$(mktemp -d)" || ! findings="$(mktemp)" || ! out="$(mktemp)"; then
    rm -rf "${stage}" "${findings}" "${out}"
    record_failure "Could not create work files to scrub ${name}"
    return 0
  fi
  if ! cp "${live_path}" "${stage}/${name}" || ! gate_scan "${stage}" "${findings}"; then
    rm -rf "${stage}" "${findings}" "${out}"
    record_failure "Could not re-scan ${name}; it was not changed"
    return 0
  fi
  if ! gate_redact_transcript "${stage}/${name}" "${findings}" "${out}" "" "${fp}"; then
    rm -rf "${stage}" "${findings}" "${out}"
    record_failure "Redaction of ${name} could not be verified; the file was NOT changed"
    return 0
  fi
  # Decided by the copy, not by what was held: a finding the scanner placed on
  # the verified .message.model line can still have cleared its secret on the
  # line that holds it.
  if cmp -s -- "${stage}/${name}" "${out}"; then
    rm -rf "${stage}" "${findings}" "${out}"
    GATE_SCRUB_OK=true
    log_warn "No matching finding left in ${name}; nothing to scrub."
    return 0
  fi
  # gate_redact_transcript re-scanned the candidate clean for the ruled
  # fingerprint before it returned: the scanner agrees the finding is gone.
  # It replaces the file only while that is still the copy it scanned: a
  # session that appended meanwhile keeps its file, and the delete is offered
  # again. What the exchange takes out becomes the pre-scrub copy.
  local snap_sum out_sum swap
  local -i xrc=0
  if ! gate_pre_scrub_ready "${live_path}"; then
    rm -rf "${stage}" "${findings}" "${out}"
    return 0
  fi
  if ! snap_sum="$(exchange_digest "${stage}/${name}")" || ! out_sum="$(exchange_digest "${out}")" \
    || ! exchange_prepare "${out}" "${live_path}"; then
    rm -rf "${stage}" "${findings}" "${out}"
    record_failure "Could not rewrite ${live_path}"
    return 0
  fi
  swap="${REPLY}"
  rm -rf "${stage}" "${findings}" "${out}"
  exchange_swap "${swap}" "${live_path}" "${snap_sum}" "${out_sum}" || xrc=$?
  case "${xrc}" in
    0)
      chmod 600 "${live_path}" 2> /dev/null || true
      gate_pre_scrub "${swap}" "transcript-${name}" move || log_warn "The file the scrub replaced is kept as ${swap}"
      GATE_SCRUB_OK=true
      log_ok "Redacted the finding in ${live_path}"
      ;;
    2)
      rm -f -- "${swap}"
      log_warn "${live_path} changed while it was scrubbed; it was NOT changed, and the delete is offered again"
      ;;
    1)
      # Kept only when it holds what the exchange took out.
      if [[ "$(exchange_digest "${live_path}")" == "${out_sum}" ]]; then
        record_failure "Could not rewrite ${live_path}: ${REPLY}"
      else
        rm -f -- "${swap}"
        record_failure "Could not rewrite ${live_path}; it was NOT changed"
      fi
      ;;
    *)
      record_failure "Could not rewrite ${live_path}: ${REPLY}; both files are kept"
      ;;
  esac
  return 0
}

# Record a `delete` under THIS host with an epoch that beats the ruling it
# answers — the other box's clock may be ahead, and a lower epoch would lose
# the union and leave an applied delete looking foreign forever.
gate_settle_delete_here() {
  local fp="$1" now ep
  now="$(gate_now)" || now=0
  ep="${GATE_DECISION_EPOCH[${fp}]:-0}"
  (( now > ep )) || now=$(( ep + 1 ))
  gate_decision_record "${fp}" delete "${now}"
}

# Deletions already ruled, applied to THIS machine's files. A decision is shared,
# the files it names are not, and a scheduled backup must never rewrite a live
# history because another machine said so: it happens here, in the review the
# operator started, behind one confirmation for the batch. Uses the caller's
# `interactive` / `answers` / `asked` (zsh scopes locals dynamically).
gate_apply_pending_deletes() {
  # What is still held under a `delete` is still in this box's own files.
  local -a pending=()
  local line kind fp rule desc redacted key record_sha file live_path entry_id preview
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    gate_read_held "${line}"
    [[ -n "${fp}" ]] || continue
    [[ "$(gate_decision "${fp}")" == delete ]] || continue
    pending+=("${line}")
  done < "${GATE_HELD_FILE}"

  (( ${#pending} > 0 )) || return 0

  local ans=""
  local prompt="Apply ${#pending} deletion(s) already decided to this machine's local files? [y = apply / N = ask again next time / k = keep this box's copies of ALL of them, records still here included, and stop offering them here] "
  if ${interactive}; then
    prompt_keys "Apply ${#pending} deletion(s) already decided to this machine's local files? (y = apply, N = ask again next time, k = keep this box's copies of ALL of them, records still here included, and stop offering them here)" "y/N/k"
    ans="${PROMPT_KEY}"
  else
    asked=$(( asked + 1 ))
    ans="${answers[asked]:-n}"
    print -r -- "${prompt}${ans}"
  fi

  # `k` settles every pending fingerprint for THIS box and touches no file; the
  # shared ruling, and so the other machines, are unaffected.
  if [[ "${ans}" == (k|K) ]]; then
    local -A kseen=()
    for line in "${pending[@]}"; do
      gate_read_held "${line}"
      [[ -n "${fp}" ]] || continue
      [[ -n "${entry_id}" ]] && GATE_SETTLED_IDS[${entry_id}]=1
      [[ -z "${kseen[${fp}]:-}" ]] || continue
      kseen[${fp}]=1
      gate_settle_delete_here "${fp}"
    done
    log_ok "Left as is on this box by operator choice; no local file was touched and these are not offered here again."
    return 0
  fi

  # Declining is NOT final: the entries stay held and the offer comes back.
  if [[ "${ans}" != (y|Y) ]]; then
    log_info "Left this machine's local files alone. The records stay held and the next --review-secrets offers them again."
    return 0
  fi

  # A fingerprint settles only when EVERY record carrying it was accounted for:
  # settling on a partial apply would prune the entries that did not go through.
  local -A failed=() seen=() done_ids=()
  local -a order=()
  local applied_now
  local -i gone=0 failures_before=0
  for line in "${pending[@]}"; do
    gate_read_held "${line}"
    [[ -n "${seen[${fp}]:-}" ]] || { seen[${fp}]=1; order+=("${fp}") }
    if [[ "${kind}" == transcript ]]; then
      gate_scrub_transcript "${live_path}" "${fp}" "${file}"
      if ${GATE_SCRUB_OK}; then
        applied_now=true
      elif ${GATE_SCRUB_MISSING}; then
        # Nothing to scrub: this box has carried out everything the ruling asked of it.
        applied_now=true
        gone=$(( gone + 1 ))
      else
        applied_now=false
      fi
    else
      # A record in none of this box's files settles (it may have come from a
      # conflict copy); a rewrite that FAILED left it in place and is offered again.
      failures_before=${FAILURES}
      gate_delete_history_record "${key}" "${record_sha}"
      if (( FAILURES > failures_before )); then
        applied_now=false
      else
        applied_now=true
      fi
    fi
    if ${applied_now}; then
      done_ids[${fp}]="${done_ids[${fp}]:-} ${entry_id}"
    else
      failed[${fp}]=1
    fi
  done

  (( gone == 0 )) || log_warn "${gone} record(s) named a file that is no longer on this box; there was nothing to scrub and they are settled."

  # Each record settles on its own: gate_prune_held keys on the entry id, so
  # the files this box did scrub leave the held list while a stuck sibling
  # stays and is offered again. The ruling counts as applied here only once
  # every record went through.
  local settled_id
  for fp in "${order[@]}"; do
    for settled_id in ${=done_ids[${fp}]:-}; do
      [[ -n "${settled_id}" ]] && GATE_SETTLED_IDS[${settled_id}]=1
    done
    if [[ -n "${failed[${fp}]:-}" ]]; then
      record_failure "A deletion already decided could not be applied to this box's local files; it stays held and will be offered again (answer k at the confirmation to keep this box's copies instead)"
      continue
    fi
    gate_settle_delete_here "${fp}"
  done
  return 0
}

# Walk the held findings and act on the operator's answer — the one place that
# DELETES history. FLAKELAB_GATE_ANSWERS is a test seam (undocumented in
# --help): one character per PROMPT, y/n for the cross-box confirmation,
# d/k/a/s per finding.
do_review_secrets() {
  if ! gate_available; then
    record_failure "Secret gate unavailable (gitleaks/jq not on PATH); cannot review held findings"
    return 0
  fi
  # A run that cannot ask has failed even when there is nothing to ask about:
  # reporting 0 would tell a scheduled caller the findings were reviewed.
  local interactive=false
  local -a answers=()
  local -i asked=0
  if prompt_tty; then
    interactive=true
  elif [[ -n "${FLAKELAB_GATE_ANSWERS:-}" ]]; then
    answers=(${(s::)FLAKELAB_GATE_ANSWERS//[^dkasyn]/})
  fi
  if ! ${interactive} && (( ${#answers} == 0 )); then
    log_error "--review-secrets asks what to do with each finding and needs a terminal."
    log_error "Run it from an interactive shell: flakelab backup --review-secrets"
    exit 1
  fi

  if [[ ! -s "${GATE_HELD_FILE}" ]]; then
    log_ok "Nothing has been held back from the state root."
    return 0
  fi
  gate_decisions_load

  local -a entries=()
  local -i settled=0
  local line kind fp rule desc redacted key record_sha file live_path entry_id preview decision
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    gate_read_held "${line}"
    [[ -n "${fp}" ]] || continue
    # A held entry whose winning decision is `keep` only exists after a
    # --revisit-keeps run put it back on the table: offer it again. allow and
    # delete rulings stay settled (deletes go through the pending path above).
    decision="$(gate_decision "${fp}")"
    if [[ -n "${decision}" && "${decision}" != keep ]]; then
      settled=$(( settled + 1 ))
      continue
    fi
    entries+=("${line}")
  done < "${GATE_HELD_FILE}"

  # Before the per-finding loop AND the nothing-to-review exit: a delete ruled
  # elsewhere has settled its fingerprint, so the loop below never sees it.
  gate_apply_pending_deletes

  local -i total=${#entries}
  if (( total == 0 )); then
    log_ok "No undecided findings left to review (${settled} already decided)."
    gate_prune_held
    return 0
  fi

  # One question per FINGERPRINT: a pasted block lands in as many records as it
  # has commands, all of them the same secret, and each is unanswerable on its own.
  local -A group=()
  local -a fps=()
  for line in "${entries[@]}"; do
    gate_read_held "${line}"
    [[ -n "${group[${fp}]:-}" ]] || fps+=("${fp}")
    group[${fp}]="${group[${fp}]:-}${line}"$'\n'
  done

  log_info "=== ${total} record(s) in ${#fps} finding(s) held back from the state root ==="
  log_warn "Nothing here has been synced. The state root is at ${STATE_ROOT:-<none>}."
  log_info "history keys are the zsh history epoch (\`: <epoch>:<n>;\` lines in ~/.zsh_history)"
  echo ""

  # `delete` is carried out per RECORD and recorded only after the group's last
  # record has been dealt with.
  local -A del_failed=() del_where=() del_ids=()
  local -a del_order=() glines=() rendered=() dates=()
  local -i gi=0 gtotal=${#fps} failures_before=0
  local gfp gline where when span grule gdesc ans
  for gfp in "${fps[@]}"; do
    gi=$(( gi + 1 ))
    glines=(${(f)group[${gfp}]})
    rendered=()
    dates=()
    grule=""
    gdesc=""
    for gline in "${glines[@]}"; do
      gate_read_held "${gline}"
      [[ -n "${preview}" ]] || preview="${redacted}"
      when="$(gate_entry_date "${kind}" "${key}" "${live_path}")"
      dates+=("${when}")
      [[ -n "${grule}" ]] || { grule="${rule}"; gdesc="${desc}" }
      where="${key}"
      [[ "${kind}" == transcript ]] && where="${file}"
      rendered+=("  ${kind} ${when} (${where})")
      rendered+=("    ${preview}")
    done
    dates=("${(@o)dates}")
    span="${dates[1]}"
    (( ${#dates} > 1 )) && span="${dates[1]} – ${dates[-1]}"
    print -r -- "[${gi}/${gtotal}] ${grule} ${gdesc} — ${#glines} record(s), ${span}"
    print -rl -- "${rendered[@]}"

    if ${interactive}; then
      prompt_keys "[d]elete from local files / [k]eep local, never sync / [a]llow, sync as-is / [s]kip?" "d/k/a/S"
      ans="${PROMPT_KEY}"
    else
      asked=$(( asked + 1 ))
      ans="${answers[asked]:-s}"
      print -r -- "  answer: ${ans}"
    fi
    case "${ans}" in
      d|D) ;;
      k|K)
        gate_decision_record "${gfp}" keep
        log_ok "Kept local; it will never be synced."
        ;;
      a|A)
        gate_decision_record "${gfp}" allow
        log_ok "Allowed; the next backup syncs it as it is."
        ;;
      *)
        log_info "Skipped; the whole group stays held back and will be offered again."
        ;;
    esac

    if [[ "${ans}" == (d|D) ]]; then
      # The RULING is recorded now, application may be pending: a record in a
      # file that cannot be rewritten yet (a live session's transcript) stays
      # held under the delete and every later --review-secrets retries it via
      # gate_apply_pending_deletes — before this, a failed scrub left the old
      # decision standing and a `keep` could never be revised into a delete.
      gate_settle_delete_here "${gfp}"
      del_order+=("${gfp}")
      for gline in "${glines[@]}"; do
        gate_read_held "${gline}"
        if [[ "${kind}" == transcript ]]; then
          gate_scrub_transcript "${live_path}" "${gfp}" "${file}"
          if ${GATE_SCRUB_OK}; then
            del_ids[${gfp}]="${del_ids[${gfp}]:-} ${entry_id}"
          else
            del_failed[${gfp}]=1
            [[ -n "${del_where[${gfp}]:-}" ]] || del_where[${gfp}]="${file}"
          fi
        else
          # A record in none of this box's files settles (it may have come from a
          # conflict copy); a rewrite that FAILED left it in place and must not.
          failures_before=${FAILURES}
          gate_delete_history_record "${key}" "${record_sha}"
          if (( FAILURES > failures_before )); then
            del_failed[${gfp}]=1
            [[ -n "${del_where[${gfp}]:-}" ]] || del_where[${gfp}]="the local history"
          else
            del_ids[${gfp}]="${del_ids[${gfp}]:-} ${entry_id}"
          fi
        fi
      done
    fi
    echo ""
  done

  # Each record settles on its own: gate_prune_held keys on the entry id, so
  # the files this box did scrub leave the held list while a stuck sibling
  # stays under the ruling and is retried. The ruling counts as applied here
  # only once every record went through.
  local dfp settled_id
  for dfp in "${del_order[@]}"; do
    for settled_id in ${=del_ids[${dfp}]:-}; do
      [[ -n "${settled_id}" ]] && GATE_SETTLED_IDS[${settled_id}]=1
    done
    if [[ -n "${del_failed[${dfp}]:-}" ]]; then
      record_failure "Could not remove the finding from ${del_where[${dfp}]} yet (a live session's file refuses a rewrite); the delete ruling stands and every later --review-secrets retries it"
      continue
    fi
    gate_settle_delete_here "${dfp}"
  done

  gate_prune_held
  return 0
}

# Drop the settled entries from the held list. `allow` and `keep` settle by the
# decision alone; a `delete` names bytes in files this box owns and leaves only
# when this run accounted for it (GATE_SETTLED_IDS) — pruning it on the
# decision alone would retire the only thing that remembers to offer it.
gate_prune_held() {
  [[ -f "${GATE_HELD_FILE}" ]] || return 0
  gate_decisions_load
  local tmp line decision kind fp rule desc redacted key record_sha file live_path entry_id preview
  if ! tmp="$(mktemp)"; then
    record_failure "Could not tidy the held list (${GATE_HELD_FILE})"
    return 0
  fi
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    gate_read_held "${line}"
    decision="$(gate_decision "${fp}")"
    if [[ "${decision}" == allow || "${decision}" == keep ]]; then
      continue
    fi
    if [[ "${decision}" == delete && -n "${GATE_SETTLED_IDS[${entry_id}]:-}" ]]; then
      continue
    fi
    print -r -- "${line}" >> "${tmp}"
  done < "${GATE_HELD_FILE}"
  if ! place_atomically "${tmp}" "${GATE_HELD_FILE}"; then
    rm -f "${tmp}"
    record_failure "Could not tidy the held list (${GATE_HELD_FILE})"
    return 0
  fi
  rm -f "${tmp}"
  chmod 600 "${GATE_HELD_FILE}" 2> /dev/null || true
  return 0
}
