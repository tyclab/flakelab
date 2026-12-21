# Tasks

## 1. The policy document and the distro's copy

- [x] 1.1 Add `nix/t3code-policy.nix` (the document as one `pkgs.writeText`), install it as
      `/etc/t3code/policy.json` in `nix/configuration.nix` when `installT3Code` or
      `installT3CodeWindowsApp` is on, pass it to the `nix-t3code-windows` wrapper as
      `FLAKELAB_T3CODE_POLICY` ('' while the Windows app is off), and update the three options'
      descriptions in `nix/options.nix`; verify by evaluating `/etc/t3code/policy.json` for a system
      with `installT3Code = true`.
- [x] 1.2 Extend `checks.t3code-options`: no `/etc/t3code/policy.json` with both options off; the
      `/etc` file and the wrapper's `FLAKELAB_T3CODE_POLICY` are the same store path; the parsed
      document has only the schema's keys, `schemaVersion` 1, a non-blank `organization`,
      `updates.mode = "off"`, and `telemetry = false` exactly while `t3codeTelemetry` is off; verify
      with `nix build .#checks.x86_64-linux.t3code-options`.

## 2. The Windows policy in `flakelab t3code-windows`

- [x] 2.1 Add `files/scripts/t3code-windows-policy.ps1` (elevates itself once, then copies the
      staged file to the target or removes it and the empty folder) and run it from
      `nix-t3code-windows` through the same copy-to-`%LOCALAPPDATA%\Temp` helper as the shortcut
      script; verify the suite's `pwsh` case writes and removes in a temporary folder.
- [x] 2.2 In `nix-t3code-windows`, after a completed app step (or in a dry run): compare the
      policy file without rights, record `pending` then `sha256` around one elevated step, refuse a
      file flakelab did not write, remove only the recorded bytes when the app is off, keep the
      `policy` entry through the app step's record writes, and ask only under the `prompt_tty` rule;
      verify with the cases in 2.3.
- [x] 2.3 Extend `files/scripts/test-nix-t3code-windows` (stub PowerShell and `wslpath`, pty for
      runs that may prompt): install, unchanged (no prompt, also without a terminal as
      `flakelab update` from an agent runs it), changed telemetry document, declined prompt (app
      synced, exit 1, dry-run drift), foreign policy refused and left in place, matching foreign
      policy neither claimed nor removed, removal on turning the app off, `FLAKELAB_NO_PROMPT=1` and
      no terminal report drift without a prompt, the document never on a command line; add `pwsh` to
      the suite's check; verify with `zsh files/scripts/test-nix-t3code-windows` and
      `nix build .#checks.x86_64-linux.nix-t3code-windows`.
- [x] 2.4 Document in `README.md`, where the Windows sync is described, that the first install or
      a change of the policy asks for administrator rights once, and that a bare
      `T3 Code (Beta).exe` start now follows the policy; verify the paragraph against the code.

## 3. Checks before handover

- [x] 3.1 Run `make lint`, `nix fmt` with `git diff --exit-code`, `gitleaks dir openspec/` and
      `openspec validate t3code-managed-policy --strict`, all passing.

## Workflow follow-up

- Verify the change against its artifacts, archive it in the branch, and run
  `openspec validate --all --strict`.
