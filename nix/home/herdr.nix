# Keep upstream's transient core supervision; manage only our recovery and menu fields.
{
  lib,
  pkgs,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  installed = cfg.installHerdrCore || cfg.installHerdrApp;
  native = cfg.sessionsBackend == "herdr";
  app = cfg.installHerdrApp || cfg.installHerdrWindowsApp;
  inherit (flakelab) flakelabWarn renderedRecord neverRestartedByActivation;
  sessionPython = pkgs.python3.withPackages (ps: [ ps.pyte ]);
  identity = [
    "CLAUDECODE"
    "CLAUDE_CODE_ENTRYPOINT"
    "CLAUDE_CODE_CHILD_SESSION"
    "CLAUDE_CODE_SESSION_ID"
    "CLAUDE_CODE_REMOTE_SESSION_ID"
    "CLAUDE_CODE_EXECPATH"
    "CLAUDE_CODE_RESUME_INTERRUPTED_TURN"
    "CLAUDE_CODE_RESUME_INTERRUPTED_TURN_MAX_AGE_MS"
    "CLAUDE_CODE_RESUME_PROMPT"
    "CLAUDE_CODE_RESUME_REASON"
    "CLAUDE_CODE_RESUME_SHOWS_CUT_OFF_CALLS"
    "CLAUDE_CODE_RESUME_SOURCE_ALIVE"
    "CLAUDE_CODE_RESUME_FROM_SESSION"
    "CLAUDE_CODE_WORKER_EPOCH"
    "CLAUDE_CODE_SESSION_KIND"
    "CLAUDE_BG_POST_CLEAR_RESPAWN"
    "CLAUDE_BG_CARRIED_PROMPTS_SHA256"
    "CLAUDE_CONFIG_DIR"
    "CLAUDE_SECURESTORAGE_CONFIG_DIR"
    "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"
    "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR"
    "CLAUDE_CODE_MESSAGING_SOCKET"
    "CLAUDE_CODE_MESSAGING_TOKEN"
    "TYCSWAP_START_HOLD"
    "TYCSWAP_START_FAMILY"
    "CODEX_SESSION_ID"
    "CODEX_THREAD_ID"
    "CODEX_TOOL_CALL_ID"
    "ANTIGRAVITY_CONVERSATION_ID"
    "HC_TERMINAL_ID"
    "HC_TERMINAL_SOCKET"
    "HC_SCOPE"
    "WT_SESSION"
    "WT_PROFILE_ID"
    "TMUX"
    "TMUX_PANE"
  ];
  recovery = pkgs.writeShellScript "flakelab-herdr-recover" ''
    export FLAKELAB_SESSIONS_BACKEND=herdr
    ${lib.optionalString (cfg.stateRoot != null) ''
      export FLAKELAB_STATE_ROOT=${lib.escapeShellArg cfg.stateRoot}
    ''}
    export PATH="${
      lib.makeBinPath [
        pkgs.herdr-core
        pkgs.git
        pkgs.coreutils
      ]
    }:$PATH"
    exec ${sessionPython}/bin/python3 ${../../files/scripts}/lib/herdr_sessions.py --recover-terminal "$@"
  '';
  start = pkgs.writeShellScript "flakelab-herdr-start" ''
    unset ${lib.concatStringsSep " " identity}
    export FLAKELAB_SESSIONS_BACKEND=herdr
    ${lib.optionalString (cfg.stateRoot != null) ''
      export FLAKELAB_STATE_ROOT=${lib.escapeShellArg cfg.stateRoot}
    ''}
    # Login startup supplies agent launchers; WSLg defaults require real sockets.
    exec ${pkgs.python3}/bin/python3 ${../../files/scripts/lib/herdr_start.py} \
      ${lib.optionalString flakelab.isWsl "--wsl"} \
      ${lib.escapeShellArg (lib.getExe osConfig.users.users.${cfg.username}.shell)} \
      ${pkgs.herdr-core}/bin/hc \
      ${sessionPython}/bin/python3 ${../../files/scripts}/lib/herdr_sessions.py --reconcile
  '';
  coreSettings = lib.optionalAttrs native { shell = [ "${recovery}" ]; };
  # The overlay's own agents first, so flakelab's Claude and Codex starts win a same name.
  programRuns = lib.optionalAttrs app (
    cfg.herdrPrograms
    // lib.optionalAttrs native {
      claude = [
        "flakelab"
        "sessions"
        "--here"
        "claude"
      ];
      codex = [
        "flakelab"
        "sessions"
        "--here"
        "codex"
      ];
    }
  );
  coreRecord = renderedRecord "herdr-core" "herdr-core/config.toml" (builtins.attrNames coreSettings);
  programsRecord = renderedRecord "herdr-programs" "herdr-app/programs.json run fields" (
    builtins.attrNames programRuns
  );
  python = pkgs.python3.withPackages (ps: [ ps.tomlkit ]);
  merge = ../../files/scripts/lib/herdr_config.py;

in
{
  assertions = [
    {
      assertion = !native || installed;
      message = "flakelab.sessionsBackend = herdr requires installHerdrCore or installHerdrApp.";
    }
    {
      assertion = !cfg.installHerdrWindowsApp || installed;
      message = "flakelab.installHerdrWindowsApp requires installHerdrCore or installHerdrApp.";
    }
  ];

  # Dash-prefix drop-ins also apply to upstream's randomly named transient units.
  # UnsetEnvironment runs after its EnvironmentFile, including first-client starts.
  xdg.configFile =
    lib.optionalAttrs installed {
      "systemd/user/hc-serve-.service.d/10-flakelab-environment.conf".text = ''
        [Service]
        UnsetEnvironment=${lib.concatStringsSep " " identity}
      '';
    }
    # The Session Map mod reads `flakelab sessions --map --json`: every agent session and who
    # started which. A store link, so the Windows app's mirror (nix-herdr-windows) carries it.
    // lib.optionalAttrs (native && app) {
      "herdr-app/mods/session-map".source = ../../files/herdr-app/mods/session-map;
    };

  systemd.user.services = lib.optionalAttrs native {
    flakelab-herdr-start = lib.recursiveUpdate neverRestartedByActivation {
      Unit = {
        Description = "flakelab: start Herdr for saved conversation recovery";
        # Dependency startup at boot is allowed. sd-switch must also leave a
        # newly installed unit alone; X-RestartIfChanged only protects old ones.
        RefuseManualStart = true;
        RefuseManualStop = true;
      };
      Service = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = "${start}";
        UnsetEnvironment = identity;
      };
      Install.WantedBy = [ "default.target" ];
    };
  };

  # The app and user keep writable settings; remove only fields recorded as ours.
  home.activation.herdrSettings =
    lib.hm.dag.entryBetween [ "flakelabHealthCheck" ] [ "writeBoundary" "flakelabWarnReset" ]
      ''
        _coreConfig="''${XDG_CONFIG_HOME:-$HOME/.config}/herdr-core/config.toml"
        _programsConfig="''${HERDR_APP_HOME:-$HOME/.config/herdr-app}/programs.json"
        ${coreRecord.load}
        if $DRY_RUN_CMD ${python}/bin/python3 ${merge} core "$_coreConfig" ${lib.escapeShellArg (builtins.toJSON coreSettings)} "$_prev"; then
          ${coreRecord.save}
        else
          ${flakelabWarn} "could not merge Herdr recovery settings into $_coreConfig."
        fi
        ${programsRecord.load}
        if $DRY_RUN_CMD ${python}/bin/python3 ${merge} programs "$_programsConfig" ${lib.escapeShellArg (builtins.toJSON programRuns)} "$_prev"; then
          ${programsRecord.save}
        else
          ${flakelabWarn} "could not merge Herdr program commands into $_programsConfig."
        fi
      '';
}
