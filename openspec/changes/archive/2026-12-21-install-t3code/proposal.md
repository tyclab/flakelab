# Proposal

## Why

The operator wants T3 Code (`pingdotgg/t3code`) installed declaratively both inside `flakelab`
(Linux/WSL `t3` CLI/server) and on Windows (native desktop Electron app), completely decoupled from
`flakelab sessions` (`tmux` remains the session host). `nixpkgs`'s current `t3code` package lags at
`v0.0.24` (which predates the built-in Antigravity provider), whereas upstream `v0.1.17` ships:

- `t3-0.1.17-linux-x64.tar.gz` (~200 MB, listed in `SHA256SUMS`) — standalone Linux x64 CLI/server
  runtime tree.
- `T3-Code-0.1.17-x64.exe` (~438 MB, listed in `latest.yml`) — the actual Windows x64 Electron
  installer containing an embedded 7z application payload (`T3 Code (Beta).exe`, `app.asar`,
  `server.asar`, `resources/app-update.yml`, `resources/wsl-runtime.tar.gz`). Note that
  `T3-Code-0.1.17-x64.zip` is the **macOS** application bundle, NOT Windows.

## What Changes

- Add three opt-in Nix options (all default `false`) in `nix/options.nix` (with module assertions
  placed in `nix/home/t3code.nix`, NOT `nix/options.nix` which is evaluated without `config`):
  - `flakelab.installT3Code`: installs the pinned upstream Linux x64 `t3` runtime tree (`0.1.17+`)
    under `$out/libexec/t3code` with `$out/bin/t3`, defaulting `T3CODE_TELEMETRY_ENABLED=false`
    across `home.sessionVariables` and `programs.zsh.envExtra`, both set from `nix/home/t3code.nix`.
  - `flakelab.installT3CodeWindowsApp`: (WSL target only, enforced by assertion in
    `nix/home/t3code.nix`) pins `T3-Code-<version>-x64.exe`, reproducibly extracts its validated
    embedded x64 7z application payload at Nix build time without executing NSIS, and wires
    `flakelab t3code-windows` to sync `%LOCALAPPDATA%\Programs\t3code-flakelab`, a tracked Start
    Menu entry (`T3 Code (flakelab).lnk`) that runs a tracked launcher (`t3code-flakelab.cmd`
    under `conhost.exe --headless`) setting `T3CODE_DISABLE_AUTO_UPDATE=true` and, unless telemetry
    is opted in, `T3CODE_TELEMETRY_ENABLED=false` before Electron starts, and a compact ownership
    manifest (`~/.local/state/flakelab/t3code-windows.json`).
  - `flakelab.t3codeTelemetry`: default `false` (off); `true` sets no variable, so upstream's
    default applies and a `DO_NOT_TRACK=1`, which T3 Code puts first, still turns it off.
- Wire `t3code` and `t3codeWindows` derivations explicitly into `flake.nix` overlay and
  `nix/checks.nix` (never resolving bare `pkgs.t3code` from `nixpkgs` `v0.0.24`), and wire all CLI
  and lifecycle entry points (`files/scripts/flakelab`, `files/scripts/flakelab-menu`,
  `files/scripts/nix-update`, `files/scripts/nix-doctor`, `nix/scripts.nix`, `nix/cli.nix`,
  `Makefile`, `test-flakelab-cli`, `test-nix-update`, `test-nix-doctor`, `test-nix-t3code-windows`).
- Enforce installation isolation: installing T3 Code leaves `flakelab sessions` (`tmux`), `claude`
  / `codex` / `agy` / `tycswap` wrappers, account stores, locks, and autostart untouched, never
  auto-starts `t3 serve` or the Windows app, and documents runtime behavior accurately.

## Capabilities

### New Capabilities

- `t3code-installation`: declarative pinned installation of T3 Code in Linux/WSL (`t3` CLI runtime)
  and on Windows (reproducibly extracted x64 desktop build via manifest-tracked sync and scoped
  launcher wrapper), decoupled from `flakelab sessions` and `tycswap`.

### Modified Capabilities

None.

## Impact

- Nix: `flake.nix`, `nix/options.nix`, `nix/scripts.nix`, `nix/cli.nix`, `nix/checks.nix`,
  `nix/home/{default.nix,t3code.nix}`.
- Scripts, tests, and docs: `files/scripts/nix-t3code-windows`,
  `files/scripts/t3code-windows-shortcut.ps1` (standalone, independent of Herdr),
  `files/scripts/test-nix-t3code-windows`, `files/scripts/{flakelab,flakelab-menu,nix-update,nix-doctor}`,
  `files/scripts/{test-flakelab-cli,test-nix-update,test-nix-doctor}`, `Makefile`, `README.md`
  (human setup stays in the root docs, per `AGENTS.md`).
- Note: touches shared CLI/router files (`files/scripts/flakelab`, `flakelab-menu`, `nix-update`,
  `nix-doctor`, `nix/cli.nix`, `nix/scripts.nix`); rebase cleanly against `remove-herdr` depending
  on merge order.
