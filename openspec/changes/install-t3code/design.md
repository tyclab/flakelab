# Design

## Context

Empirical inspection of upstream `pingdotgg/t3code` `v0.1.17` release artifacts proved critical
packaging facts:

1. `T3-Code-0.1.17-x64.zip` (236 MB) is the **macOS** application (`T3 Code (Beta).app/Contents/MacOS/`),
   NOT a Windows build.
2. `T3-Code-0.1.17-x64.exe` (438 MB) is the actual Windows x64 NSIS installer carrying an embedded
   7z payload (126 entries including `T3 Code (Beta).exe`, `app.asar`, `server.asar`,
   `resources/app-update.yml`, and `resources/wsl-runtime.tar.gz`, whose SHA-256 equals
   `t3-0.1.17-linux-x64.tar.gz`).
3. `t3-0.1.17-linux-x64.tar.gz` (200 MB, listed in `SHA256SUMS`) contains `t3`, `node_modules/`,
   `resource-monitor/`, `client/`, and `lib/libatomic.so.1`. `readelf` shows main interpreter
   `/lib64/ld-linux-x86-64.so.2`, `$ORIGIN/lib`, an unused musl `ffi-rs` addon
   (`libc.musl-x86_64.so.1`), and an optional transcription Vulkan lib (`libvulkan.so.1`).
4. Upstream `apps/desktop/src/app/DesktopConfig.ts:62` and `DesktopUpdates.ts:378-394,524-538`
   implement `T3CODE_DISABLE_AUTO_UPDATE=true`, while `docs/user/telemetry.md:11-13` distinguishes
   Windows desktop process env from WSL CLI env. A raw `.lnk` pointing directly at `T3 Code (Beta).exe`
   supplies no per-launch environment policy.
5. `flake.nix:343` evaluates `nix/options.nix` without `config`, so assertions MUST live in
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
  `T3CODE_TELEMETRY_ENABLED=false` in both `home.sessionVariables` and `programs.zsh.envExtra`
  (`nix/home/zsh.nix`).
- Keep `nix-t3code-windows` fast and memory-safe over WSL2 9P (streaming extraction, fast version +
  key-artifact digest `--dry-run`, zero 600 MB RAM buffering or full-tree 9P re-hashing on every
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
   format-aware extractor (`p7zip` / `7zz` — never magic byte offsets, never executing NSIS) to
   extract the x64 application payload into `$out/`. Build-time checks fail on unexpected layout and
   verify PE x64 header on `T3 Code (Beta).exe`, presence of `app.asar`/`server.asar`, matching
   version, and `resources/wsl-runtime.tar.gz` SHA-256 parity with `t3-${version}-linux-x64.tar.gz`.
   Require a disposable live Windows launch test before enabling in any private overlay.

2. **Linux runtime tree under `$out/libexec/t3code` with scoped `autoPatchelfHook`.**
   Preserve the full directory layout (`t3`, `node_modules/`, `resource-monitor/`, `client/`, `lib/`)
   under `$out/libexec/t3code` and expose `$out/bin/t3`. Exclude/remove non-target musl `.node`
   binaries and explicitly scope optional `libvulkan.so.1` so `autoPatchelfHook` succeeds cleanly
   without breaking optional features. Verify isolated-HOME `t3 --version`, loopback `t3 serve`
   readiness, and a real PTY command in `doInstallCheck` (mirroring upstream `smoke-cli-archive.ts`).

3. **Tracked Windows launcher wrapper for scoped telemetry & auto-update policy.**
   Rather than modifying global Windows user environment variables (which affect unrelated sessions)
   or pointing a raw `.lnk` directly at `T3 Code (Beta).exe` (which cannot set env vars),
   `nix-t3code-windows` writes a small manifest-tracked launcher script (e.g. headless VBScript /
   PowerShell or compiled shim / `.cmd` invoked via `conhost --headless` or equivalent clean no-flash
   launcher) inside `%LOCALAPPDATA%\Programs\t3code-flakelab\` that sets
   `T3CODE_TELEMETRY_ENABLED=false` (when `!t3codeTelemetry`) and `T3CODE_DISABLE_AUTO_UPDATE=true`
   in the child process before starting `T3 Code (Beta).exe`, and points `T3 Code (flakelab).lnk`
   at that launcher (with `T3 Code (Beta).exe,0` as the shortcut icon). Document that launching the
   bare `.exe` directly bypasses the wrapper env.

4. **Streaming sync + fast manifest drift detection + checkout safety.**
   Because the unpacked Electron tree is ~600+ MB across 126+ entries, `nix-t3code-windows` uses
   streaming file copy into a sibling staging dir with safe swap (never buffering whole files with
   `read_bytes()`), checks drift via pinned version + key artifact digests (`T3 Code (Beta).exe`,
   `app.asar`, `server.asar`, launcher wrapper, Start Menu shortcut) + relative file-list integrity
   so `flakelab doctor` completes in <1s over 9P. Pass an explicit `FLAKELAB_T3CODE_WINDOWS_CONFIGURED=1`
   sentinel from the Nix wrapper so running the script directly from an unconfigured git checkout
   never misinterprets an empty `FLAKELAB_T3CODE_WINDOWS_PACKAGE` as an uninstall command.

5. **Explicit check wiring & CI fetch transparency.**
   Pass `t3code` and `t3codeWindows` directly from `flake.nix` into `nix/checks.nix` (never bare
   `pkgs.t3code`). Note that `checks.t3code` + `checks.t3code-windows` fetch ~638 MB compressed
   total when built in CI (`nix flake check`) regardless of default system closure options; CI cache
   avoids repeated downloads across unchanged pins.

## Risks / Trade-offs

- **Upstream installer packaging changes:** If a future `t3code` release changes its NSIS payload
  structure or publishes a genuine Windows portable zip, the build-time layout/PE/hash check fails
  loudly rather than shipping broken files.
- **User-installed `~/.local/bin/t3` shadowing Nix `t3`:** `nix/home/packages.nix:110-111` puts
  `~/.local/bin` on PATH; `flakelab doctor` explicitly warns if `~/.local/bin/t3` shadows the
  managed Nix `t3`.
- **Two distinct WSL runtimes:** Windows `T3 Code (Beta).exe` stages its own `wsl-runtime.tar.gz`
  inside WSL (`DesktopBackendConfiguration.ts`) independently of the Nix-patched `/bin/t3` (falling
  back to distro Node 26 + `node-pty` if needed). Both must be tested on an actual WSL host before
  private enablement.
