{
  config,
  lib,
  pkgs,
  ...
}:
let
  scripts = import ../scripts.nix {
    inherit pkgs;
    cfg = config.flakelab;
  };
in
{
  wsl = {
    enable = true;
    defaultUser = config.flakelab.username;
    wslConf = {
      automount.options = "metadata";
      interop = {
        enabled = true;
        appendWindowsPath = true;
      };
      network = {
        generateHosts = true;
        generateResolvConf = true;
      };
      time.useWindowsTimezone = config.time.timeZone == null;
    };
  };

  # Every WSL 2 distro shares one network namespace. A Docker in another distro restores its networks
  # on the subnets this one uses, and its idle bridge, routed first, took the live one's traffic.
  boot.kernel.sysctl."net.ipv4.conf.all.ignore_routes_with_linkdown" = 1;

  # A clicked file path in Claude Code is selected in Explorer.
  services.dbus.packages = [ scripts.wsl-file-manager ];

  # The shim runs this before systemd: known-issues.md, "No user manager".
  system.activationScripts.flakelab-wsl-init-cgroup.text = "${scripts.wsl-init-cgroup}/bin/flakelab-wsl-init-cgroup";

  # When the distro starts and when Windows reports a zone change, WSL links
  # /etc/localtime to /usr/share/zoneinfo/<Windows zone>; NixOS keeps the zones
  # under /etc/zoneinfo, and without this link every clock reads UTC. A zone the
  # overlay sets wins.
  system.activationScripts.flakelab-wsl-zoneinfo.text =
    let
      link = "/usr/share/zoneinfo";
    in
    if config.time.timeZone == null then
      ''
        if [ ! -e ${link} ] && [ ! -L ${link} ]; then
          ${pkgs.coreutils}/bin/mkdir -p /usr/share
          ${pkgs.coreutils}/bin/ln -s /etc/zoneinfo ${link}
        fi
      ''
    else
      ''
        if [ "$(${pkgs.coreutils}/bin/readlink ${link})" = /etc/zoneinfo ]; then
          ${pkgs.coreutils}/bin/rm ${link}
        fi
      '';

  # Retire the desktop entry and icon installed by earlier flakelab releases.
  system.activationScripts.flakelab-herdr-launcher.text = "${pkgs.coreutils}/bin/rm -f /usr/share/applications/herdr-app.desktop /usr/share/icons/hicolor/scalable/apps/herdr-app.svg";

  # Binding X0 itself pins the old socket when weston restarts. WSL already
  # mounts its directory unless a separate /tmp mount hides it.
  systemd.suppressedSystemUnits = lib.optionals (
    !config.boot.tmp.useTmpfs
    && !(config.fileSystems ? "/tmp")
    && !(builtins.any (mount: mount.where == "/tmp") config.systemd.mounts)
  ) [ "tmp-.X11\\x2dunix-X0.mount" ];

  # By name: NixOS then drops systemd's packaged tmp.conf, whose /tmp age counts
  # access time, so any scan kept old files alive.
  environment.etc."tmpfiles.d/tmp.conf" = lib.mkIf (config.flakelab.tmpCleanupPeriodDays != null) {
    text = ''
      q /tmp 1777 root root cmM:${toString config.flakelab.tmpCleanupPeriodDays}d
      q /var/tmp 1777 root root 30d
    '';
  };

  # fstrim.service's ConditionVirtualization=!container never passes here, and WSL
  # mounts / with discard, which reports each freed block as it is freed.
  services.fstrim.enable = false;

  # WSL generates this shutdown guard with ExecStart=/bin/true, which NixOS
  # does not provide. Keep the generated ordering, mount condition and ExecStop
  # (including WSL's chosen automount root); only replace the startup command.
  systemd.services.wsl-mnt-guard = {
    overrideStrategy = "asDropin";
    # Restarting the active guard mid-switch would run its shutdown action and change /mnt/wsl propagation.
    restartIfChanged = false;
    serviceConfig.ExecStart = [
      ""
      "${pkgs.coreutils}/bin/true"
    ];
  };

  # Pinned to the release whose stateful defaults this system adopted.
  system.stateVersion = "25.11";
}
