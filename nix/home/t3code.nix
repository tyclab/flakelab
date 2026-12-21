# T3 Code: the pinned `t3` CLI in the distro. The Windows app is synced by
# `flakelab t3code-windows` (nix/scripts.nix), not by this module.
{
  lib,
  pkgs,
  osConfig,
  ...
}:
let
  cfg = osConfig.flakelab;
  # Unset when telemetry is allowed, so upstream's default and DO_NOT_TRACK decide.
  telemetryOff = cfg.installT3Code && !cfg.t3codeTelemetry;
in
{
  # Here and not in nix/options.nix: the facade is evaluated without `config`.
  assertions = [
    {
      assertion = !cfg.installT3CodeWindowsApp || cfg.target == "wsl";
      message = "flakelab.installT3CodeWindowsApp needs the wsl target: the app is synced to the Windows host of a WSL distro.";
    }
  ];

  home.packages = lib.optional cfg.installT3Code pkgs.t3code;

  # Both: sessionVariables reach a login shell once per session, .zshenv every zsh.
  home.sessionVariables = lib.optionalAttrs telemetryOff { T3CODE_TELEMETRY_ENABLED = "false"; };
  programs.zsh.envExtra = lib.mkAfter (
    lib.optionalString telemetryOff ''
      export T3CODE_TELEMETRY_ENABLED=false
    ''
  );
}
