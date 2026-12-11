# flakelab-agy-approvals: the user service behind agy.approvals. agy's tool
# approvals in Herdr terminals go to the question inbox and a phone answer back
# into the same prompt (files/scripts/lib/agy_approvals.py).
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
  on = cfg.agy.approvals;
in
{
  assertions = [
    {
      assertion = !on || cfg.sessionsBackend == "herdr";
      message = "flakelab.agy.approvals needs flakelab.sessionsBackend = \"herdr\": it reads agy's approvals from the Herdr core, and a tmux host has none.";
    }
  ];

  systemd.user.services = lib.mkIf on {
    flakelab-agy-approvals = lib.recursiveUpdate neverRestartedByActivation {
      Unit.Description = "flakelab: agy tool approvals in Herdr terminals, answerable from the question inbox";
      Service = {
        ExecStart = "${pkgs.python3}/bin/python3 ${../../files/scripts}/lib/agy_approvals.py";
        Environment = lib.optional (cfg.boxName != null) "FLAKELAB_BOX_NAME=${cfg.boxName}";
        Restart = "on-failure";
        RestartSec = "5s";
        # No NOTIFY_WEBHOOK_URL: stays failed, which flakelab doctor reports.
        RestartPreventExitStatus = 2;
      };
      Install.WantedBy = [ "default.target" ];
    };
  };
}
