# Tasks

## 1. The launcher

- [x] 1.1 Tests first in the launcher's suite (`files/scripts/lib/test-claude-start.py`), one per scenario "A session from before an update", "A caller's own helper" and "No helper named": what the tycswap stand-in gets in `TYCSWAP_PLACEMENT_BROKER`; verify the first fails on the code before
- [x] 1.2 The launcher replaces a value that names a `flakelab-questions` in the store with the rendered folder entry and exports it; `nix/home/claude.nix` renders the entry's path, empty where tycswap or the questions are off; verify 1.1 passes and the suite's other tests pass unchanged

## 2. The folder and who names it

- [x] 2.1 Check first (a flake check beside `sessions-tycswap-path`), for "An update while a session runs" and "The helper is not installed": the folder's entry is rendered where tycswap and the questions are on and not otherwise; the login environment and the sessions command's wrapper name the entry and no store path of the helper; after the link moves, the entry is the newer helper; and for "A lane opened from such a session": a window's `claude`, started by the sessions command from an environment with an earlier helper in the store, gives the tycswap stand-in the folder's entry
- [x] 2.2 The folder with its one link, rendered where tycswap's folder is; `nix/home/packages.nix` and the wrapper in `nix/scripts.nix` name it; verify 2.1 passes
- [x] 2.3 The CHANGELOG entry (Fixed), `known-issues.md` beside "`tycswap` in an old session is an old version" (what stays old: `tycswap start` typed directly in a shell from before this change), and the docs that name the variable

## 3. Verify

- [x] 3.1 `nix fmt`, `make lint`, `files/scripts/test-claude-start`, the flake checks `claude-start-launcher`, `claude-start`, `sessions-tycswap-path`, `claude-sessions` and the new one, `openspec validate --all --strict`
- [ ] 3.2 A reviewer who did not build reads the diff against each scenario; the pull request lists the findings and what became of each

## 4. After verify and review

- [x] 4.1 Test first in the launcher's suite (`PickerTests`) for "The model question and a Mythos start": an earlier helper exported in the fixture shell, the answers `m` and `f`, the variable in every recorded call; show that it fails with the correction moved behind the Mythos start and with the correction skipped at the model question
- [x] 4.2 Check first for "A new shell in a session from before an update" and its two guards (another value, none) and for the not-installed case, beside the check that holds the tycswap folder in `.zshenv`; then `.zshenv` replaces the value; verify the check passes
- [x] 4.3 In `sessions-questions-path`, a window on a tmux server that already runs without the variable gets the folder's entry (the hand-on of the sessions command, which the check does not see today)
- [x] 4.4 CHANGELOG, `known-issues.md`, `docs/agents/cli-development.md`, proposal (Impact with `nix/mcp-clients.nix` and `docs/agents/cli-development.md`) and design say what is built and what stays old: a shell that already runs; a shell that is not zsh in a session or on a tmux or Codex server from before this change; a question tycswap asks from inside a Claude Code session that already runs
- [ ] 4.5 `nix fmt`, `make lint`, `files/scripts/test-claude-start`, the flake checks of what 4.1 to 4.3 touched, `openspec validate --all --strict`

## Workflow follow-up

- The pull request that lands the code archives this change.
