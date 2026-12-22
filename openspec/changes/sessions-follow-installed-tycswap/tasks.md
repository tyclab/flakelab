# Tasks

## 1. The launcher

- [x] 1.1 Tests first in the launcher's suite (`files/scripts/lib/test-claude-start.py`), one per scenario of "The start launcher runs the installed tycswap": an older fake tycswap first on PATH is not run, no tycswap on PATH still starts through the installed one, the model question's next-start read, and the not-installed case; the first three fail on the code before
- [x] 1.2 The launcher and its model picker run the rendered path; `nix/home/claude.nix` renders it; verify 1.1 passes, and that the rendered launcher of a configuration with tycswap names its store path and the one without names none (a check in `nix/checks.nix`)

## 2. The window's PATH

- [x] 2.1 Tests first: the sessions suite (`files/scripts/test-claude-sessions`) or a flake check, one per scenario of "A session window resolves tycswap through a folder that follows updates": the PATH a window gets, from a terminal, from a caller without tycswap on PATH and from one that names an older tycswap, an update while the session runs, and the not-installed case; the folder's link names the installed program
- [x] 2.2 The folder with its one link, rendered where the launcher folders are; the sessions wrapper's PATH names it where the store path stood; verify 2.1 passes and the wrapper's other pinned tools and their order are unchanged
- [x] 2.3 The CHANGELOG entry, the docs that describe the launcher and the wrapper's PATH (`docs/agents/cli-development.md`, README or `remote-sessions.md` where they name it), and `known-issues.md` for sessions started before this change; verify with `make lint`

## 3. Verify

- [x] 3.1 `nix fmt`, `make lint`, the offline suites of the touched scripts, the flake checks that cover the launcher and the sessions wrapper, `openspec validate --all --strict`
- [ ] 3.2 A reviewer who did not build reads the diff against each scenario; the pull request lists the findings and what became of each

## 4. After the review

- [x] 4.1 Test first in the launcher's suite for "The installed tycswap cannot be run"; then the launcher tests that a path was rendered, not that the file is there; verify the suite passes
- [ ] 4.2 Check first for "A new shell in a session from before an update" and its not-installed case, beside the check that holds the launcher's folder in `.zshenv`; then `.zshenv` puts the folder on PATH; verify the launcher's folder stays first
- [ ] 4.3 Check first for "An update while the dashboard runs": the dashboard's wrapper names the folder's entry and no store path of tycswap; then the wrapper; verify the dashboard's suite passes
- [ ] 4.4 Tests first in `files/scripts/test-nix-doctor`, one per scenario of "The doctor checks with the installed tycswap"; then the doctor's wrapper and the doctor; verify the suite passes
- [ ] 4.5 The case "A further window on a server with an older PATH" in the check `sessions-tycswap-path`
- [ ] 4.6 Proposal, design, CHANGELOG, `known-issues.md` and `docs/agents/cli-development.md` say what is built and what stays old (a shell that already runs, a shell that is not zsh, a dashboard and a server from before this change)
- [ ] 4.7 `nix fmt`, `make lint`, the suites and flake checks of what 4.1 to 4.5 touched, `openspec validate --all --strict`

## Workflow follow-up

- The pull request that lands the code archives this change.
