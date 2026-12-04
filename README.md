# flakelab

A complete developer environment as one Nix flake: shell, Kubernetes and cloud
tooling, native Docker, language runtimes, AI CLIs. It runs as a WSL distro on
[NixOS-WSL](https://github.com/nix-community/NixOS-WSL) (`wsl` target) or as a
Proxmox guest (`proxmox-vm` target), and one command applies it:
`flakelab update`.

The flake builds for `x86_64-linux` only. How the parts work together, with
diagrams: [ARCHITECTURE.md](ARCHITECTURE.md). What goes wrong and how to fix
it: [known-issues.md](known-issues.md). Rules for changes: [AGENTS.md](AGENTS.md).

## Set up a Windows machine

Once WSL is installed (`wsl --install --no-distribution`), from Windows
PowerShell:

```powershell
git clone https://github.com/tyclab/flakelab; cd flakelab; .\setup-wsl-nix.cmd provision -Shutdown
```

It asks four questions (Linux user, git name, git mail, profiles), writes your
private overlay next door (`..\flakelab-config`), imports the `flakelab` distro
and applies the overlay. No token or key is needed; steps that want one are
deferred and say so.

- The run updates WSL first and may shut it down: **every open WSL session on
  the machine ends**. `-SkipWslUpdate` keeps the installed WSL; without
  `-Shutdown` it asks before a shutdown.
- This checkout and the overlay must sit on a Windows drive
  (`C:\Users\<you>\git\`), not on `\\wsl$`. A `'` or `#` in the path is refused.
- Your answers land in `..\flakelab-config\files\config\user_data.yaml`, the
  schema of [files/config/user_data.example.yaml](files/config/user_data.example.yaml).
  Edit it, then `provision -Force` regenerates the overlay from it. Without
  `-Force` an existing overlay is never overwritten.

| Command            | Does                                                      |
| ------------------ | --------------------------------------------------------- |
| `status` (default) | reports overlay, config, key, secrets, distro and interop |
| `provision`        | the whole run on a fresh PC                               |
| `generate`         | writes the overlay from the config and stops              |
| `init`             | writes an overlay skeleton with placeholders              |
| `bootstrap`        | base image, import and the two switches                   |

Useful flags: `-Config <user_data.yaml>` for a second machine or an unattended
run, `-FlakeRef <dir>` for another overlay location, `-InstallDir <dir>` for
another disk, `-RestoreInstance <name>` to restore a backup written under
another distro name, `-DryRun` to print every step and change nothing.

After the first login:

```bash
flakelab doctor    # checks what the setup could not check unattended
flakelab clone     # needs GITLAB_TOKEN, see Secrets
```

Inside a distro, `flakelab provision status` shows the same status;
`flakelab provision provision` prints the PowerShell command to paste, because
it cannot restart the distro it runs in.

Without Windows, write the overlay on Linux or macOS and apply it on an
`x86_64-linux` NixOS box:

```bash
cp files/config/user_data.example.yaml ~/my-user_data.yaml   # fill it in
./files/scripts/nix-overlay-generate --out ~/git/flakelab-config --config ~/my-user_data.yaml
```

## Daily commands

`flakelab --help` lists every command, `flakelab <command> --help` its flags.

| Command               | Does                                                                                |
| --------------------- | ----------------------------------------------------------------------------------- |
| `flakelab update`     | rebuilds this box from the flake and your overlay                                   |
| `flakelab update-all` | the same, then clones and fetches your repositories                                 |
| `flakelab doctor`     | diagnoses this box and prints what to run next                                      |
| `flakelab backup`     | saves secrets, keys and tool config beside the overlay; `--restore` reads them back |
| `flakelab sessions`   | the running agent sessions: `--start`, `--attach`, `--save`, `--open`               |
| `flakelab web`        | the dashboard in a browser                                                          |
| `tycswap`             | switches agent logins without a logout                                              |

`flakelab update` refuses a checkout with local changes or conflicts and leaves
it untouched.

## Where configuration lives

Your values live in the private overlay, a small flake that calls
`flakelab.lib.mkSystem`. This repository holds placeholders only.
[nix/options.nix](nix/options.nix) is the list of every option with its type,
default and description. Read one with:

```bash
nix eval .#nixosConfigurations.default.options.flakelab.stateRoot.description
```

Two boxes built from one overlay need their own `boxName`: it names each box's
backup instance and shared state, so they never overwrite each other.

For a native Windows Herdr window backed by the WSL core, set
`flakelab.installHerdrCore = true` and `flakelab.installHerdrWindowsApp = true`
in the overlay, then run `flakelab update`. Open **Herdr Windows (flakelab)**
from Start. `installHerdrApp` separately keeps the WSLg frontend available.
`flakelab herdr-windows --dry-run` reports drift; omit `--dry-run` to sync.
Close the Windows window before updating or removing its executable. To remove the managed
copy, turn `installHerdrWindowsApp` off and run `flakelab update`; user files,
edited copies and layout choices stay. To bump the Windows release, change
`herdrWindows`'s version and archive hash in `flake.nix`; its check verifies the
fetch. The adjacent SVG is omitted to disable app self-update.

There is no `pip`: install Python tooling with `uv`. The system `python3` is
there for scripts and carries PyYAML only.

## Secrets

- Nothing secret lives in this repository or in the Nix store.
- Keys, `secrets.env` and the backup payload sit in `<overlay>-payload`,
  **beside the overlay and never in it**: every `nix` command copies the whole
  overlay into the world-readable store, and `.gitignore` does not stop that.
- The shell reads secrets from exactly one place. With `sopsSecretsFile` set in
  the overlay, sops-nix decrypts an age-encrypted file into
  `/run/secrets/flakelab-env` at activation. Without it, the shell reads
  `~/.config/flakelab/secrets.env`;
  [files/config/secrets.env.example](files/config/secrets.env.example) is a skeleton.
- Bitwarden: `bwu` unlocks on your terminal and keeps the session in
  `~/.config/flakelab/bw-session` (mode 600); `bwl` locks and removes it.

| Key                                            | Needed by                           |
| ---------------------------------------------- | ----------------------------------- |
| `GITLAB_TOKEN`                                 | `flakelab clone`                    |
| `GH_TOKEN`                                     | `gh`, GitHub checks and Nix fetches |
| `HASS_TOKEN`                                   | Home Assistant MCP                  |
| `PROXMOX_TOKEN_ID`, `PROXMOX_TOKEN_SECRET`     | Proxmox MCP                         |
| `GRAFANA_SERVICE_ACCOUNT_TOKEN`                | Grafana MCP                         |
| `NTFY_URL`, `NTFY_TOKEN`, `NOTIFY_WEBHOOK_URL` | `flakelab notify`                   |

## Shared state between machines

With `stateRoot` set in the overlay, `flakelab backup` also writes
machine-independent state (merged shell history, agent memories and, with
`stateTranscripts`, session transcripts) into a folder your sync client
replicates. Unset, nothing is shared.

- Everything written there is scanned with gitleaks first and held back on a
  finding; `flakelab backup --review-secrets` goes through the findings.
- The merged history is everything ever typed at a prompt. Read
  [the architecture section](ARCHITECTURE.md#shared-state-and-the-secret-gate)
  before turning it on.
- To continue an old session, bring it back with
  `flakelab backup --fetch-session <session-uuid>` and resume the local copy.
  Never resume a file inside the state root: its appends would pass the secret
  scan.

The related options (`stateSyncInterval`, `stateSyncthing`,
`claudeCleanupPeriodDays`, `codexCleanupPeriodDays`) describe themselves in
`nix/options.nix`.

## Proxmox VM

`nix build .#proxmoxImage` builds a generic seed image without personal values;
each tagged release publishes it. On the guest, write
`/etc/flakelab/bootstrap.env`, and the `flakelab-bootstrap` unit clones your
overlay and switches the box into it, once.

| Key                    | Default                                          |
| ---------------------- | ------------------------------------------------ |
| `OVERLAY_URL`          | required                                         |
| `OVERLAY_REF`          | `main`                                           |
| `OVERLAY_ATTR`         | `default`                                        |
| `BOOTSTRAP_USER`       | the overlay's user                               |
| `REPO_PATH`            | `~/git/flakelab-config`                          |
| `OVERLAY_SSH_IDENTITY` | the first SSH key of the overlay                 |
| `OVERLAY_KNOWN_HOSTS`  | unset: the host key is accepted on first contact |

Without a readable SSH identity the unit exits 75 and names the path it wants:
put the key there, then `systemctl start flakelab-bootstrap`. Exit 4 means the
switch worked but some units did not start; `journalctl -u flakelab-bootstrap`
names them. Afterwards the box rebuilds with `flakelab update`.

## Test and lint

```bash
make test          # the offline suites
nix flake check    # the same suites plus the Nix linters; what CI runs
```

The dev shell and hooks are in [CONTRIBUTING.md](CONTRIBUTING.md).

## Credits

Built on [NixOS-WSL](https://github.com/nix-community/NixOS-WSL),
[Home Manager](https://github.com/nix-community/home-manager) and
[nixpkgs](https://github.com/NixOS/nixpkgs). Maintained under
[tyclab](https://github.com/tyclab) as a reference, not a supported product:
issues and pull requests are welcome, without a response-time promise.
