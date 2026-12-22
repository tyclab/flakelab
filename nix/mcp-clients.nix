# Servers registered in both Claude and Codex: the shared OAuth accounts and the
# headless browser; the one constant both clients' Playwright setup reads; and
# the client files `flakelab mcp doctor` reads, agy's among them.
{ pkgs, cfg }:
let
  inherit (pkgs) lib;
  # The Windows Chrome the Playwright MCP server attaches to on the wsl target.
  # Claude sets it with the mcp-playwright plugin (nix/home/claude.nix), Codex on
  # every wsl box (nix/codex-config.nix); the path itself lives here alone.
  windowsChromePath = "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe";
  # renovate: datasource=npm depName=mcp-remote
  remoteVersion = "0.19.0";
  rustServers = cfg.agy.rustMcpServers or [ ];
  bridge = pkgs.callPackage ./mcp-bridge.nix { };
  agyEnabled = cfg.agy.enable or false;
  agyPlugin = (cfg.questions.enable or false) || (cfg.agy.instructions or false) || agyEnabled;
  agyHeadless = agyPlugin && cfg.mcpBrowsers.headless;
  agyPrintQuestions =
    agyEnabled && (cfg.questions.enable or false) && (cfg.questions.nativeDialogs or false);
  settings = pkgs.writeText "flakelab-mcp.json" (
    builtins.toJSON {
      inherit remoteVersion;
      inherit (cfg.mcpShared) gateway servers;
      nativeSecretFile =
        if cfg.sopsSecretsFile != null then
          "/run/secrets/flakelab-env"
        else
          "/home/${cfg.username}/.config/flakelab/secrets.env";
      nativeClientFiles = {
        claude = "/home/${cfg.username}/.claude.json";
        codexSystem = "/etc/codex/config.toml";
        codexUser = "/home/${cfg.username}/.codex/config.toml";
        agy = "/home/${cfg.username}/.gemini/config/mcp_config.json";
        agyPlugin = "/home/${cfg.username}/.gemini/config/plugins/flakelab/mcp_config.json";
      };
      # Read only: agy's own file holds what its user added, the plugin what flakelab wrote.
      agy = {
        enable = agyEnabled;
        pluginServers =
          lib.optional ((cfg.questions.enable or false) && !agyPrintQuestions) "questions"
          ++ lib.optional agyHeadless "headless";
      };
      nativeServers =
        lib.mapAttrs
          (
            name: server:
            let
              claudeDisabled = builtins.elem name cfg.claudeMcpDisabledServers;
              claudeEnabled = cfg.installClaude && !claudeDisabled && cfg.claudeMcpServers ? ${name};
              helper = server.http_headers_helper or null;
            in
            {
              inherit (server) url;
              inherit claudeEnabled claudeDisabled helper;
              claudeInstalled = cfg.installClaude;
              codexEnabled = cfg.installCodex;
              # `flakelab mcp connect` serves agy a helper server only: as mcp_native.py's
              # is_helper, a helper that is more than blanks.
              agyEnabled = agyEnabled && builtins.isString helper && builtins.match "[[:space:]]*" helper == null;
              tokenEnv = server.bearer_token_env_var or null;
              clientsAgree =
                !claudeEnabled
                || (
                  (cfg.claudeMcpServers.${name}.url or null) == server.url
                  && (
                    if server ? http_headers_helper then
                      (cfg.claudeMcpServers.${name}.headersHelper or null) == server.http_headers_helper
                    else
                      (cfg.claudeMcpServers.${name}.headers.Authorization or null)
                      == "Bearer \${${server.bearer_token_env_var}}"
                  )
                );
            }
            // lib.optionalAttrs (lib.elem name rustServers) {
              bridge = "${bridge}/bin/flakelab-mcp-bridge";
            }
          )
          (
            lib.filterAttrs (
              _: server:
              cfg.installCodex
              && server ? url
              && (server ? bearer_token_env_var || server ? http_headers_helper)
              && (server.enabled or true)
            ) (cfg.codexSettings.mcp_servers or { })
          );
    }
  );
  launcher = pkgs.writeShellScriptBin "flakelab-mcp" ''
    export PATH=${
      lib.makeBinPath [
        pkgs.python3
        (import ./node.nix pkgs)
        pkgs.openssh
        pkgs.zsh
      ]
    }:$PATH
    export FLAKELAB_MCP_CONFIG=${settings}
    exec ${pkgs.zsh}/bin/zsh ${../files/scripts}/mcp "$@"
  '';
  ports = lib.mapAttrsToList (_: server: server.callbackPort) cfg.mcpShared.servers;
  questions = pkgs.writeShellScriptBin "flakelab-questions" ''
    exec ${pkgs.python3}/bin/python3 ${../files/scripts/lib/questions.py} "$@"
  '';

  # Playwright's MCP server from the nixpkgs build, not @playwright/mcp from npm:
  # that package is a cli.js over playwright-core, pinned to an alpha no nixpkgs
  # browser build matches. Taking the server and the headless shell from one
  # playwright-driver keeps them paired; playwright-core finds the shell by the
  # revision in its browsers.json and refuses to launch on a mismatch.
  playwrightCore = pkgs.playwright-driver;
  # The headless shell alone, the same store path the full browser set links.
  headlessShell = playwrightCore.browsers.override {
    withChromium = false;
    withFirefox = false;
    withWebkit = false;
    withFfmpeg = false;
  };
  playwrightMcpCli = pkgs.writeText "playwright-mcp-cli.js" ''
    const { program } = require("${playwrightCore}/lib/utilsBundle");
    const { tools } = require("${playwrightCore}/lib/coreBundle");
    tools.decorateMCPCommand(
      program.version("Version ${playwrightCore.version}").name("Playwright MCP"),
      "${playwrightCore.version}",
    );
    void program.parseAsync(process.argv);
  '';
  # browserName without a channel: `--browser chromium` would select the full
  # Chrome for Testing build, and only a channel-less headless launch uses the shell.
  headlessConfig = pkgs.writeText "playwright-headless.json" (
    builtins.toJSON {
      browser = {
        browserName = "chromium";
        isolated = true;
        launchOptions.headless = true;
      };
      imageResponses = "omit";
      # Snapshots and screenshots: the server's default is .playwright-mcp in the client's
      # working directory, which fills repositories and lane folders. /tmp loses files unchanged
      # for a week; a picture worth keeping is copied out by the session that took it.
      outputDir = "/tmp/flakelab-playwright-headless";
    }
  );
  headless = pkgs.writeShellScriptBin "flakelab-playwright-headless" ''
    # The bridge's PLAYWRIGHT_MCP_* settings reach every MCP server through the
    # clients' environment and would turn this one into a second bridge.
    for _var in ''${!PLAYWRIGHT_MCP_@}; do
      unset "$_var"
    done
    export PLAYWRIGHT_BROWSERS_PATH=${headlessShell}
    export PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
    exec ${import ./node.nix pkgs}/bin/node ${playwrightMcpCli} --config ${headlessConfig} "$@"
  '';
in
assert lib.assertMsg (lib.all
  (
    name:
    let
      server = cfg.codexSettings.mcp_servers.${name} or { };
    in
    cfg.installCodex
    && !(cfg.mcpShared.servers ? ${name})
    && (server.enabled or true)
    && server ? url
    && builtins.isString (server.http_headers_helper or null)
    && builtins.match "[[:space:]]*" server.http_headers_helper == null
  )
  rustServers
) "agy.rustMcpServers: expected an enabled native HTTP helper server outside mcpShared";
# The only check of names and ports: mcp.py reads the file these guard.
assert lib.assertMsg (lib.all (name: builtins.match "[a-zA-Z0-9_-]+" name != null) (
  builtins.attrNames cfg.mcpShared.servers
)) "mcpShared.servers: names use letters, digits, underscores and hyphens only";
assert lib.assertMsg (
  lib.all (port: port >= 1024) ports && lib.length (lib.unique ports) == lib.length ports
) "mcpShared.servers: callbackPort values must be distinct and 1024 or above";
assert lib.assertMsg (
  !(cfg.mcpBrowsers.headless && cfg.mcpShared.servers ? playwright-headless)
) "mcpShared.servers: playwright-headless is the name mcpBrowsers.headless registers";
{
  # Where tycswap finds the question helper (TYCSWAP_PLACEMENT_BROKER), under the home; empty
  # without tycswap or the questions. nix/home/tycswap.nix links the installed helper there: a
  # process that outlives updates keeps the value, and a store path would be an old helper's.
  placementHelper = lib.optionalString (
    (cfg.installTycswap or false) && (cfg.questions.enable or false)
  ) ".local/share/flakelab/questions/bin/flakelab-questions";
  inherit
    launcher
    windowsChromePath
    settings
    agyPlugin
    agyHeadless
    agyPrintQuestions
    ;
  agyQuestionServer = if agyPrintQuestions then "flprint_questions" else "flakelab_questions";
  servers =
    lib.mapAttrs (name: _: {
      command = "${launcher}/bin/flakelab-mcp";
      args = [
        "connect"
        name
      ];
    }) cfg.mcpShared.servers
    // lib.optionalAttrs (cfg.questions.enable or false) {
      flakelab-questions = {
        command = "${questions}/bin/flakelab-questions";
        args = [ ];
      };
    }
    // lib.optionalAttrs cfg.mcpBrowsers.headless {
      playwright-headless = {
        command = "${headless}/bin/flakelab-playwright-headless";
        args = [ ];
      };
    };
}
