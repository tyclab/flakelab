# Tasks

## 1. Package Pinned Linux Runtime and Extracted Windows x64 Payload

- [x] 1.1 Add `t3code` derivation in `flake.nix` fetching `t3-<version>-linux-x64.tar.gz` (`0.1.17+` with verified SHA-256), preserving the full runtime tree under `$out/libexec/t3code` with `$out/bin/t3`, removing the two non-target musl `.node` addons and providing `vulkan-loader` for `libvulkan.so.1` so `autoPatchelfHook` leaves nothing unsatisfied, keeping `dontStrip` for the single-executable payload, and running isolated-HOME `doInstallCheck` (`t3 --version`, loopback `t3 serve` readiness, and a PTY test).
- [x] 1.2 Add `t3codeWindows` derivation in `flake.nix` fetching `T3-Code-<version>-x64.exe` by fixed SHA-256 and reproducibly extracting its embedded 7z x64 payload via a format-aware extractor (no NSIS execution, no magic byte offsets), validating PE x64 header on `T3 Code (Beta).exe`, presence of `app.asar`/`server.asar`, version, updater metadata, and `resources/wsl-runtime.tar.gz` SHA-256 parity with `t3-<version>-linux-x64.tar.gz`.
- [x] 1.3 Pass `t3code` and `t3codeWindows` explicitly via `t3codeOverlay` and check args (`flake.nix` -> `nix/checks.nix`) so `checks.t3code` and `checks.t3code-windows` verify the pinned derivations rather than `nixpkgs`'s `v0.0.24`.
- [x] 1.4 Declare `flakelab.installT3Code` (default `false`), `flakelab.installT3CodeWindowsApp` (default `false`), and `flakelab.t3codeTelemetry` (default `false`; `true` = explicit opt-in) in `nix/options.nix` (options only — zero `config` assertions in `nix/options.nix`).

## 2. Wire Home Manager, Shell Env, Windows Sync, and All CLI Entry Points

- [x] 2.1 Add `nix/home/t3code.nix` (imported in `nix/home/default.nix`) with the `target == "wsl"` assertion for `installT3CodeWindowsApp`, installing `pkgs.t3code` when `installT3Code = true`, setting `T3CODE_TELEMETRY_ENABLED=false` in `home.sessionVariables` when `!t3codeTelemetry` (honoring `DO_NOT_TRACK=1`), and `programs.zsh.envExtra` identically from the same module (`nix/home/zsh.nix` is not touched), without auto-starting `t3 serve`; `t3codeTelemetry = true` sets neither.
- [x] 2.2 Implement `files/scripts/nix-t3code-windows` and standalone `files/scripts/t3code-windows-shortcut.ps1`: streaming sync (no RAM buffering), tracked scoped launcher wrapper setting `T3CODE_TELEMETRY_ENABLED=false` (unless opted in) and `T3CODE_DISABLE_AUTO_UPDATE=true` before starting `T3 Code (Beta).exe`, fast `--dry-run` check of the package path and each file's recorded size and mtime, digests only for the launcher and shortcut (exit 1 on drift), explicit `FLAKELAB_T3CODE_WINDOWS_CONFIGURED` checkout guard, locked-file/unreachable-mount refusal retaining the manifest, and safe `true -> false` cleanup preserving user data and unowned files.
- [x] 2.3 Wire `flakelab t3code-windows` across ALL entry points: `nix/scripts.nix`, `nix/cli.nix`, `files/scripts/flakelab:47,72,98,121,136`, `files/scripts/flakelab-menu`, `files/scripts/nix-update` (post-switch sync + retry guidance), and `files/scripts/nix-doctor` (drift check when enabled + `~/.local/bin/t3` shadowing warning), with `test-nix-doctor` covering both.

## 3. Tests, Docs, and Live Windows Pre-Enablement Proof

- [x] 3.1 Add offline suite `files/scripts/test-nix-t3code-windows` (registered in `Makefile` and `nix/checks.nix`) covering: fresh install, idempotent `--dry-run`, version upgrade, changed shortcut, locked exe, missing drive, pre-existing unowned file, invalid path/symlink, interrupted or killed upgrade + retry, unconfigured checkout refusal, and `true -> false` uninstall + retry.
- [x] 3.2 Update `files/scripts/test-flakelab-cli`, `files/scripts/test-nix-update`, and `nix/checks.nix` (`checks.t3code-options`, at evaluation) to test: default (`false`) systems evaluate to the same derivation with both packages replaced by a throw, so neither is referenced; forced `proxmox-vm` eval rejects `installT3CodeWindowsApp = true`; enabled CLI-only, desktop-only, both, and `t3codeTelemetry = true` configs; and unchanged `claude`/`codex`/`agy`/`tycswap` wrappers.
- [x] 3.3 Document T3 Code setup, WSL distro selection, bare-exe launcher caveat, the first start's Windows PATH change, and installation vs runtime relationship with `tycswap` in `README.md` (human setup stays in the root docs, per `AGENTS.md`), perform a disposable Windows launch check proving extracted `T3 Code (Beta).exe` starts with telemetry and auto-update off and attempts no update (isolated: `APPDATA`, `USERPROFILE` and `T3CODE_HOME` in a temporary folder, the first-start marker pre-created so the Windows PATH is untouched); show that the WSL runtime it stages starts on NixOS (the same bytes, through nix-ld, from a login shell) — choosing the WSL backend in the app is a user setting and writes to the distro's `~/.t3`, so it stays out of the disposable test; and run `make lint`, `nix fmt`, `gitleaks dir openspec/`, and `openspec validate install-t3code --strict` (the full `nix flake check` runs in CI).

## Review round 2

- [x] R2.1 A fixed `<name>.flakelab-new` sibling was overwritten on install and removed on disable
      though the manifest never named it (reproduced with a file and a link at that name): each run
      stages under a random name its manifest records before the file exists, created exclusively.
- [x] R2.2 A link at the destination itself was written through (reproduced: launcher and shortcut
      replaced by links to a sentinel): the link check covers the file as well as its folders.
- [x] R2.3 Removal trusted size and mtime, and below 1 MiB a digest (reproduced: an edit with the
      same size and mtime was deleted): removal compares the digest for every file; the 1 MiB
      threshold is gone.
- [x] R2.4 Every planned write was recorded with `sha256: null` before the first byte, so an
      interrupted upgrade let a later disable delete an edit it never reached (reproduced with a
      linked folder): a write records its staging copy and the digest to come just before it, keeps
      the earlier record, and the package path is recorded only once all files hold its bytes.
- [x] R2.5 A missing AppData folder under a visible profile read as an empty tree, so a disable
      cleared the record and the shortcut came back (reproduced): all three folders must be
      directories.
- [x] R2.6 The manifest's `directories` were not checked (reproduced: an unrelated empty folder was
      removed): directories, like files and staging copies, must lie in the managed paths.
- [x] R2.7 An absent or unreadable package tree read as an empty package and removed the app
      (reproduced with both): the tree must read completely and hold `T3 Code (Beta).exe`, also in
      a dry run.
- [x] R2.8 Runs were not serialized (reproduced: a second run did not wait for a held lock): a lock
      beside the manifest makes a run wait and a dry run report the run in progress.
- [x] R2.9 Saved Windows folders always won (reproduced: a moved profile kept getting writes at the
      former place): a run with the option on reads them again and moves the copy when an AppData
      folder moved.
- [x] R2.10 The termination test read the PowerShell stub's record once the file existed, before it
      was complete (reproduced by a delay between create and write): the stub writes it whole by
      rename.
- R2.11 Not a code defect, a rollout step: an updater older than this change has no
  `flakelab t3code-windows` call, so the first switch to a generation with the app on must be
  followed by `flakelab t3code-windows` (or a second `flakelab update`).
- R2.12 Not a code defect, a plan limitation recorded in 3.3: the app choosing its WSL backend and
  opening a terminal in the distro is checked live at the overlay rollout, with the bare-exe launch
  that skips the launcher's settings (`README.md`).
