# Architecture

Flakelab builds WSL and Proxmox systems from a private overlay. This guide follows the configuration into a running system, then follows sessions and state across restarts. [Setup](README.md) · [Known issues](known-issues.md)

## Options and the overlay

```mermaid
flowchart TD
  Inputs["Private overlay: userData, modules, homeModules"] --> Factory["lib.mkSystem"]
  Factory --> Profile["Resolve selected profiles and validate keys"]
  Profile --> Schema["Typed flakelab options"]
  Schema --> System["Shared NixOS configuration and target module"]
  Schema --> Home["Home Manager and user modules"]
  System --> Build["System generation"]
  Home --> Build
```

| Boundary           | Contract                                                                                                                                                                                                                                                                                                           |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Public template    | `nix/users/default.nix` holds placeholders. The overlay supplies operator values. Git-backed flakes evaluate tracked inputs.                                                                                                                                                                                       |
| Profile resolution | `profiles/merge.nix` resolves groups, CLI tools, aliases and session variables before the Nix module system runs. An unknown profile key or package fails evaluation.                                                                                                                                              |
| Overrides          | `lib.mkSystem` accepts a plain attrset or `{ userData, modules, homeModules }`. Explicit modules outrank `mkDefault` values. Scalars and lists replace their defaults. `sessionVariables`, `customAliases` and `claudeMcpServers` merge by key unless forced.                                                      |
| Target selection   | `mkSystem` chooses the platform module before evaluation and exposes it as read-only `flakelab.target`. A host’s `flakeAttr` selects its overlay output for `flakelab update`. Required options such as `username` and `repoPath` have no fallback.                                                                |
| Overlay generation | From a checkout, `nix-overlay-generate` defaults to that checkout's `path:` input. Installed `flakelab overlay-gen` requires `--flakelab-ref` because the installed template lives in a collectable store path. A committed lock for a mutable local checkout can produce a NAR hash mismatch after its next edit. |

[System factory](flake.nix) · [profile merge](profiles/merge.nix) · [option schema](nix/options.nix)

## Targets

| Target  | Image and first user                                                                                                                                                                                                                       |
| ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| WSL     | `wslImage` packages the WSL configuration. The WSL init cgroup activation keeps the systemd user managers accessible.                                                                                                                      |
| Proxmox | `proxmoxImage` builds a seed variant of the VM configuration. It omits Home Manager users and assigns the placeholder UID 65000. Cloud-init can then create the overlay user at UID 1000. The installed system retains the bootstrap unit. |

```mermaid
flowchart TD
  Conf["Seed reads bootstrap.env"] --> Identity{"Identity readable?"}
  Identity -->|No| Retry["Exit 75, retry with readable identity"]
  Identity -->|Yes| Checkout["Clone and lock overlay as BOOTSTRAP_USER"]
  Checkout --> Switch["Switch as root"]
  Switch --> Verdict{"Switch result?"}
  Verdict -->|Applied or degraded| Mark["Mark bootstrap complete"]
  Verdict -->|Other verdict| Later["Leave marker absent"]
```

The identity check runs as `BOOTSTRAP_USER`. An absent completion marker lets the next boot retry. `/etc/flakelab/bootstrap.env` must supply `OVERLAY_URL` when the seed has no configured `overlayUrl`. Writing the lock as the bootstrap user preserves ownership for later updates. [Proxmox target and bootstrap unit](nix/targets/proxmox-vm.nix)

## Why two switches

```mermaid
flowchart TD
  Start["Windows provisioner"] --> First["First switch creates user"]
  First --> Seed["Seed user keys and secrets"]
  Seed --> Held{"Key loaded?"}
  Held -->|Yes| Second["Second switch runs SSH setup"]
  Held -->|No| Deferred["Defer private plugins"]
  Second --> Restore["Restore payload, then clone"]
  Deferred --> Restore
```

Plugin and marketplace clones, and their status line, depend on the SSH identity. `flakelab update` with a loaded key can complete deferred setup. During cloning a WSL keep-alive preserves the distro and its agent across host calls. A failed key load warns, then the clone attempts its own authentication. The provisioner probes Windows interop after switches. Non-interactive provisioning never shuts WSL down automatically. [Windows provisioner](setup-wsl-nix.ps1)

## The CLI

```mermaid
flowchart TD
  Call["flakelab verb and arguments"] --> Router["Route and validate the target"]
  Router -->|Installed| Wrapper["Command wrapper with pinned PATH and environment"]
  Router -->|From checkout| Sibling["Sibling script in files/scripts"]
  Router -->|Invalid verb or target| Error["Report error; exit 2"]
  Wrapper --> Run["Execute the selected command"]
  Sibling --> Run
```

The installed router receives `FLAKELAB_DISPATCH_DIR` and `FLAKELAB_TARGET`. Wrappers provide the configured repository, backup and state roots. `build-distro` and `test-provision` use `FLAKELAB_REPO_ROOT` rather than the packaged script's location. `gitchecker`, `gitcleaner` and `gitpublisher` remain standalone commands. [Router](files/scripts/flakelab) · [dispatch](nix/cli.nix) · [wrappers](nix/scripts.nix)

### At a terminal

| Invocation                          | Behavior                                                                                                                                                                                                              |
| ----------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Bare `flakelab` in a human terminal | The menu prints the command it will run and re-enters the router with distinct literal arguments. With no interactive terminal, the bare command prints usage and exits 0.                                            |
| A script asks for input             | `prompt_tty` checks stdin and stderr, `TERM`, `FLAKELAB_NO_PROMPT` and the Claude/Codex agent-shell markers. Commands otherwise use flags, defaults or a refusal. Timers, hooks and JSON output stay non-interactive. |

[Prompt behavior](files/scripts/lib/prompt.zsh) · [session and terminal commands](README.md#daily-commands)

## Session and login ownership

```mermaid
flowchart TD
  Request["flakelab sessions --start"] --> Host{"Configured session backend"}
  Host -->|Default| Tmux["tmux window in the agents session"]
  Host -->|Herdr| Core["Kept terminal in herdr-core"]
  Tmux --> Client["Claude Code or Codex process"]
  Core --> Client
  Viewer["Terminal viewer"] -.->|Attach or detach| Tmux
  Viewer -.->|Attach or detach| Core
```

A terminal can disconnect while its hosted process continues. `flakelab sessions --save` records continuation IDs before a reboot. The autosave timer can capture them without a manual save. `--resume` prints continuation commands for the default tmux backend. On WSL, `--open` can reopen those sessions. Keep conversations and account logins separate when restoring to another box. [Session commands](files/scripts/claude-sessions) · [remote sessions](remote-sessions.md)

### Login selection

```mermaid
flowchart TD
  Claude["Managed Claude launcher"] --> Select["tycswap start selects an eligible login"]
  Select --> Native["Native Claude process and its login"]
  Native --> Hook["SessionStart reports the session to tycswap"]
  Native --> Model["Status line reports model and usage"]
  Timer["Optional user timer"] --> Switch["Automatic switching when enabled"]
  Model --> Observe["tycswap auto --observe"]
  Observe -.->|Session activity| Switch
```

With both programs installed, the launcher selects the login before starting native Claude. A change to a shared login affects sessions using that login. A managed Linux/WSL session can have its own placement. In-process subagents share their parent's login. The timer schedules work, and the user’s `autoswitch.enabled` setting controls automatic switching. The optional WSL tray connects to the configured headless dashboard. [Launcher and hooks](nix/home/claude.nix) · [timer and dashboard](nix/home/tycswap.nix)

## A switch's result

```mermaid
flowchart TD
  Request["flakelab update"] --> Inputs["Wait for boot; check checkout, overlay and inputs"]
  Inputs -->|Preflight fails| Stop["Stop before switching"]
  Inputs -->|Ready| Apply["Prefetch as caller; rebuild and activate as root"]
  Apply --> Read["Combine activation record, switch status and failed units"]
  Read -->|Applied or degraded| Finish["Complete post-switch steps and report verdict"]
  Read -->|Other verdict| Fail["Stop with classifier's exit code"]
```

The last activation snippet records its status, system and boot in `/run/flakelab/activation`. `flakelab-switch-result` compares this record with systemd. The switch exit status alone is ambiguous when both a script and a unit fail.

| Verdict             | Exit             | Effect                                                                                                        |
| ------------------- | ---------------- | ------------------------------------------------------------------------------------------------------------- |
| `applied`           | 0                | Activation succeeded and no failed units remain.                                                              |
| `degraded`          | 4                | Activation succeeded with unit failures. Report system and running user-manager units, including crash loops. |
| `activation-failed` | 2                | The activation script failed.                                                                                 |
| `unverified`        | 3                | Evidence is missing or unreadable. An empty classifier response never establishes success.                    |
| `reboot-required`   | 100              | The new init cannot take over live.                                                                           |
| `not-applied`       | Switch exit code | The switch failed before activation.                                                                          |

- A failed unit carries across switches in the same boot until active. A restart clears that carry.
- For a system predating the activation recorder, only the documented statuses 0 and 2 can establish an outcome without a record.
- After an accepted switch, the updater can restart Home Manager, report deferrals, synchronize the WSL tray and refresh declared marketplaces and permission files. `--all` adds the clone sweep. An unchecked input can still make the update exit 1.

[Update](files/scripts/nix-update) · [classifier and exit contract](files/scripts/switch-result)

## Activation and the health check

```mermaid
flowchart TD
  Settings["Home Manager declaration"] --> Merge["Merge managed keys or marked blocks"]
  Merge --> Success{"Write succeeded?"}
  Success -->|Yes| Record["Save managed key names"]
  Success -->|No| Retain["Keep old record for retry"]
  Record --> Health["Activation health check"]
  Retain --> Health
  Health -->|Reported defect| Fail["Fail activation"]
  Health -->|Prerequisite absent| Defer["Record deferred work"]
  Health -->|Complete| Done["Activation complete"]
```

| Runtime state                 | Ownership and constraints                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| CLI settings and MCP servers  | Claude rewrites its JSON. Activation merges managed values into `settings.json` and user-scope MCP entries into mode-0600 `~/.claude.json`. The record in `~/.local/state/flakelab/activation-rendered/` stores names only. Previously managed keys can be retired. A missing or unreadable record removes nothing. A backup carries each record beside its file; a restore that writes the file brings the record back, or removes the local one when the backup has none. |
| Permissions and plugins       | Activation manages declared settings, including the deny floor. Post-switch logic takes allow/ask rules only from a declared marketplace. A marketplace added by hand cannot supply these rules. An allow file granting an entire command, write or fetch tool is refused. A missing or empty catalog does not trigger plugin pruning. The detailed rule order belongs in [AUTO-MODE.md](AUTO-MODE.md).                                                                     |
| Agent instructions            | Flakelab owns only its marked blocks in `~/.claude/rules/AGENTS.md` and `~/.codex/AGENTS.md`. Permission tiers and the Codex question instructions arrive separately. `AGENTS.override.md` takes precedence in Codex. A conflicting `home.file` declaration fails evaluation for Codex; for Claude it leaves the block unwritten with a warning.                                                                                                                            |
| External and per-user options | Remote Control, agent defaults, notifications, mosh and the web dashboard are separately configured. Shared MCP definitions can feed both clients. `claudeMdExtra` extends both clients' rules. `bitwardenServer = null` leaves the existing region alone.                                                                                                                                                                                                                  |
| Git and Python                | The managed `~/.gitconfig` includes the generated Git configuration. Change global settings in the overlay. The low-priority Python package includes PyYAML for scripts and hooks. Install Python tools with `uv`.                                                                                                                                                                                                                                                          |

An absent key, locked agent or unavailable network can defer a dependent step. A reported defect fails the health check. `flakelab doctor` inspects the active system and user environment. [Claude activation](nix/home/claude.nix) · [Codex configuration](nix/home/codex.nix) · [system activation](nix/configuration.nix)

## Backup, and what a payload is

**Secrets never enter repo or store in plaintext.** The option selects one runtime source. The enrolled shell reads `/run/secrets/flakelab-env`. The vault-seeded alternative is `~/.config/flakelab/secrets.env`. An enrolled system with a missing render starts without secrets. [Secret source selection](nix/secrets.nix) · [shell environment](nix/home/zsh.nix)

```mermaid
flowchart TD
  Option{"sopsSecretsFile set?"}
  Option -->|Yes| Render["sops-nix decrypts to /run/secrets"]
  Option -->|No| File["Vault-seeded secrets.env in user config"]
  Render -->|Render available| Shell["Shell loads selected source"]
  Render -->|Missing| Empty["Start without secrets"]
  File -->|File available| Shell
```

### Payload and state routes

```mermaid
flowchart TD
  User["Local user data"] --> Seed["Provisioning seed: private keys, logins, configuration"]
  Seed --> Payload["Payload: shared and per-instance folders"]
  User --> State["History, memory and optional transcripts"]
  State -->|No stateRoot: history and memory| Payload
  State -->|Configured and usable| Gate["State-root rules below"]
  Gate --> Root["Shared state directory"]
  Payload -->|Explicit restore| Home["Additive restore to local home"]
  Root -->|Restore or two-way state sync| Home
```

| Destination                  | Writes and recovery                                                                                                                                                                                                                                                                                                                                                                            |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Private provisioning payload | The seed lives beside the overlay (`<overlay>-payload` by default), never inside it: every `nix` command copies the overlay into the world-readable store. Sops-enrolled hosts exclude `secrets.env` from backup and restore. The per-instance payload also receives raw history. Instance categories mirror deletions, shared SSH files are additive, and payload snapshots provide rollback. |
| Shared state root            | Additive writes and unions preserve other boxes’ data. The sync client owns version history. A root inside Git is refused. A missing parent, such as an unmounted sync drive, records a failure. Windows drives do not preserve POSIX modes.                                                                                                                                                   |

| Transport          | Direction and trust                                                                                                                                                                                                                      |
| ------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Daily backup       | Pushes state. `stateSyncInterval` separately runs `--state-only` to push and pull. The local payload lock cannot serialize another machine's writes.                                                                                     |
| Optional Syncthing | `stateSyncthing` shares only the state root with the receive-encrypted peer. An optional `trustedHub` receives plaintext. With `stateTranscripts` off, `.stignore` excludes transcript trees but does not erase previously synced files. |
| Checkout identity  | Claude project memory uses absolute checkout paths. Use the same path on collaborating machines and keep checkouts outside the replicated folder.                                                                                        |

### Shared state and the secret gate

```mermaid
flowchart TD
  Input["State-root write"] --> Kind{"Which data?"}
  Kind -->|Curated memory| Memory["Merge memory"]
  Kind -->|History or transcript| Scan["Scan candidate"]
  Scan -->|Scanner unavailable| Stop["Fail gated write"]
  Scan -->|History finding| Hold["Hold record"]
  Scan -->|Transcript finding| Redact["Redact copy or hold file"]
  Scan -->|Clear| Sync["Write clear data"]
```

| Data or conflict     | Merge and recovery rule                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Shell history        | Stable, deduplicated union. Conflict copies of merged history, the shared `MEMORY.md` index and `decisions.jsonl` are merged and removed. Other conflict files and sync metadata are ignored on restore.                                                                                                                                                                                                                                                                                                                                                |
| Claude memory        | Newest wins, preserving a local edit since the last sync. Index entries merge per file. Tombstones propagate deletions, a later edit lifts a tombstone, and an empty local directory is treated as a reset and refilled.                                                                                                                                                                                                                                                                                                                                |
| Transcripts          | Compare line counts, including under `--force`. An opt-in longer continuation wins. For a fork, preserve the other branch first, under `<stateRoot>/claude/diverged/` or locally on its original box. Parked branches are not pruned. Missing local sessions are pulled within the cleanup window based on their last timestamp. Unknown ages remain eligible. The default local Claude window is 30 days.                                                                                                                                              |
| Side files and Codex | Session side files are write-once and gated. Unmatchable secrets keep the file local. Codex memories use whole-file newest-wins. Rollouts compare the final timestamp of the shorter branch. Set `codexCleanupPeriodDays` on every participating box to keep old rollouts from returning. agy transcripts are pushed only.                                                                                                                                                                                                                              |
| Held findings        | `gitleaks` and `jq` are both required. A flagged history record stays local. A transcript copy uses `[REDACTED:<rule>]` if it can be cleared, and is scanned again before it is written; a model ID the scanner calls a generic API key stays only as an assistant turn's `message.model` in a Claude transcript. agy's conversation metadata is scanned before it is written. Ordinary backup leaves the originals untouched. Held findings warn. Missing scanning tools fail the gated write; a missing gate config writes nothing to the state root. |
| Explicit review      | `flakelab backup --review-secrets` requires a terminal and refuses `--dry-run`. Choose keep-local, allow, or delete. A delete must first save a local pre-scrub copy, retained for a week. Each machine must apply its own deletion. Treat the synchronized SHA-256 decision fingerprints as sensitive, especially for low-entropy secrets.                                                                                                                                                                                                             |

[Backup and restore](files/scripts/nix-backup) · [state merging](files/scripts/lib/state-sync.zsh) · [secret gate](files/scripts/lib/state-gate.zsh) · [operational caveats](known-issues.md)
