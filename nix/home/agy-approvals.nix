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
        # Also exit 2, no NOTIFY_WEBHOOK_URL: at boot the secrets may not be readable yet. Its
        # records and ended prompts are kept in $XDG_RUNTIME_DIR, so a restart pushes nothing twice.
        Restart = "on-failure";
        RestartSec = "30s";
      };
      Install.WantedBy = [ "default.target" ];
    };
  };
}
