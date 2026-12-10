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
  scripts = import ../scripts.nix { inherit pkgs cfg; };
  agyPlugin = cfg.questions.enable || cfg.agy.instructions;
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

  # agy installs itself and keeps hand-added servers in its own
  # ~/.gemini/config/mcp_config.json; a plugin in its global plugins folder adds ours
  # beside them, named `<plugin>_<server>`: flakelab_questions. agy stops a tool call
  # after 180 s unless timeoutSeconds says otherwise, and loads tools lazily unless
  # eager is set. The plugin's rules/AGENTS.md is always on without frontmatter.
  home.file.".gemini/config/plugins/flakelab/plugin.json" = lib.mkIf agyPlugin {
    text = builtins.toJSON {
      name = "flakelab";
      version = "1.0.0";
    };
  };
  home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md" = lib.mkIf agyPlugin {
    source = flakelab.agentInstructions.agy;
  };
  # The turn state `flakelab sessions` reads for an agy lane, by conversation id, and the push
  # (notify.enable) once a turn has fully ended. agy runs the Stop handlers in turn and ends the
  # turn after the last; each fails open, so neither can hold or break agy's turn.
  home.file.".gemini/config/plugins/flakelab/hooks.json" = lib.mkIf agyPlugin {
    text = builtins.toJSON {
      flakelab = {
        PreInvocation = [
          {
            type = "command";
            command = "${scripts.agy-hook}/bin/agy-hook";
            timeout = 5;
          }
        ];
        Stop = [
          {
            type = "command";
            command = "${scripts.agy-hook}/bin/agy-hook";
            timeout = 5;
          }
        ]
        ++ lib.optional cfg.notify.enable {
          type = "command";
          command = "${scripts.notify}/bin/notify --agy";
          timeout = 15;
        };
      };
    };
  };
  home.file.".gemini/config/plugins/flakelab/mcp_config.json" = lib.mkIf cfg.questions.enable {
    text = builtins.toJSON {
      mcpServers.questions = questionServer // {
        env.FLAKELAB_QUESTIONS_AGENT = "agy";
        timeoutSeconds = 1560;
        tools.ask_question.eager = true;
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
