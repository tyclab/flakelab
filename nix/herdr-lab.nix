{
  pkgs,
  herdrCore,
  herdrApp,
  workspace,
}:
let
  python = pkgs.python3.withPackages (ps: [
    ps.pyte
    ps.tomlkit
  ]);
  claudeLauncher = pkgs.runCommand "herdr-lab-claude" { } ''
    mkdir -p "$out/bin"
    substitute ${../files/scripts/claude-start-launcher} "$out/bin/claude" \
      --replace-fail '#!/usr/bin/env bash' '#!${pkgs.bash}/bin/bash' \
      --replace-fail '@realpath@' '${pkgs.coreutils}/bin/realpath' \
      --replace-fail '@python@' '${python}/bin/python3' \
      --replace-fail '@picker@' '${../files/scripts}/lib/claude-model-picker.py' \
      --replace-fail '@lane@' '${../files/scripts}/lib/claude_lane.py'
    chmod +x "$out/bin/claude"
  '';
in
pkgs.writeShellScriptBin "herdr-lab" ''
  export HERDR_LAB_RUNNER="$(readlink -f "$0")"
  export HERDR_LAB_SCRIPTS=${../files/scripts}
  export HERDR_LAB_WORKSPACE=${workspace}
  export FLAKELAB_CLAUDE_LAUNCHER=${claudeLauncher}/bin/claude
  export PATH=${
    pkgs.lib.makeBinPath [
      python
      pkgs.zsh
      pkgs.coreutils
      pkgs.procps
      pkgs.gnugrep
      pkgs.gawk
      pkgs.jq
      pkgs.git
      pkgs.tmux
      pkgs.util-linux
      herdrCore
      herdrApp
    ]
  }:$PATH
  exec ${python}/bin/python3 ${../files/scripts}/lib/herdr_lab.py "$@"
''
