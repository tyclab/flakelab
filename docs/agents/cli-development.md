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
  effort, then the first turn, and only then the window, which resumes it.
  Keep that order: a window opened before the first turn applies its own
  defaults.
- Every tmux Codex window, lane or plain, runs through the clean agent
  environment (`lib/session_common.py exec`) with `CODEX_HOME` set, as a
  client of the shared server (`codex --remote`) that titles its terminal
  with the conversation it shows (`tui.terminal_title=["thread-id"]`: the id,
  or its first 29 characters and `...`). Which conversation a window shows is
  its title resolved against the server's loaded conversations
  (`lib/codex_threads.py shown`); the mark follows it, so a thread switched in
  the client moves the window with it. Until a title names one, a lane counts
  as the conversation it resumes and a plain start stays `codex:`.
- A lane is refused in a folder Codex holds no trust decision for unless
  `--trust` is given, because a protocol start would save one by itself.
- Measured on codex-cli 0.169.0: the server accepts an unknown model name
  without an error; a turn runs on after its client disconnects; a command it
  started outlives `turn/interrupt` until `thread/backgroundTerminals/clean`;
  at effort `ultra` a session starts helper conversations that stay loaded.
- `--start` saves who ran it (`lib/session_map.py` `caller()`: the nearest
  Claude Code, Codex or agy ancestor and the id its shell variable names) in the
  tmux window option `@flakelab_caller`; `--send`/`--steer` count per sender in
  the window option `@flakelab_messages` (`lib/session_common.py`). `--map`
  reads those options and `/proc` and writes nothing.
- agy (`--start agy`, `lib/agy_lane.py`): before the terminal starts, the
  resolved folder joins `trustedWorkspaces` in
  `~/.gemini/antigravity-cli/settings.json`, and for a linked git worktree
  `write_file(<git common dir>)` joins `permissions.allow` (`read_file` mounts
  it read-only and a commit fails on `index.lock`); one locked, atomic 0600
  write that keeps every other key, never through `--settings` (its
  permissions replace the user's for the session). A trusted folder that no
  longer exists is dropped in the same write. An unreadable file starts
  nothing.
- An agy lane's environment is `agy_lane.clean_env`: the caller's without its
  agent identity, `PWD` as the trusted folder, and `agy.lanePath`'s folders
  after `PATH` (from `~/.config/flakelab/agy-lane.json`; a caller without
  `PATH` keeps none, or gets the default search path before the folders).
  `--open` on a box without tmux resumes agy in a terminal tab as plain
  `agy --conversation <id>`: none of this, and no Remote Control.
- agy Remote Control (`agy.remoteControl`, `lib/agy_lane.py`): the option is
  the file `~/.config/flakelab/agy-lane.json`, read where a lane starts,
  because tmux runs a lane's command in its server's environment. The flag
  never goes beside a first prompt: agy drops the prompt (upstream #2337;
  agy 1.5.30: in every order, 7 of 7 runs; agy runs the flag as its first
  input). `remote()` decides on the whole command line, the words after `--`
  included. With the flag agy holds a conversation and is idle within about
  3 s, so `--start` waits for it and types the brief as the lane's first
  message (`agy_lane.py tmux brief`), inside `--timeout`; a brief not
  confirmed sent is a refusal that names `--read` and `--send`. Where no
  brief can be sent the prompt wins and the start notes that the lane has no
  Remote Control: `--here` (it becomes agy), a prompt among the words after
  `--`. A raw `--remote-control` beside a raw `-i` is refused before a window
  opens. Typing `/remote-control on` after the start is not used: a blind
  `Enter` would answer a dialog that is the lane's first step.
- An agy lane's conversation is the `presence/<id>.lock` its process holds
  open; never an open `conversations/<id>.db` (a starting agy reads up to ten
  other conversations' databases before it holds its own lock: 0.65 to 0.9 s
  after its start on 1.5.30, its lock at 3.1 s), its argv, nor its crash log,
  which names another uuid. A new conversation gets its id at its first
  message; two presence locks name none. Its turn state comes from the
  flakelab plugin's hooks (`nix/home/tooling.nix`): PreInvocation writes
  `working`, Stop `idle` when `fullyIdle`, to
  `$XDG_RUNTIME_DIR/flakelab-agy/<id>.<pid>.<start>.json`, only for agy's own
  conversation process with a known start; Stop answers `{"decision": "stop"}`
  (agy's hooks.md requires a decision). An agy whose own hooks have not run
  yet is `starting`, and a lane marked with a conversation its agy does not
  hold is never idle. Idle also needs agy's cursor shown right after the
  prompt `>` and its space in its input box (the text between the last two
  rules; the bottom one may end in `ctx …`) and the footer `? for shortcuts`
  as the first line under it: a dialog or a viewer hides the cursor, a draft
  moves it and removes the footer, and the placeholder's colour follows the
  colour scheme. A tmux pane whose shell or launcher runs flakelab's own
  window command is `starting` until it execs agy; any other process there has
  ended.
- agy's `--send`, `--compact` and `--close` type only while the lane is idle.
  A send or `/compact` first marks the lane `working`, so a `--wait` after it
  does not read the last turn's idle; a send that fails restores the mark
  unless a hook wrote since. `/exit` runs no turn and gets no mark, and
  `--send` refuses a slash command. A close whose agy still runs 15 s after
  `/exit` fails. `/exit` and `/compact` go into the empty input box, and Enter
  follows a second later only while the same agy is idle, out of copy mode,
  its box holds just the command with the cursor after it, its completion
  under it and `esc to cancel` below; otherwise the typed text is erased in
  that same agy while the cursor stands right after it on a last row of
  one-cell characters, and nothing is entered. A `--send` pastes the text
  without its trailing whitespace (`tmux paste-buffer -p`), and Enter follows
  only while the same agy holds the same conversation and shows the text in
  its box, only agy's wrapping aside, with the cursor right after it;
  otherwise it stays a draft and the send fails.
- tmux controls (`--state`, `--read`, `--wait`, `--send`, `--steer`,
  `--compact`, `--close`) take a window id or a conversation id; it names
  one window by id or by the one `@flakelab_session` mark (`claude:<id>`,
  `agy:<id>`, a Codex id; `codex:` for a Codex window whose conversation is
  not known yet); a control then acts on that window. Two such windows, an
  unmarked one or none refuse, `--close` and `--attach` included: a
  conversation two windows show is closed by naming each window. A Codex
  window must have one pane running the Codex window command. Each control of
  a lane, and the wake, holds that lane's lock (`zsystem flock` on
  `$XDG_RUNTIME_DIR/flakelab-sessions/<tool>:<id>.lock`, agy by window), one
  at a time, and a lane whose lock another control holds is refused at once.
  Claude messages go only through its inbox (`lib/claude_inbox.py`), never
  typed; an answer cut off after the request is an unknown
  outcome, not retried. Codex `--send`/`--steer` go through
  `lib/codex_threads.py send`, the thread's state choosing `turn/start` or
  `turn/steer`. A Claude `--open` brings back is held from the wake by
  `<wake state>/holds/<id>` (its last explicit input: an id, `none`, or
  `unknown` without one transcript to read), written before its window
  starts; the wake leaves it until a known input differs. `--save` keeps a
  session's profile, model, effort (Claude: the statusline's selection,
  `lib/claude_selection.py`; Codex: the rollout's last `turn_context`; agy:
  its arguments) and the window's caller, and a restore gives them back; the
  tab attaches by the server's socket (`tmux -S`). A tmux server that `--start` brings up gets the clean child
  environment, so its windows inherit no caller identity or tycswap login.
- Measured on agy 1.5.28: plugin hooks run with the plugin root as cwd and
  agy as parent; SessionStart fires at a conversation's first message, not at
  TUI start; `/compact` fires PreInvocation and Stop (`fullyIdle`), also
  with nothing new to compact, while `/exit` and `/usage` fire none; a
  turn's PreInvocation follows its Enter within 0.1 s; Stop handlers run one
  after another and the turn ends after the last, while a child they leave
  behind runs on; `agy --conversation <unknown id>` warns and starts a new
  conversation, so a resume first checks `conversations/<id>.db`; a resume
  takes the default model unless `--model` is given.
- Suites: `test-claude-sessions` (with `lib/test-sessions-tmux.py`, the
  script on a private tmux socket with stand-in agents), `test-session-map`,
  `test-agy-lane`, and `test-codex-threads` against recorded answers (`FLAKELAB_CODEX_LIVE=1` runs the live checks
  after a Codex update).

## tycswap glue

- The pin workflow moves the tycswap pin in `flake.nix` in a pull request that
  merges itself; pin by hand only a release it holds (`known-issues.md`).
- `nix/home/claude.nix` puts a launcher ahead of native Claude on PATH that
  runs `tycswap start -- <real claude>` once; a nonzero start never retries.
  Never alias `claude` to `tycswap start -- claude`. Suite: `test-claude-start`.
- A session, a tmux server and the dashboard outlive updates, so flakelab gives
  them no store path of tycswap to keep: the sessions wrapper's PATH, `.zshenv`
  and the dashboard name `~/.local/share/flakelab/tycswap/bin`
  (`nix/home/tycswap.nix`), whose one link every update renews. The launcher and
  its model picker run the path rendered into the launcher, never one from PATH.
  Wrappers that run anew each time keep the store path, `nix-doctor` included;
  `nix/cli.nix` tells it what the caller's PATH resolves, and it warns where that
  is another tycswap. Flake checks `claude-start-launcher`,
  `sessions-tycswap-path`, `dashboard-tycswap-path` and `doctor-tycswap-path`.
- `TYCSWAP_PLACEMENT_BROKER`, the helper tycswap asks a start's question through, lives
  as long: the login environment and the sessions wrapper name
  `~/.local/share/flakelab/questions/bin/flakelab-questions`, linked like tycswap
  (`placementHelper` in `nix/mcp-clients.nix`). The launcher and `.zshenv` replace a
  `flakelab-questions` store path with it, never another value, through one file that
  bash and zsh both source (`lib/placement-helper.sh`). The launcher does it before the
  model question and every `tycswap` call. Flake checks `sessions-questions-path` and
  `claude-start-launcher`.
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

- `agy.approvals` (needs `questions.enable`) adds a `PreToolUse` hook on MCP
  tool calls (`call_mcp_tool|mcp_.*`) to agy's flakelab plugin:
  `flakelab-questions --agy-tool` (`lib/questions.py`, `ToolHook`). agy hands
  it the call as JSON: `toolCall.name` and `toolCall.args` (`ServerName`,
  `ToolName`, `Arguments`); an eager tool is named `mcp_<server>_<tool>`.
- A call agy would prompt for becomes one inbox record with the whole
  arguments and **Allow once**/**Deny**. The answer is the decision:
  `auto_approve`, or `deny` with any other reply as its reason. Every other
  end answers `allow`, which leaves the call to agy's own rules and terminal
  prompt: a rule of `~/.gemini/antigravity-cli/settings.json` decides the
  call; the hook's parent agy runs in print mode, with
  `--dangerously-skip-permissions` or with `--settings`; the settings cannot be
  read; the call does not fit a record; the inbox is unreachable for 60 s or
  ended the record; 25 minutes passed.
- Measured on agy 1.5.29: `auto_approve` runs an MCP call that would prompt
  and honours configured rules. No decision and no `permissionOverrides`
  approves a shell command agy would ask for, so commands are for allow rules
  (`agy.permissions.allow`). A handler past its `timeout` falls back to agy's
  own policy; the hook's parent process is the agy that runs the call.
- Open: a grant given in agy's terminal for a conversation is not known to the
  hook, which asks again; agy shows no prompt while the hook waits.
- Suite `test-questions`; flake check `agy-approvals-hook`.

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
- A branch whose every commit was picked into the default branch's history
  (rebased or cherry-picked there) is a candidate with the reason
  `every commit picked into <default>`, unless the server still has it: under
  its name, or as the upstream it tracks, the default branch aside.
  `git cherry origin/<default> <branch>` marks each commit with `-`, and the
  tool also checks that each pick is exact: the same edit in another place gets
  the same mark and does not count, and a commit there counts for one commit
  of the branch. A merge commit or an empty commit in the branch keeps it out,
  and so does a checkout on it unless its remote branch is gone. A pick the
  default branch reverted later still counts.
- A branch listed under `branches` with the action `held` is not a candidate:
  its remote branch is gone, its request merged at another commit than its tip
  and that comparison does not vouch for it. Before deleting it by hand, read
  the commits `git cherry -v origin/<default> <branch>` marks with `+`: the
  default branch has no pick of them. `--only` refuses it.
- `gitcleaner` exits 0 when nothing is left in its selection and 1 when stale
  items or held-back branches are left. Under `--only` the selection is the named branches, so 0 says
  those went, not that the repository is clean.

## gitpublisher

- GitLab remotes only. For this GitHub repository use `git push` and
  `gh pr create` after the same local checks.
- It opens or updates a merge request and never merges. `--title` alone is the
  whole commit message; pass `--message-file FILE` for a body.
- A push runs once without a time limit over its hooks. After a failed push,
  inspect the remote branch before publishing again: a network failure can leave
  its outcome unknown.
