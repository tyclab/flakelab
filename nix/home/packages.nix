# Identity, package set, session environment, and static dotfiles.
{
  config,
  lib,
  pkgs,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  inherit (flakelab) isWsl;
  inherit (cfg) whatsappMcpDir;

  scripts = import ../scripts.nix { inherit pkgs cfg; };
  cli = import ../cli.nix { inherit pkgs cfg; };

  # A name resolves through profileCliMap, else as pkgs.<name>, and must be a derivation (a
  # listed `stdenv` installs). Anything else aborts, naming its source: a typo is never silent.
  inherit (cfg) profileCliTools profileCliToolSources;
  # Names whose nixpkgs attribute is spelt differently or is another program (pkgs.helm: a synth).
  profileCliMap = {
    helm = pkgs.kubernetes-helm;
  };
  resolveCliTool =
    t:
    let
      # `or` misses a throwing alias (pkgs.nodePackages); tryEval catches it.
      fallback = builtins.tryEval (pkgs.${t} or null);
      pkg = profileCliMap.${t} or (if fallback.success then fallback.value else null);
      why =
        if !(pkgs ? ${t}) then
          "nixpkgs has no attribute of that name"
        else if !fallback.success then
          "pkgs.${t} throws when evaluated, as a removed package does"
        else
          "pkgs.${t} is a ${builtins.typeOf fallback.value}, not a package";
      from = lib.concatStringsSep ", " (
        profileCliToolSources.${t} or [ "a module setting flakelab.profileCliTools" ]
      );
    in
    lib.throwIfNot (lib.isDerivation pkg)
      "profileCliTools: '${t}' (listed by ${from}) resolves to no package: ${why}. Correct the name, or map it to its package in profileCliMap (nix/home/packages.nix)."
      pkg;
  profilePkgs = map resolveCliTool profileCliTools;
in
{
  home.username = cfg.username;
  home.homeDirectory = "/home/${cfg.username}";
  # Pinned to the release whose stateful defaults this was built against.
  home.stateVersion = "25.11";

  home.packages =
    with pkgs;
    [
      opentofu
      tofu-ls
      tflint
      trivy
      gitleaks
      go
      gopls
      (import ../node.nix pkgs)
      typescript-language-server
      typescript
      pyright
      nodeenv
      bun
      uv
      # Interpreter for `#!/usr/bin/env python3` hooks; `uv` above installs Python tooling.
      # PyYAML because agents `import yaml`; venvs made from it start without PyYAML. Low
      # priority: an overlay's own python3 replaces it instead of colliding on bin/python3.
      (lib.lowPrio (python3.withPackages (ps: [ ps.pyyaml ])))
      glab
      gh
      awscli2
      gitless
      bitwarden-cli
      openbao
      pre-commit
      yamllint
      shellcheck
      # CI runs the same three.
      nixfmt
      statix
      deadnix
      yq-go
      # claude and codex come from their own installers (claude.nix, codex.nix):
      # the nixpkgs builds lag upstream.
    ]
    ++ [
      # The one entrypoint for the distro commands.
      cli.flakelab

      # Standalone on purpose: other repos and skills invoke them by name.
      scripts.gitchecker
      scripts.gitcleaner
      scripts.gitpublisher
    ]
    # Both Linux sandboxes need bwrap on PATH; Claude also uses socat for its proxy.
    ++ lib.optional (cfg.installClaude || cfg.installCodex) pkgs.bubblewrap
    ++ lib.optional cfg.installClaude pkgs.socat
    # The account switcher for Claude Code and Codex, pinned in flake.nix.
    ++ lib.optional cfg.installTycswap pkgs.tycswap
    # The terminal runtime the Herdr app attaches to, and the app, pinned in
    # flake.nix. The app does not open without the core.
    ++ lib.optional (cfg.installHerdrCore || cfg.installHerdrApp) pkgs.herdr-core
    ++ lib.optional cfg.installHerdrApp pkgs.herdr-app
    # OpenSpec CLI, pinned in flake.nix beside its generated global skills.
    ++ lib.optional cfg.openspec.enable pkgs.openspec
    ++ profilePkgs;

  # ~/.local/bin for Claude Code, Codex, and `uv tool` installs.
  home.sessionPath = [ "$HOME/.local/bin" ];

  home.sessionVariables = {
    EDITOR = "nano";
    GOPATH = "${config.home.homeDirectory}/git/go";
    GOBIN = "${config.home.homeDirectory}/git/go/bin";
    # ~/.npm-global is writable, unlike the nix store npm defaults to.
    NPM_CONFIG_PREFIX = "${config.home.homeDirectory}/.npm-global";
    # Without this, a missing flag hangs an agent's terminal-less Bash on a prompt
    # instead of erroring out and naming the flag.
    GLAB_NO_PROMPT = "1";
  }
  // lib.optionalAttrs isWsl {
    # xdg-open reaches the Windows browser; a headless target has none.
    BROWSER = "xdg-open";
  }
  // lib.optionalAttrs (whatsappMcpDir != null) {
    # Expanded as ${WHATSAPP_MCP_DIR} by the mcp-whatsapp plugin's .mcp.json.
    WHATSAPP_MCP_DIR = whatsappMcpDir;
  }
  // lib.optionalAttrs (cfg.installTycswap && cfg.questions.enable) {
    TYCSWAP_PLACEMENT_BROKER =
      (import ../mcp-clients.nix { inherit pkgs cfg; }).servers.flakelab-questions.command;
  }
  // lib.optionalAttrs (builtins.elem "kubectl" profileCliTools) {
    KUBE_EDITOR = "code --wait";
  }
  // lib.optionalAttrs (builtins.elem "ansible" profileCliTools) {
    # Collections ship in the ansible distribution, not pkgs.ansible (ansible-core); naming them lets pre-commit's ansible-lint
    # venv see them. The writable entry stays FIRST: ansible-galaxy installs into the head, and the store is read-only.
    ANSIBLE_COLLECTIONS_PATH = "${config.home.homeDirectory}/.ansible/collections:${pkgs.python3Packages.ansible}/${pkgs.python3.sitePackages}/ansible_collections";
  }
  // lib.optionalAttrs cfg.openspec.enable {
    # Disables OpenSpec anonymous telemetry and npm update checks without touching DO_NOT_TRACK.
    OPENSPEC_TELEMETRY = "0";
  }
  // cfg.sessionVariables;

  programs.tmux = {
    enable = true;
    extraConfig = builtins.readFile ../../files/config/tmux/tmux.conf;
  };

  home.file = {
    # NPM_CONFIG_PREFIX only covers processes inheriting the session env; ~/.npmrc
    # covers every npm invocation, and must name the same directory.
    ".npmrc".text = "prefix=${config.home.homeDirectory}/.npm-global\n";
    # git reads ~/.gitconfig after ~/.config/git/config, so a real file would shadow programs.git; hence `git config --global` fails.
    ".gitconfig".text = "[include]\n  path = ~/.config/git/config\n";
  };
}
