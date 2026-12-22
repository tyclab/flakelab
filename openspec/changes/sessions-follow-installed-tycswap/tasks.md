# Tasks

## 1. The launcher

- [x] 1.1 Tests first in the launcher's suite (`files/scripts/lib/test-claude-start.py`), one per scenario of "The start launcher runs the installed tycswap": an older fake tycswap first on PATH is not run, no tycswap on PATH still starts through the installed one, the model question's next-start read, and the not-installed case; the first three fail on the code before
- [x] 1.2 The launcher and its model picker run the rendered path; `nix/home/claude.nix` renders it; verify 1.1 passes, and that the rendered launcher of a configuration with tycswap names its store path and the one without names none (a check in `nix/checks.nix`)

## 2. The window's PATH

- [x] 2.1 Tests first: the sessions suite (`files/scripts/test-claude-sessions`) or a flake check, one per scenario of "A session window resolves tycswap through a folder that follows updates": the PATH a window gets, from a terminal, from a caller without tycswap on PATH and from one that names an older tycswap, an update while the session runs, and the not-installed case; the folder's link names the installed program
- [x] 2.2 The folder with its one link, rendered where the launcher folders are; the sessions wrapper's PATH names it where the store path stood; verify 2.1 passes and the wrapper's other pinned tools and their order are unchanged
- [ ] 2.3 The CHANGELOG entry, the docs that describe the launcher and the wrapper's PATH (`docs/agents/cli-development.md`, README or `remote-sessions.md` where they name it), and `known-issues.md` for sessions started before this change; verify with `make lint`

## 3. Verify

- [ ] 3.1 `nix fmt`, `make lint`, the offline suites of the touched scripts, the flake checks that cover the launcher and the sessions wrapper, `openspec validate --all --strict`
- [ ] 3.2 A reviewer who did not build reads the diff against each scenario; the pull request lists the findings and what became of each

## Workflow follow-up

- The pull request that lands the code archives this change.
