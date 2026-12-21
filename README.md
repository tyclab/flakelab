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

It asks five questions (Linux user, git name, git mail, profiles, extra repos),
writes your private overlay next door (`..\flakelab-config`), imports the
`flakelab` distro and applies the overlay. No token or key is needed; steps
that want one are deferred and say so.

- The run updates WSL first and may shut it down: **every open WSL session on
  the machine ends**. `-SkipWslUpdate` keeps the installed WSL; without
  `-Shutdown` it asks before a shutdown.
- This checkout and the overlay must sit on a Windows drive
  (`C:\Users\<you>\git\`), not on `\\wsl$`. A `'` or `#` in the path is refused.
- Your answers land in `..\flakelab-config-payload\user_data.yaml`, the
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

`flakelab update` pulls a clean checkout that is behind its remote. It refuses
to pull one with local changes and aborts a pull that conflicts, leaving the
tree as it was. A dirty checkout that needs no pull, or has no remote, is
rebuilt as it is, with a warning. This covers the overlay's checkout and the
flakelab checkout that a `path:` input names.

The update refreshes the `flakelab` input in the box’s `flake.lock`. An overlay
can also name a Git input `agent-plugins` with `ref=main` to refresh it in the
same call. An explicit `rev` keeps that input pinned. If the combined refresh
fails or Git falls back to a cached revision, the previous lock stays in place
and the switch stops. For private repositories, load the SSH key before updating.

An overlay can provide `/etc/flakelab/check-agent-plugins`. After the switch,
a failed `check-install` triggers a Home Manager retry if the unit did not run.
A failed `check-source` skips Claude refreshes and permission changes.
An unsuccessful repair or source check leaves the update degraded (exit 4).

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

For native Windows Herdr with a WSL core, put these settings directly in
`flakelab.lib.mkSystem { ... }` or inside `userData` if your overlay uses it.
The `flakelab.` option prefix applies only inside a NixOS module.

```nix
installHerdrCore = true;
installHerdrWindowsApp = true;
```

Remove the old `installHerdrApp` key from existing overlays, even if it was
set to `false`. Run `flakelab update` and open **Herdr Windows (flakelab)**
from Start. The update removes the old Linux desktop entry and checks for
a stale WSLg shortcut for this distro.

To run flakelab sessions in Herdr, add `sessionsBackend = "herdr";`.
The Windows app then starts Claude, Codex and, when `agy.enable` is set, agy
through `flakelab sessions --here`. Add other menu entries with
`herdrPrograms.aider = [ "aider" ];` for example. The session commands take
precedence over entries with the same names.

`flakelab herdr-windows --dry-run` reports drift. Omit `--dry-run` to sync.
Close the Windows app before replacing or removing its executable. To remove
the managed copy, turn `installHerdrWindowsApp` off and run `flakelab update`.
User files, edited copies and layout choices stay.

[T3 Code](https://github.com/pingdotgg/t3code) comes from the flake's pinned
release. Turn on either part, or both, the same way:

```nix
installT3Code = true;           # the t3 CLI in the distro
installT3CodeWindowsApp = true; # the Windows app (wsl target only)
```

After `flakelab update`, open **T3 Code (flakelab)** from Start. The entry
starts the app with auto-update off, and with telemetry off unless
`t3codeTelemetry = true`. Starting `T3 Code (Beta).exe` directly skips both
settings. The shells export `T3CODE_TELEMETRY_ENABLED=false` while telemetry is
off. `flakelab t3code-windows --dry-run` reports drift. Close the app before an
update replaces it. Turning `installT3CodeWindowsApp` off removes the files
flakelab wrote and keeps T3 Code's data.

The app runs its server on Windows. To work in this distro, pick it under
Settings → Sharing & access → WSL backend. The app then puts its own copy of
`t3` in `~/.t3` in the distro, separate from the flake's. At its first start the
app adds its `t3` command to your Windows PATH. Settings → About → t3 command
removes it. A `t3` that it, or `t3 install`, writes to `~/.local/bin` runs
instead of the flake's in `flakelab sessions` windows; `flakelab doctor` reports it.

T3 Code is separate from `flakelab sessions` and tycswap. Nothing starts
`t3 serve`, and no wrapper changes. A T3 Code server in this distro (`t3 serve`
or the app's WSL backend) runs the `claude` and `codex` on its PATH, flakelab's
launchers included. The app's own Windows server runs the Windows ones.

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

### Enrol a host in sops

Enrol the host before its overlay sets `sopsSecretsFile`: a host that cannot
decrypt the file fails its activation. Until then,
`nix shell nixpkgs#sops nixpkgs#age` brings both tools; the option puts them on
PATH. In the overlay:

1. Create the host's identity at `sopsAgeKeyFile` (default
   `/var/lib/sops-nix/key.txt`; an image-backed guest points it at a disk
   excluded from backups). It prints the host's recipient, `age1…`:

   ```sh
   sudo mkdir -p /var/lib/sops-nix
   sudo env PATH="$PATH" age-keygen -o /var/lib/sops-nix/key.txt
   ```

2. Add the recipient to `.sops.yaml` and run
   `sops updatekeys secrets/secrets.env`. The first host writes the rule and
   creates the file with `sops secrets/secrets.env` instead:

   ```yaml
   creation_rules:
     - path_regex: secrets/secrets\.env$
       age: age1…,age1…
   ```

3. The template `.gitignore` ignores every `secrets.env`: add
   `!secrets/secrets.env` to it, or the ciphertext is never committed and the
   flake does not see it.
4. Set `sopsSecretsFile = ./secrets/secrets.env;` and run `flakelab update`.

Rotation: `sops secrets/secrets.env` edits values; a recipient change is an
edit of `.sops.yaml` and `sops updatekeys secrets/secrets.env`. Both need a key
that can already decrypt the file (`SOPS_AGE_KEY_FILE`).

## Shared state between machines

With `stateRoot` set in the overlay, `flakelab backup` also writes
machine-independent state (merged shell history, agent memories and, with
`stateTranscripts`, session transcripts) into a folder your sync client
replicates. Unset, nothing is shared.

- History and transcripts are scanned with gitleaks first: a flagged history
  record stays local, a flagged transcript is copied redacted or held back.
  Memory files are not scanned. `flakelab backup --review-secrets` goes through
  the findings.
- The merged history is everything ever typed at a prompt. Read
  [the architecture section](ARCHITECTURE.md#shared-state-and-the-secret-gate)
  before turning it on.
- To continue an old Claude session, bring it back with
  `flakelab backup --fetch-session <session-uuid>` and resume the local copy.
  Never resume a file inside the state root: its appends would pass the secret
  scan.
- `--fetch-session` serves only sessions the state root still holds. Where a
  hub archives the state root (`stateSyncthing.trustedHub`), it prunes a
  session after an age its deployment sets and keeps a cold copy in the folder
  it archives to (`<uuid>.<sha8>.jsonl.gz`, its subagents beside it) until that
  copy expires. Unpack it to `~/.claude/projects/<slug>/<uuid>.jsonl`, then
  `claude --resume <uuid>`.
- An agy conversation's transcript goes to `<stateRoot>/agy/conversations/`
  and never comes back: agy resumes a conversation from its database, which
  stays on its box, so the copy is for reading.

The related options (`stateSyncInterval`, `stateSyncthing`,
`claudeCleanupPeriodDays`, `codexCleanupPeriodDays`, `agy.cleanupPeriodDays`)
describe themselves in
`nix/options.nix`.

## Proxmox VM

`nix build .#proxmoxImage` builds a generic seed image without personal values;
each tagged release publishes it. On the guest, write
`/etc/flakelab/bootstrap.env`, and the `flakelab-bootstrap` unit clones your
overlay and switches the box into it, once.

| Key                    | Default                                                                             |
| ---------------------- | ----------------------------------------------------------------------------------- |
| `OVERLAY_URL`          | required                                                                            |
| `OVERLAY_REF`          | `main`                                                                              |
| `OVERLAY_ATTR`         | `default`                                                                           |
| `BOOTSTRAP_USER`       | the seed's user (`youruser` in the generic image)                                   |
| `REPO_PATH`            | `~/git/flakelab-config`                                                             |
| `OVERLAY_SSH_IDENTITY` | `~/.ssh/` plus the seed's first `sshKeys` entry (`id_ed25519` in the generic image) |
| `OVERLAY_KNOWN_HOSTS`  | unset: the host key is accepted on first contact                                    |

Without a readable SSH identity the unit exits 75 and names the path it wants:
put the key there, then `systemctl start flakelab-bootstrap`. Exit 4 means the
switch worked but some units did not start; `journalctl -u flakelab-bootstrap`
names them. Afterwards the box rebuilds with `flakelab update`.

## Migrating from flakelab accounts

`flakelab accounts`, the switcher before tycswap, is gone. Nothing reads its
store at `~/.local/state/flakelab/accounts`, and `flakelab doctor` warns while
it is there. List the account each numbered directory holds:

```zsh
jq -r '.accounts | to_entries[] | "\(.key) \(.value.tool) \(.value.label)"' ~/.local/state/flakelab/accounts/accounts.json
```

Delete each directory whose account `tycswap list` or `tycswap codex list`
already shows: adding an account tycswap holds replaces its stored login with
the store's older one. Then move the rest into tycswap, one login at a time:

```zsh
store=~/.local/state/flakelab/accounts
failed=0
for d in "$store"/<->(N/); do
  t="$(mktemp -d)"; chmod 700 "$t"
  if [[ -f "$d/credentials.json" ]]; then            # a Claude Code login
    cp "$d/credentials.json" "$t/.credentials.json"
    jq '{oauthAccount: .oauthAccount, hasCompletedOnboarding: true}' "$d/identity.json" > "$t/.claude.json"
    CLAUDE_CONFIG_DIR="$t" tycswap add || { print -u2 -- "not migrated: $d"; failed=1 }
  elif [[ -f "$d/auth.json" ]]; then                  # a Codex login
    cp "$d/auth.json" "$t/auth.json"
    CODEX_HOME="$t" tycswap codex add || { print -u2 -- "not migrated: $d"; failed=1 }
  fi
  rm -rf "$t"
done
tycswap list; tycswap codex list
(( failed )) || rm -rf "$store"   # the store stays while any login is still to move
```

A Claude login whose token has died since shows `re-login needed` in
`tycswap list`; `tycswap login <n>` signs it in again. A payload written by an
earlier `flakelab backup` may still hold an `accounts/` directory; nothing
restores it, so delete it by hand.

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
