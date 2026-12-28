# state-sync.zsh — what moves between the payload, the state root and $HOME:
# the history merge, the memory mirror and its index union, and the grow-only
# transcript copy. Sourced by nix-backup, which defines every global and helper
# it reads.

# ---------------------------------------------------------------------------
# History merging
# ---------------------------------------------------------------------------

# One deduplicated, timestamp-ordered record per command. Records are
# NUL-terminated so the ENTRY, not the line, is the unit of sorting — a
# line-oriented sort tore the continuation lines of multi-line commands away
# from their header. Two sorts: `sort -zu -t: -k2` would dedupe on the KEY and
# drop distinct commands sharing a timestamp, so dedupe whole records first,
# then order by epoch with -s. LC_ALL=C: a locale-aware sort errors on bytes it
# cannot decode.
merge_history_records() {
  LC_ALL=C tr -d '\0' | LC_ALL=C awk '
    BEGIN { ORS = "\0" }
    # `[0-9]+:[0-9]+;`: the second field is the elapsed seconds, not a constant 0.
    /^: [0-9]+:[0-9]+;/ {
      if (entry != "") print entry "\n"
      entry = $0
      next
    }
    # A continuation line before any header belongs to no command: dropped, not grafted.
    { if (entry == "") next; entry = entry "\n" $0 }
    END { if (entry != "") print entry "\n" }
  ' | LC_ALL=C sort -z -u | LC_ALL=C sort -z -s -t: -k2,2n | LC_ALL=C tr -d '\0'
}

# Non-empty and stable: feeding the merge its own output reproduces it byte for byte.
history_merge_ok() {
  local candidate="$1"
  [[ -s "${candidate}" ]] || return 1
  merge_history_records < "${candidate}" | cmp -s - "${candidate}"
}

# Sync-client conflict copies and metadata litter, plus place_atomically's own
# temps: excluded from mirrors, verification and restore. The merged history,
# MEMORY.md and the decisions file read their conflict copies before removing them.
SYNC_ARTIFACT_GLOBS=(
  '*_Conflict'
  '*_Conflict.*'
  '*.sync-conflict-*'
  '*conflicted copy*'
  '.*.flakelab-tmp.*'
  # Syncthing: its in-flight temps (Unix and Windows spelling) and its folder
  # metadata — marker, version store, ignore file — none of which is state.
  '.syncthing.*.tmp'
  '~syncthing~*.tmp'
  '.stfolder'
  '.stversions'
  '.stignore'
  '@eaDir'
  '.DS_Store'
  'Thumbs.db'
  'desktop.ini'
)

is_sync_artifact() {
  local name="$1" g
  for g in "${SYNC_ARTIFACT_GLOBS[@]}"; do
    [[ "${name}" == ${~g} ]] && return 0
  done
  return 1
}

# find(1) arguments that prune every artifact name: `-name a -o -name b ...`
# wrapped so the caller can `\( "${reply[@]}" \) -prune -o <real test>`.
sync_artifact_find_args() {
  reply=()
  local g first=true
  for g in "${SYNC_ARTIFACT_GLOBS[@]}"; do
    ${first} || reply+=(-o)
    reply+=(-name "${g}")
    first=false
  done
}

# Conflict copies a sync client left beside one file — the other machine's
# write that lost the race. Two naming shapes exist: most clients append their
# marker after the full name (MEMORY.md_<host>_<date>_Conflict), but Synology
# Drive inserts it BEFORE the extension (MEMORY_<host>_<date>_Conflict.md), so
# a plain full-name prefix never pairs those. The stem+extension match is a
# heuristic: a sibling artifact sharing the stem and extension is taken as this
# file's conflict, which is exact for the one merged file each of these
# folders holds. Sets `reply`.
sync_conflict_copies() {
  local merged="$1" f
  local -a artifacts=()
  # (D): the merged history is a dotfile, and so are its conflict copies.
  for f in "${merged:h}"/*(ND.); do
    is_sync_artifact "${f:t}" && artifacts+=("${f}")
  done
  conflict_copies_among "${merged}" "${artifacts[@]}"
}

# The name half of sync_conflict_copies: which of the sync artifacts beside
# <merged>, already listed by the caller, are conflict copies OF it. Touches no
# file, so a caller with many files in one folder lists that folder once.
conflict_copies_among() {
  local merged="$1" f
  shift
  local tail="${merged:t}" stem="" ext=""
  # Dotfiles (.zsh_history_merged) have no extension to insert before; for
  # them only the prefix shape applies.
  if [[ "${tail}" == ?*.* ]]; then
    ext="${tail##*.}"
    stem="${tail%.*}"
  fi
  reply=()
  for f in "$@"; do
    [[ "${f}" == "${merged}" ]] && continue
    if [[ "${f:t}" == "${tail}"* ]]; then
      reply+=("${f}")
    elif [[ -n "${stem}" && "${f:t}" == "${stem}"*".${ext}" ]]; then
      reply+=("${f}")
    elif [[ -z "${stem}" && "${f:t}" == *"${tail}" ]]; then
      # Synology Drive on a dotfile: the whole name is the "extension", the
      # stem is empty, so the marker lands in FRONT of the name
      # (_<host>_<date>_Conflict.zsh_history_merged). Observed 2026-09-01,
      # a copy that then sat unfolded beside the merged history for a day.
      reply+=("${f}")
    fi
  done
  return 0
}

# Any path segment that is a sync artifact poisons the whole path: a Synology
# @eaDir tree can hold .jsonl-named litter, and a conflict-named directory
# must not have its contents mirrored as transcripts.
rel_path_is_sync_artifact() {
  local seg
  for seg in ${(s:/:)1}; do
    is_sync_artifact "${seg}" && return 0
  done
  return 1
}

# Remove conflict copies once their lines are folded into the file they sat beside.
fold_conflict_copies() {
  local label="$1" c
  shift
  for c in "$@"; do
    if rm -f "${c}"; then
      log_ok "Removed folded ${label} conflict copy: ${c:t}"
    else
      log_warn "Could not remove folded ${label} conflict copy: ${c}"
    fi
  done
  return 0
}

merge_zsh_history() {
  local instance_history="${BACKUP_SHELL}/.zsh_history"
  # --state-only never writes the payload, so its instance copy can be days
  # stale; the live history is the input that actually holds what was typed.
  ${STATE_ONLY} && instance_history="${HOME_DIR}/.zsh_history"
  local merged_history
  merged_history="$(merged_history_path)"

  if [[ ! -f "${instance_history}" ]]; then
    return 0
  fi
  if state_unavailable; then
    log_warn "State root unavailable; merged history not updated this run"
    return 0
  fi

  # No scanner means no write to the state root at all, not a write nothing looked at.
  if state_enabled && ! gate_guard; then
    return 0
  fi

  # Union order: the current merged file, the payload's pre-state-root merge,
  # the conflict copies beside the merged file, this box's instance history.
  local -a inputs=()
  [[ -f "${merged_history}" ]] && inputs+=("${merged_history}")
  if state_enabled && [[ -f "${LEGACY_MERGED}" ]]; then
    inputs+=("${LEGACY_MERGED}")
  fi
  sync_conflict_copies "${merged_history}"
  local -a conflicts=("${reply[@]}")
  inputs+=("${conflicts[@]}")
  inputs+=("${instance_history}")

  if ${DRY_RUN}; then
    log_dry "Would merge ${instance_history} into ${merged_history}"
    if state_enabled; then
      gate_preview_history "${inputs[@]}"
    fi
    return 0
  fi

  ensure_dir "${merged_history:h}"

  # Input sizes are logged: a merge that produces nothing is otherwise mute.
  local merged_bytes=0 instance_bytes
  if [[ -f "${merged_history}" ]]; then
    if ! merged_bytes="$(wc -c < "${merged_history}")"; then
      record_failure "Could not read ${merged_history}; merged history not updated this run"
      return 0
    fi
  fi
  if ! instance_bytes="$(wc -c < "${instance_history}")"; then
    record_failure "Could not read ${instance_history}; merged history not updated this run"
    return 0
  fi

  # The RAW union holds every secret the merge has ever seen and is built
  # outside both roots; only filtered bytes ever land in the synced folder.
  local raw
  if ! raw="$(mktemp)"; then
    record_failure "Could not create a work file for the history merge"
    return 0
  fi

  if ! cat "${inputs[@]}" | merge_history_records > "${raw}"; then
    rm -f "${raw}"
    record_failure "History merge pipeline failed (inputs ${merged_bytes}B merged + ${instance_bytes}B instance); kept existing ${merged_history}"
    return 0
  fi

  local candidate="${raw}"
  local -i held=0
  if state_enabled; then
    if ! gate_history_candidate "${raw}"; then
      rm -f "${raw}" "${GATE_CANDIDATE}"
      return 0
    fi
    candidate="${GATE_CANDIDATE}"
    held=${GATE_FILTER_HELD}
  fi

  # Every record held filters down to an empty file: a hold, not a broken merge.
  if (( held > 0 )) && [[ ! -s "${candidate}" ]]; then
    rm -f "${raw}" "${candidate}"
    GATE_HELD_COUNT=$(( GATE_HELD_COUNT + GATE_FILTER_COUNTABLE ))
    log_warn "Secret gate: every merged history record was held back; ${merged_history} left as it was"
    return 0
  fi

  if ! history_merge_ok "${candidate}"; then
    rm -f "${raw}" "${candidate}"
    record_failure "History merge rejected (empty or unstable) from ${merged_bytes}B merged + ${instance_bytes}B instance; kept existing ${merged_history}"
    return 0
  fi

  if (( held > 0 )); then
    GATE_HELD_COUNT=$(( GATE_HELD_COUNT + GATE_FILTER_COUNTABLE ))
    log_warn "Secret gate: ${held} history record(s) held back from ${merged_history}"
  fi
  if ! place_atomically "${candidate}" "${merged_history}"; then
    rm -f "${raw}" "${candidate}"
    record_failure "Could not place merged history: ${merged_history}"
    return 0
  fi
  rm -f "${raw}" "${candidate}"
  chmod 600 "${merged_history}" 2> /dev/null || record_failure "Cannot set mode 600 on ${merged_history}"
  STATE_WROTE=true
  local placed_bytes="?"
  placed_bytes="$(wc -c < "${merged_history}")" || placed_bytes="?"
  log_ok "Merged history into ${merged_history} (${placed_bytes}B from ${merged_bytes}B + ${instance_bytes}B)"

  fold_conflict_copies history "${conflicts[@]}"
}

# A union with the live file: the home history holds everything typed since the
# last backup, and a plain copy — --force included — would destroy it.
restore_zsh_history() {
  if state_unavailable; then
    log_warn "State root unavailable; shell history not restored this run"
    local -a payload_copies=("${BACKUP_SHELL}/.zsh_history")
    [[ -f "${LEGACY_MERGED}" ]] && payload_copies+=("${LEGACY_MERGED}")
    log_warn "The payload copy (${(j:, :)payload_copies}) can still be restored by running with FLAKELAB_STATE_ROOT unset"
    return 0
  fi
  local backup_history
  backup_history="$(merged_history_path)"

  # Conflict copies are read (not removed — the backup run owns the folder's
  # tidiness), whether or not the merged file itself is there: a lost race can
  # leave a folder holding nothing but the other machine's copy.
  local -a extra=()
  sync_conflict_copies "${backup_history}"
  extra=("${reply[@]}")

  if [[ ! -f "${backup_history}" ]]; then
    backup_history="${LEGACY_MERGED}"
    [[ -f "${backup_history}" ]] || backup_history="${BACKUP_SHELL}/.zsh_history"
  fi

  # The payload's merge is an INPUT, not only a fallback: `--restore --from`
  # repoints LEGACY_MERGED at another repo's payload, which a populated state
  # root would otherwise never read. After the fallback, so `cat` never gets it twice.
  if state_enabled && [[ -f "${LEGACY_MERGED}" && "${LEGACY_MERGED}" != "${backup_history}" ]]; then
    extra+=("${LEGACY_MERGED}")
  fi

  local -a srcs=()
  [[ -f "${backup_history}" ]] && srcs+=("${backup_history}")
  srcs+=("${extra[@]}")
  if (( ${#srcs[@]} == 0 )); then
    return 0
  fi

  local dst="${HOME_DIR}/.zsh_history"

  if ${DRY_RUN}; then
    log_dry "Would merge ${backup_history} into ${dst}"
    return 0
  fi

  local build
  if ! build="$(mktemp)"; then
    record_failure "Could not create a work file for the history merge"
    return 0
  fi
  if ! {
    [[ -f "${dst}" ]] && cat "${dst}"
    cat "${srcs[@]}"
  } | merge_history_records > "${build}"; then
    rm -f "${build}"
    record_failure "History merge failed; kept existing ${dst}"
    return 0
  fi
  if ! history_merge_ok "${build}"; then
    rm -f "${build}"
    record_failure "History merge rejected (empty or unstable); kept existing ${dst}"
    return 0
  fi
  if ! place_atomically "${build}" "${dst}"; then
    rm -f "${build}"
    record_failure "Could not place restored history: ${dst}"
    return 0
  fi
  rm -f "${build}"
  chmod 600 "${dst}" 2> /dev/null || record_failure "Cannot set mode 600 on ${dst}"
  log_ok "Restored history, merged with existing: ${dst}"
}

# ---------------------------------------------------------------------------
# Claude memory
# ---------------------------------------------------------------------------

# Deletions. A box records, after each pull, the topic files it holds. A file it
# then lacks while the state root still has it was deleted here: it goes from
# the state root too and leaves a tombstone dated the last time this box saw
# it. Every box removes a copy no newer than the tombstone — a copy edited after
# the deletion lifts it instead — so no backup writes a deleted memory back.
# Tombstones live beside the memory dir, not in it: the mirror never carries
# them into a home.
memory_seen_file() { print -r -- "${HOME_DIR}/.local/state/flakelab/state-sync/memory/$1.seen" }
memory_tombstone_dir() { print -r -- "${1:h}/memory-tombstones" }

# The index file a memory directory merges line by line instead of mirroring.
# sync_memory_dir's fourth argument rebinds it for one call; empty means none.
MEMORY_INDEX=MEMORY.md

# reply = the topic files under $1, relative: no index, no sync artifacts.
memory_topic_files() {
  local dir="$1" rel
  local -a found=()
  if [[ -d "${dir}" ]]; then
    while IFS= read -r rel; do
      [[ -n "${MEMORY_INDEX}" && "${rel}" == "${MEMORY_INDEX}" ]] && continue
      found+=("${rel}")
    done < <(cd "${dir}" && sync_artifact_find_args && \
      find . \( "${reply[@]}" \) -prune -o \( -type f -o -type l \) -printf '%P\n' 2> /dev/null)
  fi
  reply=("${found[@]}")
}

# $1 = this box's memory dir, $2 = the state root's. Every copy of a tombstoned
# file that is not newer than its tombstone goes; a newer copy on either side
# lifts the tombstone and stays.
apply_memory_tombstones() {
  local home_dir="$1" state_dir="$2" tombs rel tomb d newer
  tombs="$(memory_tombstone_dir "${state_dir}")"
  [[ -d "${tombs}" ]] || return 0
  memory_topic_files "${tombs}"
  for rel in "${reply[@]}"; do
    tomb="${tombs}/${rel}"
    newer=false
    for d in "${home_dir}" "${state_dir}"; do
      [[ -e "${d}/${rel}" && "${d}/${rel}" -nt "${tomb}" ]] && newer=true
    done
    if ${newer}; then
      if rm -f "${tomb}"; then
        log_ok "Tombstone lifted by a newer copy: ${rel}"
      else
        record_failure "Could not lift the tombstone: ${tomb}"
      fi
      continue
    fi
    for d in "${home_dir}" "${state_dir}"; do
      [[ -e "${d}/${rel}" ]] || continue
      if rm -f "${d}/${rel}"; then
        log_ok "Removed ${d}/${rel} (deleted on another box)"
      else
        record_failure "Could not remove the tombstoned copy: ${d}/${rel}"
      fi
    done
  done
  return 0
}

# $1 = this box's memory dir, $2 = the state root's, $3 = slug. A file this box
# held at its last pull, absent here now and still in the state root, was
# deleted here. A directory with nothing left in it, index included, is a
# reset, not a decision: nothing propagates and the pull refills it.
propagate_memory_deletions() {
  local home_dir="$1" state_dir="$2" slug="$3" seen rel tombs
  seen="$(memory_seen_file "${slug}")"
  [[ -f "${seen}" ]] || return 0
  local -a gone=()
  while IFS= read -r rel; do
    [[ -n "${rel}" ]] || continue
    [[ ! -e "${home_dir}/${rel}" && -e "${state_dir}/${rel}" ]] && gone+=("${rel}")
  done < "${seen}"
  (( ${#gone} > 0 )) || return 0
  local -a left=("${home_dir}"/*(ND))
  if (( ${#left} == 0 )); then
    log_warn "Memory directory is empty, not propagating ${#gone} deletion(s): ${home_dir}"
    return 0
  fi
  tombs="$(memory_tombstone_dir "${state_dir}")"
  for rel in "${gone[@]}"; do
    if [[ "${rel}" == */* ]]; then ensure_dir "${tombs}/${rel:h}"; else ensure_dir "${tombs}"; fi
    if ! rm -f "${state_dir}/${rel}"; then
      record_failure "Could not delete from the state root: ${state_dir}/${rel}"
      continue
    fi
    if print -r -- "deleted on ${DISTRO_NAME}, last seen $(date -r "${seen}" -Iseconds 2> /dev/null)" > "${tombs}/${rel}" \
      && touch -r "${seen}" "${tombs}/${rel}"; then
      log_ok "Deleted from the state root (removed on this box): ${rel}"
    else
      record_failure "Could not write the tombstone: ${tombs}/${rel}"
    fi
  done
  return 0
}

# What this box holds after its pull, for the next tick's deletion check.
record_memory_seen() {
  local home_dir="$1" slug="$2" seen build
  seen="$(memory_seen_file "${slug}")"
  memory_topic_files "${home_dir}"
  if ! build="$(mktemp)"; then
    record_failure "Could not create a work file for the memory seen list"
    return 0
  fi
  (( ${#reply} > 0 )) && print -rl -- "${reply[@]}" > "${build}"
  ensure_dir "${seen:h}"
  if ! place_atomically "${build}" "${seen}"; then
    rm -f "${build}"
    record_failure "Could not write the memory seen list: ${seen}"
    return 0
  fi
  rm -f "${build}"
  return 0
}

# One line per memory file. A line's identity is the file its link names
# (`- [title](file.md) — hook`); a line naming no file is its own identity. The
# first input's order holds and a file keeps the slot it first appeared in, but
# its TEXT comes from the --prefer input when that carries the file — the side
# whose topic files the mirror just placed — else from the first input to carry
# it. --kept names a file listing the topic files the mirror left alone: their
# line stays the first input's, so a hook follows its file whichever side won.
# --present names a file listing the topic files the destination holds: a line
# whose file is on neither side is dropped, so a deleted memory leaves the index
# with the file. So a hook edited in place replaces the old line instead of
# living beside it, and once every side holds the same lines the output stops
# changing. Always returns 0; failure is signalled through FAILURES, which
# callers read before removing a folded copy.
merge_memory_index() {
  local prefer="" kept="" present=""
  while (( $# > 0 )); do
    case "$1" in
      --prefer)  prefer="$2";  shift 2 ;;
      --kept)    kept="$2";    shift 2 ;;
      --present) present="$2"; shift 2 ;;
      *)         break ;;
    esac
  done
  # With one argument awk would read stdin and hang on a terminal nobody is at.
  if (( $# < 2 )); then
    record_failure "merge_memory_index needs a destination and at least one input"
    return 0
  fi
  local dst="${@[-1]}"
  local -a inputs=("${@[1,-2]}")

  local build
  if ! build="$(mktemp)"; then
    record_failure "Could not merge memory index: ${dst}"
    return 0
  fi
  if LC_ALL=C awk -v prefer="${prefer}" -v keptfile="${kept}" -v presentfile="${present}" '
      BEGIN {
        if (keptfile != "") {
          while ((getline rel < keptfile) > 0) kept["file:" rel] = 1
          close(keptfile)
        }
        if (presentfile != "") {
          while ((getline rel < presentfile) > 0) present["file:" rel] = 1
          close(presentfile)
        }
      }
      # A target with a scheme is a link, not a memory file: the line is its own identity.
      function key(line,    m) {
        if (match(line, /^- \[[^]]*\]\([^)]+\)/)) {
          m = substr(line, RSTART, RLENGTH)
          sub(/^- \[[^]]*\]\(/, "", m)
          sub(/\)$/, "", m)
          if (index(m, ":") == 0) return "file:" m
        }
        return "line:" line
      }
      {
        k = key($0)
        if (!(k in text)) {
          order[++n] = k
          text[k] = $0
          fixed[k] = (FILENAME == prefer) || (k in kept)
        } else if (FILENAME == prefer && !fixed[k]) {
          text[k] = $0
          fixed[k] = 1
        }
      }
      END {
        for (i = 1; i <= n; i++) {
          k = order[i]
          if (presentfile != "" && substr(k, 1, 5) == "file:" && !(k in present)) continue
          print text[k]
        }
      }
    ' "${inputs[@]}" > "${build}" && place_atomically "${build}" "${dst}"; then
    rm -f "${build}"
    chmod 644 "${dst}" 2> /dev/null || record_failure "Cannot set mode 644 on ${dst}"
    log_ok "Merged memory index: ${dst}"
    return 0
  fi
  rm -f "${build}"
  record_failure "Could not merge memory index: ${dst}"
  return 0
}

# Mirror a memory directory newest-wins and merge MEMORY.md instead of copying
# it — the index is the one memory file every machine rewrites. Topic files:
# additive, and a copy the destination changed since the last sync is kept, so
# a memory rewritten between this run's push and its pull survives the pull.
# Index: backup merges into the shared dir — existing lines, then the conflict
# copies', then ours, ours winning a file both name; the copies are removed once
# folded. restore: local lines first, then the incoming index (winning a file
# both name) and its conflict copies, which stay (the backup run owns the state
# root's tidiness). $4 names the index, default MEMORY.md; empty mirrors every
# file newest-wins, for a directory whose files the tool itself regenerates.
sync_memory_dir() {
  local mode="$1" src="$2" dst="$3"
  # Dynamically scoped: every helper below reads this binding.
  local MEMORY_INDEX="${4-MEMORY.md}"
  if [[ "${mode}" == backup ]]; then
    if [[ ! -d "${src}" ]] || ${DRY_RUN}; then
      backup_dir "${src}" "${dst}" false true
      return 0
    fi
  else
    [[ -d "${src}" ]] || return 0
    if ${DRY_RUN}; then
      log_dry "${src}/ -> ${dst}/${MEMORY_INDEX:+ (${MEMORY_INDEX} merged)}"
      return 0
    fi
  fi

  local home_dir="${dst}" state_dir="${src}"
  [[ "${mode}" == backup ]] && home_dir="${src}" state_dir="${dst}"
  local slug="${state_dir:h:t}"
  apply_memory_tombstones "${home_dir}" "${state_dir}"
  [[ "${mode}" == backup ]] && propagate_memory_deletions "${home_dir}" "${state_dir}" "${slug}"

  if [[ -z "${MEMORY_INDEX}" ]]; then
    if [[ "${mode}" == backup ]]; then
      backup_dir "${src}" "${dst}" false true
    else
      restore_dir "${src}" "${dst}" true
      record_memory_seen "${home_dir}" "${slug}"
    fi
    return 0
  fi

  local index="${dst}/${MEMORY_INDEX}" incoming="${src}/${MEMORY_INDEX}" verb="restored"
  local -a conflicts=()
  if [[ "${mode}" == backup ]]; then
    verb="backed up"
    sync_conflict_copies "${index}"
  else
    sync_conflict_copies "${incoming}"
  fi
  conflicts=("${reply[@]}")

  # The index the mirror is about to overwrite. A snapshot that fails skips the
  # directory entirely: mirroring would put one box's index over the other's.
  local before=""
  if [[ -f "${index}" ]]; then
    if ! before="$(mktemp)" || ! cp "${index}" "${before}"; then
      rm -f "${before}"
      record_failure "Could not snapshot memory index for merge: ${index} — ${src} not ${verb} this run"
      return 0
    fi
  fi

  if [[ "${mode}" == backup ]]; then
    backup_dir "${src}" "${dst}" false true
  else
    restore_dir "${src}" "${dst}" true
  fi

  local -a inputs=()
  [[ -n "${before}" ]] && inputs+=("${before}")
  if [[ "${mode}" == backup ]]; then
    inputs+=("${conflicts[@]}")
    [[ -f "${incoming}" ]] && inputs+=("${incoming}")
  else
    [[ -f "${incoming}" ]] && inputs+=("${incoming}")
    inputs+=("${conflicts[@]}")
  fi
  # One input is whatever is on disk already — except a lone conflict copy on
  # backup, which is promoted rather than left beside an index that never learned its lines.
  local merge=false
  (( ${#inputs} > 1 )) && merge=true
  [[ "${mode}" == backup ]] && (( ${#conflicts} > 0 )) && merge=true
  if ${merge}; then
    if [[ "${mode}" == restore ]] && is_nix_managed "${index}"; then
      log_warn "Owned by the flake, not restoring: ${index}"
    else
      local failures_before=${FAILURES}
      local -a prefer=()
      [[ -f "${incoming}" ]] && prefer=(--prefer "${incoming}")
      # The topic files the mirror kept keep their own hook, whichever side won.
      local kept=""
      if (( ${#MIRROR_KEPT_RELS} > 0 )) && kept="$(mktemp)"; then
        print -rl -- "${MIRROR_KEPT_RELS[@]}" > "${kept}"
        prefer+=(--kept "${kept}")
      fi
      # A line whose file the destination lacks after the mirror has no file anywhere.
      local present=""
      if present="$(mktemp)"; then
        memory_topic_files "${dst}"
        (( ${#reply} > 0 )) && print -rl -- "${reply[@]}" > "${present}"
        prefer+=(--present "${present}")
      fi
      merge_memory_index "${prefer[@]}" "${inputs[@]}" "${index}"
      [[ -n "${kept}" ]] && rm -f "${kept}"
      [[ -n "${present}" ]] && rm -f "${present}"
      if [[ "${mode}" == backup ]] && (( FAILURES == failures_before )); then
        fold_conflict_copies "memory index" "${conflicts[@]}"
      fi
    fi
  fi
  [[ -n "${before}" ]] && rm -f "${before}"
  [[ "${mode}" == restore ]] && record_memory_seen "${home_dir}" "${slug}"
  return 0
}

# ---------------------------------------------------------------------------
# Transcripts: Claude's projects/, Codex's sessions/, agy's conversations
# ---------------------------------------------------------------------------

# The transcript legs below walk one tree pair at a time, this box's (TX_HOME)
# and the state root's (TX_STATE); transcripts_for picks it before each pass.
# TX_ID is the field of an entry the fork check matches the copy's last entry
# by, never redacted: Claude's uuid, the timestamp of a Codex rollout line.
# TX_STAMP is the field the tail rule reads an entry's age from.
# TX_PARK is where a local branch is parked; TX_DIVERGED a state-root one.
typeset -gA TX_SKIP=()
transcripts_for() {
  TX_KIND="$1"
  TX_SKIP=()
  TX_STAMP=timestamp
  case "$1" in
    claude)
      TX_HOME="${HOME_DIR-}/.claude/projects"
      TX_STATE="${STATE_ROOT-}/claude/projects"
      TX_DIVERGED="${STATE_ROOT-}/claude/diverged"
      TX_PARK="${HOME_DIR-}/.local/state/flakelab/state-sync/diverged"
      TX_ID=uuid
      ;;
    codex)
      TX_HOME="${HOME_DIR-}/.codex/sessions"
      TX_STATE="${STATE_ROOT-}/codex/sessions"
      TX_DIVERGED="${STATE_ROOT-}/codex/diverged"
      TX_PARK="${HOME_DIR-}/.local/state/flakelab/state-sync/diverged/codex"
      TX_ID=timestamp
      # Codex moves a session it archives to archived_sessions/, and compresses
      # an idle one to <name>.zst beside it: pulling the plain copy back would
      # undo the archive or put a second copy of the session next to the first.
      local f
      for f in "${HOME_DIR-}"/.codex/archived_sessions/**/*.jsonl(|.zst)(N.); do
        TX_SKIP[${${f:t}%.zst}]=archived
      done
      ;;
    agy)
      # Push only, one copy per conversation (transcript_sources). No pull: a
      # conversation resumes from its SQLite database, which stays on its box.
      TX_HOME="${HOME_DIR-}/.gemini/antigravity-cli/brain"
      TX_STATE="${STATE_ROOT-}/agy/conversations"
      TX_DIVERGED="${STATE_ROOT-}/agy/diverged"
      TX_PARK="${HOME_DIR-}/.local/state/flakelab/state-sync/diverged/agy"
      TX_ID=created_at
      TX_STAMP=created_at
      ;;
  esac
}
transcripts_for claude

# path_linked <base> <rel>: whether <base>/<rel> or a folder on the way to it
# below <base> is a link, which a guard must not follow.
path_linked() {
  local p="$1" seg
  for seg in "${(@s:/:)2}"; do
    [[ -n "${seg}" ]] || continue
    p+="/${seg}"
    [[ -L "${p}" ]] && return 0
  done
  return 1
}

# This box's transcripts into reply, and in TX_RELS the path of each one's copy
# below TX_STATE. Claude's and Codex's keep their path; `**` reaches subagent
# transcripts below a session file. agy's full transcript (transcript.jsonl
# holds the same lines with long fields cut) has the same name in every
# conversation, so its copy is named after the conversation's folder; one
# reached through a link is another file, and is left out.
typeset -ga TX_RELS=()
transcript_sources() {
  local f rel
  reply=()
  TX_RELS=()
  if [[ "${TX_KIND}" == agy ]]; then
    for f in "${TX_HOME}"/*/.system_generated/logs/transcript_full.jsonl(N.); do
      rel="${${f#${TX_HOME}/}%%/*}"
      [[ "${rel}" =~ ${SIDE_UUID_RE} ]] || continue
      path_linked "${TX_HOME}" "${f#${TX_HOME}/}" && continue
      reply+=("${f}")
      TX_RELS+=("${rel}.jsonl")
    done
    return 0
  fi
  for f in "${TX_HOME}"/**/*.jsonl(N.); do
    rel="${f#${TX_HOME}/}"
    rel_path_is_sync_artifact "${rel}" && continue
    reply+=("${f}")
    TX_RELS+=("${rel}")
  done
  return 0
}

# Whether the pull leg must leave <rel>'s local copy alone (see transcripts_for).
tx_pull_skip() {
  local rel="$1"
  [[ "${TX_KIND}" == codex ]] || return 1
  [[ -n "${TX_SKIP[${rel:t}]:-}" || -e "${TX_HOME}/${rel}.zst" ]]
}

# Unknown age stays eligible: trailing metadata or an incomplete append need not
# carry a timestamp. Read only the tail, never a full multi-megabyte transcript.
transcript_epoch() {
  local stamp
  stamp="$(tail -n 64 -- "$1" 2> /dev/null | jq -Rr --arg k "${TX_STAMP}" '
    fromjson? | objects | .[$k]? | strings | select(length > 0)
  ' 2> /dev/null | tail -n 1)" || return 1
  [[ "${stamp}" =~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T' ]] || return 1
  REPLY="$(date -d "${stamp}" +%s 2> /dev/null)" || return 1
}

# The pull window in seconds: Claude's cleanupPeriodDays (30 when unset or not a
# whole positive number), Codex's codexCleanupPeriodDays from
# CODEX_CLEANUP_PERIOD_DAYS. Codex without one has no window (REPLY empty) and
# every rollout is pulled: nothing deletes its local copies, so nothing churns.
# With one, codex-cleanup deletes what is older and this keeps it gone.
transcript_window() {
  local days
  REPLY=""
  # agy has no pull leg (transcripts_for), so no window either.
  [[ "${TX_KIND}" == agy ]] && return 1
  if [[ "${TX_KIND}" == codex ]]; then
    days="${CODEX_CLEANUP_PERIOD_DAYS:-}"
    [[ "${days}" == <1-> ]] && REPLY=$(( days * 86400 ))
    return 0
  fi
  days="$(jq -er '.cleanupPeriodDays | select(type == "number" and . > 0 and . == floor)' \
    "${HOME_DIR}/.claude/settings.json" 2> /dev/null)" || days=30
  REPLY=$(( days * 86400 ))
}

# Use the local bytes, including when grow-only kept a longer or unredacted copy.
# A writer that appended while the timestamp was read must retain its fresh age.
transcript_set_age() {
  [[ "${TX_KIND}" == claude && -f "$1" ]] || return 0
  ${DRY_RUN} && return 0
  local before after epoch
  before="$(stat -c '%d:%i:%s %y' -- "$1" 2> /dev/null)" || return 0
  transcript_epoch "$1" || return 0
  epoch="${REPLY}"
  after="$(stat -c '%d:%i:%s %y' -- "$1" 2> /dev/null)" || return 0
  [[ "${before}" == "${after}" ]] || return 0
  touch -c -d "@${epoch}" -- "$1" || record_failure "Cannot set transcript age: $1"
  after="$(stat -c '%d:%i:%s' -- "$1" 2> /dev/null)" || return 0
  if [[ "${before%% *}" != "${after}" ]]; then
    touch -c -- "$1" || record_failure "Cannot preserve resumed transcript age: $1"
  fi
  return 0
}

typeset -gA CLAUDE_PULL_PLANNED=()
claude_session_present() {
  [[ -f "$1" ]] || { ${DRY_RUN} && [[ -n "${CLAUDE_PULL_PLANNED[$1]:-}" ]] }
}

# Whether the pull leaves out a state-root transcript this box lacks: older than
# the window by its tail. A Codex child rollout is a file of its own and ages by
# its own tail; a Claude subagent follows its parent.
transcript_age_skip() {
  local rel="$1" now="$2" window="$3"
  [[ -n "${window}" ]] || return 1
  [[ -f "${TX_HOME}/${rel}" ]] && return 1
  if [[ "${TX_KIND}" == claude ]]; then
    local -a segs=("${(@s:/:)rel}")
    if (( ${#segs} > 2 )); then
      # Missing subagents follow their parent, including old resumed-session context.
      claude_session_present "${TX_HOME}/${segs[1]}/${segs[2]}.jsonl" && return 1
      return 0
    fi
  fi
  transcript_epoch "${TX_STATE}/${rel}" || return 1
  (( now - REPLY > window ))
}

# Whether the last sync_transcript placed bytes; the gate's redaction warn reads it.
SYNC_TRANSCRIPT_WROTE=false

# Line counts, remembered across runs. Both legs decide by comparing the line
# counts of the two copies, and counting is reading: every transcript on both
# sides, every run — the whole corpus over the mount twice per half hour,
# growing with a retention that is unlimited by ruling. A transcript is
# append-only and every placement is a rename, so an unchanged size, mtime and
# inode is an unchanged count. Only the two trees both legs walk are
# remembered; a staged candidate has a throwaway path. Local and per-box, like
# the other state-sync bookkeeping: the identity of a file is this mount's view.
typeset -gA TRANSCRIPT_LINES=() TRANSCRIPT_LINES_SEEN=()
TRANSCRIPT_LINES_LOADED=false
TRANSCRIPT_LINES_DIRTY=false
TRANSCRIPT_LINES_STAT=false
transcript_lines_file() { print -r -- "${HOME_DIR}/.local/state/flakelab/state-sync/transcript-lines" }

transcript_lines_load() {
  ${TRANSCRIPT_LINES_LOADED} && return 0
  TRANSCRIPT_LINES_LOADED=true
  # Without zstat nothing is remembered and every count is a read, as before.
  zmodload -F zsh/stat b:zstat 2> /dev/null || return 0
  TRANSCRIPT_LINES_STAT=true
  local file line
  file="$(transcript_lines_file)"
  [[ -r "${file}" ]] || return 0
  while IFS= read -r line; do
    [[ "${line}" == [0-9]*$'\t'/* ]] || continue
    TRANSCRIPT_LINES[${line#*$'\t'}]="${line%%$'\t'*}"
  done < "${file}"
  return 0
}

# "<size> <mtime> <inode>" of <file> into REPLY; 1 when it cannot be stat'ed.
transcript_identity() {
  local -a st
  zstat -A st -- "$1" 2> /dev/null || return 1
  REPLY="${st[8]} ${st[10]} ${st[2]}"
}

# The line count of <file> into REPLY; 1 when it cannot be read. A file that
# changed while it was counted (a live session appending) is not remembered.
transcript_lines() {
  local file="$1" id="" lines
  transcript_lines_load
  if ${TRANSCRIPT_LINES_STAT} \
    && [[ "${file}" == "${TX_HOME}/"* || ( -n "${STATE_ROOT}" && "${file}" == "${TX_STATE}/"* ) ]] \
    && transcript_identity "${file}"; then
    id="${REPLY}"
    TRANSCRIPT_LINES_SEEN[${file}]=1
    if [[ "${TRANSCRIPT_LINES[${file}]:-}" == "${id} "* ]]; then
      REPLY="${TRANSCRIPT_LINES[${file}]##* }"
      return 0
    fi
  fi
  lines="$(wc -l < "${file}" 2> /dev/null)" || return 1
  lines=$(( lines ))
  if [[ -n "${id}" ]] && transcript_identity "${file}" && [[ "${REPLY}" == "${id}" ]]; then
    TRANSCRIPT_LINES[${file}]="${id} ${lines}"
    TRANSCRIPT_LINES_DIRTY=true
  fi
  REPLY="${lines}"
  return 0
}

# Written after each leg, so a run the timer kills keeps what it counted. An
# entry not looked at this run survives while its file does (a leg that was
# skipped, a live session the pull passed over); one whose file is gone is dropped.
transcript_lines_save() {
  ${TRANSCRIPT_LINES_DIRTY} || return 0
  ${DRY_RUN} && return 0
  local file tmp entry
  file="$(transcript_lines_file)"
  ensure_dir "${file:h}"
  [[ -d "${file:h}" ]] || return 0
  if ! tmp="$(mktemp "${file}.XXXXXX")"; then
    log_warn "Could not write the transcript line index; the next run counts every transcript again"
    return 0
  fi
  for entry in "${(@k)TRANSCRIPT_LINES}"; do
    [[ -n "${TRANSCRIPT_LINES_SEEN[${entry}]:-}" || -e "${entry}" ]] || continue
    print -r -- "${TRANSCRIPT_LINES[${entry}]}"$'\t'"${entry}"
  done > "${tmp}"
  if mv -f "${tmp}" "${file}"; then
    TRANSCRIPT_LINES_DIRTY=false
  else
    rm -f "${tmp}"
    log_warn "Could not write the transcript line index; the next run counts every transcript again"
  fi
  return 0
}

# The TX_ID of the last complete entry that carries one — the message a copy ends
# on. From the tail only: a transcript is append-only, and a half-written last
# line (a live session mid-append) is skipped, not an error.
transcript_last_uuid() {
  tail -n 64 "$1" 2> /dev/null | jq -R -r --arg id "${TX_ID}" 'fromjson? | .[$id]? // empty' 2> /dev/null | tail -n 1
}

# Whether <src> continues <dst>: the entry <dst> ends on is somewhere in <src>.
# A copy ending on no id at all (metadata only) is continued by anything. Ids
# are never redacted, so a redacted copy answers the same as its source.
transcript_continues() {
  local src="$1" dst="$2" last
  last="$(transcript_last_uuid "${dst}")"
  [[ -n "${last}" ]] || return 0
  grep -q -F -- "\"${last}\"" "${src}" 2> /dev/null
}

# Whether a state-root copy holds every line of a local transcript: the proof
# codex-cleanup and agy-cleanup delete by. Never bytes: the gate writes
# [REDACTED:<rule>] in place of a secret, so a complete copy is often shorter,
# and a redaction never touches a TX_STAMP.

# transcript_unpacked <file>: its lines, a .zst decompressed; fails on a read error.
transcript_unpacked() {
  if [[ "$1" == *.zst ]]; then
    zstd -dcq -- "$1" 2> /dev/null
  else
    cat -- "$1" 2> /dev/null
  fi
}

# transcript_tail_stamp <file>: REPLY = its line count, STAMP_AT = the number of
# its last line with a top-level TX_STAMP, STAMP = that value and STAMP_TAIL =
# the lines after it, both as JSON: transcript_epoch's tail rule, so the line
# found is the one the age was read from. One pass; fails when it cannot be
# read whole or its last 64 lines carry no stamp. Split by (f): a pattern
# expansion over a long line is quadratic in zsh.
transcript_tail_stamp() {
  local out
  local -a parts
  out="$(transcript_unpacked "$1" | awk '
    { kept[NR % 64] = $0 }
    END { print NR; for (i = (NR > 64 ? NR - 63 : 1); i <= NR; i++) print kept[i % 64] }
  ' | jq -Rrn --arg k "${TX_STAMP}" '
    (input | tonumber) as $count | [inputs] as $lines | ($count - ($lines | length)) as $skip
    | [$lines | to_entries[] | (.value | fromjson? | objects | .[$k]? | strings | select(length > 0)) as $stamp
       | [.key, $stamp]]
    | last // empty
    | $count, $skip + .[0] + 1, (.[1] | tojson), ($lines[.[0] + 1:] | tojson)
  ' 2> /dev/null)" || return 1
  parts=("${(@f)out}")
  (( ${#parts} == 4 )) || return 1
  REPLY="${parts[1]}" STAMP_AT="${parts[2]}" STAMP="${parts[3]}" STAMP_TAIL="${parts[4]}"
  [[ "${REPLY}" == <-> && "${STAMP_AT}" == <1-> ]]
}

# transcript_copy_complete <transcript> <copy>: at the transcript's last stamped
# line number a line with the same stamp, and after it each of the transcript's
# lines, or its redaction: whole JSON that holds [REDACTED:. A count alone would
# pass a copy cut inside an unstamped last line, which awk still counts.
transcript_copy_complete() {
  local -i lines at
  local stamp tail out
  transcript_tail_stamp "$1" && lines="${REPLY}" && at="${STAMP_AT}" \
    && stamp="${STAMP}" && tail="${STAMP_TAIL}" || return 1
  out="$(transcript_unpacked "$2" | awk -v at="${at}" -v n="${lines}" '
    NR >= at && NR <= n { print }
    END { exit (NR < n) }
  ' | jq -Rrn --arg k "${TX_STAMP}" --argjson stamp "${stamp}" --slurpfile want <(print -r -- "${tail}") '
    def redacted: . as $l | (fromjson? | objects | ($l | contains("[REDACTED:"))) // false;
    [inputs] as $got | $want[0] as $tail
    | ($got | length) == ($tail | length) + 1
      and [$got[0] | fromjson? | objects | .[$k]? | strings] == [$stamp]
      and all(range($tail | length); $got[. + 1] == $tail[.] or ($got[. + 1] | redacted))
  ' 2> /dev/null)" || return 1
  [[ "${out}" == true ]]
}

# Copy <file> — a branch about to lose its path — beside the root it lives in,
# named after <named>, the transcript whose path it had: TX_DIVERGED for a
# state-root copy (it replicates, and its bytes already passed a gate), TX_PARK
# for a local one (raw, so it stays on this box). Outside the transcript trees on
# purpose: neither leg syncs it again and neither tool lists it; `claude --resume
# <file> --fork-session` reopens a Claude branch as a session of its own. Returns
# 1 when it could not be parked, and the caller must then leave the original.
park_diverged_transcript() {
  local file="$1" named="${2:-$1}" rel dir parked stamp
  if [[ -n "${STATE_ROOT}" && "${named}" == "${TX_STATE}/"* ]]; then
    rel="${named#${TX_STATE}/}"
    dir="${TX_DIVERGED}"
  else
    rel="${named#${TX_HOME}/}"
    dir="${TX_PARK}"
  fi
  if ! stamp="$(date +%Y%m%dT%H%M%S)"; then
    record_failure "Could not read the clock; the diverged branch of ${rel} was not parked"
    return 1
  fi
  parked="${dir}/${rel%.jsonl}.${stamp}-${DISTRO_NAME}.jsonl"
  if ${DRY_RUN}; then
    log_dry "Diverged: would park ${file} at ${parked}"
    return 0
  fi
  ensure_dir "${parked:h}"
  if [[ ! -d "${parked:h}" ]] || ! cp "${file}" "${parked}" || ! verify_copy "${file}" "${parked}"; then
    rm -f "${parked}"
    record_failure "Could not park the diverged branch of ${rel}; ${file} was left in place"
    return 1
  fi
  chmod 600 "${parked}" 2> /dev/null || true
  local reopen=" — reopen it with: claude --resume ${parked} --fork-session"
  [[ "${TX_KIND}" == claude ]] || reopen=""
  log_warn "Diverged transcript ${rel}: the session was carried on in two places. The branch that lost its path is parked at ${parked}${reopen}"
  return 0
}

# Grow-only copy of one append-only transcript, either direction, --force
# included: the daily timer runs on both boxes. LINES, not bytes: redaction
# usually lengthens a line, so by size a restore would put the older redacted
# copy over an intact local file. Equal is a no-op — neither side is provably newer.
sync_transcript() {
  local src="$1"
  local dst="$2"
  SYNC_TRANSCRIPT_WROTE=false

  local src_size src_lines dst_lines
  if ! transcript_lines "${src}"; then
    record_failure "Could not read transcript: ${src}"
    return 0
  fi
  src_lines="${REPLY}"
  if [[ -f "${dst}" ]]; then
    if ! transcript_lines "${dst}"; then
      record_failure "Could not read transcript copy: ${dst}"
      return 0
    fi
    dst_lines="${REPLY}"
    (( src_lines <= dst_lines )) && return 0
  fi
  # A longer copy that does not continue the one it would replace is a fork —
  # the same session carried on in two places — not a newer state of it. The
  # loser is parked first, so the grow-only rule never destroys a branch.
  local diverged=false
  if [[ -f "${dst}" ]] && ! transcript_continues "${src}" "${dst}"; then
    diverged=true
  fi
  src_size="$(wc -c < "${src}")" || src_size="?"

  if ${DRY_RUN}; then
    ${diverged} && park_diverged_transcript "${dst}"
    log_dry "${src} -> ${dst} (${src_size}B)"
    return 0
  fi

  ensure_dir "${dst:h}"
  if ${diverged} && ! park_diverged_transcript "${dst}"; then
    return 0
  fi
  # A live session is being appended to: snapshot it, then copy and verify THAT.
  local snap
  if ! snap="$(mktemp)"; then
    record_failure "Could not create a work file for transcript: ${src}"
    return 0
  fi
  if ! cp "${src}" "${snap}"; then
    rm -f "${snap}" || true
    record_failure "Could not read transcript: ${src}"
    return 0
  fi
  # Verified before it replaces dst: a short copy never reaches the state root.
  if ! place_atomically "${snap}" "${dst}"; then
    rm -f "${snap}" || true
    record_failure "Transcript copy failed or did not verify: ${src} -> ${dst}"
    return 0
  fi
  rm -f "${snap}" || true
  chmod 600 "${dst}" 2> /dev/null || record_failure "Cannot set mode 600 on ${dst}"
  SYNC_TRANSCRIPT_WROTE=true
  STATE_WROTE=true
  log_ok "Synced transcript: ${src:t} -> ${dst:h}"
  return 0
}

# A transcript conflict copy in the state root is the other machine's gated
# write that lost the rename race — its bytes already passed that machine's
# secret gate, and folding moves them only within the root, so no rescan is
# needed. The same grow-only line rule decides: a copy with more lines than
# the base replaces it, otherwise the base stands; either way the copy is
# removed so it stops shadowing the file. A copy whose base is gone entirely
# is left in place — there is nothing safe to fold it into — and a copy that
# FORKS the base (it ends on an entry the base does not hold) is parked before
# it is removed, whichever of the two keeps the path. Runs before both legs so
# push and pull see the folded file.
fold_transcript_conflicts() {
  local base copy rel f dir
  # ONE walk names the folders that hold a sync artifact at all, and which.
  # sync_conflict_copies per transcript lists the folder once for every
  # transcript in it; a workflow's subagent folder holds hundreds, and on a
  # Windows mount each entry is a round trip — 2 M of them on a real state
  # root, which ate the state-sync timer's whole 30 min and let no run reach
  # the push or the pull. No (D): a transcript is never a dotfile, so neither
  # is a conflict copy of one.
  local -A artifacts_in=()
  for f in "${TX_STATE}"/**/*(N.); do
    is_sync_artifact "${f:t}" && artifacts_in[${f:h}]+="${f}"$'\0'
  done
  local -a artifacts
  for dir in "${(@ko)artifacts_in}"; do
    artifacts=("${(@0)artifacts_in[${dir}]%$'\0'}")
    for base in "${dir}"/*.jsonl(N.); do
      rel="${base#${TX_STATE}/}"
      rel_path_is_sync_artifact "${rel}" && continue
      conflict_copies_among "${base}" "${artifacts[@]}"
      for copy in "${reply[@]}"; do
        # Listed once per folder, so a copy an earlier transcript already
        # folded and removed is still in the list.
        [[ -f "${copy}" ]] || continue
        local failures_before=${FAILURES}
        sync_transcript "${copy}" "${base}"
        # Not placed, and not contained in the base: a branch of its own, not a
        # stale write. Left in place when it cannot be parked.
        if ! ${DRY_RUN} && ! ${SYNC_TRANSCRIPT_WROTE} && ! transcript_continues "${base}" "${copy}"; then
          park_diverged_transcript "${copy}" "${base}" || continue
        fi
        if ! ${DRY_RUN} && (( FAILURES == failures_before )); then
          fold_conflict_copies transcript "${copy}"
        fi
      done
    done
  done
  return 0
}

# Pull leg: state-root transcripts this box lacks, or that grew on another one.
# A local copy written to in the last PULL_FRESH_SECONDS is a live session
# appending through an open fd — sync_transcript places by rename, which would
# orphan that fd's inode and silently drop the session's tail — so freshness
# skips it; the next run picks it up once the session has gone quiet. The
# grow-only line rule inside sync_transcript still applies on top.
PULL_FRESH_SECONDS=600
pull_transcripts() { pull_transcript_tree false }

# Restore has no live-session freshness guard, but uses the same age policy.
restore_transcripts() { pull_transcript_tree true }

pull_transcript_tree() {
  local restore="$1" transcript rel dst mtime now window
  local -i skipped=0 failures_before
  CLAUDE_PULL_PLANNED=()
  [[ "${TX_KIND}" == agy ]] && return 0
  if ! now="$(date +%s)"; then
    record_failure "Could not read the clock; transcripts not pulled this run"
    return 0
  fi
  transcript_window
  window="${REPLY}"
  local -a files=()
  if [[ "${TX_KIND}" == claude ]]; then
    # Parents first: only sessions present locally may acquire a subtree.
    files=("${TX_STATE}"/*/*.jsonl(N.) "${TX_STATE}"/*/*/**/*.jsonl(N.))
  else
    files=("${TX_STATE}"/**/*.jsonl(N.))
  fi
  for transcript in "${files[@]}"; do
    rel="${transcript#${TX_STATE}/}"
    rel_path_is_sync_artifact "${rel}" && continue
    tx_pull_skip "${rel}" && continue
    if transcript_age_skip "${rel}" "${now}" "${window}"; then
      skipped=$(( skipped + 1 ))
      continue
    fi
    dst="${TX_HOME}/${rel}"
    if ! ${restore} && [[ -f "${dst}" ]]; then
      if ! mtime="$(stat -c %Y "${dst}" 2> /dev/null)"; then
        record_failure "Could not stat transcript: ${dst}"
        continue
      fi
      if (( now - mtime < PULL_FRESH_SECONDS )); then
        log_info "Session still live, not pulled: ${dst:t}"
        continue
      fi
    fi
    failures_before=${FAILURES}
    sync_transcript "${transcript}" "${dst}"
    if (( FAILURES == failures_before )); then
      if ${DRY_RUN} && [[ "${TX_KIND}" == claude && "${rel#*/}" != */* ]]; then
        CLAUDE_PULL_PLANNED[${dst}]=1
      fi
      transcript_set_age "${dst}"
    fi
  done
  (( skipped > 0 )) && log_info "Transcripts: ${skipped} skipped by age or absent parent"
  transcript_lines_save
  return 0
}

# Every STAGED transcript scanned in ONE gitleaks run, then synced through
# the redactor. Grow-only compares the CANDIDATE (redacted or not) against the
# synced copy, never the raw source.
#
# Staging is incremental: redaction rewrites text WITHIN lines, so the synced
# copy always has the line count its source had when it was synced, and a
# source with no more lines than its synced copy is one sync_transcript would
# refuse anyway — comparing line counts up front skips the copy + gitleaks
# pass for it entirely. Without this the phase re-staged and re-scanned the
# whole corpus every run, which grew past what activation and a short timer
# tolerate (the home-manager timeout of 2026-09-01). Two consequences, both
# intended: a transcript held back whole has no synced copy and is staged
# again when it, a ruling or the gate changes (held_whole_known), and a
# partially-redacted transcript stops re-warning about already-held findings
# until it grows again. An unreadable source falls through to staging, where
# the existing failure paths name it.
# TX_COPIED gets the path below TX_STATE of each copy the run found current or
# placed: not one of a transcript it skipped, through a link or held back whole.
typeset -ga TX_COPIED=()

# A transcript held back whole has no synced copy, so the line counts name it
# for staging on every run, and a refusal costs all of the gate's work: one
# ended transcript of 95 MiB took 12 minutes of every half-hourly run, day and
# night (2026-12-26). The refusal is remembered with what it rests on: the
# file as it was staged (transcript_identity) and GATE_INPUTS_STAMP, which a
# ruling, other rules, another scanner or other scripts change. While both
# stand, and for a day at most, the transcript is not staged; it is counted
# as held whole, with the records the review can show. Only the gate's
# judgement of the copy is remembered as a refusal, never a fault of the run.
# Beside it stands when a run last took the transcript, whatever came of it
# (held_whole_tried): that only orders the bounded run. Without zstat or a
# stamp nothing is remembered and every run stages it, as before. Local and
# per-box, like the line index.
typeset -gA HELD_WHOLE=()
HELD_WHOLE_LOADED=false
HELD_WHOLE_UNSAVED=false
HELD_WHOLE_SECONDS=86400
# The identity of an entry that holds no refusal: no file has inode 0.
HELD_WHOLE_TRIED="0 0 0"
held_whole_file() { print -r -- "${HOME_DIR}/.local/state/flakelab/state-sync/held-whole" }

# HELD_WHOLE[<source>]="<size> <mtime> <inode>\t<records to review>\t<epoch>\t<tried>":
# the refusal (the file as staged, its records, when) and when a run last took
# the transcript, of the entries made under the stamp this run decides by (the
# rulings are loaded first: their part of the stamp is what the run read).
held_whole_load() {
  ${HELD_WHOLE_LOADED} && return 0
  HELD_WHOLE_LOADED=true
  transcript_lines_load
  gate_decisions_load
  if [[ -z "${GATE_INPUTS_STAMP}" ]] && gate_inputs_stamp; then
    GATE_INPUTS_STAMP="${REPLY}"
  fi
  ${TRANSCRIPT_LINES_STAT} && [[ -n "${GATE_INPUTS_STAMP}" ]] || return 0
  local file line
  local -a f
  file="$(held_whole_file)"
  [[ -r "${file}" ]] || return 0
  while IFS= read -r line; do
    f=("${(@ps:\t:)line}")
    (( ${#f} >= 6 )) || continue
    [[ "${f[1]}" == "${GATE_INPUTS_STAMP}" && "${f[2]}" == <->" "<->" "<-> \
      && "${f[3]}" == <-> && "${f[4]}" == <-> && "${f[5]}" == <-> ]] || continue
    HELD_WHOLE[${(pj:\t:)f[6,-1]}]="${(pj:\t:)f[2,5]}"
  done < "${file}"
  return 0
}

# Whether the gate refused <source> as it is now, under what it reads now,
# within the last day; REPLY is then the number of its records to review.
held_whole_known() {
  local now
  local -a e
  held_whole_load
  [[ -n "${HELD_WHOLE[$1]:-}" ]] || return 1
  e=("${(@ps:\t:)HELD_WHOLE[$1]}")
  transcript_identity "$1" || return 1
  [[ "${e[1]}" == "${REPLY}" ]] || return 1
  now="$(date +%s)" || return 1
  (( now - e[3] < HELD_WHOLE_SECONDS )) || return 1
  REPLY="${e[2]}"
}

# The last refusal of <source>, as whatever file it was then: its records to
# review and its epoch into reply. A transcript only grows, so one refused
# before is held until the gate passes it, staged this time or not.
held_whole_last() {
  local -a e
  held_whole_load
  [[ -n "${HELD_WHOLE[$1]:-}" ]] || return 1
  e=("${(@ps:\t:)HELD_WHOLE[$1]}")
  [[ "${e[1]}" != "${HELD_WHOLE_TRIED}" ]] || return 1
  reply=("${e[2]}" "${e[3]}")
}

# When a run last took <source>, whatever came of it: REPLY its epoch.
held_whole_tried_at() {
  held_whole_load
  [[ -n "${HELD_WHOLE[$1]:-}" ]] || return 1
  REPLY="${HELD_WHOLE[$1]##*$'\t'}"
}

# Whether this run keeps the list at all: not without zstat or a stamp, and
# not in a dry run.
held_whole_kept() {
  held_whole_load
  ${TRANSCRIPT_LINES_STAT} && [[ -n "${GATE_INPUTS_STAMP}" ]] || return 1
  ! ${DRY_RUN}
}

# Note <source>... as taken now, before the run does anything with them. A
# transcript the run faults on, is killed over or cannot place gets no
# verdict and no new copy: ordered by those alone it was first on every
# bounded run and took the run from every other transcript. A refusal the
# entry holds stands. One write for all of them.
held_whole_tried() {
  local src now
  (( $# )) || return 0
  held_whole_kept || return 0
  now="$(date +%s)" || return 0
  for src in "$@"; do
    if [[ -n "${HELD_WHOLE[${src}]:-}" ]]; then
      HELD_WHOLE[${src}]="${HELD_WHOLE[${src}]%$'\t'*}"$'\t'"${now}"
    else
      HELD_WHOLE[${src}]="${HELD_WHOLE_TRIED}"$'\t'"0"$'\t'"0"$'\t'"${now}"
    fi
  done
  held_whole_write
}

# Remember the refusal of <source>, staged as <identity>, with <records>. A
# source that grew since is another file to held_whole_known and is staged
# again. Written at once: a refusal is the end of minutes of work, and the
# timer may kill the run before its end.
held_whole_set() {
  local src="$1" id="$2" records="${3:-0}" now
  held_whole_kept || return 0
  now="$(date +%s)" || return 0
  HELD_WHOLE[${src}]="${id}"$'\t'"${records}"$'\t'"${now}"$'\t'"${now}"
  held_whole_write
}

# The gate passed <source>: a refusal of it is over, and that is written at
# once. With <placed> the run wrote its copy, which orders it from now on:
# the entry goes, with the next write or at the end of the phase. Without,
# when the run took it stays: a copy that could not be placed, or needed no
# change, would by its age alone be first on every bounded run.
held_whole_passed() {
  local src="$1" placed="$2"
  held_whole_kept || return 0
  [[ -n "${HELD_WHOLE[${src}]:-}" ]] || return 0
  if held_whole_last "${src}"; then
    if ${placed}; then
      unset "HELD_WHOLE[${src}]"
    else
      HELD_WHOLE[${src}]="${HELD_WHOLE_TRIED}"$'\t'"0"$'\t'"0"$'\t'"${HELD_WHOLE[${src}]##*$'\t'}"
    fi
    held_whole_write
  elif ${placed}; then
    unset "HELD_WHOLE[${src}]"
    HELD_WHOLE_UNSAVED=true
  fi
  return 0
}

held_whole_write() {
  local file tmp entry
  HELD_WHOLE_UNSAVED=false
  file="$(held_whole_file)"
  ensure_dir "${file:h}"
  [[ -d "${file:h}" ]] || return 0
  if ! tmp="$(mktemp "${file}.XXXXXX")"; then
    log_warn "Could not write the list of transcripts held back whole; the next run scans them again"
    return 0
  fi
  for entry in "${(@k)HELD_WHOLE}"; do
    [[ -e "${entry}" ]] || continue
    print -r -- "${GATE_INPUTS_STAMP}"$'\t'"${HELD_WHOLE[${entry}]}"$'\t'"${entry}"
  done > "${tmp}"
  if ! mv -f "${tmp}" "${file}"; then
    rm -f "${tmp}"
    log_warn "Could not write the list of transcripts held back whole; the next run scans them again"
  fi
  return 0
}

# 24 live transcripts, 632 MiB, were more than the narrow sync's 30 minutes hold, so the
# timer killed each run and started the next (2026-12-26). One such run takes
# this much transcript over all kinds, and of each kind at least one: the
# copies furthest behind first, by when a copy was placed or a run last tried
# the transcript (one never tried before any other). The rest wait for the
# next run. A full backup takes everything.
TX_ROUND_MIB="${FLAKELAB_STATE_TX_ROUND_MIB:-128}"
[[ "${TX_ROUND_MIB}" == <1-> ]] || TX_ROUND_MIB=128
TX_ROUND_TAKEN=0

backup_transcripts() {
  TX_COPIED=()
  backup_transcript_copies
  [[ "${TX_KIND}" == agy ]] && write_agy_meta
  return 0
}

# The state root already holds this prefix. Compare it with the private snapshot
# before reusing it. Start on a record boundary with at least 256 KiB of overlap
# (gitleaks reads 100 kB plus 25 kB of lookahead). A partial last line, a fork
# or a previously redacted prefix takes the whole-file path.
stage_transcript_append() {
  local snapshot="$1" dst="$2" input="$3" bytes lines rule_file
  [[ -f "${dst}" && ! -L "${dst}" && -n "${GATE_RULINGS_DIGEST}" ]] || return 1
  bytes="$(wc -c < "${dst}")" || return 1
  (( bytes > 1048576 )) || return 1
  for rule_file in "${GATE_RULING_FILES[@]}" "$(gate_config_path)"; do
    [[ "${dst}" -nt "${rule_file}" ]] || return 1
  done
  [[ "$(tail -c 1 "${dst}" | wc -l)" == 1 ]] || return 1
  cmp -s -n "${bytes}" "${snapshot}" "${dst}" || return 1
  lines="$(head -c "$(( bytes - 262144 ))" "${snapshot}" | wc -l)" || return 1
  (( lines > 0 )) || return 1
  tail -n "+$(( lines + 1 ))" "${snapshot}" > "${input}"
}

# A newly detected secret may occur anywhere in the old records too. Only
# reuse a prefix when the gate leaves the entire overlapping tail unchanged.
gate_transcript_copy() {
  local input="$1" report="$2" candidate="$3" snapshot="$4" live="$5" held="$6"
  if [[ -n "${snapshot}" ]]; then
    if (gate_redact_transcript "${input}" "${report}" "${candidate}" "" "" "${live}" "${input:t}" \
      && (( GATE_REDACT_HELD == 0 )) && cmp -s "${input}" "${candidate}"); then
      GATE_REDACT_HELD=0
      GATE_REDACT_COUNTABLE=0
      log_info "Transcript ${input:t}: verified shared prefix, scanned append with overlap"
      mv -f "${snapshot}" "${candidate}" && return 0
      record_failure "Could not stage verified transcript ${input:t}"
      return 1
    fi
    input="${snapshot}"
    report="${snapshot:h}.json"
    if ! gate_scan "${snapshot:h}" "${report}"; then
      record_failure "Secret gate scan failed for full transcript ${input:t}"
      return 1
    fi
  fi
  gate_redact_transcript "${input}" "${report}" "${candidate}" "${held}" "" "${live}" "${input:t}"
}

backup_transcript_copies() {
  local -a srcs=() dsts=() ids=() found rels
  local dst src_lines dst_lines
  local -i unchanged=0 i
  local phase_started
  phase_started="$(date +%s)" || phase_started=""
  transcript_sources
  found=("${reply[@]}")
  rels=("${TX_RELS[@]}")
  for (( i = 1; i <= ${#found}; i++ )); do
    dst="${TX_STATE}/${rels[i]}"
    if [[ -f "${dst}" ]] \
      && transcript_lines "${found[i]}" && src_lines="${REPLY}" \
      && transcript_lines "${dst}" && dst_lines="${REPLY}" \
      && (( src_lines <= dst_lines )); then
      unchanged=$(( unchanged + 1 ))
      TX_COPIED+=("${rels[i]}")
      continue
    fi
    if held_whole_known "${found[i]}"; then
      GATE_HELD_COUNT=$(( GATE_HELD_COUNT + REPLY ))
      GATE_HELD_WHOLE=$(( GATE_HELD_WHOLE + 1 ))
      if ${DRY_RUN}; then
        log_dry "Secret gate: would hold back ${dst:t} whole — unchanged since the gate last refused it"
      else
        log_warn "Secret gate: ${dst:t} held back whole — unchanged since the gate last refused it, not scanned again"
      fi
      continue
    fi
    srcs+=("${found[i]}")
    dsts+=("${dst}")
    # What is staged, to tell a refusal of it from one of a file that grew since.
    if ${TRANSCRIPT_LINES_STAT} && transcript_identity "${found[i]}"; then
      ids+=("${REPLY}")
    else
      ids+=("")
    fi
  done
  transcript_lines_save
  if (( ${#srcs} == 0 )); then
    (( unchanged > 0 )) && log_info "Transcripts: ${unchanged} unchanged, nothing to stage"
    return 0
  fi
  gate_guard || return 0

  local -i left=0
  if ${STATE_ONLY}; then
    local -a keyed=() take_srcs=() take_dsts=() take_ids=()
    local -i budget=$(( TX_ROUND_MIB * 1048576 )) size
    local key behind
    for (( i = 1; i <= ${#srcs}; i++ )); do
      behind=0
      if [[ -f "${dsts[i]}" ]] && ${TRANSCRIPT_LINES_STAT} && transcript_identity "${dsts[i]}"; then
        behind="${${(s: :)REPLY}[2]}"
      fi
      # A transcript that was refused, or that a run faulted on, has no copy
      # or an old one: by its copy alone it would be first on every run and
      # take the run from the others.
      if held_whole_tried_at "${srcs[i]}" && (( REPLY > behind )); then
        behind="${REPLY}"
      fi
      keyed+=("${(l:12::0:)behind} ${(l:8::0:)i}")
    done
    for key in "${(@o)keyed}"; do
      i=$(( 10#${key##* } ))
      size=0
      [[ -n "${ids[i]}" ]] && size="${ids[i]%% *}"
      if (( left > 0 || ( ${#take_srcs} > 0 && TX_ROUND_TAKEN + size > budget ) )); then
        left=$(( left + 1 ))
        if held_whole_last "${srcs[i]}"; then
          GATE_HELD_COUNT=$(( GATE_HELD_COUNT + reply[1] ))
          GATE_HELD_WHOLE=$(( GATE_HELD_WHOLE + 1 ))
        fi
        continue
      fi
      TX_ROUND_TAKEN=$(( TX_ROUND_TAKEN + size ))
      take_srcs+=("${srcs[i]}")
      take_dsts+=("${dsts[i]}")
      take_ids+=("${ids[i]}")
    done
    srcs=("${take_srcs[@]}")
    dsts=("${take_dsts[@]}")
    ids=("${take_ids[@]}")
  fi
  held_whole_tried "${srcs[@]}"

  local stage findings
  if ! stage="$(mktemp -d)" || ! findings="$(mktemp)"; then
    rm -rf "${stage}" "${findings}" || true
    record_failure "Secret gate: could not create work files for the transcript scan"
    return 0
  fi

  local staged name snapshot
  local -A appends=()
  for (( i = 1; i <= ${#srcs}; i++ )); do
    staged="${stage}/in/${i}/${dsts[i]:t}"
    snapshot="${stage}/full/${i}/${dsts[i]:t}"
    if ! mkdir -p "${staged:h}" "${snapshot:h}" || ! cp "${srcs[i]}" "${snapshot}"; then
      rm -rf "${stage}" "${findings}" || true
      record_failure "Secret gate: could not snapshot transcript ${dsts[i]:t}"
      return 0
    fi
    if stage_transcript_append "${snapshot}" "${dsts[i]}" "${staged}"; then
      appends[${i}]="${snapshot}"
    elif ! mv -f "${snapshot}" "${staged}"; then
      rm -rf "${stage}" "${findings}" || true
      record_failure "Secret gate: could not stage transcript ${dsts[i]:t} for scanning"
      return 0
    fi
  done

  if ! gate_scan "${stage}/in" "${findings}"; then
    rm -rf "${stage}" "${findings}" || true
    record_failure "Secret gate scan failed (gitleaks); transcripts NOT written to ${STATE_ROOT} this run"
    return 0
  fi

  local held_file="${GATE_HELD_FILE}" candidate
  ${DRY_RUN} && held_file=""
  # The verified .message.model and .params.betas names are Claude Code's:
  # kept in its transcripts only.
  local GATE_KEEP_MODELS=false GATE_KEEP_BETAS=false
  if [[ "${TX_KIND}" == claude ]]; then
    GATE_KEEP_MODELS=true
    GATE_KEEP_BETAS=true
  fi
  local -i faults
  for (( i = 1; i <= ${#srcs}; i++ )); do
    # Named as its copy is: agy's transcripts share one file name.
    name="${dsts[i]:t}"
    faults=$(( FAILURES - GATE_VERDICT_FAILURES ))
    staged="${stage}/in/${i}/${name}"
    candidate="${stage}/out/${i}/${name}"
    if ! mkdir -p "${candidate:h}"; then
      record_failure "Secret gate: could not stage transcript ${name}"
      continue
    fi
    # The held entry names the LIVE transcript: the staging tree is gone by the review.
    if gate_transcript_copy "${staged}" "${findings}" "${candidate}" "${appends[${i}]:-}" "${srcs[i]}" "${held_file}"; then
      sync_transcript "${candidate}" "${dsts[i]}"
      held_whole_passed "${srcs[i]}" "${SYNC_TRANSCRIPT_WROTE}"
      { ${DRY_RUN} || [[ -f "${dsts[i]}" ]] } && TX_COPIED+=("${dsts[i]#${TX_STATE}/}")
      if (( GATE_REDACT_HELD > 0 )); then
        GATE_HELD_COUNT=$(( GATE_HELD_COUNT + GATE_REDACT_COUNTABLE ))
        if ${DRY_RUN}; then
          log_dry "Secret gate: would redact ${GATE_REDACT_HELD} secret(s) out of the synced copy of ${name}"
        else
          local note=""
          ${SYNC_TRANSCRIPT_WROTE} || note="; synced copy unchanged"
          if [[ "${TRANSCRIPT_SECRETS}" == redact ]] && (( GATE_REDACT_COUNTABLE == 0 )); then
            log_info "Secret gate: redacted ${GATE_REDACT_HELD} secret(s) out of the synced copy of ${name}${note}"
          else
            log_warn "Secret gate: ${GATE_REDACT_HELD} secret(s) held back from the synced copy of ${name} (redacted${note})"
          fi
        fi
      fi
    else
      # Only what the review can show is a record to review: a ruled finding in
      # a file held whole was counted as one for days, and the review found nothing.
      GATE_HELD_COUNT=$(( GATE_HELD_COUNT + GATE_REDACT_COUNTABLE ))
      GATE_HELD_WHOLE=$(( GATE_HELD_WHOLE + 1 ))
      # A fault of the run (a work file, a tool that died) is no judgement of
      # the copy: a later run tries the transcript again.
      if [[ -n "${ids[i]}" ]] && (( FAILURES - GATE_VERDICT_FAILURES == faults )); then
        held_whole_set "${srcs[i]}" "${ids[i]}" "${GATE_REDACT_COUNTABLE}"
      fi
      if ${DRY_RUN}; then
        log_dry "Secret gate: would hold back ${name} whole — the redaction cannot be verified"
      else
        log_warn "Secret gate: ${name} held back whole — the redaction could not be verified (invalid JSON or a secret that could not be matched literally)"
      fi
    fi
  done

  rm -rf "${stage}" "${findings}" || true
  transcript_lines_save
  if ${HELD_WHOLE_UNSAVED}; then
    held_whole_write
  fi
  # One journal line per run so a phase creeping back toward activation- and
  # timer-hostile durations is visible before it breaks something again.
  if [[ -n "${phase_started}" ]]; then
    local phase_ended
    if phase_ended="$(date +%s)"; then
      log_info "Transcripts: ${#srcs} staged and scanned, ${unchanged} unchanged, $(( phase_ended - phase_started ))s"
    fi
  fi
  if (( left > 0 )); then
    log_info "Transcripts: ${left} left for the next run (a narrow sync takes ${TX_ROUND_MIB} MiB a run, the copies furthest behind first)"
  fi
  return 0
}

# No agy transcript record names its conversation's workspace folders or its
# parent: agy keeps both in conversation_summaries.db. Beside each copy in
# TX_COPIED goes <uuid>.meta.json, {"workspaces":[<path>,...],"parent":<uuid>|null},
# the folders in agy's order (its file:// URIs decoded), read with sqlite3
# -readonly, which sees what a running agy committed to its write-ahead log.
# Grow-only and written in one rename when it changes: a known list or parent
# is never emptied, and a file that cannot be read is reported, never replaced.
# A row that cannot be read fails its own conversation's file only.
# AGY_META_SHAPE (jq -s, $re SIDE_UUID_RE) is the one shape a metadata file
# passes, here, in agy-cleanup and in tycmcp's agy.meta.
AGY_META_SHAPE='length == 1 and (.[0] | type == "object" and has("workspaces") and has("parent")
  and (.workspaces | type == "array" and all(.[]; type == "string" and startswith("/")))
  and (.parent == null or (.parent | type == "string" and length == 36 and test($re))))'
agy_meta_valid() { jq -e -s --arg re "${SIDE_UUID_RE}" "${AGY_META_SHAPE}" > /dev/null 2>&1 }

# agy_meta_rows <db>: one "<id> <json>" line per conversation agy's list names
# by a uuid, <json> its metadata as flakelab writes it, or `!` for a row that
# cannot be read. Non-zero when the list cannot be read.
agy_meta_rows() {
  local rows
  rows="$(sqlite3 -readonly -json -cmd '.timeout 5000' "$1" \
    'SELECT conversation_id, workspace_uris, parent_conversation_id FROM conversation_summaries' 2> /dev/null)" \
    || return 1
  print -r -- "${rows:-[]}" | jq -r --arg re "${SIDE_UUID_RE}" '
    .[] | (.conversation_id | strings | select(length == 36 and test($re))) as $id
    | "\($id) \(try ({
        workspaces: ((.workspace_uris // "") | if . == "" then [] else fromjson end
          | if type == "array" then . else error("not a list") end
          | [.[] | strings | select(startswith("file:///")) | ltrimstr("file://") | @urid]),
        parent: ((.parent_conversation_id // "") | if . == "" then null elif length == 36 and test($re) then .
          else error end)
      } | tojson) catch "!")"' 2> /dev/null
}

# agy_meta_merge: the metadata agy's list gives now (the first JSON on stdin)
# over the sidecar written before (the second), as one compact line: a list
# that no longer names a workspace or a parent keeps the one already known.
# Read from stdin, never from the command line: a workspace path can hold a
# finding.
agy_meta_merge() {
  jq -c -n 'input as $new | input as $old | {
    workspaces: (if ($new.workspaces | length) > 0 then $new.workspaces else ($old.workspaces // []) end),
    parent: ($new.parent // $old.parent)
  }' 2> /dev/null
}

write_agy_meta() {
  (( ${#TX_COPIED} )) || return 0
  local db="${TX_HOME:h}/conversation_summaries.db"
  if [[ -L "${db}" || -L "${db}-wal" || -L "${db}-shm" ]]; then
    record_failure "agy's conversation list is a link, not read; no conversation metadata written this run"
    return 0
  fi
  [[ -e "${db}" ]] || return 0
  if [[ ! -f "${db}" ]]; then
    record_failure "agy's conversation list is not a file, not read; no conversation metadata written this run"
    return 0
  fi
  if (( ! ${+commands[sqlite3]} || ! ${+commands[jq]} )); then
    record_failure "agy conversation metadata: sqlite3 or jq is not on PATH; none written this run"
    return 0
  fi
  local lines
  if ! lines="$(agy_meta_rows "${db}")"; then
    record_failure "Could not read agy's conversation list; no conversation metadata written this run"
    return 0
  fi
  local -A meta=()
  local line rel id json old dst tmp
  local -a w_dsts=() w_jsons=()
  local -i written=0 i
  for line in "${(@f)lines}"; do
    [[ -n "${line}" ]] && meta[${line%% *}]="${line#* }"
  done
  for rel in "${TX_COPIED[@]}"; do
    id="${rel%.jsonl}"
    tmp=""
    json="${meta[${id}]:-}"
    [[ -n "${json}" ]] || continue
    dst="${TX_STATE}/${id}.meta.json"
    if [[ "${json}" == "!" ]]; then
      record_failure "agy's conversation list holds a row that cannot be read; no metadata for ${id}"
      continue
    fi
    if [[ -L "${dst}" ]]; then
      record_failure "agy conversation metadata is a link, left as it is: ${dst}"
      continue
    fi
    if [[ -e "${dst}" ]]; then
      if ! old="$(cat -- "${dst}" 2> /dev/null)"; then
        record_failure "agy conversation metadata cannot be read, left as it is: ${dst}"
        continue
      fi
      [[ "${json}" == "${old}" ]] && continue
      if ! agy_meta_valid <<< "${old}" || ! json="$(print -r -- "${json}"$'\n'"${old}" | agy_meta_merge)"; then
        record_failure "agy conversation metadata is not flakelab's JSON, left as it is: ${dst}"
        continue
      fi
      [[ "${json}" == "${old}" ]] && continue
    fi
    w_dsts+=("${dst}")
    w_jsons+=("${json}")
  done
  # The workspace paths are the operator's folder names, and they reach the
  # state root like a transcript: through the gate, in one scan. A file with a
  # finding not ruled `allow` is not written (the one already there stays);
  # its paths cannot be redacted without breaking them.
  if (( ${#w_dsts} )); then
    gate_guard || return 0
    local stage findings fp start end rule desc match secret decoded rec staged
    local -i hits
    if ! stage="$(mktemp -d)" || ! findings="$(mktemp)"; then
      rm -rf "${stage}" "${findings}"
      record_failure "Secret gate: could not create work files for the agy metadata scan; none written this run"
      return 0
    fi
    for (( i = 1; i <= ${#w_dsts}; i++ )); do
      if ! mkdir -p "${stage}/in/${i}" || ! print -r -- "${w_jsons[i]}" > "${stage}/in/${i}/${w_dsts[i]:t}"; then
        rm -rf "${stage}" "${findings}"
        record_failure "Secret gate: could not stage agy metadata for scanning; none written this run"
        return 0
      fi
    done
    if ! gate_scan "${stage}/in" "${findings}"; then
      rm -rf "${stage}" "${findings}"
      record_failure "Secret gate scan failed (gitleaks); agy conversation metadata NOT written to ${STATE_ROOT} this run"
      return 0
    fi
    gate_decisions_load
    for (( i = 1; i <= ${#w_dsts}; i++ )); do
      dst="${w_dsts[i]}"
      staged="${stage}/in/${i}/${dst:t}"
      if ! gate_findings_load "${findings}" "${staged}"; then
        record_failure "Secret gate: could not read the scanner's findings for ${dst:t}; not written"
        continue
      fi
      hits=0
      for rec in "${GATE_RECS[@]}"; do
        IFS=$'\x01' read -r start end rule desc match secret decoded <<< "${rec}"
        if ! fp="$(gate_fingerprint "${rule}" "${secret}")" || [[ "$(gate_decision "${fp}")" != allow ]]; then
          hits=$(( hits + 1 ))
        fi
      done
      if (( hits > 0 )); then
        log_warn "Secret gate: agy conversation metadata ${dst:t} holds ${hits} finding(s); not written to the state root"
        continue
      fi
      # A dry run names what the gate lets through, and writes nothing.
      if ${DRY_RUN}; then
        log_dry "Would write ${dst}"
        written=$(( written + 1 ))
        continue
      fi
      tmp=""
      if ! tmp="$(mktemp)" || ! cp -- "${staged}" "${tmp}" || ! place_atomically "${tmp}" "${dst}"; then
        [[ -n "${tmp}" ]] && rm -f -- "${tmp}"
        record_failure "Could not write agy conversation metadata: ${dst}"
        continue
      fi
      rm -f -- "${tmp}"
      chmod 600 "${dst}" 2> /dev/null || record_failure "Cannot set mode 600 on ${dst}"
      written=$(( written + 1 ))
      STATE_WROTE=true
    done
    rm -rf "${stage}" "${findings}"
  fi
  (( written > 0 )) && log_info "agy conversation metadata: ${written} written"
  return 0
}

# ---------------------------------------------------------------------------
# Replacing a file a writer may append to
# ---------------------------------------------------------------------------

# exchange_digest <file>: its sha256, read from stdin.
exchange_digest() {
  local s
  s="$(sha256sum < "$1")" || return 1
  s="${s%% *}"
  [[ "${s}" =~ ^[0-9a-f]{64}$ ]] || return 1
  print -r -- "${s}"
}

# exchange_prepare <src> <dest>: a copy of <src> beside <dest>, named
# .<name>.flakelab-tmp.XXXXXX (no sync takes it), checked and synced to disk;
# REPLY names it. Non-zero, nothing left behind, when it cannot be made.
exchange_prepare() {
  local src="$1" dest="$2" swap
  REPLY=""
  swap="$(mktemp "${dest:h}/.${dest:t}.flakelab-tmp.XXXXXX")" || return 1
  if ! cp -- "${src}" "${swap}" || ! cmp -s -- "${src}" "${swap}" || ! sync -- "${swap}"; then
    rm -f -- "${swap}"
    return 1
  fi
  REPLY="${swap}"
}

# exchange_swap <swap> <dest> <expect> <ours>: the prepared <swap> (sha256
# <ours>) in place of <dest>, which must be the regular file with sha256
# <expect>, by one atomic exchange in <dest>'s folder (renameat2
# RENAME_EXCHANGE, GNU mv --exchange). What comes out must be <expect>: a
# writer that appended in between gets its file swapped back. Nothing is
# deleted here; what <swap> holds afterwards is the caller's to keep or drop.
#   0  placed; <swap> holds what <dest> was
#   2  left alone: <dest> was another file or became one before the exchange,
#      and <swap> holds ours
#   3  left alone, but a second write landed on ours before the swap back:
#      <dest> holds the first writer's version, <swap> the second's
#   1  failed; REPLY says what is where
exchange_swap() {
  local swap="$1" dest="$2" expect="$3" ours="$4" got
  REPLY=""
  if [[ -L "${dest}" || ! -f "${dest}" ]] || [[ "$(exchange_digest "${dest}")" != "${expect}" ]]; then
    return 2
  fi
  if ! mv --exchange -T -- "${swap}" "${dest}"; then
    REPLY="the exchange failed; ${dest} is as it was and ${swap} holds the new copy"
    return 1
  fi
  got="$(exchange_digest "${swap}")" || got=""
  [[ "${got}" == "${expect}" ]] && return 0
  if ! mv --exchange -T -- "${swap}" "${dest}"; then
    REPLY="${dest} holds the new copy and ${swap} what the exchange took out, a write that came in between"
    return 1
  fi
  got="$(exchange_digest "${swap}")" || got=""
  [[ "${got}" == "${ours}" ]] && return 2
  REPLY="${dest} holds a write that came in before the exchange and ${swap} one that came in before the swap back"
  return 3
}

# ---------------------------------------------------------------------------
# Session side files
# ---------------------------------------------------------------------------

# What a transcript points at beside itself: the large tool outputs Claude Code
# spills to <slug>/<session>/tool-results/, a subagent's .meta.json next to its
# transcript. A session resumed without them still resumes, but every reference
# into them dangles. Write-once, so presence is the whole comparison: each is
# copied only to a side that lacks it, in either direction, and never again.
SIDE_UUID_RE='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'

# Side files the gate could not clear, one relative path per line. Local and
# never synced: the files it names stay on this box, and are not re-scanned (or
# re-warned about) on every run.
side_held_file() { print -r -- "${HOME_DIR}/.local/state/flakelab/state-sync/side-files.held" }

# <slug>/<session uuid>/…/<file>: not a transcript, no sync artifact anywhere in
# it. The memory directory is not a session, so it never matches.
side_file_rel() {
  local rel="$1"
  local -a segs=("${(@s:/:)rel}")
  (( ${#segs} >= 3 )) || return 1
  [[ "${segs[2]}" =~ ${SIDE_UUID_RE} ]] || return 1
  [[ "${rel}" != *.jsonl ]] || return 1
  rel_path_is_sync_artifact "${rel}" && return 1
  return 0
}

# Push leg, through the same gate as the transcripts but as plain text: every
# reported secret is replaced literally with [REDACTED:<rule>], longest first so
# a shorter variant cannot leave the tail of a longer one behind. A file with a
# secret that cannot be found literally (the scanner reported it across a line
# break, or decoded it from an encoded run, even one whose secret is literal
# elsewhere in the file) is held back and recorded in side_held_file. The local
# file is never modified.
backup_side_files() {
  local f rel line held_file
  local -a srcs=() rels=()
  local -A held=()
  held_file="$(side_held_file)"
  if [[ -f "${held_file}" ]]; then
    while IFS= read -r line; do
      [[ -n "${line}" ]] && held[${line}]=1
    done < "${held_file}"
  fi
  for f in "${HOME_DIR}"/.claude/projects/*/*/**/*(N.); do
    rel="${f#${HOME_DIR}/.claude/projects/}"
    side_file_rel "${rel}" || continue
    [[ -e "${STATE_ROOT}/claude/projects/${rel}" ]] && continue
    [[ -n "${held[${rel}]:-}" ]] && continue
    srcs+=("${f}")
    rels+=("${rel}")
  done
  (( ${#srcs} > 0 )) || return 0
  if ${DRY_RUN}; then
    log_dry "Would push ${#srcs} session side file(s) through the secret gate"
    return 0
  fi
  gate_guard || return 0

  local stage findings
  if ! stage="$(mktemp -d)" || ! findings="$(mktemp)"; then
    rm -rf "${stage}" "${findings}"
    record_failure "Secret gate: could not create work files for the side-file scan"
    return 0
  fi
  local -i i j pushed=0 redacted=0 kept=0
  for (( i = 1; i <= ${#srcs}; i++ )); do
    if ! mkdir -p "${stage}/in/${i}" || ! cp "${srcs[i]}" "${stage}/in/${i}/${srcs[i]:t}"; then
      rm -rf "${stage}" "${findings}"
      record_failure "Secret gate: could not stage side file ${rels[i]} for scanning"
      return 0
    fi
  done
  if ! gate_scan "${stage}/in" "${findings}"; then
    rm -rf "${stage}" "${findings}"
    record_failure "Secret gate scan failed (gitleaks); session side files NOT written to ${STATE_ROOT} this run"
    return 0
  fi

  local staged candidate content dst start end rule desc match secret decoded k clear rec forms found
  local -a secrets=() rules=() by_len=() cands=() known=()
  for (( i = 1; i <= ${#srcs}; i++ )); do
    staged="${stage}/in/${i}/${srcs[i]:t}"
    candidate="${staged}"
    secrets=()
    rules=()
    clear=true
    if ! gate_findings_load "${findings}" "${staged}"; then
      rm -rf "${stage}" "${findings}"
      record_failure "Secret gate: could not read the scanner's findings; session side files NOT written to ${STATE_ROOT} this run"
      return 0
    fi
    for rec in "${GATE_RECS[@]}"; do
      IFS=$'\x01' read -r start end rule desc match secret decoded <<< "${rec}"
      [[ -n "${start}" ]] || continue
      [[ -n "${secret}" ]] || secret="${match}"
      secrets+=("${secret}")
      rules+=("${rule}")
      [[ "${decoded}" == 0 ]] || clear=false
    done
    if (( ${#secrets} > 0 )); then
      # $(cat; print x): a command substitution strips trailing newlines, the x keeps them.
      content="$(cat "${staged}"; print -n x)"
      content="${content%x}"
      : > "${stage}/forms"
      for secret in "${secrets[@]}"; do
        [[ -n "${secret}" && "${content}" == *"${secret}"* ]] || clear=false
        if [[ -n "${secret}" ]]; then
          if forms="$(gate_encoded_forms "${secret}")"; then
            [[ -z "${forms}" ]] || print -r -- "${forms}" >> "${stage}/forms"
          else
            clear=false
          fi
        fi
      done
      # An encoded copy the scanner left unreported beside the literal one,
      # in any case; a search that fails clears nothing.
      if ${clear}; then
        found="$(gate_form_matches "${staged}" "${stage}/forms")" || found="?"
        [[ -z "${found}" ]] || clear=false
      fi
      if ${clear}; then
        by_len=()
        for (( j = 1; j <= ${#secrets}; j++ )); do
          by_len+=("${#secrets[j]}:${j}")
        done
        for k in "${(@On)by_len}"; do
          j="${k#*:}"
          content="${content//"${secrets[j]}"/[REDACTED:${rules[j]}]}"
        done
        for secret in "${secrets[@]}"; do
          [[ "${content}" == *"${secret}"* ]] && clear=false
        done
      fi
      if ${clear}; then
        candidate="${stage}/out.${i}"
        if ! print -rn -- "${content}" > "${candidate}" || ! gate_put_values "${stage}/secrets" "${secrets[@]}"; then
          record_failure "Secret gate: could not write the redacted copy of ${rels[i]}"
          continue
        fi
        # An escaped copy (JSON \u escapes) that no literal replacement reaches.
        gate_json_holds "${candidate}" "${stage}/secrets" && clear=false
      fi
      if ! ${clear}; then
        side_file_hold "${rels[i]}" "${held_file}"
        kept=$(( kept + 1 ))
        continue
      fi
      # Scanned once more below, with the secrets found in it.
      if ! mkdir -p "${stage}/check/${i}" || ! cp "${candidate}" "${stage}/check/${i}/${srcs[i]:t}"; then
        record_failure "Secret gate: could not stage the redacted copy of ${rels[i]} for scanning"
        continue
      fi
      for (( j = 1; j <= ${#secrets}; j++ )); do
        known+=("${secrets[j]}" "${rules[j]}")
      done
    fi
    cands[i]="${candidate}"
  done
  # The redacted copies, scanned again with one literal rule per secret found
  # in them: the scanner's decoders find an encoded copy of one in any case,
  # partly escaped or nested, and its file stays on this box with anything
  # else the scan still reports.
  if (( ${#known} )); then
    if ! gate_put_values "${stage}/known" "${known[@]}" \
      || ! gate_known_config "${stage}/known" "${stage}/known.toml" \
      || ! gate_scan "${stage}/check" "${stage}/check.json" "${stage}/known.toml"; then
      rm -rf "${stage}" "${findings}"
      record_failure "Secret gate scan failed (gitleaks); session side files NOT written to ${STATE_ROOT} this run"
      return 0
    fi
    for (( i = 1; i <= ${#srcs}; i++ )); do
      staged="${stage}/check/${i}/${srcs[i]:t}"
      [[ -n "${cands[i]:-}" && -f "${staged}" ]] || continue
      if ! gate_findings_load "${stage}/check.json" "${staged}"; then
        rm -rf "${stage}" "${findings}"
        record_failure "Secret gate: could not read the scanner's findings; session side files NOT written to ${STATE_ROOT} this run"
        return 0
      fi
      (( ${#GATE_RECS} )) || continue
      side_file_hold "${rels[i]}" "${held_file}"
      kept=$(( kept + 1 ))
      cands[i]=""
    done
  fi
  for (( i = 1; i <= ${#srcs}; i++ )); do
    candidate="${cands[i]:-}"
    [[ -n "${candidate}" ]] || continue
    [[ "${candidate}" == "${stage}/out."* ]] && redacted=$(( redacted + 1 ))
    dst="${STATE_ROOT}/claude/projects/${rels[i]}"
    ensure_dir "${dst:h}"
    if ! place_atomically "${candidate}" "${dst}"; then
      record_failure "Could not push the session side file ${rels[i]}"
      continue
    fi
    chmod 600 "${dst}" 2> /dev/null || record_failure "Cannot set mode 600 on ${dst}"
    pushed=$(( pushed + 1 ))
  done
  rm -rf "${stage}" "${findings}"
  (( pushed > 0 )) && STATE_WROTE=true
  log_info "Session side files: ${pushed} pushed (${redacted} redacted), ${kept} held on this box"
  return 0
}

# A side file the gate could not clear: named in <held-file>, it stays on this box.
side_file_hold() {
  if ensure_dir "${2:h}" && print -r -- "$1" >> "$2"; then
    log_warn "Secret gate: session side file $1 held back — its secret cannot be matched literally, so it stays on this box"
  else
    record_failure "Could not record the held side file $1"
  fi
}

# Pull leg: every side file the state root has and this box lacks. Its bytes
# already passed the pushing box's gate.
pull_side_files() {
  local f rel dst
  local -i pulled=0
  for f in "${STATE_ROOT}"/claude/projects/*/*/**/*(N.); do
    rel="${f#${STATE_ROOT}/claude/projects/}"
    side_file_rel "${rel}" || continue
    local -a segs=("${(@s:/:)rel}")
    claude_session_present "${HOME_DIR}/.claude/projects/${segs[1]}/${segs[2]}.jsonl" || continue
    dst="${HOME_DIR}/.claude/projects/${rel}"
    [[ -e "${dst}" ]] && continue
    if ${DRY_RUN}; then
      log_dry "${f} -> ${dst}"
      continue
    fi
    ensure_dir "${dst:h}"
    if ! place_atomically "${f}" "${dst}"; then
      record_failure "Could not pull the session side file ${rel}"
      continue
    fi
    chmod 600 "${dst}" 2> /dev/null || record_failure "Cannot set mode 600 on ${dst}"
    touch -r "${f}" "${dst}" || record_failure "Cannot set session side file age: ${dst}"
    pulled=$(( pulled + 1 ))
  done
  (( pulled > 0 )) && log_ok "Pulled ${pulled} session side file(s)"
  return 0
}

# ---------------------------------------------------------------------------
# Slug manifests and garbage collection
# ---------------------------------------------------------------------------

# Every box that syncs writes the list of Claude project slugs it currently
# holds; the union of all manifests is what the state root is allowed to keep.
# A slug no box claims — a renamed checkout's old name, a deleted project, a
# machine's leftovers — is an orphan that would otherwise replicate forever:
# the sync has no other notion of deletion.
manifest_dir() { print -r -- "${STATE_ROOT}/.flakelab-state-manifests" }

write_state_manifest() {
  state_enabled || return 0
  local dst
  dst="$(manifest_dir)/${DISTRO_NAME}"
  if ${DRY_RUN}; then
    log_dry "Would write the slug manifest: ${dst}"
    return 0
  fi
  local build slug_dir
  if ! build="$(mktemp)"; then
    record_failure "Could not create a work file for the slug manifest"
    return 0
  fi
  for slug_dir in "${HOME_DIR}"/.claude/projects/*(N/); do
    print -r -- "${slug_dir:t}" >> "${build}"
  done
  ensure_dir "${dst:h}"
  if ! place_atomically "${build}" "${dst}"; then
    rm -f "${build}"
    record_failure "Could not write the slug manifest: ${dst}"
    return 0
  fi
  rm -f "${build}"
  chmod 600 "${dst}" 2> /dev/null || true
  return 0
}

# Root slugs claimed by NO manifest are listed, and removed only under --force.
# Refuses to judge when any manifest is stale (that box may hold slugs its old
# manifest never recorded) or when none exist at all. The gate and shell
# folders are out of scope: GC touches only claude/projects/<slug> trees.
GC_MANIFEST_MAX_AGE_DAYS="${FLAKELAB_STATE_GC_MAX_AGE_DAYS:-7}"
do_state_gc() {
  log_info "=== State-root slug GC [${DISTRO_NAME}] ==="
  log_state_root
  echo ""
  if ! state_enabled; then
    log_error "--state-gc needs a usable state root"
    FAILURES=$(( FAILURES + 1 ))
    return 0
  fi

  local -a manifests=("$(manifest_dir)"/*(N.))
  if (( ${#manifests} == 0 )); then
    log_error "No slug manifests in $(manifest_dir) — run a backup or --state-only on every box first"
    FAILURES=$(( FAILURES + 1 ))
    return 0
  fi

  local m mtime now
  if ! now="$(date +%s)"; then
    record_failure "Could not read the clock; nothing collected"
    return 0
  fi
  local -A claimed=()
  local slug
  for m in "${manifests[@]}"; do
    if ! mtime="$(stat -c %Y "${m}" 2> /dev/null)"; then
      record_failure "Could not stat manifest ${m}; nothing collected"
      return 0
    fi
    if (( now - mtime > GC_MANIFEST_MAX_AGE_DAYS * 86400 )); then
      log_error "Manifest ${m:t} is older than ${GC_MANIFEST_MAX_AGE_DAYS} day(s) — that box has not synced; refusing to collect"
      FAILURES=$(( FAILURES + 1 ))
      return 0
    fi
    while IFS= read -r slug; do
      [[ -n "${slug}" ]] && claimed[${slug}]=1
    done < "${m}"
  done
  log_info "${#manifests} manifest(s), ${#claimed} slug(s) claimed"

  local -a orphans=()
  local slug_dir
  for slug_dir in "${STATE_ROOT}"/claude/projects/*(N/); do
    is_sync_artifact "${slug_dir:t}" && continue
    [[ -n "${claimed[${slug_dir:t}]:-}" ]] && continue
    orphans+=("${slug_dir}")
  done

  if (( ${#orphans} == 0 )); then
    log_ok "No orphaned slugs in the state root."
    return 0
  fi

  for slug_dir in "${orphans[@]}"; do
    if ${FORCE} && ! ${DRY_RUN}; then
      if rm -rf "${slug_dir}"; then
        log_ok "Removed orphaned slug: ${slug_dir:t}"
      else
        record_failure "Could not remove orphaned slug: ${slug_dir}"
      fi
    else
      log_warn "Orphaned (no box claims it): ${slug_dir:t}"
    fi
  done
  if ! ${FORCE} || ${DRY_RUN}; then
    log_info "Nothing removed. Re-run with --force to delete the ${#orphans} slug(s) above."
  fi
  return 0
}
