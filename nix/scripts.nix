# Wrappers around files/scripts, with a pinned PATH each.
# `cfg` is the flakelab option set, so every field read below is already typed and
# defaulted and nothing here needs an `or` fallback.
{ pkgs, cfg }:
let
  inherit (pkgs) lib;
  # From the flake source, not repoPath: an overlay's repoPath has no files/scripts.
  s = ../files/scripts;
  # For nix-overlay-generate alone, which requires templates/overlay/ and profiles/
  # next to itself: a store path shaped like the repo root, holding only what the
  # script reads. Not `../.`, which materialises a second full copy of the tree.
  # Add to this list when the script learns to read anything else from its checkout,
  # or it dies in installed mode while checkout mode stays green.
  srcRoot = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../files/scripts/nix-overlay-generate
      ../files/scripts/lib/overlay-git.zsh
      ../templates/overlay
      ../profiles
    ];
  };
  # What lib/overlay-git.zsh measures a plain-directory overlay's first commit
  # against. Named, because a store path cannot start with a dot.
  overlayGitignore = builtins.path {
    path = ../templates/overlay/.gitignore;
    name = "flakelab-overlay-gitignore";
  };
  zsh = "${pkgs.zsh}/bin/zsh";
  bin = lib.makeBinPath;
  # Backups must land somewhere that survives distro re-provisioning.
  # Beside repoPath, never under it: every `nix` command given the overlay copies
  # the whole directory into the world-readable store, .gitignore or not, and the
  # payload is keys and cleartext secrets. setup-wsl-nix.ps1 (Get-PayloadRoot) and
  # nix-overlay-generate apply the same `-payload` rule on their side.
  backupRoot =
    if cfg.backupRoot == null then
      "${cfg.repoPath}-payload"
    else
      lib.throwIf (cfg.backupRoot == cfg.repoPath || lib.hasPrefix "${cfg.repoPath}/" cfg.backupRoot)
        "flakelab.backupRoot (${cfg.backupRoot}) is inside repoPath (${cfg.repoPath}): nix copies the overlay directory whole into the world-readable store, so the payload - keys, cleartext secrets - must live outside it. Leave it null for ${cfg.repoPath}-payload."
        cfg.backupRoot;
  # The secrets file the shell sources, as zsh.nix picks it: exactly one, no fallback.
  # $HOME expands in the wrapper, so a moved home is followed.
  secretsSource =
    if cfg.sopsSecretsFile != null then
      "/run/secrets/flakelab-env"
    else
      ''"$HOME/.config/flakelab/secrets.env"'';
  # The setup script the remedy for a Windows OpenSSH Server that accepts passwords copies to
  # Windows and runs elevated (files/scripts/lib/windows-sshd.zsh); only the wsl target has one.
  opensshHostEnv = lib.optionalString (
    cfg.target == "wsl"
  ) "export FLAKELAB_OPENSSH_HOST_PS1=${../files/config/windows/enable-openssh-host.ps1}";
  # Where a key is added, for messages: the render is not edited, its ciphertext is.
  secretsName =
    if cfg.sopsSecretsFile != null then
      lib.escapeShellArg "the overlay's sops secrets (sopsSecretsFile)"
    else
      secretsSource;
in
# `rec`, because wrappers pin sibling wrappers: nix-update and nix-update-all pin
# switch-result; web pins accounts and claude-sessions.
rec {
  mcp = (import ./mcp-clients.nix { inherit pkgs cfg; }).launcher;

  # The file nix.conf `!include`s for GitHub's access token (nix/nix-access-tokens.nix). Only
  # this path is in the store; the token is rendered into it at run time.
  nixAccessTokensFile = "/run/flakelab-nix/access-tokens.conf";

  # Not a `flakelab` subcommand: run as the login by flakelab-nix-access-tokens.service and by
  # nix-update, which pin it. Its PATH is pinned whole, as the unit has none worth inheriting.
  nix-access-tokens = pkgs.writeShellScriptBin "flakelab-nix-access-tokens" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
      ]
    }
    export FLAKELAB_SECRETS_NAME=${secretsName}
    exec ${zsh} ${s}/nix-access-tokens --source ${secretsSource} --out ${nixAccessTokensFile} "$@"
  '';

  clone-repos = pkgs.writeShellScriptBin "clone-repos" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.openssh
        pkgs.coreutils
        pkgs.gnugrep
        pkgs.findutils
      ]
    }:$PATH
    exec ${zsh} ${s}/clone-repos "$@"
  '';

  activate-hooks = pkgs.writeShellScriptBin "activate-hooks" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.pre-commit
        pkgs.gnumake
        pkgs.findutils
        pkgs.gnugrep
        pkgs.coreutils
        pkgs.gnused
      ]
    }:$PATH
    exec ${zsh} ${s}/activate-hooks "$@"
  '';

  # Every sweep parses forge JSON; gh is probed only for a github.com remote.
  gitchecker = pkgs.writeShellScriptBin "gitchecker" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.jq
        pkgs.glab
        pkgs.gh
        pkgs.coreutils
        pkgs.findutils
        pkgs.gnugrep
      ]
    }:$PATH
    exec ${zsh} ${s}/gitchecker "$@"
  '';

  # The mutating half of the sweep, sharing gitchecker's discovery and forge routing.
  gitcleaner = pkgs.writeShellScriptBin "gitcleaner" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.jq
        pkgs.glab
        pkgs.gh
        pkgs.coreutils
        pkgs.findutils
        pkgs.gnugrep
      ]
    }:$PATH
    exec ${zsh} ${s}/gitcleaner "$@"
  '';

  # No gh: GitLab-only, and the script refuses other forges itself.
  gitpublisher = pkgs.writeShellScriptBin "gitpublisher" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.jq
        pkgs.glab
        pkgs.coreutils
        pkgs.gnugrep
      ]
    }:$PATH
    exec ${zsh} ${s}/gitpublisher "$@"
  '';

  # Wrapped so it is callable by hand: its output is what a discovery gap is debugged
  # with.
  glab-group-projects = pkgs.writeShellScriptBin "glab-group-projects" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.glab
        pkgs.jq
        pkgs.coreutils
      ]
    }:$PATH
    exec ${zsh} ${s}/glab-group-projects "$@"
  '';

  # --save lands under FLAKELAB_STATE_ROOT, so the list replicates with the
  # transcripts it names. tmux is the session host --start / --attach / --open
  # use; the same package the user's shell has, so a view and the server agree.
  # ~/.local/bin holds the tools a --start window runs (the native installs of
  # Claude Code and Codex); the window gets this PATH, so a caller with
  # no login environment (the dashboard's service) still starts them. The
  # managed Claude launcher (nix/home/claude.nix) comes first: `claude` in a
  # window is then tycswap's start, as in a login shell, not the native binary.
  # python3 runs lib/codex_threads.py (Codex lanes, the table's STATE) and git
  # tells it a lane folder's repository root, which Codex keys trust by.
  # A caller without the login environment gets the placement broker too, so a
  # detached Claude window can ask its placement on the phone (start_session).
  claude-sessions = pkgs.writeShellScriptBin "claude-sessions" ''
    export FLAKELAB_SESSIONS_BACKEND=${lib.escapeShellArg cfg.sessionsBackend}
    ${lib.optionalString (cfg.installTycswap && cfg.questions.enable) ''
      export TYCSWAP_PLACEMENT_BROKER="''${TYCSWAP_PLACEMENT_BROKER:-${
        (import ./mcp-clients.nix { inherit pkgs cfg; }).servers.flakelab-questions.command
      }}"
    ''}
    ${lib.optionalString (cfg.stateRoot != null) ''
      export FLAKELAB_STATE_ROOT=${lib.escapeShellArg cfg.stateRoot}
    ''}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
        pkgs.procps
        pkgs.gnugrep
        pkgs.gawk
        pkgs.jq
        pkgs.tmux
        (pkgs.python3.withPackages (ps: [ ps.pyte ]))
        pkgs.git
      ]
    }${lib.optionalString cfg.installTycswap ":${pkgs.tycswap}/bin"}${
      lib.optionalString (cfg.sessionsBackend == "herdr") ":${pkgs.herdr-core}/bin"
    }:$HOME/.local/share/flakelab/claude/bin:$HOME/.local/bin:$PATH
    exec ${zsh} ${s}/claude-sessions "$@"
  '';

  # After an auto-switch tick: tells Claude sessions parked on a usage-limit banner
  # to go on once the live account of their store has room for the limit they hit.
  claude-wake-parked = pkgs.writeShellScriptBin "claude-wake-parked" ''
    export FLAKELAB_SESSIONS_BACKEND=${lib.escapeShellArg cfg.sessionsBackend}
    ${lib.optionalString (cfg.stateRoot != null) ''
      export FLAKELAB_STATE_ROOT=${lib.escapeShellArg cfg.stateRoot}
    ''}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
        pkgs.gnugrep
        pkgs.gawk
        pkgs.jq
        pkgs.tmux
        (pkgs.python3.withPackages (ps: [ ps.pyte ]))
      ]
    }${lib.optionalString cfg.installTycswap ":${pkgs.tycswap}/bin"}:$PATH
    exec ${zsh} ${s}/claude-wake-parked "$@"
  '';

  # What a bare `flakelab` opens at a terminal. stty is the one tool it runs;
  # the caller's PATH is kept aside and restored before the chosen command runs,
  # so that command's own wrapper sees the PATH a typed `flakelab <command>` has.
  flakelab-menu = pkgs.writeShellScriptBin "flakelab-menu" ''
    export FLAKELAB_CALLER_PATH="$PATH"
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
      ]
    }:$PATH
    exec ${zsh} ${s}/flakelab-menu "$@"
  '';

  # agy's PreInvocation and Stop hook (nix/home/tooling.nix): the turn state `flakelab sessions` reads.
  agy-hook = pkgs.writeShellScriptBin "agy-hook" ''
    exec ${pkgs.python3}/bin/python3 ${s}/lib/agy_lane.py hook
  '';

  # The endpoints are read from the secrets at use time; nothing is baked in.
  notify = pkgs.writeShellScriptBin "notify" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
        pkgs.jq
        pkgs.curl
      ]
    }:$PATH
    exec ${zsh} ${s}/notify "$@"
  '';

  # The dashboard: python3 from the store, the page from the store, the two
  # commands it shells out to by their wrappers so their pinned PATHs hold.
  web = pkgs.writeShellScriptBin "web" ''
    export FLAKELAB_WEB_STATIC=${../files/config/web}
    export FLAKELAB_WEB_TYCSWAP=${lib.getExe pkgs.tycswap}
    export FLAKELAB_WEB_SESSIONS=${claude-sessions}/bin/claude-sessions
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
        pkgs.python3
      ]
    }:$PATH
    exec ${zsh} ${s}/web "$@"
  '';

  report-stale-repos = pkgs.writeShellScriptBin "report-stale-repos" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.glab
        pkgs.jq
        pkgs.git
        pkgs.coreutils
      ]
    }:$PATH
    exec ${zsh} ${s}/report-stale-repos "$@"
  '';

  # tr/sed strip the UTF-16 nulls wsl.exe output carries.
  get_current_wsl_distro_name = pkgs.writeShellScriptBin "get_current_wsl_distro_name" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
        pkgs.gnused
      ]
    }:$PATH
    exec ${zsh} ${s}/get_current_wsl_distro_name "$@"
  '';

  # The Windows tray for the dashboard behind tycswapAppPort, installed from the
  # flake's pin: files/scripts/tycswap-tray.ps1 over PowerShell, driven by
  # nix-tycswap-tray (`flakelab tray`). The exe is referenced only where a tray is
  # configured, so a box without one never fetches it; the script reads an unset
  # port as "no tray" and exits 0.
  trayConfigured = cfg.target == "wsl" && cfg.installTycswap && cfg.tycswapAppPort != null;
  trayEnv = lib.optionalString trayConfigured ''
    export FLAKELAB_TYCSWAP_APP_PORT=${toString cfg.tycswapAppPort}
    export FLAKELAB_TYCSWAP_VERSION=${pkgs.tycswap.version}
    export FLAKELAB_TYCSWAP_TRAY_EXE=${pkgs.tycswapWindows}
    export FLAKELAB_TYCSWAP_TRAY_PS1=${s}/tycswap-tray.ps1
  '';
  nix-tycswap-tray = pkgs.writeShellScriptBin "nix-tycswap-tray" ''
    ${trayEnv}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
      ]
    }:$PATH
    exec ${zsh} ${s}/nix-tycswap-tray "$@"
  '';

  nix-herdr-windows = pkgs.writeShellScriptBin "nix-herdr-windows" ''
    export FLAKELAB_HERDR_WINDOWS_PACKAGE=${
      lib.escapeShellArg (
        if cfg.target == "wsl" && cfg.installHerdrWindowsApp then "${pkgs.herdrWindows}" else ""
      )
    }
    export FLAKELAB_HERDR_RETIRED_DESKTOP=/usr/share/applications/herdr-app.desktop
    exec ${pkgs.python3}/bin/python3 ${s}/nix-herdr-windows "$@"
  '';

  # T3 Code's Windows app (installT3CodeWindowsApp): the package is referenced only where
  # it is on, so a box without it never fetches it; CONFIGURED tells the script that an
  # empty package means "turned off" (files/scripts/nix-t3code-windows).
  nix-t3code-windows = pkgs.writeShellScriptBin "nix-t3code-windows" ''
    export FLAKELAB_T3CODE_WINDOWS_CONFIGURED=1
    export FLAKELAB_T3CODE_WINDOWS_PACKAGE=${
      lib.escapeShellArg (
        if cfg.target == "wsl" && cfg.installT3CodeWindowsApp then "${pkgs.t3codeWindows}" else ""
      )
    }
    export FLAKELAB_T3CODE_TELEMETRY=${if cfg.t3codeTelemetry then "1" else "0"}
    exec ${pkgs.python3}/bin/python3 ${s}/nix-t3code-windows "$@"
  '';

  # $0 yields /nix once packaged, so FLAKELAB_REPO_ROOT carries the repo root instead.
  # `nix` and `nixos-rebuild` stay on $PATH: they must be the running system's, not a
  # second copy pinned here.
  build-dev-wsl-nix = pkgs.writeShellScriptBin "build-dev-wsl-nix" ''
    export FLAKELAB_REPO_ROOT=${cfg.repoPath}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.jq
        pkgs.coreutils
        pkgs.gnugrep
        pkgs.gnused
        # setsid, so the long rebuild's null bytes go to the log, not the terminal.
        pkgs.util-linux
      ]
    }:$PATH
    exec ${zsh} ${s}/build-dev-wsl-nix "$@"
  '';

  test-provision-nix = pkgs.writeShellScriptBin "test-provision-nix" ''
    export FLAKELAB_REPO_ROOT=${cfg.repoPath}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.jq
        pkgs.coreutils
        pkgs.gnugrep
      ]
    }:$PATH
    exec ${zsh} ${s}/test-provision-nix "$@"
  '';

  # Provisioning runs powershell.exe by absolute path, and never detached: a Windows
  # process started over interop dies with the distro that launched it, so the
  # commands that restart this distro print the Windows command instead (see the
  # header of files/scripts/nix-provision).
  nix-provision = pkgs.writeShellScriptBin "nix-provision" ''
    export FLAKELAB_REPO_ROOT=${cfg.repoPath}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
        pkgs.gnugrep
      ]
    }:$PATH
    exec ${zsh} ${s}/nix-provision "$@"
  '';

  # System-wide (nix/configuration.nix), not a `flakelab` subcommand: root runs it
  # at /run/current-system/sw/bin, from provisioning that has no user profile yet.
  # systemctl and loginctl come from $PATH first, so they talk to the running systemd;
  # the pinned copy after it only covers a caller whose PATH has none.
  switch-result = pkgs.writeShellScriptBin "flakelab-switch-result" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
        pkgs.gnugrep
        pkgs.gnused
      ]
    }:$PATH:${bin [ pkgs.systemd ]}
    exec ${zsh} ${s}/switch-result "$@"
  '';

  # Run by the wsl target's activation (nix/targets/wsl.nix), at boot before systemd
  # starts, so nothing is taken from the ambient PATH: it is pinned whole.
  wsl-init-cgroup = pkgs.writeShellScriptBin "flakelab-wsl-init-cgroup" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
        pkgs.gnugrep
      ]
    }
    exec ${zsh} ${s}/wsl-init-cgroup "$@"
  '';

  # System-wide on the wsl target (nix/configuration.nix). rundll32.exe and wslpath
  # exist only on the ambient PATH WSL builds, so that one leads; the pinned
  # coreutils after it covers a caller whose PATH has no mktemp.
  xdg-open = pkgs.writeShellScriptBin "xdg-open" ''
    export PATH=$PATH:${bin [ pkgs.coreutils ]}
    exec ${zsh} ${s}/xdg-open "$@"
  '';

  # Claude Code asks a file manager on the session bus to show a clicked file path;
  # the bus starts this one on the first call (nix/targets/wsl.nix). No PATH: the
  # user manager's has neither /bin nor the Windows directories, and the script
  # falls back to /bin/wslpath and /mnt/c/Windows/explorer.exe.
  wsl-file-manager = pkgs.writeTextDir "share/dbus-1/services/org.freedesktop.FileManager1.service" ''
    [D-BUS Service]
    Name=org.freedesktop.FileManager1
    Exec=${pkgs.python3.withPackages (ps: [ ps.jeepney ])}/bin/python3 ${s}/wsl-file-manager
  '';

  # Update THIS distro. The repo to rebuild is repoPath, which a store path cannot
  # derive from $0, and FLAKELAB_FLAKE_ATTR names which box in it to switch into.
  # No pkgs.openssh: the sibling sweep tools leave ssh to $PATH, so pinning one here
  # would change which ssh this uses.
  nix-update = pkgs.writeShellScriptBin "nix-update" ''
    export FLAKELAB_REPO_ROOT=${cfg.repoPath}
    export FLAKELAB_FLAKE_ATTR=${cfg.flakeAttr}
    export FLAKELAB_TARGET=${cfg.target}
    ${opensshHostEnv}
    export FLAKELAB_OVERLAY_GITIGNORE=${overlayGitignore}
    export FLAKELAB_CLAUDE_MARKETPLACES=${
      lib.escapeShellArg (lib.concatMapStringsSep " " (m: m.name) cfg.claudePluginMarketplaces)
    }
    export FLAKELAB_NIX_TOKENS_FILE=${nixAccessTokensFile}
    export FLAKELAB_SECRETS_NAME=${secretsName}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.coreutils
        pkgs.findutils
        switch-result
        nix-access-tokens
      ]
    }:$PATH
    exec ${zsh} ${s}/nix-update "$@"
  '';

  # Same script with `--all` prepended, so the pre-flight stays in one place.
  nix-update-all = pkgs.writeShellScriptBin "nix-update-all" ''
    export FLAKELAB_REPO_ROOT=${cfg.repoPath}
    export FLAKELAB_FLAKE_ATTR=${cfg.flakeAttr}
    export FLAKELAB_TARGET=${cfg.target}
    ${opensshHostEnv}
    export FLAKELAB_OVERLAY_GITIGNORE=${overlayGitignore}
    export FLAKELAB_CLAUDE_MARKETPLACES=${
      lib.escapeShellArg (lib.concatMapStringsSep " " (m: m.name) cfg.claudePluginMarketplaces)
    }
    export FLAKELAB_NIX_TOKENS_FILE=${nixAccessTokensFile}
    export FLAKELAB_SECRETS_NAME=${secretsName}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.coreutils
        pkgs.findutils
        switch-result
        nix-access-tokens
      ]
    }:$PATH
    exec ${zsh} ${s}/nix-update --all "$@"
  '';

  nix-backup = pkgs.writeShellScriptBin "nix-backup" ''
    export FLAKELAB_BACKUP_ROOT=${backupRoot}
    ${lib.optionalString (
      cfg.boxName != null
    ) "export FLAKELAB_BOX_NAME=${lib.escapeShellArg cfg.boxName}"}
    ${lib.optionalString (cfg.sopsSecretsFile != null) "export FLAKELAB_SOPS_RENDER=1"}
    ${
      # Gated at eval time, not on WSL_DISTRO_NAME: that variable is unset inside the
      # backup timer too, so a runtime gate would move every WSL payload.
      lib.optionalString (
        cfg.target != "wsl"
      ) "export FLAKELAB_INSTANCE=${lib.escapeShellArg cfg.hostName}"
    }
    ${lib.optionalString (cfg.stateRoot != null) ''
      export FLAKELAB_STATE_ROOT=${lib.escapeShellArg cfg.stateRoot}
      ${lib.optionalString cfg.stateTranscripts ''
        export FLAKELAB_STATE_TRANSCRIPTS=1
        export FLAKELAB_STATE_TRANSCRIPT_SECRETS=${cfg.stateTranscriptSecrets}
        ${
          # The Codex pull window, the one flakelab-codex-cleanup deletes by: without
          # it a deleted rollout is pulled straight back. Unset, every one is pulled.
          lib.optionalString (
            cfg.codexCleanupPeriodDays != null
          ) "export CODEX_CLEANUP_PERIOD_DAYS=${toString cfg.codexCleanupPeriodDays}"
        }
      ''}
    ''}
    # As a store path, so the gate scans with the same rules on every machine.
    export FLAKELAB_STATE_GATE_CONFIG=${../files/config/gitleaks-state.toml}
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.git
        pkgs.coreutils
        pkgs.gnutar
        pkgs.gzip
        # mirror_tree and verify_tree. flake.nix's rsyncOverlay, not pkgs.rsync.
        pkgs.flakelab-rsync
        pkgs.findutils
        pkgs.gnugrep
        pkgs.diffutils
        pkgs.gawk
        pkgs.util-linux
        # Load-bearing: without gitleaks and jq the gate writes nothing to the state root.
        pkgs.gitleaks
        pkgs.jq
        # Reads agy's conversation_summaries.db for each conversation's <uuid>.meta.json.
        pkgs.sqlite
      ]
    }:$PATH
    exec ${zsh} ${s}/nix-backup "$@"
  '';

  # srcRoot, not `s`: the script reads templates/overlay/ and profiles/ relative to
  # itself. zsh and coreutils are the whole dependency set - the YAML reader is a
  # hand-rolled zsh parser and it never builds anything - and the suite does not guard
  # that, so re-prove it with `env -i` when the script grows an external call.
  nix-overlay-generate = pkgs.writeShellScriptBin "nix-overlay-generate" ''
    export PATH=${
      bin [
        pkgs.zsh
        pkgs.coreutils
      ]
    }:$PATH
    exec ${zsh} ${srcRoot}/files/scripts/nix-overlay-generate "$@"
  '';

  # The counts let nix-doctor tell "GitLab is broken" from "this box never used
  # GitLab", where a missing token is not a finding; the CLI list does the same for
  # an installer the overlay switched off.
  nix-doctor = pkgs.writeShellScriptBin "nix-doctor" ''
    export FLAKELAB_MCP_CONFIG=${(import ./mcp-clients.nix { inherit pkgs cfg; }).settings}
    export FLAKELAB_REPO_ROOT=${cfg.repoPath}
    export FLAKELAB_TARGET=${cfg.target}
    ${opensshHostEnv}
    export FLAKELAB_OVERLAY_GITIGNORE=${overlayGitignore}
    ${lib.optionalString (cfg.stateRoot != null) ''
      export FLAKELAB_STATE_ROOT=${lib.escapeShellArg cfg.stateRoot}
    ''}
    export FLAKELAB_GITLAB_GROUPS="${toString (builtins.length cfg.gitlabGroups)}"
    export FLAKELAB_GITLAB_REPOS="${toString (builtins.length cfg.repos)}"
    export FLAKELAB_AI_CLIS="${
      toString (
        lib.optional cfg.installClaude "claude"
        ++ lib.optional cfg.installCodex "codex"
        ++ lib.optional cfg.agy.enable "agy"
      )
    }"
    # As tooling.nix writes agy's flakelab plugin.
    export FLAKELAB_AGY_PLUGIN=${
      lib.boolToString (cfg.questions.enable || cfg.agy.instructions || cfg.agy.enable)
    }
    export FLAKELAB_AGY_AGENT_DEFAULTS=${lib.boolToString cfg.agy.agentDefaults}
    export FLAKELAB_INSTALL_TYCSWAP=${lib.boolToString cfg.installTycswap}
    export FLAKELAB_INSTALL_T3CODE=${lib.boolToString cfg.installT3Code}
    export FLAKELAB_TYCSWAP_AUTOSWITCH=${lib.boolToString (cfg.tycswapAutoSwitchInterval != null)}
    ${trayEnv}
    # Which secrets file the shell sources, decided on the same option as zsh.nix.
    export FLAKELAB_SOPS_RENDER=${if cfg.sopsSecretsFile != null then "1" else "0"}
    export FLAKELAB_NIX_TOKENS_FILE=${nixAccessTokensFile}
    export FLAKELAB_CLAUDE_REMOTE_CONTROL=${lib.boolToString cfg.claudeRemoteControl}
    export FLAKELAB_CLAUDE_UPDATE_CHANNEL=${cfg.claudeAutoUpdatesChannel}
    export PATH=${
      bin [
        pkgs.zsh
        nix-tycswap-tray
        nix-herdr-windows
        nix-t3code-windows
        nix-access-tokens
        pkgs.git
        pkgs.openssh
        pkgs.glab
        pkgs.jq
        (import ./node.nix pkgs)
        pkgs.coreutils
        pkgs.gnugrep
        pkgs.gnused
        pkgs.findutils
        pkgs.python3
        pkgs.util-linux
      ]
    }:$HOME/.local/bin:$PATH
    exec ${zsh} ${s}/nix-doctor "$@"
  '';

  nix-clone-repos =
    let
      groups = cfg.gitlabGroups;
      inherit (cfg) repos sshKeys;
      cloneKeyResolve = import ./clone-key.nix { inherit lib sshKeys; };
      hasWork = groups != [ ] || cfg.cloneGithub || repos != [ ];
      # Where the shell's GITLAB_TOKEN comes from, as zsh.nix sources it.
      tokenSource =
        if cfg.sopsSecretsFile != null then
          "the sops secrets file (sopsSecretsFile)"
        else
          "~/.config/flakelab/secrets.env";

      # --include-subgroups also returns projects shared INTO the group, and the "/"
      # boundary keeps sibling namespaces out. The jq keeps `.archived != true` and is
      # the only filter for the deletion-scheduled markers the API flag misses.
      # `.empty_repo` drops a project with no commits: cloning one leaves a checkout
      # the sweep reports as skipped on every later run, and it arrives as a normal
      # clone anyway once someone pushes a first commit.
      jqSelect = "select(.archived != true and .marked_for_deletion_on == null and .marked_for_deletion_at == null and .empty_repo != true and ((.namespace.full_path // \"\") | . == $group or startswith($group + \"/\")))";
      listGroup =
        g:
        "${zsh} ${s}/glab-group-projects --group ${lib.escapeShellArg g} --no-archived"
        + " | jq -r --arg group ${lib.escapeShellArg g} '${jqSelect} | .ssh_url_to_repo'";

      # Fail fast: a truncated list is indistinguishable from "those repos are gone".
      # The exclusion grep stays outside that fence, because under pipefail filtering
      # everything out looks like a failed glab call.
      # Exit 3 is this refusal alone, so setup-wsl-nix.ps1 can tell it from a failed clone.
      discoveryBlock = lib.optionalString (groups != [ ] || cfg.cloneGithub) ''
        ${lib.optionalString (groups != [ ]) ''
          if [ -z "''${GITLAB_TOKEN:-}" ]; then
            echo "nix-clone-repos: GITLAB_TOKEN is not set, so the GitLab groups cannot be listed and nothing was cloned. Add it to ${tokenSource}, open a new shell, then run flakelab clone." >&2
            exit 3
          fi
        ''}
        set -e
        {
        ${lib.concatMapStringsSep "\n        " listGroup groups}
        ${lib.optionalString cfg.cloneGithub "${zsh} ${s}/gh-repos ${
          lib.concatMapStringsSep " " (owner: "--owner ${lib.escapeShellArg owner}") cfg.githubOwners
        }"}
        } > "$_raw"
        set +e

        if [ -n "$_exclude" ]; then
          # rc 1 is every repo excluded; rc >1 is a real grep failure, and reading that
          # as an empty list would silently stop cloning everything.
          grep -vE "/($_exclude)\.git$" "$_raw" > "$_list"
          _grep_rc=$?
          if [ "$_grep_rc" -gt 1 ]; then
            echo "nix-clone-repos: could not apply cloneExclude (grep rc=$_grep_rc)" >&2
            exit 2
          fi
        else
          cp "$_raw" "$_list"
        fi
      '';
      reposBlock = lib.optionalString (repos != [ ]) (
        lib.concatMapStringsSep "\n        " (r: ''echo "${r.url} $_repos/${r.relPath}" >> "$_list"'') repos
      );
      # No options, and every argument refused rather than ignored: an ignored
      # --help started the whole fetch-and-rebase sweep.
      argGuard = ''
        case "''${1:-}" in
          "") ;;
          -h|--help)
            echo "Usage: flakelab clone"
            echo ""
            echo "Clones configured GitLab groups, opt-in GitHub owners, and extra repos under"
            echo "~/git, includes existing local clones, fetches every remote and rebases"
            echo "them, installs their pre-commit hooks, names the clones under ~/git it"
            echo "did not fetch, and reports clones whose project is archived or"
            echo "scheduled for deletion. No options: the groups, the repos and the"
            echo "exclusions come from the overlay. Exits 3, cloning nothing, when"
            echo "GitLab groups are configured and GITLAB_TOKEN is not set."
            exit 0
            ;;
          *)
            echo "nix-clone-repos: takes no arguments (got '$1'); see --help" >&2
            exit 2
            ;;
        esac
      '';
      staleBlock = lib.optionalString (groups != [ ]) ''
        ${zsh} ${s}/report-stale-repos --repos-dir "$_repos" \
          ${lib.concatMapStringsSep " " (g: "--group ${lib.escapeShellArg g}") groups}
      '';
    in
    pkgs.writeShellScriptBin "nix-clone-repos" (
      if !hasWork then
        ''
          ${argGuard}
          echo "nix-clone-repos: no gitlabGroups, enabled GitHub discovery or repos — nothing to clone."
        ''
      else
        ''
          ${argGuard}
          export PATH=${
            bin [
              pkgs.zsh
              pkgs.glab
              pkgs.gh
              pkgs.jq
              pkgs.git
              pkgs.openssh
              pkgs.coreutils
              pkgs.gnugrep
            ]
          }${lib.optionalString cfg.installTycswap ":${pkgs.tycswap}/bin"}:$PATH
          # No `set -e`: one failed clone must not skip activate-hooks.
          set -uo pipefail
          # The same first-key-on-disk rule the activation steps use (nix/clone-key.nix).
          ${cloneKeyResolve}
          if [ -z "$_cloneKey" ]; then
            echo "nix-clone-repos: none of the configured sshKeys (${lib.concatStringsSep ", " sshKeys}) exists under ~/.ssh — drop one there (flakelab backup --restore puts the payload's keys back), then re-run flakelab clone." >&2
            exit 1
          fi
          _key="$_cloneKey"
          _repos="$HOME/git"
          # ERE-escaped then shell-quoted: a repo called `c++` would otherwise be an
          # alternation of metacharacters, over-matching or emptying the clone list.
          _exclude=${lib.escapeShellArg (lib.concatMapStringsSep "|" lib.escapeRegex cfg.cloneExclude)}
          _raw="$(mktemp)"
          _list="$(mktemp)"
          _local="$(mktemp)"
          trap 'rm -f "$_raw" "$_list" "$_local"' EXIT

          ${discoveryBlock}
          ${reposBlock}

          # Discovery controls creation; existing hand clones and second copies
          # still need fetching. Linked worktrees stay with their main clone.
          ${zsh} ${s}/report-unswept-clones --repos-dir "$_repos" --swept "$_list" \
            --skip ${lib.escapeShellArg cfg.repoPath} --list-local > "$_local" || exit 1
          cat "$_local" >> "$_list"

          # Groups overlap, and two clones racing into one destination corrupt it.
          sort -u "$_list" \
            | ${zsh} ${s}/clone-repos --key-file "$_key" --repos-dir "$_repos" --max-jobs 4
          # Before activate-hooks: without groups its exit status is the sweep's.
          # flakelab update fetches the overlay checkout itself.
          ${zsh} ${s}/report-unswept-clones --repos-dir "$_repos" --swept "$_list" --discovered "$_raw" \
            --skip ${lib.escapeShellArg cfg.repoPath}
          ${zsh} ${s}/activate-hooks --repos-dir "$_repos"
          ${staleBlock}
        ''
    );
}
