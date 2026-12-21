# T3 Code's managed policy, one document for /etc/t3code/policy.json (nix/configuration.nix)
# and C:\Program Files\T3Code\policy.json (flakelab t3code-windows). T3 Code reads it at
# every start, however it was started, and refuses to start on a key its schema does not
# know, so checks.t3code-options holds it to that schema. `limits.telemetry = false` stops
# its analytics and relay traces; `updates.mode = "off"` its self-update: the flake pins it.
{ pkgs, cfg }:
pkgs.writeText "t3code-policy.json" (
  builtins.toJSON {
    schemaVersion = 1;
    organization = "flakelab";
    limits = {
      updates.mode = "off";
    }
    // pkgs.lib.optionalAttrs (!cfg.t3codeTelemetry) { telemetry = false; };
  }
)
