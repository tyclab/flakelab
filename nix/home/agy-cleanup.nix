# flakelab-agy-cleanup: the user timer behind agy.cleanupPeriodDays. A local agy
# conversation past the window goes once its transcript's state-root copy is
# complete (files/scripts/agy-cleanup). The state sync never pulls an agy
# transcript, so nothing brings a cleaned conversation back. Off while null.
{
  lib,
  pkgs,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  inherit (flakelab) neverRestartedByActivation;
  on = cfg.agy.enable && cfg.agy.cleanupPeriodDays != null;
  # From the flake source, as nix/scripts.nix takes it: the script sources
  # lib/state-sync.zsh beside it for the tail rule and the completeness check.
  cleanup = pkgs.writeShellScript "flakelab-agy-cleanup" ''
    ${lib.optionalString (cfg.stateRoot != null) ''
      export FLAKELAB_STATE_ROOT=${lib.escapeShellArg cfg.stateRoot}
    ''}
    export AGY_CLEANUP_PERIOD_DAYS=${toString cfg.agy.cleanupPeriodDays}
    # agy deletes the database itself; it installs and updates itself in ~/.local/bin.
    export PATH=${
      lib.makeBinPath [
        pkgs.zsh
        pkgs.coreutils
        # transcript_epoch and the completeness check read created_at through
        # jq; awk counts the lines.
        pkgs.jq
        pkgs.gawk
        # Which conversations agy's conversation_summaries.db lists.
        pkgs.sqlite
      ]
    }:"$HOME/.local/bin"
    exec ${pkgs.zsh}/bin/zsh ${../../files/scripts}/agy-cleanup "$@"
  '';
in
{
  assertions = [
    {
      assertion = !on || (cfg.stateRoot != null && cfg.stateTranscripts);
      message = "flakelab.agy.cleanupPeriodDays needs flakelab.stateRoot and flakelab.stateTranscripts: a conversation is deleted only once its transcript's copy in the state root is complete, and without them there is none.";
    }
  ];

  systemd.user.services = lib.mkIf on {
    flakelab-agy-cleanup = lib.recursiveUpdate neverRestartedByActivation {
      Unit.Description = "flakelab: delete local agy conversations past agy.cleanupPeriodDays whose state-root copy is complete";
      Service = {
        Type = "oneshot";
        # A few reads and one agy call per conversation; this long is wedged, not slow.
        TimeoutStartSec = "30min";
        ExecStart = "${cleanup}";
        Nice = 19;
        IOSchedulingClass = "idle";
      };
    };
  };

  systemd.user.timers = lib.mkIf on {
    flakelab-agy-cleanup = {
      Unit.Description = "flakelab: agy conversation cleanup (daily, ${toString cfg.agy.cleanupPeriodDays} days)";
      Timer = {
        OnCalendar = "daily";
        # A box that was off at the slot catches up at its next start.
        Persistent = true;
        RandomizedDelaySec = "1h";
      };
      Install.WantedBy = [ "timers.target" ];
    };
  };
}
