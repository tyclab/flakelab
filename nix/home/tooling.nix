# Small tool convergences: the npm pin, the Bitwarden CLI endpoint and agy's question server.
# An activation entry added here must also be named in health.nix's
# flakelabHealthCheck entryAfter list, or that check stops running last.
{
  lib,
  pkgs,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  inherit (flakelab)
    flakelabWarn
    flakelabDefer
    ;

  # The npm nodejs bundles refuses pre-commit's node-hook install with EALLOWGIT,
  # blocking every commit in a repo with a node hook.
  # renovate: datasource=npm depName=npm
  npmVersion = "12.2.3";

  inherit (cfg) bitwardenServer;

  questionServer = (import ../mcp-clients.nix { inherit pkgs cfg; }).servers.flakelab-questions;
in
{
  # The pinned npm lands in ~/.npm-global, whose bin dir .zshenv prepends so it beats
  # the nix profile's in every zsh context, hook installs included.
  home.activation.pinNpm = lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" ] ''
    export PATH="${
      lib.makeBinPath [
        (import ../node.nix pkgs)
        pkgs.coreutils
      ]
    }:$PATH"
    export NPM_CONFIG_PREFIX="$HOME/.npm-global"
    if [ "$("$NPM_CONFIG_PREFIX/bin/npm" --version 2>/dev/null || true)" != "${npmVersion}" ]; then
      # npm's 5 min default timeout and 2 retries outlive the unit's 5 min TimeoutStartSec, so the defer never ran.
      $DRY_RUN_CMD npm install -g "npm@${npmVersion}" --fetch-timeout=60000 --fetch-retries=1 \
        --fetch-retry-mintimeout=5000 --fetch-retry-maxtimeout=15000 || \
        ${flakelabDefer} "npm ${npmVersion} pin failed: the npm registry was unreachable (offline?). Until it lands, pre-commit node hooks EALLOWGIT on the bundled npm 11. Retry: flakelab update"
    fi
  '';

  # pre-commit builds a node hook from the box's node only while node and npm both
  # resolve outside $HOME. The pinned npm does not, and without this file nodeenv
  # then downloads the newest node release for each hook. A hook's language_version
  # and a repo's own nodeenv config still win.
  home.file.".nodeenvrc".text = ''
    [nodeenv]
    node = system
  '';

  # agy installs itself and keeps hand-added servers, with their tokens, in its own
  # ~/.gemini/config/mcp_config.json; a plugin in its global plugins folder adds ours
  # beside them, named `<plugin>_<server>`: flakelab_questions. agy stops a tool call
  # after 180 s unless timeoutSeconds says otherwise. The plugin's rules/AGENTS.md is
  # always on: agy answers the tool's dialog request with a cancel at once, and its
  # own question tool has no route to the phone, so the rule says which to use.
  home.file.".gemini/config/plugins/flakelab/plugin.json" = lib.mkIf cfg.questions.enable {
    text = builtins.toJSON { name = "flakelab"; };
  };
  home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md" = lib.mkIf cfg.questions.enable {
    text =
      builtins.readFile ../../files/config/question-instructions.md
      + builtins.readFile ../../files/config/agy-question-instructions.md;
  };
  home.file.".gemini/config/plugins/flakelab/mcp_config.json" = lib.mkIf cfg.questions.enable {
    text = builtins.toJSON {
      mcpServers.questions = questionServer // {
        env.FLAKELAB_QUESTIONS_AGENT = "agy";
        timeoutSeconds = 1560;
      };
    };
  };

  # `bw config server` drops the stored session when the endpoint changes, so only
  # write when the CLI actually points elsewhere. Null skips the activation entirely.
  home.activation.bwConfigServer = lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" ] (
    lib.optionalString (bitwardenServer != null) ''
      export PATH="${
        lib.makeBinPath [
          pkgs.bitwarden-cli
          pkgs.coreutils
        ]
      }:$PATH"
      if [ "$(bw config server 2>/dev/null || true)" != "${bitwardenServer}" ]; then
        $DRY_RUN_CMD bw config server "${bitwardenServer}" >/dev/null 2>&1 || \
          ${flakelabWarn} "could not point the Bitwarden CLI at ${bitwardenServer}; bw login will fail against its default endpoint."
      fi
    ''
  );
}
