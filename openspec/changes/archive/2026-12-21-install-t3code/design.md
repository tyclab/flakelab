# Design

## Context

Empirical inspection of upstream `pingdotgg/t3code` `v0.1.17` release artifacts proved critical
packaging facts:

1. `T3-Code-0.1.17-x64.zip` (236 MB) is the **macOS** application (`T3 Code (Beta).app/Contents/MacOS/`),
   NOT a Windows build.
2. `T3-Code-0.1.17-x64.exe` (438 MB) is the actual Windows x64 NSIS installer carrying the 7z
   payload `$PLUGINSDIR/app-64.7z` (126 entries, 71 files, 944 MB unpacked, including
   `T3 Code (Beta).exe`, `app.asar`, `server.asar`, `resources/app-update.yml`, and
   `resources/wsl-runtime.tar.gz`, whose SHA-256 equals `t3-0.1.17-linux-x64.tar.gz`).
3. `t3-0.1.17-linux-x64.tar.gz` (200 MB, listed in `SHA256SUMS`) contains `t3`, `node_modules/`,
   `resource-monitor/`, `client/`, and `lib/libatomic.so.1`. `readelf` shows main interpreter
   `/lib64/ld-linux-x86-64.so.2`, `$ORIGIN/lib`, two unused musl addons (`ffi-rs-linux-x64-musl`,
   koffi `musl_x64`, needing `libc.musl-x86_64.so.1`), and a transcription Vulkan lib
   (`libvulkan.so.1`). `t3` is a Node single-executable application: its payload is an ELF note
   that stripping would remove.
4. Upstream `apps/desktop/src/app/DesktopConfig.ts:62` and `DesktopUpdates.ts:378-394,524-538`
   implement `T3CODE_DISABLE_AUTO_UPDATE=true`, while `docs/user/telemetry.md:11-13` distinguishes
   Windows desktop process env from WSL CLI env. A raw `.lnk` pointing directly at `T3 Code (Beta).exe`
   supplies no per-launch environment policy. The process environment wins over what the app reads
   from the Windows profile or a login shell.
5. At every start the desktop app writes `<T3CODE_HOME or %USERPROFILE%\.t3>\bin\t3.cmd`
   (`DesktopApp.ts`); at its first start it also adds that folder to the user's Windows PATH
   (`DesktopCliCommand.ts`); Settings → About → t3 command removes it. The marker
   `<T3CODE_HOME>\userdata\cli-command-first-launch` skips the PATH step. The app's WSL backend is a
   user choice (Settings → Sharing & access → WSL backend); it stages its own runtime in the distro's
   `~/.t3`. Upstream's own installers (`t3 install`, the app's t3 command in WSL) write
   `~/.local/bin/t3`.
6. `flake.nix:343` evaluates `nix/options.nix` without `config`, so assertions MUST live in
   `nix/home/t3code.nix` (matching `nix/home/tycswap.nix:40-48`), never `nix/options.nix`.
   `flake.nix:521-537` passes un-overlaid `pkgs` to `nix/checks.nix`, where `pkgs.t3code` resolves
   to `nixpkgs` `v0.0.24` — so `t3code` and `t3codeWindows` derivations MUST be passed explicitly
   into `nix/checks.nix`!

## Goals / Non-Goals

**Goals:**

- Pin and reproducibly package BOTH `t3code` (Linux x64 runtime tree) and `t3codeWindows` (extracted
  x64 payload from `T3-Code-<version>-x64.exe` without executing NSIS) in `flake.nix` at matching
  upstream `v0.1.17+` with explicit check inputs (`checks.t3code`, `checks.t3code-windows`).
- Enforce `T3CODE_TELEMETRY_ENABLED=false` (unless `t3codeTelemetry = true`) and
  `T3CODE_DISABLE_AUTO_UPDATE=true` on managed Windows launches via a tracked launcher wrapper, plus
  `T3CODE_TELEMETRY_ENABLED=false` in both `home.sessionVariables` and `programs.zsh.envExtra`,
  set from `nix/home/t3code.nix` as `claude.nix` and `tooling.nix` set theirs.
- Keep `nix-t3code-windows` fast and memory-safe over WSL2 9P (streaming copy, a `--dry-run` that
  reads no app file's contents, no 944 MB RAM buffering or full-tree re-hashing on every
  `flakelab doctor`).
- Wire all CLI, menu, update, and doctor entry points cleanly and guard unconfigured checkout runs
  from accidentally uninstalling.

**Non-Goals:**

- Replacing `flakelab sessions` (`tmux`) with T3 Code or promising runtime credential isolation
  against `tycswap` (T3 Code may invoke `claude` on PATH, which resolves to `flakelab`'s launcher;
  document runtime behavior accurately rather than making unproven runtime promises).
- Auto-starting `t3 serve` or `T3 Code (Beta).exe`, or overwriting T3 Code's user-owned WSL distro
  settings.

## Decisions

1. **Reproducible build-time payload extraction of `T3-Code-<version>-x64.exe`.**
   In `flake.nix`, `t3codeWindows` fetches `T3-Code-${version}-x64.exe` by fixed SHA-256 and uses a
   format-aware extractor (`7zz` — never magic byte offsets, never executing NSIS) to extract
   `$PLUGINSDIR/app-64.7z` and then its contents into `$out/`. Build-time checks fail on unexpected
   layout and verify PE32+ x64 header on `T3 Code (Beta).exe`, presence of `app.asar`/`server.asar`,
   `FileVersion` equal to the pin, `app-update.yml` naming `pingdotgg/t3code` on GitHub, and
   `resources/wsl-runtime.tar.gz` SHA-256 parity with `t3-${version}-linux-x64.tar.gz`. Both pins
   are the hex SHA-256 digests upstream publishes. Require a disposable live Windows launch test
   before enabling in any private overlay.

2. **Linux runtime tree under `$out/libexec/t3code` with scoped `autoPatchelfHook`.**
   Preserve the full directory layout (`t3`, `node_modules/`, `resource-monitor/`, `client/`, `lib/`)
   under `$out/libexec/t3code` and expose `$out/bin/t3`. Remove the two musl addons, provide
   `vulkan-loader` for `libvulkan.so.1`, and keep `dontStrip` for the single-executable payload, so
   `autoPatchelfHook` leaves no dependency unsatisfied. Verify isolated-HOME `t3 --version`, loopback
   `t3 serve` readiness, and a real PTY command (node-pty spawning a shell whose stdin and stdout are
   terminals, loaded into `t3 serve` with `NODE_OPTIONS=--require`) in `doInstallCheck`.

3. **Tracked Windows launcher wrapper for scoped telemetry & auto-update policy.**
   Rather than modifying global Windows user environment variables (which affect unrelated sessions)
   or pointing a raw `.lnk` directly at `T3 Code (Beta).exe` (which cannot set env vars),
   `nix-t3code-windows` writes the manifest-tracked `t3code-flakelab.cmd` inside
   `%LOCALAPPDATA%\Programs\t3code-flakelab\` that sets `T3CODE_DISABLE_AUTO_UPDATE=true` and, when
   `!t3codeTelemetry`, `T3CODE_TELEMETRY_ENABLED=false`, then `start`s `T3 Code (Beta).exe`.
   `T3 Code (flakelab).lnk` runs it as `conhost.exe --headless "<launcher>"` (as the tycswap tray
   does), so no console shows, with `T3 Code (Beta).exe,0` as its icon. Document that launching the
   bare `.exe` directly bypasses the launcher's environment.

4. **Streaming sync + fast manifest drift detection + checkout safety.**
   The unpacked Electron tree is 944 MB in 71 files; hashing `app.asar` and the executables alone
   would read about 535 MB over 9P on every `flakelab doctor`. So `nix-t3code-windows` records, per
   file it writes, the source digest and the written file's size and mtime. `--dry-run` compares the
   package store path and each file's size and mtime, and hashes only the small launcher and
   shortcut. Removal goes by digest: a file is removed only while it holds the bytes recorded for
   it, since an edit can keep size and mtime; that reads the files once, when the option is turned
   off or a release drops them. A real run hashes the new package only to skip files a release did
   not change. Each file is copied as a stream into a staging copy beside it, named at random per
   run (`<stem>.<16 hex>.flakelab-new<suffix>`) and created exclusively, then renamed over the path,
   the executable first. Before the copy the record names the staging copy and the digest of the
   bytes to come; after the rename it records the file. A killed run so leaves each path as it was
   or holding recorded bytes: the next run removes the recorded staging copy and owns the path only
   if it holds those bytes. A file that merely looks like a staging copy is never touched. The
   package path is recorded once every file holds its bytes. A link anywhere from the managed folder
   to the file, the file itself included, refuses the write or removal. The record's files, staging
   copies and directories must lie in the managed paths. All three Windows folders must be
   directories, and the package tree must read completely and hold the executable; otherwise the
   run stops unchanged, never reading either as empty. A lock beside the record serializes runs:
   a real run waits, a dry run reports the run in progress. With the option on, each run reads the
   Windows folders again; when an AppData folder moved, the copy at the recorded place is removed
   as when turned off, then written at the current one. A whole-tree staging swap was not used: it
   needs twice the space and a running app's locked executable stops it the same way. Before any
   change, the existing executable is opened for writing; a running app fails that, and the run
   stops untouched. Pass an explicit `FLAKELAB_T3CODE_WINDOWS_CONFIGURED=1` sentinel from the Nix
   wrapper so running the script directly from an unconfigured git checkout never misinterprets an
   empty `FLAKELAB_T3CODE_WINDOWS_PACKAGE` as an uninstall command.

5. **Explicit check wiring & CI fetch transparency.**
   Pass `t3code` and `t3codeWindows` directly from `flake.nix` into `nix/checks.nix` (never bare
   `pkgs.t3code`). Note that `checks.t3code` + `checks.t3code-windows` fetch ~638 MB compressed
   total when built in CI (`nix flake check`) regardless of default system closure options; CI cache
   avoids repeated downloads across unchanged pins.

## Risks / Trade-offs

- **A moved AppData folder whose former place is gone:** the copy there cannot be removed, so the
  sync stops, naming that folder, until it is reachable again.
- **Upstream installer packaging changes:** If a future `t3code` release changes its NSIS payload
  structure or publishes a genuine Windows portable zip, the build-time layout/PE/hash check fails
  loudly rather than shipping broken files.
- **User-installed `~/.local/bin/t3` shadowing Nix `t3`:** login shells append `~/.local/bin`
  (`nix/home/packages.nix:111`), but the `flakelab sessions` and doctor wrappers put it first
  (`nix/scripts.nix`). With `installT3Code`, `flakelab doctor` warns when `~/.local/bin/t3` exists.
- **Two distinct WSL runtimes:** Windows `T3 Code (Beta).exe` stages its own `wsl-runtime.tar.gz`
  in the distro's `~/.t3`, independently of the Nix-patched `t3`. It is an unpatched glibc binary;
  on NixOS it runs through nix-ld (`nix/configuration.nix`), started from a login shell as the app
  does.
- **First start changes the Windows PATH:** upstream behavior, documented in `README.md` with the
  setting that removes it. The disposable launch test pre-creates the marker so it does not.
- **Off is not offline:** with telemetry and auto-update off, the app still reaches its sign-in
  service (`clerk.t3.codes`) and the server fetches its model list from `raw.githubusercontent.com`
  (`ModelManifest.ts`). Neither is an update or telemetry; the launch test saw no update check and
  no telemetry batch.
