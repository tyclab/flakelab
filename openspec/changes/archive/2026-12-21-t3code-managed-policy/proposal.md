# Proposal

## Why

T3 Code's telemetry and auto-update are off only through environment variables: the distro's
shells and the Windows Start menu launcher set them. Starting `T3 Code (Beta).exe` any other way
(a taskbar pin, a `t3code://` link, a restart) runs with upstream's defaults: product analytics
and relay traces on, auto-update on. T3 Code 0.1.17 reads an administrator's managed policy from
a fixed system path at every start, whoever starts it, and that policy can turn both off.

## What Changes

- One policy document, defined once in Nix: `schemaVersion 1`, `organization "flakelab"`,
  `limits.updates.mode "off"` always, and `limits.telemetry false` unless `t3codeTelemetry = true`.
- NixOS writes it to `/etc/t3code/policy.json` when `installT3Code` or `installT3CodeWindowsApp`
  is on. The second covers the Windows app's WSL backend: that server runs in the distro and reads
  the distro's policy, not the Windows one.
- `flakelab t3code-windows` keeps `C:\Program Files\T3Code\policy.json` equal to the document while
  `installT3CodeWindowsApp` is on and removes it (and its empty folder) when the app is turned off.
  It compares without elevation first and asks Windows for administrator rights (one UAC prompt)
  only when the file must change, only for a person at a terminal, and never with
  `FLAKELAB_NO_PROMPT=1` or in an agent's shell: there it reports the policy as drift and exits 1.
- The sync's ownership record holds the digest of the policy it wrote. A policy file flakelab did
  not write is never overwritten or removed; the run refuses with a message.
- A declined or failed prompt leaves the app sync complete, says so and exits 1, which
  `flakelab update` already turns into a warning; `--dry-run` and `flakelab doctor` report the
  policy's drift.
- The launcher and the shells' variables stay as they are.

## Capabilities

### New Capabilities

- none

### Modified Capabilities

- `t3code-installation`: telemetry and auto-update are also turned off through T3 Code's managed
  policy on Linux and on Windows, and the Windows sync manages that policy file with its own
  ownership and prompt rules.

## Impact

- `nix/t3code-policy.nix` (new, the document), `nix/configuration.nix` (`/etc/t3code/policy.json`),
  `nix/scripts.nix` (the wrapper passes the document), `nix/options.nix` (descriptions).
- `files/scripts/nix-t3code-windows`, new `files/scripts/t3code-windows-policy.ps1`,
  `files/scripts/test-nix-t3code-windows`, `nix/checks.nix` (`t3code-options`, the suite's PATH).
- `README.md`: the UAC prompt at the first install or a change.
- Out of scope: T3 Connect sign-in, user environment variables, the registry policy
  (`HKLM\SOFTWARE\Policies\T3Tools\T3Code`, which T3 Code refuses beside a policy file), other
  tools' telemetry.
