# Validation and CI

Read for this topic; paths below are relative to the repository root unless stated otherwise.

- Changing a script means running its offline suite. `make test` runs every
  offline suite except `test-provision-nix`; the Makefile's `test` target is the
  list of record. `nix flake check` is the full gate and what CI's `test` job runs.
- A new suite is added by hand to that list and to `nix/checks.nix`: nothing
  discovers it.
- The harnesses keep their `test-nix-*` names; they run the scripts by path, not
  by command name.
- `test-state-gate` runs the transcript gate against the real gitleaks, which
  `nix develop` provides; without it the suite fails unless
  `TEST_STATE_GATE_SKIP=1` is set.
- The flake checks copy the whole tree into the sandbox, so a suite may read the
  tracked templates and example config.
- The tycswap pin workflow's suite is `.github/scripts/test_tycswap_pin.py`;
  `make test` runs it. `FLAKELAB_TYCSWAP_PIN_LIVE=1` adds a run against real
  releases with network and nix.
- CI's other jobs are `lint` (`make lint && nix fmt && git diff --exit-code`)
  and `gitleaks`. Neither `make lint` nor `nix flake check` formats: run
  `make lint-nix` or `nix fmt` before pushing a `.nix` change.
- Run `make install-hooks` once per clone, inside `nix develop`.
- Flake outputs and checks exist for `x86_64-linux` only.
- The pin workflow opens its pull request with the `tyclab-release` App's
  token, so CI runs on it as on any pull request. `ci.yml` has no
  `workflow_dispatch` trigger on purpose: checks from such a run do not unblock
  a pull request.
