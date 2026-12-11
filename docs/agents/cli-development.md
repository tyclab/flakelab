# CLI development and runtime contracts

Read for this topic; paths below are relative to the repository root unless stated otherwise.
What each command does is in its `--help` and its script; this file holds the
rules and the measured behaviour the code does not show.

## The router

- `flakelab` is a router (`files/scripts/flakelab`). Each verb runs the wrapper
  `nix/scripts.nix` builds for its script, with its own pinned PATH and exported
  environment; `nix/cli.nix` assembles them. A new verb needs all three. No
  script name is on PATH.
- `gitchecker`, `gitcleaner` and `gitpublisher` stay standalone: other
  repositories and skills call them by name.
- Exit codes: a usage error exits 2 on every command, failed work exits 1 (2 in
  the three git tools, whose 1 asks for attention), and the doctor's 1 is a
  failed check (`--strict` counts warnings as failures).
- The scripts are zsh, not bash. In `${VAR:-word}` the word ends at the first
  unquoted `}` unless it closes a nested `${…}`, so a literal brace in a
  default truncates it: branch on the variable instead. Globs are zsh's
  (`(N.)`, `<->`), arrays are 1-based, `read -A` fills an array, and
  `$path`/`$fpath` are live arrays.
- Only a person at a terminal is asked instead of refused (`lib/prompt.zsh`).
  In an agent's shell (`CLAUDECODE`, `CODEX_THREAD_ID`,
  `ANTIGRAVITY_CONVERSATION_ID`), without a terminal or
  with `FLAKELAB_NO_PROMPT=1` nothing prompts, so an agent always passes the
  flags. Every `[y/N]` goes through `prompt_confirm`/`prompt_keys`, never a
  bare `read`.

## Sessions

- Never find sessions with `pgrep -f`: it matches helpers. Claude Code's come
  from its registry `~/.claude/sessions/<pid>.json`, Codex's from the rollouts a
  process holds open.
- Saves go to the state root's `claude/sessions/` when one is set, else
  `~/.local/state/flakelab/sessions/`, never into `~/.claude/sessions`. Their
  names carry the hostname and the machine id, because two distros from one
  overlay share the hostname.
- A Codex lane (`--start codex … --prompt`) is created through Codex's own
  protocol (`lib/codex_threads.py`): first the conversation with model and
  effort, then the first turn, and only then the window, which runs
  `codex resume <id>`. Keep that order: a window opened before the first turn
  applies its own defaults.
- A lane is refused in a folder Codex holds no trust decision for unless
  `--trust` is given, because a protocol start would save one by itself.
- Measured on codex-cli 0.169.0: the server accepts an unknown model name
  without an error; a turn runs on after its client disconnects; a command it
  started outlives `turn/interrupt` until `thread/backgroundTerminals/clean`;
  at effort `ultra` a session starts helper conversations that stay loaded.
- `--start` saves who ran it (`lib/session_map.py` `caller()`: the nearest
  Claude Code, Codex or agy ancestor and the id its shell variable names) in the
  Herdr record's `caller` or the tmux window option `@flakelab_caller`;
  `--send`/`--steer` count per sender in the record's `messages`. `--map`
  reads the save without its lock and never calls `snapshot()`, which closes
  exited records. The Session Map mod (`files/herdr-app/mods/session-map`)
  polls it.
- A Herdr lead's tab goes into the space `--start` saves as the record's
  `space`: the caller's `herdr.space` when it runs in a terminal of this core
  (`HC_TERMINAL_SOCKET`) and the space is in doc `herdr-app`; else, with a
  conversation id, `flakelab-lead-<tool>-<id[:8]>`, named by its title (the
  newest Claude registry entry whose `nameSource` is not `derived`, Codex's
  `session_index.jsonl`, agy's metadata cache) or `<tool> <id[:8]>`; else
  `flakelab-agents`. A record without `space` and a `--here` start stay in
  `flakelab-agents`; a worker has no tab. The space is saved, then written
  before the terminal is labelled, because the app adds an unknown one
  unnamed. flakelab adds or names only the record's own lead space and
  `flakelab-agents`; a saved space that is gone and neither of those is not
  brought back: restore and `--open` move the record to its own lead space,
  else `flakelab-agents`; after the doc, a live terminal whose `herdr.space`
  differs from the record's is relabelled, so a cut-off move is finished
  later (the app shows a terminal in its `herdr.space` and adds an unknown
  id as a new space). `snapshot()` alone removes a `flakelab-lead-*`
  space, only when it has no tab and no open record names it, so a listing
  (`flakelab sessions`, `--json`, `--autosave`) can write the doc.
- agy (`--start agy`, both hosts, `lib/agy_lane.py`): before the terminal
  starts, the resolved folder joins `trustedWorkspaces` in
  `~/.gemini/antigravity-cli/settings.json`, and for a linked git worktree
  `read_file(<git common dir>)` joins `permissions.allow`; one locked,
  atomic 0600 write that keeps every other key, never through `--settings`
  (its permissions replace the user's for the session). An unreadable file
  starts nothing.
- An agy lane's conversation is the `presence/<id>.lock` its process holds
  open, else its open `conversations/<id>.db`; never its argv, nor its crash
  log, which names another uuid. A new conversation gets its id at its first
  message; two presence locks name none. Its turn state comes from the
  flakelab plugin's hooks (`nix/home/tooling.nix`): PreInvocation writes
  `working`, Stop `idle` when `fullyIdle`, to
  `$XDG_RUNTIME_DIR/flakelab-agy/<id>.<pid>.<start>.json`, only for agy's own
  conversation process with a known start; Stop answers `{"decision": "stop"}`
  (agy's hooks.md requires a decision). An agy whose own hooks have not run
  yet is `starting`, and a lane marked with a conversation its agy does not
  hold is never idle. Herdr adds agy's own status reports: `blocked` (a
  dialog), and `idle` before the first turn. On tmux, idle also needs agy's
  cursor shown right after the prompt `>` and its space in its input box
  (the text between the last two rules; the bottom one may end in `ctx …`)
  and the footer `? for shortcuts` as the first line under it: a dialog or a
  viewer hides the cursor, a draft moves it and removes the footer, and the
  placeholder's colour follows the colour scheme. A tmux pane whose shell or
  launcher runs flakelab's own window command is `starting` until it execs
  agy; any other process there has ended.
- Herdr's `--send`, `--compact` and `--close` type only while idle, with
  `terminal.send`; it refuses a blocked terminal, and its `if: "idle"`
  precondition is passed while agy reports `idle`: after a turn agy reports
  `done`, which the precondition (idle or working) cannot name. A send or
  `/compact` first marks the lane `working`, so a `--wait` after it does not
  read the last turn's idle; a refused send restores the mark. `/exit` runs
  no turn and gets no mark, and `--send` refuses a slash command. A close
  whose agy changed under the lock types nothing; one whose agy still runs
  after 15 s reopens the record and fails. tmux has `--close` only: `/exit`
  goes into the empty input box, and Enter follows a second later only while
  the same agy is idle, out of copy mode, its box holds just `/exit` with the
  cursor after it, `> /exit` under it and `esc to cancel` below; otherwise
  the typed text is erased in that same agy while the cursor stands right
  after it on a last row of one-cell characters, and nothing is entered.
- Measured on agy 1.5.28: plugin hooks run with the plugin root as cwd and
  agy as parent; SessionStart fires at a conversation's first message, not at
  TUI start; `/compact` fires PreInvocation and Stop (`fullyIdle`), also
  with nothing new to compact, while `/exit` and `/usage` fire none; a
  turn's PreInvocation follows its Enter within 0.1 s; Stop handlers run one
  after another and the turn ends after the last, while a child they leave
  behind runs on; `agy --conversation <unknown id>` warns and starts a new
  conversation, so a resume first checks `conversations/<id>.db`; a resume
  takes the default model unless `--model` is given.
- Suites: `test-claude-sessions`, `test-agy-lane`, and `test-codex-threads`
  against recorded answers (`FLAKELAB_CODEX_LIVE=1` runs the live checks
  after a Codex update).

## tycswap glue

- The pin workflow moves the tycswap pin in `flake.nix` in a pull request that
  merges itself; pin by hand only a release it holds (`known-issues.md`).
- `nix/home/claude.nix` puts a launcher ahead of native Claude on PATH that
  runs `tycswap start -- <real claude>` once; a nonzero start never retries.
  Never alias `claude` to `tycswap start -- claude`. Suite: `test-claude-start`.
- Only `claude` typed alone at an interactive zsh prompt, or with a resume or
  continue flag and neither `--model` nor print mode, asks for the model
  (`lib/claude-model-prompt.zsh` marks the line, `lib/claude-model-picker.py`
  reads the key). On a bare start, Enter passes a settings file's `model` the
  line showed as `--model`: Claude Code rewrites `settings.json` whenever any
  session picks a model. On a resume, Enter keeps the session's model and a key
  adds `--model mythos|fable|opus`; tycswap owns the Mythos model id, so
  flakelab names no Claude model id.

## Questions and notifications

- `flakelab-questions` approves no tool. Of the native dialogs it answers one,
  Claude Code's AskUserQuestion, through the PermissionRequest hook
  `flakelab-questions --hook`, and only with answers the inbox holds for every
  question of that dialog. The hook prints its decision on stdout and nothing
  else, ever; every other end prints nothing and cancels its inbox records.
- Claude Code runs that hook beside the open dialog and does not stop it when
  the terminal answers, which is observed, not documented: the hook learns of
  it from the call's result in the transcript. Check both on a Claude Code
  update with a real session.
- A running session keeps the server process it started with; only a restarted
  session runs a newly deployed server. The hook is read from `settings.json`
  per call.
- `NOTIFY_WEBHOOK_URL` is a secret: never on a command line or in output.

## agy approvals

- `lib/agy_approvals.py`, the user service `flakelab-agy-approvals`
  (`agy.approvals`, Herdr hosts only), lists the core's terminals every 3 s and
  reads the screen of each agy approval: agy's own status `blocked`/`permission`
  with msg `Approve <Kind>: …` (`Bash`, `McpTool`), of the agy at or below the
  terminal's foreground process. No agy hook runs while one is open or after a
  deny (agy 1.5.28, measured), so `flakelab notify --agy`, a Stop hook, never
  pushes for one.
- Measured on 1.5.28: the msg collapses a command's whitespace and cuts it
  after 74 characters with `…`, and names an MCP tool without its arguments.
  Each command line is indented three spaces, a wrap goes on in column 0. An
  MCP prompt's call line stands in the contiguous block of `●` call lines right
  above it (single calls and parallel tool-call batches; duplicate or malformed
  siblings for the same tool fail closed), a blank line between, and is
  cut with `...` when it does not fit. The menu must agree with the msg; the
  call line is part of the prompt, and cut arguments make its record one the
  phone cannot answer. Every prompt reaches `blocked` at a new Herdr turn, also
  after a deny.
- A digit chooses and submits its option wherever the marker stands: `1` allow
  once, `4` deny, in both menus; neither writes a rule. Before the key: the same
  core, then `terminal.get` (same agy pid and start, turn and msg), the menu read
  again and equal to the record's, `terminal.get` once more. `terminal.keys`
  takes no precondition, so input in that last moment is not excluded.
  `LAYOUTS` is keyed by agy version (`1.5.28`, `1.5.29`, measured under standard
  settings): an unmeasured version types nothing. When an MCP call line is cut
  with `...`, `transcript_args()` reads the tail (4 MiB, no symlinks) of the
  session's `transcript_full.jsonl` back to its latest `PLANNER_RESPONSE` (before
  any newer `USER_INPUT`) and promotes the prompt back to answerable only when a
  single matching call fits within 2,000 characters (pinning the full JSON inside
  `block`). Prompts the phone still cannot answer go out with `op: "remind"` and
  an explicit `approve in terminal (cannot answer from phone)` headline so
  `flakelab_questions` renders no reply input.
- One record per prompt: terminal, agy pid and start, turn and msg, and the
  menu on screen. Its end is final while the prompt shows. Records and ended
  prompts live in `$XDG_RUNTIME_DIR/flakelab-agy-approvals/state.json`, so a
  restart takes the open ones over; after 60 s without the core they come down.
  Activation never restarts the unit, and `flakelab doctor` names a previous
  generation's code.
- Open: tmux hosts; MCP tool calls whose full JSON exceeds 2,000 characters.
- Suites `test-agy-approvals`, `test-nix-doctor`; flake check
  `agy-approvals-unit`.

## Codex cleanup

- Only the `flakelab-codex-cleanup` timer runs it. It deletes a local rollout
  only when its last entry is older than the window and the state root's copy
  is complete: the same timestamp on the last timestamped line, and after it
  each line the rollout's own or its redaction (whole JSON holding
  `[REDACTED:`); a count alone passes a copy cut inside an unstamped last line.
  Never compare bytes: the secret scan's redaction makes a complete copy shorter.
- The local copy has to go: while a box keeps a rollout, the push leg puts it
  back into a state root that pruned it.
- The backup wrapper exports the same `CODEX_CLEANUP_PERIOD_DAYS`. Keep the two
  on one window, or a deleted rollout is pulled straight back.

## agy cleanup

- Only the `flakelab-agy-cleanup` timer runs it, with the Codex cleanup's
  completeness rule (`transcript_copy_complete`) on `created_at`. A link on
  the transcript's path or in place of the database keeps the conversation:
  never prove its age or copy by a file a link points at.
- Delete a conversation's database only through agy's own
  `agy conversations clean --yes <uuid>`, options before the id, then its
  `brain/<uuid>/`, which agy leaves. agy exits 0 when it skips a conversation
  it has open: check that the database is gone, not the exit status.
- Never add a pull or restore leg for agy transcripts: a transcript without
  its database is no conversation agy can open, and no pull is what keeps a
  cleaned conversation gone.
- A conversation's workspace folders and parent exist only in its row of
  agy's `conversation_summaries.db`, which `agy conversations clean` deletes:
  keep a conversation that list names until its `<uuid>.meta.json` is in the
  state root, and decide that from the list itself. Read it with
  `sqlite3 -readonly`, never `immutable=1`, which misses what a running agy
  holds in its write-ahead log.

## gitchecker and gitcleaner

- Both take `--repo <path>` and `--json`; use those instead of parsing the
  human report.
- To remove a branch, take the plan from `gitcleaner --repo . --json` and act
  with `--only <branch> --yes`. Never `--yes` alone: it sweeps every repository
  it can reach. A branch still checked out is listed under `parked` and also
  needs `--unpark`.
- To retire a linked checkout and keep its branch: plan with
  `gitcleaner --repo <clone> --worktree <absolute-path> --json`, then repeat the
  selection with `--yes`. Read the plan's `ignored` list first: the removal
  deletes those gitignored files without asking.
- `gitcleaner` exits 0 when nothing is left in its selection and 1 when stale
  items are left. Under `--only` the selection is the named branches, so 0 says
  those went, not that the repository is clean.

## gitpublisher

- GitLab remotes only. For this GitHub repository use `git push` and
  `gh pr create` after the same local checks.
- It opens or updates a merge request and never merges. `--title` alone is the
  whole commit message; pass `--message-file FILE` for a body.
- A push runs once without a time limit over its hooks. After a failed push,
  inspect the remote branch before publishing again: a network failure can leave
  its outcome unknown.
