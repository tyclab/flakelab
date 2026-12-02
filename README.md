# Herdr Lab

An independent flakelab copy for developing and evaluating the Herdr agent
workspace. The lab runs its own Herdr core, desktop profile and saved-session
directory. It uses the installed Claude and Codex clients and their existing
logins.

```bash
nix run .                         # open the lab desktop
nix run . -- shell                # interactive shell with lab agent launches
nix run . -- sessions --json      # list the lab's sessions
nix run . -- terminal SESSION     # attach here, or open a Windows Terminal tab
```

In the lab shell, `codex` and `claude` start a Herdr-hosted conversation and
attach the calling terminal. `flakelab sessions` manages those conversations.
The desktop's Agent Columns layout includes the lead list and helper panel.
The graph button opens the selected lead's conversation graph.

The default instance lives in `~/.local/state/herdr-lab`. Pass
`--root /path/to/instance` before the command to use another instance. The core
keeps sessions alive when a view closes. Restoring a conversation with queued
Codex work waits for Enter or `flakelab sessions --release SESSION` in a lab
shell. `nix run . -- open SESSION` focuses its desktop view.

The source retains flakelab's environment modules and upstream history. The
environment documentation below describes those inherited modules. The lab
entrypoint is `nix run .`.

## Inherited flakelab environment

A complete developer environment, not a distro image: zsh/Oh My Zsh,
Kubernetes tooling, native Docker, cloud CLIs, language runtimes, AI CLIs and
dev utilities, applied with a single `flakelab update`. Two targets share this
one flake — `wsl`, a distro on top of
[NixOS-WSL](https://github.com/nix-community/NixOS-WSL) with the Windows-side
provisioning that stands a machine up from nothing, and `proxmox-vm`, a
Proxmox guest built from a seed image and bootstrapped in place.

Both targets need WSL >= 2.5.7 (native systemd) or an equivalent
`x86_64-linux` host — the flake builds for **`x86_64-linux` only**:
`nixosConfigurations.default`, `nixosConfigurations.proxmox-vm`, `.#wslImage`,
`.#proxmoxImage`, the dev shell and every `nix flake check` output are declared
for that system and no other, so an `aarch64` Windows box or an Apple Silicon
host cannot build or run this system.
Design and internals: [`ARCHITECTURE.md`](ARCHITECTURE.md).
Driving a Windows browser from inside WSL (Chrome DevTools across the WSL2 NAT):
[`browser-debugging-from-wsl.md`](browser-debugging-from-wsl.md).

> Run `flakelab build-distro` and `flakelab test-provision` in a disposable
> session: they create and stop distros. WSL 3.0.3 keeps sibling interop through
> that (verified 2026-10-25); older releases wiped it, see
> [known-issues.md](known-issues.md).

## Process

Repository rules: [AGENTS.md](AGENTS.md).

```mermaid
flowchart LR
  Template[Shareable flakelab modules] --> Overlay[Private overlay and userData]
  Overlay --> Check[Offline tests and flake checks]
  Check --> Build[NixOS system build]
  Build --> Switch[Explicit flakelab update]
  Switch --> System[WSL or Proxmox VM]
  System --> CLI[flakelab command router]
  CLI --> Wrappers[Per-command wrappers and pinned tools]
```

## Architecture at a glance

Two repos: a private overlay flake supplies the **data** (plus optional extra
modules); this repo holds the machinery and no personal values. Everything
flows through the typed `options.flakelab.*` schema — a typo aborts evaluation,
defaults are neutral — into per-concern modules, from which the same
configuration builds a WSL tarball or a Proxmox seed image, picked by
`target`. Secrets arrive at runtime from a vault, never entering repo or store.

```mermaid
flowchart LR
    subgraph priv["flakelab-config — private overlay"]
        UD["userData { … }<br/>+ modules / homeModules"]
        SEC["sops render / secrets.env<br/>sourced at shell start,<br/>never in repo or store"]
    end
    subgraph pub["flakelab — this repo"]
        MK["lib.mkSystem"] --> PROF["profiles/merge.nix"]
        PROF --> OPT["options.flakelab.*<br/>typed schema"]
        OPT --> SYS["configuration.nix + nix/targets/<br/>system layer"]
        OPT --> HOME["nix/home/*<br/>one module per concern"]
        OPT --> SCR["scripts"]
    end
    UD --> MK
    SEC -.-> HOME
    SYS --> IMG[".#wslImage"]
    HOME --> IMG
    SCR --> IMG
    SYS --> VMIMG[".#proxmoxImage<br/>seed"]
```

Not drawn: `nix flake check` (the offline suites plus statix/deadnix) and
`devShells.default` guard every change with the same pinned tooling.

## Bootstrap

**Must** — from a **Windows** PowerShell, once WSL itself is installed
(`wsl --install --no-distribution`, once per machine, may reboot):

```powershell
git clone https://github.com/tyclab/flakelab; cd flakelab; .\setup-wsl-nix.cmd provision -Shutdown
```

Four questions (Linux user, git name, git mail, which profiles), then it
generates the private overlay next door (`..\flakelab-config`), downloads the
base image, imports the `flakelab` distro, applies the overlay twice and prints
`wsl -d flakelab`. **No token, key or secret is needed** — the steps that want
one defer and say so. `-Shutdown` pre-answers the `wsl --shutdown` the run
offers if its interop check fails after a rebuild; leave the flag off to be asked
instead. The run starts with `wsl --update` (`-SkipWslUpdate` skips it), which
restarts WSL when it installs a new version. A shutdown or that restart kills
every WSL session on the machine; an unattended run updates only with
`-Shutdown`, and from a non-elevated console the install waits on a UAC
prompt. The answers land in
`..\flakelab-config\files\config\user_data.yaml` — the same schema as
[`files/config/user_data.example.yaml`](files/config/user_data.example.yaml),
so everything optional (locale, aliases, env vars, MCP servers, plugins, extra
repos) is added there, then `provision -Force` regenerates the flake from it.

**Optional** — same command, add what applies:

| Flag                                       | When                                                                                                                                                           |
| ------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-Config <user_data.yaml>`                 | You already have a config (second machine, unattended runs): skips the questions. Required when there is no console to ask in.                                 |
| `-FlakeRef <dir>`                          | Put the overlay somewhere other than `..\flakelab-config` (a scratch dir for a test run, a synced folder).                                                     |
| `-DistroName <name>` / `-InstallDir <dir>` | Distro name and vhdx location (defaults `flakelab`, `%LOCALAPPDATA%\WSL\<name>`). `-InstallDir D:\wsl\flakelab` when C: is tight.                              |
| `-Tarball <nixos.wsl>` / `-ImageUrl <url>` | Reuse a downloaded base image, or pin / mirror the release (air-gapped).                                                                                       |
| `-SshPassphrase <pw>`                      | Load the key under `<overlay>-payload\shared\ssh\keys` into the distro's ssh-agent unattended, so the SSH-dependent activation steps run instead of deferring. |
| `-RestoreInstance <name>`                  | Restore a `flakelab backup` payload written under another distro's name (migrating a box called `NixOS` into `flakelab`).                                      |
| `-SkipCloneRepos` / `-SkipSecondSwitch`    | Faster iteration when debugging provisioning; both steps are idempotent and run later anyway.                                                                  |
| `-SkipWslUpdate`                           | Keep the installed WSL; otherwise `bootstrap`/`provision` run `wsl --update` first, and an install restarts WSL (ends every session).                          |
| `-Force`                                   | Regenerate the overlay flake from the config (a hand-edited flake is otherwise kept).                                                                          |
| `-DryRun`                                  | Print every step, touch nothing.                                                                                                                               |

`setup-wsl-nix.cmd` is the entry point: it supplies the execution-policy
boilerplate a bare `.\setup-wsl-nix.ps1` call trips over, passes arguments
straight through, and double-clicked with no arguments offers a
status / dry-run / provision menu with a warning gate before the real run.

**The config is small.** Four things are required — `user`, `gitfullname`,
`gitmail`, and at least one of `profiles:` (entries of [`profiles/`](profiles)),
`gitlab_groups:` or `repos:`; a config that resolves to none of the three is
refused, because it would build green and leave the box with no profile
packages and an empty `~/git`. A GitHub-only adopter names their clones under
`repos:` and needs neither of the other two — the questions cover that with
their last, optional prompt.

Without a console, `-Config` or an existing `..\flakelab-config` — `provision`,
`bootstrap` and `generate` **refuse**: this repo's own values are placeholders
(`youruser`, no keys, no MCP servers, no plugins), and a distro built from them
is not a usable box. Only `status` still reports that fallback. Declining the
interop heal right after the first switch stops the run — nothing has been
seeded yet, and re-running `provision` resumes from there with the import
skipped.

| Command     | Action                                                                                                                                                     |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `status`    | **default** — overlay / config / key / secrets / distro / interop                                                                                          |
| `provision` | the fresh-PC run: generate the overlay, `bootstrap`, restore (`-RestoreInstance <name>` restores a backup instance saved under another distro name), clone |
| `generate`  | write the overlay flake from the config and STOP (inspect / `nix eval`)                                                                                    |
| `init`      | overlay skeleton with PLACEHOLDERS, for writing the flake by hand                                                                                          |
| `bootstrap` | base image, import, and the two `nixos-rebuild switch` runs                                                                                                |

The generated overlay flake is the profile from then on: `provision` never
overwrites an existing one, so hand-edits survive. `-Force` regenerates it from
the config; `generate` writes it and stops, for a look (or a `nix eval`) before
anything is imported. Either leaves the overlay as a git repository — one
commit, no remote — so hand-edits and `-Force` regenerations are diffs to
review, never commits made for you. An overlay from before that, a plain
directory, gets the same one commit from the next `flakelab update`. Every
writer keeps a `.gitignore` that is already there, so the first commit is
measured against the shipped template first: if it would carry anything the
template keeps out of git - the key, `secrets.env`, the backup payload - the
paths are named and no repository is made. The sops ciphertext you re-include
with `!secrets/secrets.env` is the exception, as long as it is ciphertext
throughout. `overlay_url` in the config names its
remote: it is added as `origin` and the clone sweep excludes the repository it
names instead of guessing from the folder name. The push is yours to do;
`flakelab update` checks drift only once there is a remote, and `flakelab
doctor` points out an origin that was never pushed to. An overlay that is to
stay a plain directory - a folder-synced one, say - is updated with
`FLAKELAB_STALE_OK=1`, which rebuilds it as it is.

A `provision` applies the overlay **twice** — the SSH-dependent steps need a
user that only the first switch creates. The second switch runs **only if a
private key was in the overlay and went into the ssh-agent**; on the keyless run
this README recommends there is nothing to load, so it is skipped and the
SSH-dependent steps stay deferred until a later `flakelab update`. See
[`ARCHITECTURE.md`](ARCHITECTURE.md#why-two-switches).

**Both this checkout and the overlay must sit on a Windows drive** —
`C:\Users\<WindowsUser>\git\`, not WSL's own filesystem reached through `\\wsl$`.
Every path handed to the distro is converted by stripping the drive letter, so a
UNC path has nothing to convert and the run fails. A space in the path is
percent-encoded into the flake URLs and quoted into the key and secrets seeding
commands (`C:\Users\First Last\git\`); a single quote or a `#` in a folder
name is refused outright — nothing can quote the first across the `wsl.exe`
boundary, and the second is the flake-ref fragment delimiter, so `--flake
<path>#default` would be cut at it.

What is still manual: installing WSL; filling in the config; placing a private
SSH key in `<overlay>-payload\shared\ssh\keys\` and populating
`secrets.env` (see [Secrets](#secrets)) if you want the steps that need them —
before a distro exists, that file is the Windows-side
`<overlay>-payload\shared\secrets\secrets.env`, which is the one
`provision` reads and writes; and any `flakelab.*` option the config schema has
no counterpart for — the AI-CLI and plugin options among them — which keep the
default their option declares in [`nix/options.nix`](nix/options.nix) until the
generated flake is edited.

After the first login:

```powershell
wsl -d flakelab
flakelab doctor                  # verify what activation cannot check unattended
flakelab clone                   # needs GITLAB_TOKEN (see Secrets)
```

### Already inside a distro

`flakelab provision` drives the read-only half of the same script over interop:

```bash
flakelab provision status                 # read-only, runs in the foreground
flakelab provision provision -- -DryRun   # rehearsal, also foreground
flakelab provision provision              # prints the PowerShell command to paste
```

The doubled word is not a typo — the second word is the `setup-wsl-nix.ps1`
command passed through. It refuses to run `provision` or `bootstrap` from inside
the distro they restart, and prints the command to paste instead.

### No Windows? Generate the overlay on Linux or macOS

The overlay is the one artefact an adopter needs before anything else, and
`files/scripts/nix-overlay-generate` writes it with no PowerShell, no WSL and no
distro. It is a **zsh** script — zsh is the only prerequisite for generating,
and `nix` is needed for the `nix flake metadata` check below and for anything
that applies the result:

```bash
git clone https://github.com/tyclab/flakelab && cd flakelab
cp files/config/user_data.example.yaml ~/my-user_data.yaml   # then fill it in
./files/scripts/nix-overlay-generate --out ~/git/flakelab-config \
  --config ~/my-user_data.yaml
nix flake metadata ~/git/flakelab-config                     # it locks as written
```

It reads the schema `provision -Config` reads and refuses what it refuses,
with one exception: `provision -Config` writes `wsl` overlays only and refuses
any other `target:`, where this also writes a `proxmox-vm` one. It splits
secrets the same way (the tokens are dropped, not written; only an empty
mode-600 git-ignored `secrets.env` stub is created) and warns about the same
things the overlay has no field for: an unmapped key that holds a value or an
entry field, a key in a shape the generator does not read, a line outside the
flat YAML it parses are each named (a line by number, never by value) and
dropped, and each needs a hand-written
overlay entry if the box still wants it. Run **from a checkout** and
`--flakelab-ref` defaults to `path:` that checkout, which is why the lock above
works offline — as `flakelab overlay-gen` from PATH it is required instead
([`ARCHITECTURE.md`](ARCHITECTURE.md#options-and-the-overlay) says why).

It does not provision: applying a `wsl`-target overlay is
`setup-wsl-nix.ps1 provision` from Windows, or
`sudo nixos-rebuild switch --flake <overlay>#default` inside a distro that
already runs NixOS-WSL; a `proxmox-vm`-target overlay applies via
`flakelab-bootstrap` on a `.#proxmoxImage` seed instead (below). macOS is a
place to **generate** from, not to run this system: the flake's outputs are
`x86_64-linux` only (above), so the overlay written on a Mac is applied on an
`x86_64-linux` NixOS box — WSL2 or a Proxmox guest.

## Daily commands

Everything is a subcommand of the one `flakelab` binary; `flakelab --help` lists
them all, and the table has the daily ones.

| Command                   | Action                                                                       |
| ------------------------- | ---------------------------------------------------------------------------- |
| `flakelab update`         | `sudo nixos-rebuild switch --flake path:<repoPath>#<flakeAttr>`              |
| `flakelab update-all`     | rebuild + clone                                                              |
| `flakelab clone`          | clone / fetch GitLab group, GitHub owner and extra repos                     |
| `flakelab doctor`         | diagnose a provisioned distro                                                |
| `flakelab backup`         | payload + optional shared state root                                         |
| `flakelab sessions`       | running agents in tmux or Herdr; `--start`, `--attach`, `--close`            |
| `tycswap`                 | the account switcher: stored logins per agent CLI; a switch without a logout |
| `flakelab notify`         | a push (ntfy, a JSON webhook) when a session waits on you; the hooks call it |
| `flakelab web`            | the dashboard in a browser: tycswap logins, sessions, switch, start          |
| `flakelab mcp`            | MCP accounts shared by Claude and Codex (`mcp.md`)                           |
| `flakelab overlay-gen`    | write the private overlay from a config                                      |
| `flakelab test-provision` | throwaway-distro smoke test                                                  |

`update` / `update-all` are commands, not aliases: they gate the rebuild on a
pre-flight's exit status. The checkout is fetched (`--all --prune`); a clean
one behind its remote is pulled (`--rebase`), a dirty or conflicting one is
refused with the tree untouched, and an unverifiable one is refused without a
terminal (`FLAKELAB_STALE_OK=1` rebuilds it as it is, per invocation). A
checkout behind the default branch warns and, at a terminal, offers a rebase.
An overlay with no remote has nothing to be behind: one line says the check
was skipped and the switch runs. One that is not a git checkout is made a
repository first, as described under the overlay above.

They also re-lock a **`path:`** flakelab input before the switch, saying so in
one line. An overlay generated from a checkout points at it with `path:`, which
is mutable while its `flake.lock` entry is not — so without the re-lock every
`git pull` in the flakelab checkout leaves the rebuild evaluating the previously
locked snapshot, successfully and silently. A `github:` or `git+` input is left
alone: that pin is deliberate. A lock the caller cannot write — root's, left by a
switch that had to lock — is taken back first and again after the switch, pins
unchanged; if it cannot be, a `path:` re-lock that fails on it refuses the switch
and names the `chown`.
A re-lock never pulls the checkout: `flakelab doctor` warns when a local
flakelab checkout is dirty, behind its tracking ref as last fetched, or gone,
and says nothing about a clean one.

Activation ends in a health check, and `flakelab doctor` covers what it cannot
assert from a non-interactive context; which failures are fatal and which are
only deferred is in
[`ARCHITECTURE.md`](ARCHITECTURE.md#activation-and-the-health-check). Override a
failing check with `touch ~/.local/state/flakelab/skip-healthcheck`.

`gitchecker`, `gitcleaner` and `gitpublisher` are **not** subcommands — they stay
standalone. AI CLIs: `c`/`cc` (Claude Code: base / full-trust) and `codex`
(Codex, no alias).

Codex uses native permission profiles, automatic review and exact MCP tool
grants when `codexAutoReview` is enabled. Setup and verification:
[`CODEX-PERMISSIONS.md`](CODEX-PERMISSIONS.md).

`flakelab clone` enumerates `gitlabGroups` through `glab`. GitHub discovery is
opt-in per device: set `cloneGithub = true;` in its overlay and optionally
`githubOwners = [ "your-organization" ];`. Empty owners means repositories
owned by the authenticated account or its organizations. `gh` uses its existing
login or `GH_TOKEN`/`GITHUB_TOKEN`; no token is stored in the flake. All pages are
read before cloning, archived/disabled/empty repositories are skipped, and
`cloneExclude` applies to both forges. Checkouts use `~/git/<owner>/<repo>`;
choose owners without namespace collisions with your GitLab groups. Individual
repositories on any forge can still be listed under `repos`.

The sweep also updates existing clones under `~/git`, including hand clones and
second copies outside those discovery destinations. `cloneExclude` prevents
creation through discovery; a copy already on disk is still updated. Every
remote is fetched and the usual dirty, detached and history guards apply before
rebasing. Linked worktrees and nested repositories inside a clone are not swept
separately. The live overlay at `repoPath` remains managed by `flakelab update`.
Clones without an origin or with a mismatched discovery destination are reported.

`laneCleanupRoot = "/home/<user>/git/worktrees/lanes";` names a folder whose
subfolders are disposable work areas (lanes), each holding the clones, linked
worktrees, build output and notes of one piece of agent work. The daily
`flakelab-lane-cleanup` timer deletes a lane once nothing in it outside its git
directories changed for `laneCleanupPeriodDays` days (14 by default), no
process uses it (checked again just before it is moved), and its git work is
clean and pushed: no uncommitted or untracked change, no stash, a remote, every
branch and detached HEAD in a remote-tracking ref (a tag goes with the lane, so
it does not count), and no linked worktree outside the lane. A linked
worktree of a repository elsewhere goes once it is clean, pushed and unlocked,
and that repository forgets it. Every doubt keeps the lane.
`journalctl --user -u flakelab-lane-cleanup` lists each lane kept with its
reason and each one deleted with what it lost (git-ignored paths, files outside
any repository).
`zsh files/scripts/lane-cleanup --dry-run --root <dir> --days 14` prints the
same lines and deletes nothing. A bare clone without
remote-tracking refs (`git clone --bare`, `--mirror`) reads as unpushed and
keeps its lane. Unset (the default), nothing is scheduled.

## Where configuration lives

`nix/users/default.nix` in this repo holds **placeholders**, and the supported
way to set your values is the private overlay flake — a small flake that calls
`flakelab.lib.mkSystem` with your data. Flakes only evaluate git-tracked files,
so a git-ignored config would be invisible to `nixos-rebuild`; the overlay keeps
real values out of a public fork instead. Scaffold it, do not write it by hand:

```powershell
.\setup-wsl-nix.ps1 init -FlakeRef ..\flakelab-config    # skeleton, placeholders
```

```bash
nix flake new -t github:tyclab/flakelab#overlay flakelab-config
./files/scripts/nix-overlay-generate --out ../flakelab-config \
  --config ~/my-user_data.yaml                           # filled in from a config
```

All three produce the same two files, but only `.gitignore` is copied from
`templates/overlay/` verbatim. `flake.nix` is **generated** whenever a config is
given; `init` and a bare `nix flake new` emit the template's placeholder text
instead, for hand-editing. `init` and `nix-overlay-generate` also create the
key directory `<overlay>-payload/shared/ssh/keys/` beside it and point the `flakelab` input at this
checkout; `nix flake new` leaves that input on the
public coordinate, which you edit (one marked line) or override with
`--override-input flakelab path:/path/to/flakelab`. Then point `repoPath` at the
overlay and rebuild with `flakelab update`.

[`nix/options.nix`](nix/options.nix) is the schema of record — every option, its
type, default and description. Read one with:

```bash
nix eval .#nixosConfigurations.default.options.flakelab.stateRoot.description
```

One of them is per box rather than per person: `hostName` sets the distro's
`networking.hostName` and defaults to `flakelab`, so a box registered under
another name overrides it there. An existing box therefore flips from `nixos`
to `flakelab` at its next `flakelab update`, effective at the next distro
restart; set `hostName = "nixos"` in the overlay to keep the name it has. A
second box built from the same overlay that keeps the shared hostname sets
`boxName` in its own `nixosConfigurations.<box>` instead: that name, not the
hostname, is what the box writes into the state the boxes share — its backup
payload instance under `instances/`, its slug manifest in the state root and
the gate ledger's `host` — so two boxes never overwrite one instance or answer
for each other. The box's next `flakelab backup` starts a fresh instance under
the new name; the old one stays for `--restore --instance <old>`.

Two options bound what a box accumulates on its disk. `pruneSchedule` (daily by
default) runs Docker's prune and the `flakelab-prune` user timer, which deletes
unused tool caches: Codex releases other than the current one that no session
runs, uv and pre-commit entries,
`~/.platformio` and `~/.cache/huggingface` after 30 days unwritten, PlatformIO
build cache entries in `~/.buildcache` unused for more than 7 days, and npx
package folders in `~/.npm/_npx` unchanged for 7 days that no running process
uses. On the wsl target, `tmpCleanupPeriodDays = 7;` replaces systemd's stock
`/tmp` rule, which counts access time so that any scan keeps old files alive,
with one that deletes each file unchanged for that many days, also inside a
tree still in use; unset, the stock rule stays. A WSL image only grows to the
highest usage it reached, so these keep that peak low; compacting it is in
[`known-issues.md`](known-issues.md#the-wsl-disk-image-grows-until-the-operator-compacts-it).

This repo ships **no committed secrets**; the personal values live in the
private overlay. `profiles/example.nix` and
`files/config/user_data.example.yaml` are neutral placeholders — replace them
with your own rather than reading them as defaults. A selected profile with a
key `profiles/merge.nix` does not read, such as a misspelt `gitlabGroup`,
aborts evaluation instead of being dropped, and so does a `profileCliTools` name
that resolves to no package, such as a misspelt `ansibel`.

### Layout

| Path                                      | Purpose                                                                                           |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `flake.nix`                               | inputs, `nixosConfigurations.{default,proxmox-vm}`, `lib.mkSystem`, `.#wslImage`/`.#proxmoxImage` |
| `nix/options.nix`                         | `flakelab.*` option schema — the names, types and defaults of record                              |
| `nix/configuration.nix`                   | system, every target: locale, native Docker, nix-ld                                               |
| `nix/targets/`                            | the platform half: `wsl.nix` (wsl.conf, interop), `proxmox-vm.nix`                                |
| `nix/home/`                               | user: packages, zsh, git/ssh, claude, codex, tycswap, web, tooling, health, backup                |
| `nix/secrets.nix`                         | the optional sops-nix enrolment (`sopsSecretsFile`)                                               |
| `nix/state-syncthing.nix`                 | the state root replicated by Syncthing through an untrusted hub (`stateSyncthing`)                |
| `nix/mcp-clients.nix`                     | the servers registered in both Claude and Codex (`mcpShared`, `mcpBrowsers`)                      |
| `nix/codex-config.nix`, `codex-rules.nix` | Codex's fleet config in `/etc/codex` and its command rules                                        |
| `nix/users/default.nix`                   | per-user values (placeholders here; real ones in the overlay)                                     |
| `nix/scripts.nix`                         | the per-command wrappers (pinned PATH + exported env) each subcommand runs                        |
| `nix/cli.nix`                             | assembles those wrappers into the `flakelab` CLI                                                  |
| `nix/checks.nix`                          | the flake's checks: the suite wrappers, the nix linters, the eval-time assertions                 |
| `files/scripts/flakelab`                  | the router: subcommand table, `--help`, did-you-mean                                              |
| `profiles/`                               | profile registry + merge (`example`)                                                              |
| `templates/overlay/`                      | scaffold for the private overlay flake (`init`, `flake new`, `overlay-gen`)                       |
| `files/`                                  | scripts + config consumed by the flake                                                            |
| `files/config/user_data.example.yaml`     | provisioning config for `provision -Config` / `overlay-gen`                                       |
| `files/config/claude/target-*.md`         | per-target facts appended into the managed `~/.claude/rules/AGENTS.md` and `~/.codex/AGENTS.md`   |
| `files/config/claude/auto-mode.md`        | Claude's permission tiers, in the managed `~/.claude/rules/AGENTS.md` only                        |
| `setup-wsl-nix.ps1`                       | Windows provisioning: status / generate / init / bootstrap / provision                            |
| `.github/workflows/release.yml`           | tag push → builds and publishes the `.#proxmoxImage` seed asset                                   |

## Secrets

Nothing secret lives in the repo or the Nix store in plaintext. That is why
keys, `secrets.env`, the provisioning config and the `flakelab backup` payload
sit in **`<overlay>-payload`, beside the overlay and never in it**: every `nix`
command given the overlay copies the whole directory into the world-readable
store, and a `.gitignore` does not stop that. `flakelab.backupRoot` names
another place; one inside `repoPath` fails to evaluate.

An overlay from before that layout still has them under its `files/config/`.
Nothing moves them for you - `flakelab update`, `flakelab doctor` and
`setup-wsl-nix.ps1` say so on every run, and the doctor prints the one `mv`.
Afterwards `nix-collect-garbage` drops the store copies already made; if the
box is shared, rotate a key that was in them.

Two sources, of which the shell reads exactly one — chosen at build time by
whether the overlay sets `sopsSecretsFile`, with no fallback from one to the
other:

1. **sops-nix (opt-in)** — the overlay sets
   `sopsSecretsFile = ./secrets/secrets.env;`, an age-encrypted sops **dotenv**
   file it commits as ciphertext - the template `.gitignore` ignores every
   `secrets.env`, so the overlay re-includes this one with
   `!secrets/secrets.env`. sops-nix decrypts it at activation into the
   `/run/secrets` ramfs (`/run/secrets/flakelab-env`, mode 0400, owned by the login)
   and the zsh init sources it from there — plaintext never touches a disk, a
   repo, or a backup. `sops` and `age` ship _with_ the option
   (`nix/secrets.nix` installs them under the same `mkIf`), so a first enrolment
   borrows them: `nix shell nixpkgs#sops nixpkgs#age`. Enrolment per host:
   `age-keygen -o <keyFile>` (default `/var/lib/sops-nix/key.txt`; point
   `sopsAgeKeyFile` at a disk excluded from image backups where one exists), add
   the printed recipient to the overlay's `.sops.yaml`,
   `sops updatekeys <file>`, set the option, `flakelab update` — which puts both
   on PATH for every rotation after that.
   Rotation: `sops <file>` edits values; `.sops.yaml` + `sops updatekeys`
   changes recipients.
2. **Without sops** — `~/.config/flakelab/secrets.env` (git-ignored), populated
   from your secret store or by hand;
   `files/config/secrets.env.example` is a copyable skeleton.

`provision` writes the fallback file
for you from the `custom_env_vars` of the config it provisions from (it asks
first): the names in the table below go there, and so does any name shaped
like a credential, in any case: `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`,
`APIKEY` or `CREDENTIAL` as a whole `_`-separated word, or `API_KEY` or
`PRIVATE_KEY` anywhere, unless the name ends in `_URL`, `_DIR`, `_FILE`,
`_PATH`, `_HOST` or `_NAMESPACE` and is no `WEBHOOK`. Everything else becomes `sessionVariables`
in the generated flake, so no token reaches the world-readable store. On a box set up while these files lived in `~/.config/tyc`,
`flakelab doctor` warns and prints the one `mv` that moves them.

There are **two** files, and only one of them exists before a distro does. The
Windows side — `provision`, and anything you edit by hand on a fresh PC — reads
and writes `<overlay>-payload\shared\secrets\secrets.env`. The in-distro
`~/.config/flakelab/secrets.env` that the shell actually sources is restored from it
by `flakelab backup --restore`, which `provision` runs for you.

| Key                             | Needed by                                          |
| ------------------------------- | -------------------------------------------------- |
| `GITLAB_TOKEN`                  | `flakelab clone` (glab group discovery)            |
| `GH_TOKEN`                      | `gh` CLI, GitHub repository checks and Nix fetches |
| `HASS_TOKEN`                    | homeassistant MCP (mapped to `HA_TOKEN`)           |
| `PROXMOX_TOKEN_ID`              | proxmox MCP                                        |
| `PROXMOX_TOKEN_SECRET`          | proxmox MCP                                        |
| `GRAFANA_SERVICE_ACCOUNT_TOKEN` | grafana MCP (covers Grafana + Prometheus + Loki)   |
| `NTFY_URL`                      | `flakelab notify` (the topic it posts to)          |
| `NTFY_TOKEN`                    | `flakelab notify` (a protected topic)              |
| `NOTIFY_WEBHOOK_URL`            | `flakelab notify` (a JSON webhook it posts to)     |

Nix reads `GH_TOKEN` (or `GITHUB_TOKEN`) from the same secrets source through
`/run/flakelab-nix/access-tokens.conf`, a mode-600 runtime file owned by the login.
Only its include path enters the Nix store. The service renders it at boot and
after activation; `flakelab update` refreshes it before checking the flake input.
Rotation replaces the file, and removing the token removes the file. Without a
token, public GitHub fetches continue anonymously and share GitHub's anonymous
rate limit. `flakelab doctor` reports missing, stale or incorrectly protected
renders without printing the value. If Nix falls back to a cached input after a
failed lookup, `flakelab update` reports that failure again at the end and exits
nonzero even if rebuilding that cached input succeeded.

The non-secret half of each pair (`HASS_URL`, `PROXMOX_API_URL`, …) lives in
`sessionVariables`; the MCP servers inherit both halves from the shell, so a
missing key means that server starts and then fails on first call.

The Bitwarden CLI (`bw`) keeps whatever endpoint it already has unless
`bitwardenServer` names one (default `null`); set it — `"https://vault.bitwarden.eu"`
for the EU region — and every rebuild points `bw config server` there. Unlocking
stays interactive: `bwu` runs `bw unlock` on your TTY and parks the session token
it prints in mode-600 `~/.config/flakelab/bw-session`, which every shell exports as
`BW_SESSION` — agents and MCP servers inherit it without the token ever appearing
on a command line or in a transcript; `bwl` locks the vault and removes the file.
The token is per-unlock (valid until `bw lock`/`bw logout`), so it is not a
`secrets.env` entry and `flakelab backup` does not carry it.

## Shared state between machines

`flakelab backup` writes a provisioning seed (host-specific: secrets, keys, tool
config) into the payload beside the overlay, and — if `stateRoot` is set —
machine-independent **state** (merged shell history, Claude Code auto-memory,
Codex memories, optionally Claude and Codex session transcripts) into a plain
directory your own sync client replicates:

```nix
# in your overlay (flakelab-config/flake.nix)
stateRoot = "/mnt/c/Users/<you>/Sync/flakelab-state";   # a folder your sync client replicates
stateTranscripts = true;                    # optional
```

Unset (the default), nothing changes. Everything written into the state root is
scanned with `gitleaks` first and held back on a finding —
`flakelab backup --review-secrets` triages them. The merge semantics, the
conflict-copy handling, the fingerprint caveat and the two built-in refusals are
in [`ARCHITECTURE.md`](ARCHITECTURE.md#shared-state-and-the-secret-gate).
**Read that section before turning it on:** the merged history is everything
ever typed at a prompt.

`stateSyncInterval = "5min";` adds a two-way `flakelab backup --state-only`
timer. It needs `stateRoot` but not `backupAutostart`, so a box that should not
run the daily payload pass still converges its state, and while it is scheduled
a closing Claude Code session is pushed at once.

Claude's local transcript cleanup window is `claudeCleanupPeriodDays` (30 days
by default). Automatic pulls and restores leave absent sessions older than that
window in the state root. To bring one back, including its subagents and
tool-result files, run
`flakelab backup --fetch-session <session-uuid>`, then
`claude --resume <session-uuid>`. Fetch requires `stateRoot` and
`stateTranscripts`, preserves active local transcripts, and supports `--dry-run`.
Fetched transcripts keep their last-entry age, so resume promptly before the
next Claude cleanup; fetch again if that sweep removes them. Always resume the
local copy; resuming a path inside the state root would send raw appends past
the secret gate.

Where a hub archives the state root (as its `stateSyncthing.trustedHub`, below),
the state root holds a session until the hub prunes it, a number of days after
its last entry that the hub's deployment sets; `--fetch-session` serves a session
only while the state root holds it. After that, and for as long as the hub keeps
it, the full transcript is a cold copy on the Drive folder the hub archives to
(`<uuid>.<sha8>.jsonl.gz`, its subagents beside it), found through the session's
card, which lives as long as the copy. To resume such a session, unpack that
copy to `~/.claude/projects/<slug>/<uuid>.jsonl` and run
`claude --resume <uuid>`; like the state root's copy it carries
`[REDACTED:<rule>]` where the secret gate found a secret. Once the hub expires
the cold copy, the session is gone.

`codexCleanupPeriodDays = 7;` gives Codex rollouts a local window too: the
daily `flakelab-codex-cleanup` timer deletes a rollout in `~/.codex/sessions`
or `~/.codex/archived_sessions`, compressed or not, whose last entry is older
than that many days, once its copy in the state root is complete: as many
lines or more, and the same timestamp on the rollout's last timestamped line
(a redaction changes a copy's length, so bytes are not compared). A rollout
without such a copy, or one a running process holds open, stays. Automatic
pulls and restores then leave a missing rollout older than the window in the
state root, so a deleted one stays gone, but only when every box sharing the
state root sets the option: a box left at the default pulls old rollouts back,
and its push re-creates copies pruned from the state root. To bring a cleaned
rollout back, copy it from `<stateRoot>/codex/sessions/<yyyy>/<mm>/<dd>/` into
`~/.codex/sessions/<yyyy>/<mm>/<dd>/` and resume that local copy before the
next daily run deletes it again; never resume it in place in the state root,
which would send raw appends past the secret gate, as with Claude. It needs
`stateRoot` and `stateTranscripts`; each run logs one line of counts
(`codex-cleanup: scanned=N deleted=N kept_unsynced=N kept_young=N`). Unset
(the default), nothing is deleted and every rollout is pulled, as before.

`stateSyncthing = { hubDeviceId = "…"; hubName = "hub"; passwordEnvKey = "STATE_PASSWORD"; };`
makes the box its own sync client: Syncthing with one folder, the state root,
shared with an untrusted hub that holds it Receive Encrypted under a password
read from the sops render, so the hub never sees plaintext. It needs a Linux
`stateRoot` (not a `/mnt` mount) and `sopsSecretsFile`; `nix/options.nix` has
the rest (`hubAddresses`, `folderId`, `configDir`, `guiAddress`).
`trustedHub = { deviceId = "…"; addresses = [ … ]; }` adds a second device that
gets the folder without the password: a processing replica that holds plaintext,
so it belongs on a disk you trust as much as the box's own.

Crash recovery needs no state root at all: `flakelab-sessions-autosave`
snapshots the running agent sessions (Claude Code, Codex) every
`sessionsAutosaveInterval` (default 5 min), one file per box and boot (the file
name carries the hostname and the machine id, so two boxes that share a
hostname and a synced state root never read each other's). After a crash,
`flakelab sessions --resume` prints — and on WSL `--open` reopens — every
session that was open here; `flakelab sessions --recent` lists the ones closed
in the last day. Nothing a restore brings back goes on by itself: a Codex
conversation with an active goal or queued input, or one whose quiet resume
cannot be checked, waits as "Restore held" until someone presses Enter in it or
a lead runs `flakelab sessions --release <id>`, in a tmux window as in Herdr.

On WSL, TycSnap registers each top-level zsh pane in Windows Terminal. When
Terminal reopens a saved layout, each recognized pane restores its directory,
saved title and any recorded foreground Claude, Codex or tmux session. A live
tmux window reattaches with its current conversation. In a registered pane,
`codex` on the local shared server shows its thread ID in the terminal title.
TycSnap matches that title against the server’s loaded IDs, including after
`/new` and `/resume`. It saves the ID without logging terminal output.
With `--add-dir` or `--worktree`, TycSnap keeps the native launch and can use
a thread ID displayed by the user’s own terminal-title setting. Explicit
profiles and other servers keep their normal launch. A direct client can also
be identified by a unique open rollout file. If its current
thread cannot be identified, the pane opens at its saved directory. Use
`flakelab tycsnap --name "My project"` to name the current pane, or
`flakelab tycsnap --name ""` to clear its title. An intentional shell exit
removes the pane from recovery.

If Terminal opens a fresh pane after a reboot, the first shell offers to reopen
saved tabs. Run `flakelab tycsnap` to request recovery manually or retry a
failed restore. Both actions are also in the terminal menu.

### Account switcher

More than one claude.ai or ChatGPT login on the box is tycswap's job: the
account switcher for Claude Code and Codex logins in one static binary, pinned
to a release in `flake.nix` (`installTycswap = false;` leaves it out). A new
tycswap release reaches `main` by itself: tycswap's Release workflow starts
the `tycswap pin` workflow (`.github/workflows/tycswap-pin.yml`), which computes
the new version's hashes and opens a pull request that merges itself once CI
passes.
`tycswap add` stores the live login, `tycswap add --login` logs the next one in
beside it (the tool's own login in a scratch profile, nothing logged out),
`tycswap switch <n|email|alias>` makes another one live and a running Claude
Code session carries on with its next message; `tycswap list` shows every
login's windows, `tycswap switch --strategy best` takes the one with the most
headroom; every session shares that one rotating login (per-account
profiles, `tycswap run` / `env`, are retired); `tycswap codex …` does the
same for Codex. `flakelab.tycswapAutoSwitchInterval
= "2min";` installs a user timer that runs `tycswap auto --once`, moving the
live login before it hits a limit while auto-switch is on (`tycswap auto
on|off`, the tray's toggle); the thresholds, the strategy and the cooldown
are `tycswap config`. Its store, `~/.local/share/tycswap`, is carried
by `flakelab backup` (`tycswap/`) and read by `flakelab doctor` (`Switcher`),
`flakelab web` and `flakelab sessions`.

What tycswap did is in the journal: the user service `flakelab-tycswap-log`
follows `tycswap.log` (every switch whoever made it, usage fetch failures,
credential warnings; `journalctl --user -t tycswap`), the timer's ticks print
their events as JSON lines under their unit, and the ticks the quota hook and
the status line run print theirs under `-t flakelab-tycswap-hook` and
`-t flakelab-tycswap-observe` (an observed tick only what it decided, not the
reading). A box that ships its journal ships all of it.

With `installClaude` and `installTycswap`, plain `claude` goes through a managed
launcher at `~/.local/share/flakelab/claude/bin/claude`, ahead of the native
installer's untouched `~/.local/bin/claude` on PATH. `tycswap start --allow ID`
marks a login for new sessions; `--disallow ID` clears the mark and `--list`
shows the marks. Before launch, `tycswap start` may select a marked login from
cached usage while auto-switch is on: one with room first, else one at its
limit, which a session needs only while it comes up. tycswap then holds
auto-switch until the session reports through the SessionStart hook flakelab
writes into Claude Code's settings (`tycswap start --started`), and moves the
shared login on before the session's first request; without a report the hold
ends after 30 seconds. No marks, an already-marked live login with room, a
pinned profile, auth overrides or `--bare` leave selection alone.
Selection failures report the reason and launch on the current login; cached
usage and concurrent switches mean the selected login is best effort. Existing
sessions share any switch. Arguments and inherited auth settings pass through,
and a nonzero result never causes a second launch. Without tycswap on PATH,
the launcher executes native Claude directly.

Type `claude` by itself at an interactive zsh prompt to choose a model for
that session. Enter keeps the model shown. Press `m` for Mythos, `f` for Fable
or `o` for Opus. The prompt lists the alternatives to the configured model.
Any other key keeps that model, and Ctrl-C cancels the start. A Mythos choice
runs `tycswap start --mythos` and reports the reason if the login is unavailable.
A choice at startup applies to that launch only.

To choose ahead of time, run `tycswap start --next mythos`. The next bare
start uses that request without prompting. The chooser requires a tycswap
that supports `start --next show`. Arguments, redirected streams, aliases,
functions, agent sessions and shells configured for another identity or provider
keep their ordinary startup behavior. Set `FLAKELAB_NO_PROMPT=1` to skip the
chooser in an interactive shell.

For an ordinary start, the launcher passes the verified real executable explicitly:
`tycswap start -- "$(realpath -e ~/.local/bin/claude)" [Claude arguments]`.
Direct `tycswap start` skips the known launcher when finding native Claude;
an alias such as `claude='tycswap start -- claude'` can recurse. A missing native
installation or a native link pointing back to the launcher fails with a repair
hint. `flakelab update` installs the launcher; open a new shell to pick up PATH.

The status line feeds `tycswap auto --observe`, so the live login follows the
model each session runs. tycswap retired its Fable and Opus/other session groups; a former group's
conversations are copied into `~/.claude` when it retires, so `flakelab
sessions --resume` resumes them with `claude --resume` (in the group's own
profile until that copy exists).

**Fable store** (tycswap 0.16). A session started on a Fable model uses a
second login per account, the Fable login, which lives in tycswap's Fable
store beside the shared login; `tycswap start` picks the store by the
session's model, so the launcher and `flakelab sessions --resume` need nothing
more. Sign each account in once per box with `tycswap add --login --lineage
fable --slot N`; a box without a Fable login runs as before. The waker that
tells parked sessions to go on after a tick (`claude-wake-parked`) follows
the store reported for the pane’s Claude process. It uses the shared or Fable
login’s reported room. Dedicated stores, private profiles and processes it
cannot identify stay on Claude’s native recovery schedule. A session a restore
brought back (`flakelab sessions --open`, TycSnap, Herdr recovery) is not told
to go on until a prompt reached it after the restore or `flakelab sessions
--release <id>` names it: its terminal records when it came back. `flakelab
backup` carries the Fable logins (`credentials-fable/`) but not the Fable
store, whose live login belongs to the running sessions, and `flakelab doctor`
checks their modes. The rest is in tycswap's README.

A distro has no tray, so `flakelab.tycswapAppPort = 7337;` runs `tycswap app
--headless --port 7337` as the user service `flakelab-tycswap-app`, and the
same release's Windows binary is the tray for it. The flake owns that side
too: on a WSL box `flakelab update` runs `flakelab tray sync` after the
switch, which

- installs the pinned `tycswap.exe` (a fixed-output fetch in `flake.nix`,
  verified by hash) under `%LOCALAPPDATA%\Programs\tycswap`, renaming a
  running one to `.old` first;
- registers the scheduled task `io.github.tyclab.tycswap.remote`, which at
  your logon starts the distro and then the tray — at once, not from
  Explorer's startup queue, which runs the Run key entries half a minute
  apart — restarts a crashed tray, and has the Task Scheduler service as the
  tray's parent, so `wsl --shutdown` cannot end it;
- removes the Run key value an earlier `--autostart on` left, since two
  starts would race for the tray's single-instance lock;
- starts the tray when none runs.

`flakelab tray status` reports those facts and `flakelab doctor` shows them
under Switcher; a tray that is gone comes back with `flakelab tray`. The task
is one per Windows user, so set `tycswapAppPort` in one distro per PC: a
second distro's sync would point the task, and the tray, at itself. Nothing
on the Windows side updates itself: the tray runs with `--no-update-check`
and follows the pin like the distro's binary, so once the pin's pull request
has merged, a tycswap release is a `flakelab update` on each box.

The app writes that token on every start and the tray reads it again by
itself; the tray switches, toggles auto-switch and opens the distro's
dashboard, while adding a login stays on the dashboard. Its auto-switch
toggle turns auto-switch off and on: it writes tycswap's
`autoswitch.enabled`, which every tick honours (`tycswap auto off|on` does
the same from a shell, `tycswap auto status` shows it). With
`tycswapAutoSwitchInterval` set the timer does the ticking and the service
sets `TYCSWAP_AUTO_MANAGED_BY`, so the app hosts no second engine; without
the timer the toggle also starts and stops the engine inside the app. The
activation seeds the setting to on once, where a box schedules the timer and
its store holds no choice yet, and never changes it afterwards.
Model-window settings apply on the next tick. The tray's Start at login
switch turns the logon task off and on, and `flakelab tray` leaves a
turned-off task off: it registers nothing for that reason, keeps it off when
it registers the task for another, and turns it on only for the moment it
has to start the tray.

#### Migrating from flakelab accounts

`flakelab accounts`, the zsh switcher this flake carried before tycswap, is
gone; its store at `~/.local/state/flakelab/accounts` is read by nothing and
`flakelab doctor` warns while it is there. Each stored login goes into tycswap
once, then the store can be removed:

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
tycswap list
(( failed )) || rm -rf "$store"   # the store stays while any login is still to move
```

A payload archived by an earlier `flakelab backup` keeps its `accounts/`
directory; it is not restored and can be deleted by hand. A box that still
holds a cswap store at `~/.local/share/claude-swap` copies it once with
`tycswap migrate`.

A session need not die with its terminal either: `flakelab sessions --start
claude` (or `codex`) runs it in a window of the `agents` tmux session (in a
kept Herdr terminal with `sessionsBackend = "herdr";`, see [Herdr](#herdr))
and attaches; close the tab, drop the SSH connection, and
`flakelab sessions --attach` from any terminal joins it again. The table's
`HOST` column names the window. `questions.enable = true;` gives Claude and Codex
the same `ask_question` tool: the full question stays in Home Assistant's Agent
questions inbox and a phone or inbox reply returns to the originating call.
It requires hatyc's `flakelab_questions` integration and the existing
`NOTIFY_WEBHOOK_URL` secret; see [remote-sessions.md](remote-sessions.md).
Native dialogs and tool approvals are not intercepted.
The legacy `notify.enable = true;` sends a push (an ntfy
topic, a JSON webhook such as Home Assistant's `/api/webhook/<id>`, or both;
endpoints in the secrets, and `sopsKeyFiles.NOTIFY_WEBHOOK_URL = null;` keeps
the webhook URL out of every process's environment, since notify reads it from
the render) when a session waits on a permission or a prompt, with the line
that answers it; `mosh.enable = true;` puts mosh beside the
VM's sshd, and `files/config/windows/enable-openssh-host.ps1` opens a WSL
distro's Windows host on the WireGuard subnet. `web.enable = true;` with
`web.bind` set to the box's WireGuard address serves a dashboard (the logins
with their windows and a switch button, the sessions, a start form) behind a
token, the port opened in the VM's firewall, `web.terminal = true;` a browser terminal on the `agents` tmux
session beside it, and `web.logo` an image of the overlay's choosing as the
page's mark and tab icon.
[`remote-sessions.md`](remote-sessions.md) has
the whole picture, the phone included.

### Herdr

`installHerdrApp = true;` puts the Herdr desktop app (`herdr-app`,
<https://herdr.dev>) and herdr-core (`hc`, <https://herdr.dev/core/>), the
terminal runtime it attaches to, on PATH. `installHerdrCore = true;` puts the
core alone. Both are pinned to a release in `flake.nix` as upstream's prebuilt
binaries; neither updates a copy it cannot write, so a new release reaches a
box through a bump of those pins.

`sessionsBackend = "herdr";` (which needs one of the two) changes only where
`flakelab sessions` hosts a session: a kept Herdr terminal instead of a tmux
window, with the same commands and output. A lead is a tab in the app's Agents
space. A worker started from inside a lead runs under that lead's terminal
(`--parent` names another), and Herdr types nothing into the lead. `--attach`,
and `--start` at a terminal, view the session with `hc attach`; detaching
(`ctrl+\`) leaves it running. The session a terminal hosts is a label on that
terminal in the core, so there is no second session store. On WSL the Windows
Terminal `codex` and `claude` commands start a Herdr lead and attach the tab as a
view; closing the tab leaves the agent in Herdr (pipes, print mode and
subcommands still run in the tab). A view ends when its agent exits or its
terminal is recovered; `flakelab sessions --attach <id>` opens it again. The app's Claude and Codex menu
entries run `flakelab sessions --here claude|codex`, which starts the tool in
that terminal as a flakelab session.

`--state`, `--wait` and `--read` take a Claude or Codex id: Claude is judged by
its native records as on tmux (plus Herdr's own report of a dialog), Codex by
its shared app-server, which also carries `--send`, `--steer` and `--compact`.
On Herdr hosts `--send` queues a Claude message through its native inbox and
`--steer` uses immediate delivery. Claude compaction and close inspect the
styled input so a suggested prompt is distinct from an unsent draft. Native
hooks and the statusline record the current conversation, model and effort,
including after a clear or resume. Codex records its native identity as the
displayed conversation changes. Workers retain their originating conversation
when its viewer switches to another thread. Agents started outside
`flakelab sessions` (a raw `claude` or `codex`, a script, nested tmux) are
listed and saved but never adopted, messaged or interrupted while they run.
Windows the box started in tmux before the switch stay in tmux: `--close`
(also with `--force` and `--archive`), `--wait`, `--read` and `--state` reach
them there as long as no Herdr terminal holds the same window or session.

A kept terminal resumes its exact conversation after the core is lost (a crash,
a WSL restart, a reboot). flakelab manages the core's `shell` setting, which
every terminal runs first: a terminal labelled with a session that is not open
elsewhere resumes it with the command `--open` uses, without replaying a brief
or sending a continuation prompt; any other terminal gets the login shell.
Codex resumes an active goal or queued input by itself, so a restored Codex
conversation that has either waits, shown as blocked ("Restore held"), until
someone presses Enter in it or a lead runs `flakelab sessions --release <id>`.
`--open` resumes saved sessions as Herdr leads. A session resumes on its own
model and effort: Codex's from its rollout, Claude's as its statusline last
reported them, else those a flakelab start recorded; only a session none of these
knows gets the client's defaults. Changing the option does not move running
sessions.

On a wsl box the app runs in the distro and shows through WSLg: the Windows
Start menu lists it as Herdr under the distro's name once WSL has started
again after the switch. A systemd drop-in removes agent and terminal identities
from newly started cores. With the Herdr session backend, a login service also
starts the core, so kept terminals come back without opening the app. Activation
does not start or stop that service, restart an already running core, or move
its terminals.

## Proxmox VM

`nix build .#proxmoxImage` produces a generic qcow2 **seed**: cloud-init, the
qemu guest agent, keys-only sshd and the shared system layer, with no
home-manager closure and no personal values in it, so one image serves every
box. Each tagged release publishes it as `flakelab-proxmox-vm-<tag>.qcow2` next
to a `.sha256`, which is what a hypervisor pins and imports.

The seed is half a system. Write `/etc/flakelab/bootstrap.env` on the guest and
the `flakelab-bootstrap` unit clones your private overlay and switches the box
into it:

```ini
OVERLAY_URL=git@gitlab.example.com:you/flakelab-config.git
OVERLAY_REF=main
OVERLAY_ATTR=devbox
BOOTSTRAP_USER=you
REPO_PATH=~/git/flakelab-config
OVERLAY_SSH_IDENTITY=~/.ssh/flakelab_deploy
OVERLAY_KNOWN_HOSTS=~/.ssh/known_hosts.flakelab
```

systemd parses that file itself rather than handing it to a shell: a `#` starts
a comment only at the start of a line, a trailing one is part of the value, and
nothing but a leading `~/` in the three path keys is expanded. `OVERLAY_URL` is
the only required key, and a seed built from an overlay that sets
`overlayUrl` defaults to that.

| Key                    | Default                                                        |
| ---------------------- | -------------------------------------------------------------- |
| `OVERLAY_REF`          | `main` — any branch or tag                                     |
| `OVERLAY_ATTR`         | `default` — the `nixosConfigurations` attribute to switch into |
| `BOOTSTRAP_USER`       | `flakelab.username`                                            |
| `REPO_PATH`            | `~/git/flakelab-config`                                        |
| `OVERLAY_SSH_IDENTITY` | `~/.ssh/<first sshKeys entry>`                                 |
| `OVERLAY_KNOWN_HOSTS`  | unset — `ssh -o StrictHostKeyChecking=accept-new`              |

`~/` resolves against the home the passwd database gives `BOOTSTRAP_USER`, which
is not always `/home/<user>`.

The clone, the lock and the checkout run as `BOOTSTRAP_USER`; only
`nixos-rebuild switch` runs as root. With no `OVERLAY_SSH_IDENTITY` that
`BOOTSTRAP_USER` can read, the unit exits 75 and names the path it wants — seed
the key, then `systemctl start flakelab-bootstrap`. A switch whose activation
succeeded counts as done even when units did not come up — a unit that would not
start, or the per-user activation for a user logged in while it runs — but the
unit then exits 4, shows failed, and names those units in its journal. A failed
or unverifiable activation is not done, and the next boot retries it. It runs
once,
`/var/lib/flakelab/bootstrapped` is the marker, and
`journalctl -u flakelab-bootstrap` is the log. After that the box rebuilds with
`flakelab update` like any other.

The overlay declares the box on the `proxmox-vm` target, and `flakeAttr` is the
attribute `OVERLAY_ATTR` and `flakelab update` both switch into:

```nix
nixosConfigurations.devbox = flakelab.lib.mkSystem {
  target = "proxmox-vm";
  userData = base // {
    hostName = "devbox";
    flakeAttr = "devbox";
    repoPath = "/home/you/git/flakelab-config";
    sshKeys = [ "id_ed25519" "flakelab_deploy" ];
    extraReposDirs = [ ];
    stateRoot = null;
    backupRoot = "/mnt/backup/flakelab";   # a mount that outlives the guest
  };
  modules = [ { time.timeZone = "Europe/Berlin"; } ];
};
```

## Test and lint

```bash
make test          # the offline suites, seconds
nix flake check    # the same suites + statix/deadnix; what CI runs
```

The dev shell, the hooks and the rest of the gate are in
[`CONTRIBUTING.md`](CONTRIBUTING.md#required-local-gate).

## Credits

Built on [NixOS-WSL](https://github.com/nix-community/NixOS-WSL) (the distro
image and WSL integration options),
[Home Manager](https://github.com/nix-community/home-manager) (the whole
user-environment layer), and [nixpkgs](https://github.com/NixOS/nixpkgs). The
interop findings in [`known-issues.md`](known-issues.md) build on the reports
and discussion in [microsoft/WSL](https://github.com/microsoft/WSL).

## About

Maintained under [tyclab](https://github.com/tyclab). The reasoning behind these
setups — WSL/NixOS, the homelab, and the automation around them — gets written
up at **[tycstation.com](https://tycstation.com)**.

Published as a traceable reference, not a supported product: issues and pull
requests are welcome, but nothing here carries a response-time promise.
