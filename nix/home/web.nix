# The browser dashboard (remote-sessions.md): `flakelab web`, the dashboard
# over the tycswap logins and the sessions, as a user service. It binds the
# address flakelab.web.bind names (127.0.0.1 unless it is the box's WireGuard
# address) and holds the one token. Nothing carries the token on a command
# line, and `flakelab web --rotate-token` replaces it with no restart. Off
# unless flakelab.web.enable.
{
  lib,
  pkgs,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  scripts = import ../scripts.nix { inherit pkgs cfg; };
  inherit (flakelab) neverRestartedByActivation;
  web = cfg.web.enable;
in
{
  assertions = [
    {
      assertion =
        !web
        || !(builtins.elem cfg.web.bind [
          "0.0.0.0"
          "::"
          "*"
          "0"
          ""
        ]);
      message = "flakelab.web.bind must name one address (127.0.0.1 or the box's WireGuard address), never every interface";
    }
  ];

  systemd.user.services = lib.optionalAttrs web {
    flakelab-web = lib.recursiveUpdate neverRestartedByActivation {
      Unit.Description = "flakelab: the dashboard on ${cfg.web.bind}:${toString cfg.web.port}";
      Service = {
        ExecStart =
          "${scripts.web}/bin/web --bind ${lib.escapeShellArg cfg.web.bind} --port ${toString cfg.web.port}"
          + lib.optionalString (cfg.web.logo != null) " --logo ${lib.escapeShellArg "${cfg.web.logo}"}";
        Restart = "on-failure";
        RestartSec = "5s";
      };
      Install.WantedBy = [ "default.target" ];
    };
  };
}
