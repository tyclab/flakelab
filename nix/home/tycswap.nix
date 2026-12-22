{
  lib,
  pkgs,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  binDir = ".local/share/flakelab/tycswap/bin";
  # Timer: one `tycswap auto --once` per interval. A tick does nothing while tycswap's own
  # `autoswitch.enabled` is off (tray, dashboard, `tycswap auto on|off`), so the timer schedules and
  # the user decides; the activation only seeds "on" where no choice exists yet.
  # App: tycswap's dashboard on loopback for the Windows tray (`tycswap app --remote`, installed by `flakelab tray`); no update check, the binary is this pin.
  on = cfg.installTycswap && cfg.tycswapAutoSwitchInterval != null;
  app = cfg.installTycswap && cfg.tycswapAppPort != null;
  # tycswap's spend view also reads the transcript archive (<stateRoot>/claude, codex/, agy/) only
  # where this box keeps transcripts there; tycswap ignores a path that is not absolute.
  spendArchiveEnabled =
    cfg.installTycswap
    && cfg.stateRoot != null
    && lib.hasPrefix "/" cfg.stateRoot
    && cfg.stateTranscripts;
  inherit (flakelab) neverRestartedByActivation;
  scripts = import ../scripts.nix { inherit pkgs cfg; };
  inherit (import ../mcp-clients.nix { inherit pkgs cfg; }) placementHelper servers;
  # A Claude session that hit a limit parks until its reset and never re-reads the login, so a
  # switch alone leaves it waiting: after every tick, parked sessions on room are told to go on.
  wake = on && cfg.installClaude;
  # tycswap keeps its own record (every switch whoever made it, usage fetch failures, credential
  # warnings) in a private file; the journal is the record a box reads and ships, so it is followed.
  # journald takes a leading <N> as the line's priority.
  logLevels = pkgs.writeShellScript "flakelab-tycswap-log-levels" ''
    while IFS= read -r line; do
      case $line in
        *' - ERROR - '*) printf '<3>%s\n' "$line" ;;
        *' - WARNING - '*) printf '<4>%s\n' "$line" ;;
        *) printf '<6>%s\n' "$line" ;;
      esac
    done
  '';
  # -F follows the name across tycswap's rotation and waits for a file not written yet; -n 0 because
  # the journal already holds what an earlier run followed.
  logFollower = pkgs.writeShellScript "flakelab-tycswap-log" ''
    ${pkgs.coreutils}/bin/tail -F -n 0 "$HOME/.local/share/tycswap/tycswap.log" | ${logLevels}
  '';
in
{
  assertions = [
    {
      assertion = cfg.tycswapAutoSwitchInterval == null || cfg.installTycswap;
      message = "flakelab.tycswapAutoSwitchInterval needs flakelab.installTycswap = true: the timer runs tycswap.";
    }
    {
      assertion = cfg.tycswapAppPort == null || cfg.installTycswap;
      message = "flakelab.tycswapAppPort needs flakelab.installTycswap = true: the service runs tycswap.";
    }
    {
      assertion = !(cfg.sessionVariables ? TYCSWAP_SPEND_ARCHIVE_DIR);
      message = "flakelab.sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR is flakelab's own: stateRoot where installTycswap, an absolute stateRoot and stateTranscripts are set, unset everywhere else. Remove it from sessionVariables.";
    }
  ];

  # What a process that outlives updates runs tycswap through, a session window and the dashboard
  # (nix/scripts.nix): this link follows every update where a store path would not.
  home.file."${binDir}/tycswap" = lib.mkIf cfg.installTycswap {
    source = lib.getExe pkgs.tycswap;
  };
  # The question helper beside it, for what keeps TYCSWAP_PLACEMENT_BROKER past an update.
  home.file.${placementHelper} = lib.mkIf (placementHelper != "") {
    source = servers.flakelab-questions.command;
  };

  home.sessionVariables = lib.mkIf spendArchiveEnabled { TYCSWAP_SPEND_ARCHIVE_DIR = cfg.stateRoot; };
  # .zshenv on every start: a shell whose parent sourced the session variables before this
  # activation skips them, and one started from an old tmux server or shell inherits a value, so
  # where the archive is off it is dropped. The PATH such a shell inherits can name an older
  # tycswap, so the folder goes before it, behind the claude launcher's (claude.nix, mkAfter).
  # An earlier question helper in TYCSWAP_PLACEMENT_BROKER is replaced as the launcher does it.
  programs.zsh.envExtra =
    lib.optionalString cfg.installTycswap ''
      export PATH="$HOME/${binDir}:$PATH"
    ''
    + lib.optionalString (placementHelper != "") ''
      source ${../../files/scripts/lib/placement-helper.sh} "$HOME/${placementHelper}"
    ''
    + (
      if spendArchiveEnabled then
        ''
          export TYCSWAP_SPEND_ARCHIVE_DIR=${lib.escapeShellArg cfg.stateRoot}
        ''
      else
        ''
          unset TYCSWAP_SPEND_ARCHIVE_DIR
        ''
    );

  systemd.user.services =
    lib.optionalAttrs cfg.installTycswap {
      flakelab-tycswap-log = {
        Unit.Description = "flakelab: tycswap's log in the journal";
        Service = {
          ExecStart = "${logFollower}";
          SyslogIdentifier = "tycswap";
          Restart = "always";
          RestartSec = "5s";
        };
        Install.WantedBy = [ "default.target" ];
      };
    }
    // lib.optionalAttrs on {
      flakelab-tycswap-autoswitch = lib.recursiveUpdate neverRestartedByActivation {
        Unit.Description = "flakelab: tycswap moves the live agent login before it hits a rate limit";
        Service = {
          Type = "oneshot";
          # A tick is a few usage requests and at most one switch per tool.
          TimeoutStartSec = "3min";
          ExecStart = "${lib.getExe pkgs.tycswap} auto --once --json";
          # "-": a wake that fails never marks the tick failed.
          ExecStartPost = lib.optional wake "-${scripts.claude-wake-parked}/bin/claude-wake-parked";
          # tycswap's "no action" (2) and "blocked" (3) are outcomes, not failures.
          SuccessExitStatus = "2 3";
          Nice = 10;
        };
      };
    }
    // lib.optionalAttrs app {
      flakelab-tycswap-app = {
        Unit.Description = "flakelab: tycswap's dashboard on 127.0.0.1:${toString cfg.tycswapAppPort} for the Windows tray";
        Service = {
          ExecStart = "${lib.getExe pkgs.tycswap} app --headless --port ${toString cfg.tycswapAppPort} --no-update-check";
          # The timer ticks, so the app hosts no second engine; its toggle writes autoswitch.enabled.
          # The archive entry is quoted and C-escaped as NixOS writes Environment=, % doubled
          # for systemd's specifiers.
          Environment =
            lib.optional on "TYCSWAP_AUTO_MANAGED_BY=flakelab-tycswap-autoswitch.timer"
            ++ lib.optional spendArchiveEnabled (
              lib.replaceStrings [ "%" ] [ "%%" ] (builtins.toJSON "TYCSWAP_SPEND_ARCHIVE_DIR=${cfg.stateRoot}")
            );
          # Without the archive, a value the user manager still carries never reaches the app.
          UnsetEnvironment = lib.optional (!spendArchiveEnabled) "TYCSWAP_SPEND_ARCHIVE_DIR";
          Restart = "on-failure";
          RestartSec = "5s";
        };
        Install.WantedBy = [ "default.target" ];
      };
    };

  # A box that schedules the timer wants auto-switch on until its user says otherwise: seed the
  # setting once, never over a choice. Only into an existing store: a settings file written into an
  # empty one would stand in the way of `tycswap migrate`.
  home.activation.tycswapAutoDefault = lib.mkIf on (
    lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      if [ -d "$HOME/.local/share/tycswap" ]; then
        $DRY_RUN_CMD ${lib.getExe pkgs.tycswap} auto on --if-unset >/dev/null ||
          echo "flakelab: tycswap auto on --if-unset failed; auto-switch stays as it is" >&2
      fi
    ''
  );

  systemd.user.timers = lib.mkIf on {
    flakelab-tycswap-autoswitch = {
      Unit.Description = "flakelab: tycswap auto-switch tick every ${cfg.tycswapAutoSwitchInterval}";
      Timer = {
        OnStartupSec = "2min";
        OnUnitActiveSec = cfg.tycswapAutoSwitchInterval;
      };
      Install.WantedBy = [ "timers.target" ];
    };
  };
}
