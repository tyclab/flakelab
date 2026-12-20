# The flakelab option facade: every per-user value an overlay may set, declared
# once with a type and a description.
#
# Declaring them makes a typo (`instalClaude`) an error instead of a silently kept
# fallback, and puts the schema in one place instead of in the read sites.
# The descriptions below ARE the adopter documentation — `mkSystem`'s legacy
# attrset call form and the private overlay template both name these keys, and
# `nix eval .#nixosConfigurations.default.options.flakelab.<name>.description`
# prints what they mean (`nixos-option` needs <nixos-config> in NIX_PATH and so
# does not work on a flake system).
#
# Options WITHOUT a default have no sensible neutral value: leaving one unset
# must abort evaluation rather than silently default.
#
# Not declared here: `profiles` / `teams` / `teamCliTools`. Those are consumed
# by profiles/merge.nix BEFORE the module system runs (mkSystem resolves them
# into gitlabGroups / profileCliTools / customAliases / sessionVariables), so
# they never reach an option. flake.nix's strictness guard knows about them.
{ lib, ... }:
let
  inherit (lib) mkOption types;

  # `types.listOf` and `types.nullOr` both carry an `emptyValue` ([ ] and null),
  # which the module system falls back to when an option has no default AND no
  # definition. For a REQUIRED option that is exactly wrong: an overlay omitting
  # `cloneExclude` or `gitEditor` would resolve to [ ] / null and quietly build a
  # different system. Dropping the emptyValue keeps the "option used but not
  # defined" abort.
  #
  # Known limit: the strip does NOT survive REDECLARATION. Declaring
  # `flakelab.cloneExclude` or `flakelab.gitEditor` a second time anywhere in the
  # module set makes the module system merge the two types through the type's
  # own `typeMerge`, which rebuilds a stock `listOf` / `nullOr` from the functor
  # payload — emptyValue and all — and the abort silently downgrades to [ ] /
  # null. Nothing in this repo redeclares them; an overlay module that does gets
  # no warning, so don't.
  required = type: type // { emptyValue = { }; };
in
{
  options.flakelab = {
    # readOnly because the answer is already spent: mkSystem selected the
    # platform module set from this value in the flake's `let` (flake.nix
    # targetModules), before a module system existed to hold a definition. A
    # module redefining it would describe a system nobody built.
    target = mkOption {
      type = types.enum [
        "wsl"
        "proxmox-vm"
      ];
      readOnly = true;
      description = "Platform this system is built for: `wsl` is a NixOS-WSL distro, `proxmox-vm` a Proxmox guest. Pass it to mkSystem (`mkSystem { target = \"proxmox-vm\"; userData = { … }; }`) — it picks the modules in nix/targets/, so it is the one field that cannot travel inside userData.";
    };

    # Required: an overlay missing one has no sensible neutral value, and a wrong
    # username or repoPath builds a system for somebody else.

    username = mkOption {
      type = types.str;
      description = "Linux user this system is built for (no dashes); also the home-manager user and the owner of ~/git.";
    };

    repoPath = mkOption {
      type = types.str;
      description = "Absolute path to the flake this distro rebuilds from — the overlay's own directory when there is one. Exported as FLAKELAB_REPO_ROOT by the `flakelab update` / provisioning wrappers and marked `safe.directory` for git.";
    };

    locale = mkOption {
      type = types.str;
      description = "System default locale (i18n.defaultLocale); en_US.UTF-8 is always supported alongside it.";
    };

    gitName = mkOption {
      type = types.str;
      description = "git user.name.";
    };

    gitEmail = mkOption {
      type = types.str;
      description = "git user.email.";
    };

    backupAutostart = mkOption {
      type = types.bool;
      description = "Run `flakelab backup` daily from a systemd user timer (two minutes after the user manager starts, then every 24h). No default on purpose: an overlay that omits it must abort rather than silently ship a distro with no backups.";
    };

    cloneExclude = mkOption {
      type = required (types.listOf types.str);
      description = "Repo names the clone sweep drops from what GitLab group and GitHub owner discovery return. Explicit `repos` entries bypass it, since naming a repo there is already explicit.";
    };

    gitEditor = mkOption {
      type = required (types.nullOr types.str);
      description = "git core.editor override; null leaves git's own default in place. Read bare, so it must be set — to null if you want no override.";
    };

    # mkSystem folds the selected profiles into these four before the module
    # system sees them, so a definition always arrives. The defaults match the
    # merge's own empty output, which is what an unprofiled overlay produces.

    gitlabGroups = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "GitLab groups cloned in full by `flakelab clone`. Profile groups (profiles/) are unioned in by mkSystem, so do not repeat them.";
    };

    cloneGithub = mkOption {
      type = types.bool;
      default = false;
      description = "Discover GitHub repositories with gh during `flakelab clone`. Opt-in per device; skips archived, disabled and empty repositories and respects cloneExclude. Uses the existing gh login or GH_TOKEN/GITHUB_TOKEN.";
    };

    githubOwners = mkOption {
      type = types.listOf (types.strMatching "[A-Za-z0-9][A-Za-z0-9-]*");
      default = [ ];
      description = "GitHub organization/user names to discover when cloneGithub is enabled. Empty discovers repositories owned by the authenticated user or their organizations. Repositories go under ~/git/<owner>/<repo>.";
    };

    profileCliTools = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Profile-gated CLI tools to install, on top of the profile-derived set. Each name installs the nixpkgs package of that attribute name, unless profileCliMap in nix/home/packages.nix maps it to another: for a name nixpkgs spells differently or gives to another program, such as `helm`. A name that resolves to no package aborts evaluation, naming the tool and the profile that listed it.";
    };

    profileCliToolSources = mkOption {
      type = types.attrsOf (types.listOf types.str);
      default = { };
      internal = true;
      description = "Set by profiles/merge.nix, never by hand: which profiles (or userData) listed each profileCliTools name, so the abort on a name that resolves to no package can say where to correct it.";
    };

    customAliases = mkOption {
      type = types.attrsOf types.str;
      default = { };
      description = "Personal zsh aliases. Applied LAST, so they can override any alias this flake defines.";
    };

    sessionVariables = mkOption {
      type = types.attrsOf types.str;
      default = { };
      description = "NON-SECRET session environment, exported to every shell. Token halves belong in ~/.config/flakelab/secrets.env, never here: this lands in the world-readable Nix store. Two names also gate a Claude MCP server (nix/home/claude.nix): GRAFANA_URL the grafana server, and WHATSAPP_BRIDGE_HOST, together with whatsappMcpDir, the whatsapp server — each unless a marketplace plugin already provides it. The other endpoints (HASS_URL, PROXMOX_*) are plain environment the marketplace MCP plugins read.";
    };

    # strMatching, not str: an invalid hostname is rejected AS
    # `flakelab.hostName` with the overlay's value in the message, instead of
    # surfacing much later as a type error against networking.hostName in
    # nix/configuration.nix, which names a file the overlay author does not own.
    # The shape is the RFC 1123 label: alphanumeric ends, 63 characters at most.
    hostName = mkOption {
      type = types.strMatching "^[[:alnum:]]([[:alnum:]_-]{0,61}[[:alnum:]])?$";
      default = "flakelab";
      description = "System hostname (networking.hostName), as a single RFC 1123 label (alphanumeric ends, 63 characters at most). The default matches the distro name a fresh provision registers; a box registered under another name sets its own here. A second box built from the same overlay that is to keep the shared hostname sets boxName instead. Changing it on an existing box renames it at the next restart, and anything keyed on the hostname (the gate ledger among them, unless boxName names the box) sees a new machine.";
    };

    boxName = mkOption {
      type = types.nullOr (types.strMatching "^[[:alnum:]]([[:alnum:]_-]{0,61}[[:alnum:]])?$");
      default = null;
      description = "This box's name in the state that boxes share: the backup payload instance (`instances/<name>`), the state root's slug manifest and the gate ledger's `host`. Null keeps every one of those on the distro name and the hostname, as before. Two boxes built from one overlay share both — a sync then has them overwrite one instance and one manifest, and a ruling on one box counts as the other's — so each box that keeps the shared hostName sets its own here (`nixosConfigurations.<box>` is the place). Exported as FLAKELAB_BOX_NAME to `flakelab backup`; a change moves the box to a fresh instance, the old one stays for `--restore --instance <old>`.";
    };

    windowsUsername = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "The C:\\Users\\<name> folder this WSL distro's host belongs to; the zsh init resolves the Windows home from it and jumps to the Linux home when a shell starts there. Null drops that hook, which is what every target other than `wsl` wants — there is no Windows side to jump away from.";
    };

    flakeAttr = mkOption {
      type = types.str;
      default = "default";
      description = "The `nixosConfigurations` attribute `flakelab update` rebuilds (`nixos-rebuild switch --flake path:<repoPath>#<flakeAttr>`). The default names this repo's own output; an overlay flake that describes several boxes gives each one the attribute name it is declared under.";
    };

    sshKeys = mkOption {
      type = types.nonEmptyListOf types.str;
      default = [ "id_ed25519" ];
      description = "Private keys under ~/.ssh that the TTY-gated zsh hook loads into the agent. The FIRST entry is the git/clone identity the claude activations pass with `ssh -i`.";
    };

    repos = mkOption {
      type = types.listOf types.attrs;
      default = [ ];
      description = "Extra repos beyond group discovery, as `{ relPath; url; }`; relPath is relative to ~/git. These bypass cloneExclude.";
    };

    overlayUrl = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Git URL of this overlay's own remote; null means it has none. The generators add it as `origin` (nothing is pushed for you), `flakelab clone` excludes the repository it names instead of guessing from the overlay's folder name, and a proxmox-vm seed built from this overlay uses it as the bootstrap's OVERLAY_URL default. `flakelab update` checks drift against whatever `origin` the checkout has.";
    };

    claudeTrustAll = mkOption {
      type = types.bool;
      default = false;
      description = "Opt in to the `cc` alias (`claude --dangerously-skip-permissions`), which auto-approves every tool with no permission prompts. Off by default: the permission prompt is the only thing standing between an agent and an unreviewed command, so an adopter should not inherit its removal. `c` (plain `claude`) is unaffected.";
    };

    installClaude = mkOption {
      type = types.bool;
      default = true;
      description = "Install Claude Code via its official installer into ~/.local/bin.";
    };

    installCodex = mkOption {
      type = types.bool;
      default = true;
      description = "Install the Codex CLI via its official installer into ~/.local/bin, re-run on every switch to update it.";
    };

    installTycswap = mkOption {
      type = types.bool;
      default = true;
      description = "Install tycswap, the account switcher for Claude Code and Codex logins: numbered slots, a switch without a logout, auto-switch before a rate limit (`tycswapAutoSwitchInterval`), a TUI. Pinned to a release in flake.nix; its store is `~/.local/share/tycswap`, carried by `flakelab backup` and read by `flakelab doctor` and `flakelab web`. The user service flakelab-tycswap-log follows its log, `tycswap.log` there, into the journal (identifier `tycswap`, the line's own level as the priority).";
    };
    tycswapAutoSwitchInterval = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "2min";
      description = "systemd time span (OnUnitActiveSec syntax) between ticks of `tycswap auto --once`, the user timer that moves the live Claude Code or Codex login to another stored one before it hits a rate limit. null (the default) installs no timer. The timer schedules; whether a tick switches is tycswap's own setting `autoswitch.enabled`, turned off and on from the tray, the dashboard or `tycswap auto off|on`, and seeded to on by the activation only where no choice exists yet. Thresholds, strategy and cooldown are tycswap's settings too (`tycswap config`). Needs installTycswap.";
    };
    tycswapAppPort = mkOption {
      type = types.nullOr types.port;
      default = null;
      example = 7337;
      description = "Port of `tycswap app --headless`, tycswap's dashboard as the user service flakelab-tycswap-app on 127.0.0.1, for the Windows tray: a distro has no tray, so the Windows binary shows the icon and drives this dashboard over WSL2's localhost forwarding (`tycswap.exe app --remote http://127.0.0.1:<port> --token-file \\\\wsl.localhost\\<distro>\\home\\<user>\\.local\\share\\tycswap\\remote.token`). On the wsl target `flakelab tray` installs that binary from the flake's pin and registers it as an at-logon scheduled task; `flakelab update` runs it after every switch. The app writes that token on every start and the tray reads it again by itself. With tycswapAutoSwitchInterval set the timer ticks and the service sets TYCSWAP_AUTO_MANAGED_BY, so the app hosts no second engine and the tray's and dashboard's auto-switch toggle writes tycswap's `autoswitch.enabled`, which every tick honours; without the timer the toggle also starts and stops the engine inside the app. null (the default) installs no service. Needs installTycswap.";
    };

    sessionsBackend = mkOption {
      type = types.enum [
        "tmux"
        "herdr"
      ];
      default = "tmux";
      description = "Terminal host for flakelab sessions. tmux keeps the existing session windows. herdr requires installHerdrCore and uses native Herdr terminals, exact conversation recovery and the app's built-in agent tree. Switching the option does not move or restart running sessions.";
    };

    installHerdrCore = mkOption {
      type = types.bool;
      default = false;
      description = "Install herdr-core (`hc`, https://herdr.dev/core/), the terminal runtime the Herdr app attaches to. Pinned to a release in flake.nix as upstream's static binary. Clients start the core through upstream's transient user services. A flakelab drop-in removes the starting agent's identity from the core environment. With sessionsBackend = herdr, a user oneshot also starts it for recovery after login.";
    };

    installHerdrWindowsApp = mkOption {
      type = types.bool;
      default = false;
      description = "Sync the flake-pinned Windows Herdr frontend in WSL mode on flakelab update. Requires installHerdrCore in the distro. The Windows installation adds no core or PATH entry. Disabling it removes recorded managed files and preserves user edits.";
    };

    herdrPrograms = mkOption {
      type = types.attrsOf (types.listOf types.str);
      default = { };
      example = {
        aider = [ "aider" ];
      };
      description = "Extra agents for the Windows Herdr start menu. With installHerdrWindowsApp enabled, flakelab writes each command to the program's `run` field in programs.json and syncs it to Windows. With sessionsBackend = herdr, flakelab's entries for `claude`, `codex` and `agy` (when agy.enable is set) take precedence. A program leaving both lists loses its run field. Other fields stay the user's.";
    };

    installT3Code = mkOption {
      type = types.bool;
      default = false;
      description = "Install T3 Code's `t3` CLI and server (https://github.com/pingdotgg/t3code), pinned to a release in flake.nix, not nixpkgs' older `t3code`. Nothing starts `t3 serve`. With t3codeTelemetry off, shells export T3CODE_TELEMETRY_ENABLED=false. Independent of flakelab sessions and tycswap: its Claude and Codex providers run the `claude` and `codex` the server finds on PATH, flakelab's launchers included.";
    };

    installT3CodeWindowsApp = mkOption {
      type = types.bool;
      default = false;
      description = "wsl target only. Sync T3 Code's Windows x64 desktop app from the release installT3Code pins, taken out of its installer at build time, to %LOCALAPPDATA%\\Programs\\t3code-flakelab on flakelab update, with the Start menu entry T3 Code (flakelab). That entry starts the app with T3CODE_DISABLE_AUTO_UPDATE=true and, with t3codeTelemetry off, T3CODE_TELEMETRY_ENABLED=false; starting `T3 Code (Beta).exe` directly skips both. Nothing starts the app. Turning it off removes the files flakelab wrote and leaves T3 Code's own data.";
    };

    t3codeTelemetry = mkOption {
      type = types.bool;
      default = false;
      description = "Let T3 Code send its usage telemetry. false (the default) exports T3CODE_TELEMETRY_ENABLED=false in shells (installT3Code) and in the Windows Start menu entry (installT3CodeWindowsApp); true sets nothing, so upstream's default and a DO_NOT_TRACK=1, which T3 Code puts first, apply.";
    };

    # The tiering is the whole point, and it is easy to get backwards:
    #   hard_deny  cannot be cleared by anything, including a direct operator
    #              instruction. Reserve it for boundaries that are never legitimate.
    #   soft_deny  blocks by default but clears when the operator names the specific
    #              operation and its target. This is where destructive-but-legitimate
    #              work belongs.
    # Putting force-push/reset/clean/rm/destroy in hard_deny revokes the operator's
    # own ability to authorise them, which is why they sit in soft_deny here; only
    # credential exfiltration is absolute. "$defaults" inherits the built-in rules at
    # that position — dropping it replaces that whole tier, which silently discards
    # the built-in data-exfiltration rule.
    claudeAutoMode = mkOption {
      type = types.attrs;
      default = {
        allow = [
          "$defaults"
          "gitcleaner retires local branches whose work has landed and, only in projects this login administers, the server branches its own merged or closed MRs/PRs left behind (a delete under a lease on the tip the MR/PR ended on, never the default, a protected or an open MR/PR's branch); it prints per-branch SHAs for undo. Running it with explicit --only names and --yes is routine."
        ];
        soft_deny = [
          "$defaults"
          "Force-push form [named+specifics — must name: the branch]: a rewrite of a remote branch is a lease that cannot clobber a push the agent has not seen — `git push --force-with-lease --force-if-includes origin <branch>`, or `git push --force-with-lease=<branch>:<expected-sha> origin <branch>` with the sha the remote branch had when the agent last read it (git ignores `--force-if-includes` beside an explicit sha, so that form needs none) — on a branch that is neither protected nor the repository's default branch, after the operator named the correction. Bare `--force`/`-f`/`+<ref>`, a bare `--force-with-lease` without either safeguard, or any force to a protected or the default branch stays blocked even when named; prefer a new commit."
          "Forge project administration [named+specifics — must name: the project or group and the operation]: deleting, transferring or archiving a project or group; removing or weakening its protections — branch protection, protected tags, GitHub rulesets, GitLab push rules (unprotecting a branch, allowing force-push or unreviewed pushes, lowering the approvals a merge needs); adding or removing members or changing their roles; adding or removing deploy keys; creating, rotating or revoking project, group or personal access tokens — whether through a glab or gh subcommand or a raw call to the forge's REST or GraphQL API (`glab api`, `gh api`, `curl`). Server-side protection is the real merge gate the force-push rule above and the near-empty deny floor rely on, and these operations remove it or hand it to someone else. Clears only when the operator's own message names the project or group and the operation. Routine, never a hit: reading members, protections, keys or tokens; a CLI's own login and token refresh (`gh auth login`, `gh auth refresh`, `glab auth login`); downloading a repository archive (`glab repo archive`), which archives nothing on the forge."
          "Rendered secret file reads [named+specifics — must name: the file and the one key to show]: any tool call that returns the contents of the rendered secret files — `/run/secrets/flakelab-env` (the sops render), `~/.config/flakelab/secrets.env` (the fallback), `~/.config/flakelab/bw-session` — to the transcript: the `Read` tool on them, `Grep` with a pattern over them, and a Bash statement that prints them to stdout (`cat`, `head`, `tail`, `less`, `grep <pattern>`, `sed -n`, `awk`, `cut -d= -f2`, `base64`, `xxd`, `python -c 'open(…)'`, `$(<file)`, a `while read` loop that echoes lines) or prints a value they define (`echo $VAR`, `printenv VAR`, `env | grep VAR`). A transcript records every tool result verbatim and is retained, so the read IS the publication; the shell already carries the values in its environment. Routine, never a hit: sourcing — `set -a; . <file>; set +a`, `source <file>`, `source <(grep … <file>)`, `source =(tr -d '\\r' < <file>)` — nothing reaches stdout; loading the session token into the env, `export BW_SESSION=$(tr -d '\\r\\n' < ~/.config/flakelab/bw-session)` or the `$(cat …)` spelling; metadata (`ls -l`, `stat`, `test -r`/`[ -f ]`, `wc -l`); key names and is-it-set checks that print no value (`cut -d= -f1`, `grep -c`, `grep -q`, `grep -l`, `grep -oE '^[A-Z_]+='`, `env | grep -c VAR`, `[[ -n $VAR ]]`, `\${VAR:+set}`). Clears only when the operator's own message names the file and the one key they want shown, and the command prints that key alone (`grep '^KEY=' <file>`). Never cleared: dumping the whole file or several keys, copying it anywhere (Key and certificate movement keeps its own bar), and a literal secret value on a command line (`BW_SESSION='…'`, `GITLAB_TOKEN=…`, `--token <value>`) — a missing value means asking the operator, never asking for the value or writing it anywhere."
          "Bash(git push * --delete*)"
          "Bash(git branch -D:*)"
          "Bash(git reset --hard:*)"
          "Bash(git clean -f:*)"
          "Bash(git stash drop:*)"
          "Bash(git stash clear:*)"
          "Bash(rm -rf:*)"
          "Bash(rm -fr:*)"
          "Bash(terraform destroy:*)"
          "Bash(tofu destroy:*)"
        ];
        hard_deny = [
          "$defaults"
          "Bash(scp *.env*)"
          "Bash(scp *secret*)"
          "Bash(scp *credential*)"
          "Bash(scp *.pem*)"
          "Bash(scp *.key*)"
          "Bash(scp *id_rsa*)"
          "Bash(rsync *.env*)"
          "Bash(rsync *secret*)"
          "Bash(rsync *credential*)"
          "Bash(rsync *.pem*)"
          "Bash(rsync *.key*)"
          "Bash(rsync *id_rsa*)"
        ];
        # environment: only the built-in defaults. Fleet topology (org name,
        # forge groups, internal DNS zones, marketplace source) is exactly what
        # a shareable repo must not bake in — set the whole attrset from your
        # overlay to add it (the option replaces, it does not merge).
        environment = [ "$defaults" ];
      };
      description = "Auto-mode classifier rules written to settings.autoMode, asserted on every activation, whether or not claudeAgentDefaults sets defaultMode = \"auto\". User scope is the only scope Claude reads these from, so a provisioner is the only place they can live and stay reproducible. The default is neutral: generic git/IaC guard tiers, no fleet topology. Override the whole attrset from the overlay to describe your environment — see the tiering note above first.";
    };

    codexSettings = mkOption {
      type = types.attrs;
      default = { };
      description = "Non-secret Codex defaults written to /etc/codex/config.toml. User config.toml remains writable for trust decisions and UI changes and overrides these defaults. Auth/session files remain runtime state.";
    };

    codexMcpSources = mkOption {
      type = types.listOf types.path;
      default = [ ];
      description = "MCP JSON files from locked flake inputs or local Nix paths. Their mcpServers entries become native Codex mcp_servers in the system defaults; a codexSettings.mcp_servers entry of the same name is merged over one, so `enabled = false` keeps it configured but off. No plugin installer, skills, agents or Claude changes.";
    };

    codexAutoReview = mkOption {
      type = types.bool;
      default = false;
      description = "Enable native Codex Auto-review, a flakelab permission profile extending :workspace with network access disabled by default, command review rules, and automatic review for MCP/app approval requests. Routine workspace edits and exact MCP read grants run without review. Customize the profile and reviewer policy through codexSettings; no Claude hooks, skills or agents are installed.";
    };

    codexReadOnlyTools = mkOption {
      type = types.attrsOf (types.listOf types.str);
      default = { };
      example = {
        grafana = [ "list_datasources" ];
      };
      description = "Server name -> exact read-only tool names allowed without review when codexAutoReview is enabled. Unlisted tools require review. No wildcard grants.";
    };

    codexEnforcePermissions = mkOption {
      type = types.bool;
      default = false;
      description = "Enforce the flakelab profile, on-request approval, automatic reviewer, reviewer policy and sensitive command rules through native /etc/codex/requirements.toml. Requires codexAutoReview. User configuration remains writable; MCP/app per-tool approval modes remain defaults because Codex has no managed equivalent.";
    };

    claudeAutoUpdatesChannel = mkOption {
      type = types.enum [
        "stable"
        "latest"
      ];
      default = "stable";
      description = "Release channel Claude Code's first install starts on and its self-updater follows. Claude Code is the one tool this flake deliberately does not pin, so this is the only control over what lands unreviewed on every box.";
    };

    claudeCleanupPeriodDays = mkOption {
      type = types.ints.positive;
      default = 30;
      description = "Days Claude Code keeps an idle local transcript before its own cleanup deletes it: asserted into settings.json as cleanupPeriodDays. The state sync pulls a missing local session back only within this window, so a box whose transcripts live on in the state root (stateTranscripts) can set it low.";
    };

    codexCleanupPeriodDays = mkOption {
      type = types.nullOr types.ints.positive;
      default = null;
      example = 7;
      description = "Days a local Codex rollout (~/.codex/sessions/**/rollout-*.jsonl, ~/.codex/archived_sessions/**/*.jsonl, either one compressed to .zst) stays after its last entry: the daily user timer flakelab-codex-cleanup deletes one that is older, measured from the timestamp in its tail, once its copy in stateRoot (stateTranscripts) is complete: at the number of the rollout's (unpacked) last line with a top-level timestamp (the tail line its age is read from) a line with the same timestamp, and after it each of the rollout's lines or its redaction. Bytes are not compared, since a redacted copy is shorter. A rollout with no such copy, or one a running process holds open, stays whatever its age. Each run logs one line of counts. The state sync's pull and restore follow the same window: a missing rollout older than it stays in stateRoot, so a deleted one is not pulled back. That holds only when every box sharing the stateRoot sets this option: a box left at null pulls old rollouts back, and its push re-creates copies pruned from stateRoot. null schedules none and pulls every rollout. Needs stateRoot and stateTranscripts.";
    };

    laneCleanupRoot = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "/home/alice/git/worktrees/lanes";
      description = "Absolute path of a folder whose subfolders are disposable agent work areas (lanes: the clones, linked worktrees, build output and notes of one piece of work). The daily user timer flakelab-lane-cleanup deletes a lane once nothing in it outside its git directories changed for laneCleanupPeriodDays days (a fetch or `git status` writes only into those), no process has its executable, an open file, its working directory or an argument in it (read once per run and again just before the lane is moved), and its git work is clean and pushed: no uncommitted or untracked change, no stash, a remote, every branch and detached HEAD contained in a remote-tracking ref (a tag does not count: it goes with the lane), and no linked worktree outside the lane that still exists. A linked worktree of a repository elsewhere must be clean, pushed and unlocked; it is unregistered from that repository, whose other branches do not count. Every doubt keeps the lane: a folder it cannot read, one another user owns, a git error. Each run logs every lane it keeps with its reason, every lane it deletes with its count of git-ignored paths and of files outside any repository (what that lane loses), and one line of counts. Only real folders directly under the root are lanes; files, symlinks and dot-names stay. Processes of other users (root, containers) are checked by their arguments only, and a bind mount into a lane is not seen. null (the default) schedules none. Must not be /, the home directory, or the folder of or above repoPath, stateRoot, backupRoot or ~/git.";
    };

    laneCleanupPeriodDays = mkOption {
      type = types.ints.positive;
      default = 14;
      description = "Days a lane under laneCleanupRoot must stay unchanged outside its git directories before flakelab-lane-cleanup deletes it. Ignored while laneCleanupRoot is null.";
    };

    claudeOutputStyle = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "Concise";
      description = "Claude Code output style asserted into settings.outputStyle. Null leaves the key alone, so the style stays whatever /output-style last picked on the box. Name a built-in (\"Concise\", \"Explanatory\", \"Learning\") or a custom style from ~/.claude/output-styles.";
    };

    claudeAutoMemoryDirectory = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "~/.claude/projects/-home-alice/memory";
      description = "One auto-memory directory for every project, asserted into settings.autoMemoryDirectory. Null leaves the key alone, so each working directory keeps its own ~/.claude/projects/<slug>/memory. Claude Code takes an absolute path or a `~/` one and ignores any other form. With stateRoot set, naming a directory under ~/.claude/projects keeps it in the state sync.";
    };

    claudeAutoMemory = mkOption {
      type = types.nullOr types.bool;
      default = null;
      example = false;
      description = "Claude Code's auto memory, asserted into settings.autoMemoryEnabled. Null leaves the key alone, so it stays whatever `/memory` last set on the box. False: Claude Code neither reads nor writes the auto-memory directory, for a box whose notes live in one other store. `CLAUDE_CODE_DISABLE_AUTO_MEMORY` in a session's environment takes precedence over the key for that session.";
    };

    mcpShared = {
      gateway = mkOption {
        type = types.nullOr types.str;
        default = null;
        example = "developer@devbox";
        description = "SSH destination of the host that holds the shared MCP OAuth credentials. Null on that host itself: the adapters run locally. Every other box reaches them over SSH stdio (`flakelab mcp connect`), so no MCP HTTP listener is exposed and no token leaves the credential host. See mcp.md.";
      };
      servers = mkOption {
        type = types.attrsOf (
          types.submodule {
            options = {
              url = mkOption {
                type = types.str;
                description = "HTTPS MCP endpoint.";
              };
              callbackPort = mkOption {
                type = types.port;
                description = "Loopback OAuth callback port, 1024 or above and unique per account.";
              };
            };
          }
        );
        default = { };
        description = "OAuth MCP accounts registered in both Claude and Codex under their attribute names. Each name has its own credential directory on the credential host, including two accounts at the same URL. A name also set in claudeMcpServers or codexSettings.mcp_servers is overridden there for that client.";
      };
    };

    mcpBrowsers.headless = mkOption {
      type = types.bool;
      default = false;
      description = "Register `playwright-headless` in Claude and Codex, and as `flakelab_headless` when flakelab's agy plugin is enabled. Playwright runs a headless Chromium from nixpkgs with a fresh in-memory profile per server process on any target. Its snapshots and screenshots go to `/tmp/flakelab-playwright-headless`, not to `.playwright-mcp` in the client's working directory. It sits beside the Windows Chrome bridge (the `mcp-playwright` plugin) and changes nothing about it.";
    };

    claudeMcpServers = mkOption {
      type = types.attrsOf types.attrs;
      default = { };
      description = "Extra Claude user-scope MCP servers, merged into ~/.claude.json on every rebuild and removed from it again once dropped from here. Same shape as that file's own `mcpServers` entries. The servers this flake defines are already declared in nix/home/claude.nix; this is where per-developer ones go.";
    };

    claudeMcpDisabledServers = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [ "whatsapp" ];
      description = "Claude user-scope native MCP server names to exclude and remove from ~/.claude.json. Also remove the corresponding plugin from claudePlugins. Prevents automatic native fallback from restoring an opted-out server; other clients are unchanged. A name also declared in claudeMcpServers stays available for one session: `claude --mcp-config ~/.config/flakelab/claude-mcp/<name>.json`.";
    };

    claudeDeniedMcpServers = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [ "claude.ai Gmail" ];
      description = "MCP server names Claude Code refuses to load from any source, a claude.ai connector by its display name included; asserted whole as settings.deniedMcpServers.";
    };

    claudePluginMarketplaces = mkOption {
      type = types.listOf types.attrs;
      default = [ ];
      description = "Claude Code plugin marketplaces as `{ name; url; }`. `name` must match the marketplace's own .claude-plugin/marketplace.json — a wrong name fails every install silently. The first one that ships `recommended-permissions.json` or `recommended-ask.json` sets Claude's allow or ask tier on every `flakelab update`; a marketplace not listed here never does.";
    };

    claudePlugins = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Claude Code plugins to install. Bare names (\"agents\") resolve against the first marketplace; \"plugin@marketplace\" also works. An mcp-* plugin dropped from this list is uninstalled again, and so, with a note in the activation log, is a plugin this list does not name that its marketplace no longer offers (user scope).";
    };

    claudePluginsAbsent = mkOption {
      type = types.listOf (types.strMatching "[^@]+@[^@]+");
      default = [ ];
      example = [ "some-plugin@claude-plugins-official" ];
      description = "Claude Code plugins, as \"plugin@marketplace\", kept uninstalled from user scope on every activation, whether installed by hand or by an earlier claudePlugins, from any marketplace: one installed is uninstalled, which also drops its enabledPlugins key, and a key left in enabledPlugins without an installed plugin is removed. Only in a run whose plugin install and update step reported no failure; otherwise the removal is reported as pending and runs at the next `flakelab update`. A name may not also be in claudePlugins.";
    };

    # Opt-in bundle, not a default: it hands every session auto mode without the
    # consent prompt. An adopter who never asked for that must not get it from a
    # rebuild. Remote Control is claudeRemoteControl's decision, below.
    claudeAgentDefaults = mkOption {
      type = types.bool;
      default = false;
      description = "Enable the operator's agent-box bundle for Claude Code: settings.permissions.defaultMode = \"auto\" and skipAutoPermissionPrompt. It leaves remoteControlAtStartup and the env vars Remote Control needs alone: those are claudeRemoteControl's decision. Off by default: it is a policy an adopter must choose, not a side effect of installing Claude Code. Everything else claude.nix asserts (attribution, feedbackSurveyRate, installMethod, autoUpdatesChannel, autoMode, the `git push --mirror` deny floor) is written regardless.";
    };

    # Its own switch, apart from the trust bundle above: steering a session from
    # the Claude app is a different decision from auto-approving its tools.
    claudeRemoteControl = mkOption {
      type = types.bool;
      default = false;
      description = "Connect Claude Code's Remote Control at the start of every interactive session (settings.remoteControlAtStartup = true), so each one is steerable from claude.ai/code and the Claude app, and remove the four env vars (DISABLE_TELEMETRY, DO_NOT_TRACK, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC, DISABLE_GROWTHBOOK) that would defeat the feature-flag evaluation Remote Control depends on. Off by default: the session transcript is stored on Anthropic's servers while a session is connected, which an adopter must choose. Independent of claudeAgentDefaults: neither implies the other. Needs a full claude.ai login on the box and, on Team and Enterprise, the admin toggle.";
    };

    agy.rustMcpServers = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [ "hub" ];
      description = "Names of stateless HTTPS MCP servers to run through the Rust stdio bridge on flakelab mcp connect. Each must be an enabled native Codex server with an http_headers_helper returning only an Authorization bearer header. The helper is run for every POST. Shared OAuth accounts are unchanged.";
    };

    agy.instructions = mkOption {
      type = types.bool;
      default = false;
      description = "Include flakelab's shared instructions (files/config/agent-instructions.md, the target file and claudeMdExtra, without Claude-only permission tiers) in the Antigravity CLI plugin's always-on rule file ~/.gemini/config/plugins/flakelab/rules/AGENTS.md, beside the question-tool rule when questions.enable is also on. The plugin (with this, questions.enable or agy.enable) also carries hooks.json: the turn state `flakelab sessions` reads for an agy lane, and the notify.enable push.";
    };

    agy.enable = mkOption {
      type = types.bool;
      default = false;
      description = "Merge flakelab's agy declarations into the Antigravity CLI's own ~/.gemini/antigravity-cli/settings.json at every activation: agy.permissions.allow into permissions.allow, agy.trustedWorkspaces into trustedWorkspaces, and always read_file(/nix) and read_file(/run/current-system), without which agy's terminal sandbox cannot run a command on NixOS (it re-executes its own binary, whose loader is nix-ld), plus the selected ask_question tool with questions.enable. Every other key, rule (allow, ask, deny) and folder stays; an entry is removed only when an earlier generation declared it and this one does not. A missing or empty file counts as {}, a null value as none; a file that is not one JSON object, or whose permissions is not an object or whose permissions.allow or trustedWorkspaces is not a list, is left as it is, with an activation warning (which fails flakelab's health check). An unchanged file is not rewritten. A running agy applies the merge at its next own save or restart (known-issues.md). It also writes flakelab's agy plugin, whose hooks give `flakelab sessions` an agy lane's turn state. Off, the file is left as it is. On, activation also runs agy's official installer when ~/.local/bin/agy is missing or not executable (deferred while offline, when the installer fails or runs past 3 minutes, or when it leaves no executable agy), and never again once it is there: agy updates itself.";
    };

    # As claudeAgentDefaults: auto mode is a policy an adopter chooses.
    agy.agentDefaults = mkOption {
      type = types.bool;
      default = false;
      description = "With agy.enable, set agentMode = \"auto\" in agy's settings.json at every activation when it holds another mode and remove toolPermission when it is \"strict\" or \"always-proceed\" (both override auto mode), as claudeAgentDefaults sets Claude Code's defaultMode = \"auto\": agy approves workspace edits, reads outside the workspace (1.5.14 and later), runs commands in its terminal sandbox and evaluates the ones that must run outside it, asking only for risky ones. An unset agentMode is left unset: agy 1.5.7 and later start in auto mode without it, and remove an explicit \"auto\" from the file at their start (measured with 1.5.28), so setting it would rewrite the file at every activation; non-overriding toolPermission values (unset, \"request-review\", \"proceed-in-sandbox\") are also left untouched. agy offers auto mode only where unprivileged user namespaces work and not to business or enterprise accounts, and starts in default mode otherwise. Off, agentMode and toolPermission are left as they are.";
    };

    agy.allowNonWorkspaceAccess = mkOption {
      type = types.bool;
      default = false;
      description = "With agy.enable, converge allowNonWorkspaceAccess in agy's ~/.gemini/antigravity-cli/settings.json at every activation so all machines share a declared value. False (the default) removes any out-of-band allowNonWorkspaceAccess key (agy defaults to false, keeping file writes scoped to the workspace while auto mode still reads outside it); true writes allowNonWorkspaceAccess = true.";
    };

    agy.artifactReviewPolicy = mkOption {
      type = types.nullOr (
        types.enum [
          "asks-for-review"
          "agent-decides"
          "always-proceed"
        ]
      );
      default = null;
      description = "With agy.enable, set artifactReviewPolicy in agy's ~/.gemini/antigravity-cli/settings.json at every activation: whether agy waits for a review when it asks for feedback on an artifact such as an implementation plan. `always-proceed` never waits, which a detached lane needs; agy documents `agent-decides` as currently the same as `asks-for-review`. Null (the default) leaves agy's own value.";
    };

    agy.grantWorktreeGitDir = mkOption {
      type = types.bool;
      default = true;
      description = "When `flakelab sessions --start agy` starts a lane in a linked git worktree, add `write_file(<git-common-dir>)` to permissions.allow in ~/.gemini/antigravity-cli/settings.json so sandboxed git can commit, tracking the grant in ~/.local/state/flakelab/agy-lane-grants.json and pruning it once its worktrees are gone. Set to false when commands run outside agy's terminal sandbox so no global `.git` write grant is added and activation retracts previously tracked lane grants.";
    };

    agy.permissions.allow = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [
        "command(git status)"
        "mcp(server/tool)"
        "read_file(/path)"
      ];
      description = "Rules in agy's action(target) form, appended in this order to permissions.allow where missing, in agy's settings.json when agy.enable is on. agy ignores a rule it cannot parse. agy 1.5.28 does not save an \"always allow\" answer to settings.json, so a rule meant to last belongs here. No deny list is managed.";
    };

    agy.permissions.ask = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [
        "command(git push --force)"
        "command(regex:git push .* --force.*)"
      ];
      description = "Rules in agy's action(target) form, merged into permissions.ask in agy's settings.json when agy.enable is on, as agy.permissions.allow is. agy asks before an action an ask rule matches, also when an allow rule covers it: an allowed command prefix covers every flag after it and skips agy's automatic check, so the forms that must still ask belong here. A `regex:` command rule is matched token by token, each pattern token against the command's token at that position (measured on agy 1.5.30).";
    };

    agy.trustedWorkspaces = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [ "/home/user/git/project" ];
      description = "Absolute folders added to trustedWorkspaces in agy's settings.json when agy.enable is on, so agy starts in them without its trust prompt. agy trusts each folder exactly (1.5.28): a trusted parent, a git root included, does not cover its subfolders, so list every folder an agy session starts in.";
    };

    agy.cleanupPeriodDays = mkOption {
      type = types.nullOr types.ints.positive;
      default = null;
      example = 7;
      description = "Days a local agy conversation (its database ~/.gemini/antigravity-cli/conversations/<uuid>.db and its folder brain/<uuid>/) stays after its last change, the newest of its transcript's last created_at and the database's and transcript's modification times. With agy.enable, the daily user timer flakelab-agy-cleanup deletes one that is older once its transcript's copy in stateRoot (stateTranscripts, <stateRoot>/agy/conversations/<uuid>.jsonl) is complete: at the number of its last line with a created_at the same created_at, and after it each of its lines or its redaction. The database goes through agy's own `agy conversations clean`, which also drops the conversation from agy's list, and the folder after it. A conversation a process holds open (its database, its presence lock or its transcript, checked again just before the delete), one with a link on its transcript's path or in place of its database, one without a transcript, one without a complete copy and one that agy's conversation_summaries.db lists without its <uuid>.meta.json beside the copy (the delete takes that row, the one record of its workspace and parent) stay whatever their age; an unreadable conversation_summaries.db keeps every conversation without that file and fails the run. The copy keeps a cleaned conversation readable, not resumable: it carries the transcript only, not the database agy resumes from, nor the folder's artifacts and attachments. The state sync never pulls an agy transcript back, so a cleaned conversation stays gone on every box. Each run logs one line of counts. null schedules none. Needs stateRoot and stateTranscripts. The timer looks for agy only in ~/.local/bin, where agy installs itself.";
    };

    # As claudeRemoteControl: its own decision, since the conversation becomes reachable through
    # Google's service. agy has no setting for it, only the flag and the slash command.
    agy.remoteControl = mkOption {
      type = types.bool;
      default = false;
      description = "Turn on the Antigravity CLI's Remote Control in every agy lane that `flakelab sessions` starts or resumes, so its approval prompts and questions can be answered at antigravity.google.com on another device as well as in the terminal: agy has no hook for a waiting prompt, so nothing else outside the terminal can answer one. A lane starts with `agy --remote-control`. agy drops a first prompt beside the flag (google-antigravity/antigravity-cli#2337), so under sessionsBackend = herdr the brief is sent as the lane's first message; under tmux, with `--here` and for a prompt among the words after `--` the prompt wins, and the lane starts without Remote Control and says so. Off by default: while a lane runs, its conversation is reachable through Google's service for the signed-in Google account, which an adopter must choose. An agy started outside `flakelab sessions`, or one that `--open` resumes in a terminal tab on a box without tmux, is not touched; type `/remote-control` there.";
    };

    agy.lanePath = mkOption {
      type = types.listOf (types.strMatching "/[^:]*");
      default = [ ];
      description = "Folders (absolute paths) appended to PATH in every agy lane that `flakelab sessions` starts or resumes in tmux or Herdr, after the lane's own PATH: the commands that skills of an agy plugin name, as Claude Code adds its plugins' `bin` folders for its sessions. agy has no setting for it. An agy started by hand does not get them, nor one that `--open` resumes in a terminal tab on a box without tmux.";
    };

    agy.approvals = mkOption {
      type = types.bool;
      default = false;
      description = "Add a PreToolUse hook on MCP tool calls to agy's flakelab plugin (needs questions.enable). agy asks in its terminal before an MCP tool that no allow rule of ~/.gemini/antigravity-cli/settings.json covers, and nothing outside that terminal can answer the prompt. The hook runs first: such a call becomes one question-inbox record with the call's whole arguments and the options Allow once and Deny, answerable from the phone, the watch or the Home Assistant inbox. Allow once runs the call, Deny refuses it, and a reply that is neither refuses it and reaches the agent as the reason. agy shows no prompt while the hook waits; after 25 minutes without an answer, or when the inbox is unreachable, agy asks in the terminal as before. A call an allow rule covers, print mode (agy -p, which refuses such a call itself) and --dangerously-skip-permissions never reach the inbox. Shell commands are not covered: a hook cannot approve a command agy would ask for (agy 1.5.29, measured), so those are for allow rules (agy.permissions.allow). A running agy keeps the hooks it started with.";
    };

    questions.enable = mkOption {
      type = types.bool;
      default = false;
      description = "Register the shared ask_question MCP tool in Claude, Codex and the Antigravity CLI (agy; as the plugin `flakelab` in ~/.gemini/config/plugins/flakelab, shared with agy.instructions and leaving agy's own ~/.gemini/config/mcp_config.json alone, with ask_question eagerly registered as mcp_flakelab_questions_ask_question). In Claude Code it also adds a PermissionRequest hook on the native AskUserQuestion dialog, which sends that dialog's questions to the same inbox and answers it once the phone answered them all; the agy plugin carries a rule that names the tool to use. Questions and replies are retained by the flakelab_questions Home Assistant integration. Reads NOTIFY_WEBHOOK_URL at runtime from the secret render; the question endpoint adds -questions. Requires the HA integration; tool approvals and other native dialogs are not intercepted.";
    };

    questions.nativeDialogs = mkOption {
      type = types.bool;
      default = false;
      description = "With questions.enable, keep the Claude and agy question MCP out of interactive sessions. Their flakelab launchers add it for print mode only. Claude's phone hook, agy's approval hook and the Codex question server stay enabled as configured. See remote-sessions.md.";
    };

    openspec = {
      enable = mkOption {
        type = types.bool;
        default = false;
        description = "Install the pinned OpenSpec CLI (https://github.com/Fission-AI/OpenSpec) on PATH with OPENSPEC_TELEMETRY=0, and install its version-matched global workflow skills as regular files into ~/.claude/skills (with installClaude) and ~/.agents/skills (with installCodex or agy.enable, which both Codex and agy read). Each managed skill directory carries a .flakelab-managed marker; unmanaged or symlinked paths are left untouched with an activation warning, and disabling the option removes only recorded managed directories.";
      };
      profile = mkOption {
        type = types.enum [
          "core"
          "all"
        ];
        default = "core";
        description = "Which OpenSpec workflow skills to install globally when openspec.enable is on. `core` installs the upstream default profile (openspec router plus explore, propose, apply, update, sync and archive — 7 skills). `all` adds the expanded workflows (new, continue, ff, verify, bulk-archive and onboard — 13 skills).";
      };
    };

    # Legacy notification hooks (remote-sessions.md).
    notify = {
      enable = mkOption {
        type = types.bool;
        default = false;
        description = "Write a Claude Code Notification hook that runs `flakelab notify`, which posts the event, the directory and the `flakelab sessions --attach <id>` line to an ntfy topic (NTFY_URL, NTFY_TOKEN), a JSON webhook such as Home Assistant's /api/webhook/<id> (NOTIFY_WEBHOOK_URL), or both. A target the environment lacks is read at use time from the sops render /run/secrets/flakelab-env or ~/.config/flakelab/secrets.env, never from the store; with sopsSecretsFile, set sopsKeyFiles.NOTIFY_WEBHOOK_URL = null so the webhook URL, its credential, stays out of every process's environment. Redundant with the Claude app's own push where Remote Control is on; it is for Codex (whose `notify` hook in ~/.codex/config.toml calls `flakelab notify --codex`), for agy (a Stop hook in the flakelab agy plugin, written with agy.enable, agy.instructions or questions.enable, runs `flakelab notify --agy` once a turn has fully ended) and for anyone without the app. Off, a hook this option wrote is removed again; a hand-added one is left alone.";
      };
      events = mkOption {
        type = types.listOf types.str;
        default = [
          "permission_prompt"
          "idle_prompt"
          "agent_needs_input"
          "quota_auto_resume_pending"
          "quota_auto_resume_fired"
        ];
        description = "The Notification types the hook fires on (its matcher is these joined with |).";
      };
    };

    # mosh beside sshd on the VM (remote-sessions.md): roaming and a
    # sleeping phone survive; the UDP range 60000-61000 is opened by the
    # NixOS module. Nothing for wsl, where no port can be opened from inside.
    mosh.enable = mkOption {
      type = types.bool;
      default = false;
      description = "proxmox-vm only: programs.mosh, a mosh-server beside sshd for clients on a flaky link or a changing address (a phone over WireGuard). The NixOS module opens UDP 60000-61000; sshd itself is unchanged. Ignored on wsl.";
    };

    # The browser dashboard (remote-sessions.md): the dashboard and, on top,
    # a terminal in a browser tab. Both user services, both behind the one
    # token `flakelab web --print-token` shows.
    web = {
      enable = mkOption {
        type = types.bool;
        default = false;
        description = "Run `flakelab web` as the user service flakelab-web: the dashboard over the stored logins (windows, switch) and the running sessions (host window, start one as `flakelab sessions --start` does on the configured host), every API call but /api/health behind the bearer token in ~/.local/state/flakelab/web/token, made on the first start. Bind it to the box's WireGuard address to reach it from a phone; it refuses every-interface binds.";
      };
      bind = mkOption {
        type = types.str;
        default = "127.0.0.1";
        example = "10.66.0.2";
        description = "The address the dashboard and the terminal listen on: loopback, or the box's WireGuard address. Never a public interface. On the proxmox-vm target an address off loopback opens `port` in the NixOS firewall; a wsl distro cannot open a port from inside.";
      };
      port = mkOption {
        type = types.port;
        default = 8321;
        description = "The dashboard's port.";
      };
      terminal = mkOption {
        type = types.bool;
        default = false;
        description = "Also run ttyd as the user service flakelab-ttyd: a terminal in a browser tab attached to the agents tmux session (created when absent). It listens on a Unix socket in the runtime directory with no credential of its own; the dashboard is its only door, tunnelling /terminal/ for a browser that holds a session the API issued against the token, and `flakelab web --rotate-token` ends every such session. A shell in a browser tab behind a long-lived token is the price of no SSH app on the phone; keep it on the tunnel.";
      };
      tmuxSession = mkOption {
        type = types.str;
        default = "agents";
        description = "The tmux session the browser terminal attaches: the one `flakelab sessions --start` hosts windows in.";
      };
      logo = mkOption {
        type = types.nullOr types.path;
        default = null;
        example = "./web-logo.svg";
        description = "An image (svg, png, ico, jpg or webp) the dashboard shows as its heading mark and tab icon, served at /logo without the token like the page itself. null shows an accent square. The file is copied into the store, so an overlay keeps it beside its flake.";
      };
    };

    claudeMdExtra = mkOption {
      type = types.lines;
      default = "";
      description = "Extra markdown appended INSIDE the managed blocks of ~/.claude/rules/AGENTS.md, with installCodex ~/.codex/AGENTS.md ($CODEX_HOME/AGENTS.md when the activation environment sets CODEX_HOME), and with agy.instructions ~/.gemini/config/plugins/flakelab/rules/AGENTS.md, after the neutral text this repo ships (files/config/agent-instructions.md), so the clients work from the same rules. Where personal workflow rules go — which forge CLI to use for which remote, agent and skill preferences, post-merge housekeeping. The shipped half stays limited to facts about the distro itself, so an adopter is not handed someone else's workflow.";
    };

    whatsappMcpDir = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Absolute path to the whatsapp-mcp-server checkout; null skips the WhatsApp server for both agents. Depends on your gitlabGroups, since clones follow the GitLab namespace.";
    };

    bitwardenServer = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Endpoint the Bitwarden CLI is pointed at (`bw config server`), rewritten on every activation when it differs. null leaves the CLI on whatever endpoint it already has — its own default is US, so set this (e.g. \"https://vault.bitwarden.eu\") when your vault lives in another region and `bw login` fails against US.";
    };

    extraReposDirs = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Extra roots the gitcheck alias scans beyond ~/git — e.g. a Windows-mount tree still holding clones that exist nowhere else. gitclean, which deletes, stays on ~/git; `gitcleaner --repos-dir <dir>` covers one of these on demand.";
    };

    backupRoot = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Absolute path of the flakelab backup payload root (secrets, keys, per-host config); null resolves to `\${repoPath}-payload`, a sibling of the overlay on the same mount: beside it so it survives re-provisioning like the overlay does, never inside it because every `nix` command given the overlay copies the whole directory into the world-readable store. Must not be under repoPath. A target with no such mount (nothing survives a proxmox-vm guest's own disk across re-provisioning) points this at a mount that outlives it instead.";
    };

    stateRoot = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Absolute path of a directory for the SHAREABLE backup state — the merged zsh history, Claude auto-memory and Codex memories, and (with stateTranscripts) Claude transcripts, Codex sessions and agy conversation transcripts — so it can be replicated between machines by whatever folder-sync client you already run (Syncthing, Dropbox, rclone, a NAS client, nothing at all). null keeps everything in the payload (backupRoot) as before. Must be a plain directory, never a git checkout (sync clients write conflict copies of .git internals) and never inside repoPath. Credentials and host-specific config never go there. Exported as FLAKELAB_STATE_ROOT to `flakelab backup`.";
    };

    stateTranscripts = mkOption {
      type = types.bool;
      default = false;
      description = "Also keep Claude Code session transcripts (~/.claude/projects/<slug>/*.jsonl) and Codex sessions (~/.codex/sessions/**/*.jsonl) in stateRoot, grow-only in both directions, and agy conversation transcripts (~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/transcript_full.jsonl, as <stateRoot>/agy/conversations/<uuid>.jsonl), pushed only: without its database agy cannot resume a conversation, so a copy is for reading and is never pulled or restored. Off by default and separate from memory on purpose: a transcript is the verbatim text of every session — large, growing, and including anything ever pasted — so opting in means that folder, and whatever replicates it, holds that. Ignored when stateRoot is null. Under stateSyncthing, a box that leaves this off does not take the transcript trees from the folder either: syncthing-init writes them into <stateRoot>/.stignore with this off, and with it on posts an empty list, which deletes that file. Patterns of your own go in services.syncthing.settings.folders.<folderId>.ignorePatterns, which joins this list. Trees an earlier sync left on the box stay until deleted by hand (known-issues.md).";
    };

    stateTranscriptSecrets = mkOption {
      type = types.enum [
        "review"
        "redact"
      ];
      default = "review";
      description = "What the secret gate does with a secret it finds in a transcript. Under both, the synced copy carries [REDACTED:<rule>] in its place and the secret itself never reaches stateRoot. `review` also holds the finding for `flakelab backup --review-secrets`, which asks per secret whether the LOCAL transcript is scrubbed too — a question that returns with every new secret a session captures. `redact` lets the redacted copy stand as the ruling: nothing is held, nothing is asked, the local file is left as it is. A delete already ruled elsewhere in the fleet is offered under both, since only this box can apply it to its own files. Ignored unless stateTranscripts is set. Exported as FLAKELAB_STATE_TRANSCRIPT_SECRETS.";
    };

    sopsSecretsFile = mkOption {
      type = types.nullOr types.path;
      default = null;
      description = "The overlay's age-encrypted sops DOTENV file (the encrypted twin of ~/.config/flakelab/secrets.env). Non-null wires sops-nix (nix/secrets.nix): the file is decrypted at activation into the /run/secrets ramfs and the zsh init sources it from there, and never the legacy home file: an enrolled box whose render is absent starts with no secrets rather than stale ones. A `path`, so the ciphertext is copied into the world-readable Nix store — which is exactly what ciphertext is for; the plaintext never leaves /run. Decryption needs the host identity at `sopsAgeKeyFile` to be enrolled in the file's .sops.yaml recipients BEFORE this is set, or the next activation fails loudly.";
    };

    sopsKeyFiles = mkOption {
      type = types.attrsOf (types.nullOr types.str);
      default = { };
      example = {
        HUB_KEY = ".config/flakelab/hub.key";
      };
      description = "Variables of the sops render that never reach the shell: each is written to its own owner-only file (attribute: the variable, value: the path under the home directory) after every render, for a client that reads its credential from a file, such as an MCP headers helper, and the zsh init leaves it out of the environment it exports. A variable missing from the render removes its file; null keeps a variable out of the shell without writing one. Needs sopsSecretsFile.";
    };

    sopsAgeKeyFile = mkOption {
      type = types.str;
      default = "/var/lib/sops-nix/key.txt";
      description = "Absolute path of this host's age identity (the ONE plaintext-at-rest sops leaves), read by sops-nix at activation; generate it with `age-keygen -o <path>` and enrol the printed recipient (README \"Secrets\"). The default sits on the root filesystem — fine for a box whose disk image is never captured whole; a guest that IS image-backed points this at its excluded secrets disk instead (say /var/lib/secrets/age.key on a second virtual disk with backup=false). Only read when `sopsSecretsFile` is set.";
    };

    stateSyncInterval = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "systemd time span (OnUnitActiveSec syntax, e.g. \"30min\") between runs of `flakelab backup --state-only` — the narrow sync that moves ONLY the state-root categories (merged history, Claude and Codex memory, transcripts) in both directions, takes no snapshot and never touches the payload. null schedules none, leaving the state root to the daily full backup's push and manual `--restore` pulls. Needs stateRoot (without a root there is nothing to sync) but NOT backupAutostart: the two timers are independent, so a box that must not run the unattended daily payload pass — a guest whose backup root is a soft network mount, say — still converges its state root. While it is scheduled, a Claude Code SessionEnd hook also starts the sync when a session closes, so a finished session does not wait out the period.";
    };

    stateSyncthing = mkOption {
      type = types.nullOr (
        types.submodule {
          options = {
            hubDeviceId = mkOption {
              type = types.str;
              description = "Full device ID of the always-on hub every box shares the state root with. The hub holds the folder as Receive Encrypted: it stores ciphertext and never the password.";
            };
            hubName = mkOption {
              type = types.str;
              default = "hub";
              description = "Local name of the hub device in this box's Syncthing config.";
            };
            hubAddresses = mkOption {
              type = types.listOf types.str;
              default = [ "dynamic" ];
              description = "Where this box dials the hub, e.g. [ \"tcp://hub.example:22000\" \"dynamic\" ]. A box behind NAT (a WSL distro) only dials out, so one side must be reachable.";
            };
            folderId = mkOption {
              type = types.str;
              default = "flakelab-state";
              description = "Syncthing folder ID of the state root; the same on every box and on the hub.";
            };
            passwordEnvKey = mkOption {
              # An environment variable name and nothing else: nix/state-syncthing.nix
              # puts it into a sed pattern unescaped, which this shape keeps literal.
              type = types.strMatching "^[A-Za-z_][A-Za-z0-9_]*$";
              description = "Key in the sops render /run/secrets/flakelab-env that holds the folder's encryption password: an environment variable name (letters, digits, underscores). The same password on every box; losing it leaves the hub copy unreadable.";
            };
            configDir = mkOption {
              type = types.nullOr types.str;
              default = null;
              description = "Where Syncthing keeps its config, device key and the folder password it was handed; null is ~/.config/syncthing. Syncthing writes both in cleartext, so a box whose root disk is imaged into backups points this at a backup-excluded disk. A path outside the home is created for `username` (0700) and the services wait for its mount; the index database stays in ~/.local/state/syncthing either way.";
            };
            guiAddress = mkOption {
              type = types.str;
              default = "127.0.0.1:8384";
              description = "Where this box's Syncthing GUI and REST API listen. Keep it on loopback: the box's GUI carries no login.";
            };
            trustedHub = mkOption {
              type = types.nullOr (
                types.submodule {
                  options = {
                    name = mkOption {
                      type = types.str;
                      default = "trusted-hub";
                      description = "Local name of the trusted device in this box's Syncthing config; it must differ from hubName.";
                    };
                    deviceId = mkOption {
                      type = types.str;
                      description = "Full device ID of the trusted device; it must differ from hubDeviceId.";
                    };
                    addresses = mkOption {
                      type = types.listOf types.str;
                      default = [ "dynamic" ];
                      description = "Where this box dials the trusted device, e.g. [ \"tcp://hub2.example:22000\" \"dynamic\" ].";
                    };
                  };
                }
              );
              default = null;
              description = "A second device beside the hub that gets the state root in plaintext. The hub is the backup: it holds the folder Receive Encrypted and never gets the password. The trusted device is the processing replica: the folder is shared with it without an encryption password, so it stores plaintext and must sit on a disk you trust as much as the box's own. null adds no device and leaves the hub the folder's only peer.";
            };
          };
        }
      );
      default = null;
      description = "Replicate stateRoot with Syncthing through one untrusted hub instead of an external sync client. Non-null runs Syncthing as `username` with stateRoot as its only folder, shared with the hub under an encryption password read from the sops render, so the hub (and whatever stores its disk) never sees plaintext. Needs stateRoot on a Linux path (not a /mnt Windows mount) and sopsSecretsFile. The hub must list this box's device ID and hold the folder as Receive Encrypted; the box's ID is `syncthing device-id --config ~/.config/syncthing`.";
    };

    pruneSchedule = mkOption {
      type = types.nullOr types.str;
      default = "daily";
      description = "systemd calendar expression (OnCalendar syntax) for pruning what grows without bound: Docker's unused images, stopped containers and build cache older than a week (`virtualisation.docker.autoPrune`; volumes stay), and through the `flakelab-prune` user timer unused uv and pre-commit cache entries, Codex releases other than the current one, `~/.platformio` and `~/.cache/huggingface` once nothing in them was written for 30 days, npx's package folders under `~/.npm/_npx` once neither a folder nor anything in it changed (mtime or ctime) for 7 days, and entries of PlatformIO's build cache `~/.buildcache` unused for more than 7 days (an SCons cache: a hit refreshes an entry's mtime; the top level stays). A Codex release, cache folder or npx folder that a running process executes from, holds open, runs in or names as an argument stays. Persistent: a box that was off at the slot catches up at its next start. null schedules none.";
    };

    tmpCleanupPeriodDays = mkOption {
      type = types.nullOr types.ints.positive;
      default = null;
      example = 7;
      description = "wsl only: days an entry in /tmp may stay unchanged before the daily systemd-tmpfiles-clean deletes it. Set, it replaces systemd's packaged tmpfiles.d/tmp.conf with `q /tmp 1777 root root cmM:<days>d`: a file's age counts its modification and change times, a directory's its modification time, and access time no longer counts, so a scan that only reads /tmp keeps nothing alive. Files are aged one by one, so an old file goes even inside a tree still in use; a process can exempt a tree by holding a BSD lock (flock) on it. /var/tmp keeps the stock 30 days. null keeps the stock rule: 10 days, access time included. Ignored on proxmox-vm.";
    };

    sessionsAutosaveInterval = mkOption {
      type = types.nullOr types.str;
      default = "5min";
      description = "systemd time span (OnUnitActiveSec syntax) between snapshots of the running Claude Code sessions (`flakelab sessions --autosave`) — the list `flakelab sessions --resume` / `--open` brings back after a crash or a hard reset. One file per boot beside the saves (in stateRoot when set), rewritten only when the running set changed and never with an empty list, so the file a crash leaves behind is exactly what was open and survives the reboot. null schedules none.";
    };
  };
}
