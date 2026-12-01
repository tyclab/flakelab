# flakelab-lane-cleanup: the user timer behind laneCleanupRoot. A lane folder
# that is old, idle, clean and pushed goes; every doubt keeps it and is logged
# with its reason (files/scripts/lane-cleanup). Off while laneCleanupRoot is null.
{
  lib,
  pkgs,
  config,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  inherit (flakelab) neverRestartedByActivation;
  root = cfg.laneCleanupRoot;
  on = root != null;
  home = config.home.homeDirectory;
  # "/a//b/" and "/a/b" are one folder; "" is /.
  norm = p: lib.concatMapStrings (c: "/${c}") (lib.filter (c: c != "") (lib.splitString "/" p));
  under = r: p: p == r || lib.hasPrefix "${r}/" p;
  # A root at or above any of these would make them lanes.
  kept = map norm (
    [
      cfg.repoPath
      (if cfg.backupRoot == null then "${cfg.repoPath}-payload" else cfg.backupRoot)
      "${home}/git"
      home
    ]
    ++ lib.optional (cfg.stateRoot != null) cfg.stateRoot
  );
  rootOk =
    lib.hasPrefix "/" root
    && !(lib.any (c: c == "." || c == "..") (lib.splitString "/" root))
    && norm root != ""
    && !(lib.any (under (norm root)) kept);
  cleanup = pkgs.writeShellScript "flakelab-lane-cleanup" ''
    export PATH=${
      lib.makeBinPath [
        pkgs.zsh
        pkgs.coreutils
        pkgs.findutils
        pkgs.git
        # flock: one run at a time empties the trash.
        pkgs.util-linux
      ]
    }
    exec ${pkgs.zsh}/bin/zsh ${../../files/scripts}/lane-cleanup --root ${lib.escapeShellArg root} --days ${toString cfg.laneCleanupPeriodDays} "$@"
  '';
in
{
  assertions = [
    {
      assertion = !on || rootOk;
      message = "flakelab.laneCleanupRoot (${toString root}) must be an absolute path without . or .. that is not /, the home directory, or the folder of or above repoPath, stateRoot, backupRoot or ~/git: every folder directly under it is deleted once it is old, idle, clean and pushed.";
    }
  ];

  systemd.user.services = lib.mkIf on {
    flakelab-lane-cleanup = lib.recursiveUpdate neverRestartedByActivation {
      Unit.Description = "flakelab: delete lane folders under laneCleanupRoot that are old, idle, clean and pushed";
      Service = {
        Type = "oneshot";
        # A tree walk and a few git reads per lane; this long is wedged, not slow.
        TimeoutStartSec = "30min";
        ExecStart = "${cleanup}";
        Nice = 19;
        IOSchedulingClass = "idle";
      };
    };
  };

  systemd.user.timers = lib.mkIf on {
    flakelab-lane-cleanup = {
      Unit.Description = "flakelab: lane folder cleanup (daily, ${toString cfg.laneCleanupPeriodDays} days)";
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
