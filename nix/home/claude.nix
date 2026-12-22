# Claude Code: installer, plugins/marketplaces, settings.json policy, ~/.claude.json
# servers, and the managed block in ~/.claude/rules/AGENTS.md.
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
  scripts = import ../scripts.nix { inherit pkgs cfg; };
  sharedMcp = import ../mcp-clients.nix { inherit pkgs cfg; };
  inherit (flakelab)
    installClaude
    isWsl
    sshAgentPreamble
    sshDefer
    flakelabWarn
    flakelabDefer
    renderedRecord
    cloneKeyResolve
    sshKeys
    stateDir
    ;
  inherit (cfg) whatsappMcpDir;
  # The Windows Chrome the Playwright plugin attaches to, from the one place
  # Codex's config (nix/codex-config.nix) reads it too.
  inherit (sharedMcp) windowsChromePath;

  # A separate PATH entry leaves the official installer's self-updating symlink
  # untouched. Direct `tycswap start` recognises the launcher's marker and skips it.
  printQuestions = cfg.questions.enable && cfg.questions.nativeDialogs;
  startLauncher = installClaude && (cfg.installTycswap || printQuestions);
  startLauncherDir = "$HOME/.local/share/flakelab/claude/bin";

  # Pins live in variables so renovate.json's customManagers can see them; an inline
  # pin in an args list has no manager watching it.
  # renovate: datasource=pypi depName=mcp-grafana
  grafanaMcpVersion = "2.10.0";

  # One server covering Grafana, Prometheus and Loki; GRAFANA_* is inherited.
  grafanaServer = {
    command = "uvx";
    args = [
      "mcp-grafana==${grafanaMcpVersion}"
      "--usage-stats=disabled"
    ];
  };

  # Run from the cloned repo, talking REST to the bridge at WHATSAPP_BRIDGE_HOST.
  # It can send messages as the user, so it stays gated on that host being set.
  whatsappServer = {
    command = "sh";
    args = [
      "-c"
      ''BRIDGE_HOST="$WHATSAPP_BRIDGE_HOST" WHATSAPP_MCP_TOOLSETS="''${WHATSAPP_MCP_TOOLSETS:-core,send,media}" exec uv run --directory "${whatsappMcpDir}" python main.py''
    ];
  };

  inherit (cfg)
    claudeAutoUpdatesChannel
    claudeCleanupPeriodDays
    claudeAutoMode
    claudePlugins
    claudePluginsAbsent
    ;

  claudeOutputStyleJq = lib.optionalString (cfg.claudeOutputStyle != null) ''
    | .outputStyle = ${builtins.toJSON cfg.claudeOutputStyle}
  '';

  # Both auto-memory keys; an option left null leaves its key as the box has it.
  claudeAutoMemoryJq =
    lib.optionalString (cfg.claudeAutoMemoryDirectory != null) ''
      | .autoMemoryDirectory = ${builtins.toJSON cfg.claudeAutoMemoryDirectory}
    ''
    + lib.optionalString (cfg.claudeAutoMemory != null) ''
      | .autoMemoryEnabled = ${builtins.toJSON cfg.claudeAutoMemory}
    '';

  # A file, not an inline literal: the prose carries apostrophes.
  claudeAutoModeFile = pkgs.writeText "claude-automode.json" (builtins.toJSON claudeAutoMode);

  # permissions.deny is the one layer neither the classifier nor the operator can
  # clear, so it holds only what no workflow types: --mirror deletes every remote
  # ref the local lacks, on refs branch protection does not cover. Force-push is
  # refused by the forge on main for every clone and token. See AUTO-MODE.md.
  claudeDeny = [
    "Bash(git push --mirror*)"
    "Bash(git -C * push --mirror*)"
  ];

  # defaultMode and skipAutoPermissionPrompt travel together: Claude clears the
  # consent flag whenever the mode is not auto.
  claudeAgentDefaultsJq = lib.optionalString cfg.claudeAgentDefaults ''
    | .permissions.defaultMode = "auto"
    | .skipAutoPermissionPrompt = true
  '';

  # Remote Control on its own switch: the agent bundle does not imply it, so a
  # box can auto-approve tools without connecting every session to the app, and
  # the other way round. The four vars are deleted, not set to "0": they gate
  # the feature-flag evaluation Remote Control needs. Off, both the key and the
  # vars are left as the user has them.
  claudeRemoteControlJq = lib.optionalString cfg.claudeRemoteControl ''
    | .remoteControlAtStartup = true
    | .env |= del(
        .DISABLE_TELEMETRY,
        .DO_NOT_TRACK,
        .CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC,
        .DISABLE_GROWTHBOOK
      )
  '';

  # SessionEnd starts the state-sync oneshot so a closed session reaches the state
  # root at once. Owned by its unit name: a box without the sync drops the hook
  # again, and a hand-added SessionEnd hook is left alone.
  stateSyncScheduled = cfg.stateRoot != null && cfg.stateSyncInterval != null;
  claudeStatePushCmd = "systemctl --user start --no-block flakelab-state-sync.service >/dev/null 2>&1 || true";
  claudeStatePushArg = lib.optionalString stateSyncScheduled "--arg push ${lib.escapeShellArg claudeStatePushCmd}";
  claudeStatePushJq = ''
    | .hooks = ((.hooks // {})
        | .SessionEnd = (((.SessionEnd // [])
            | map(select((.hooks // []) | any((.command // "") | contains("flakelab-state-sync.service")) | not)))
            + ${
              if stateSyncScheduled then ''[{hooks: [{type: "command", command: $push}]}]'' else "[]"
            })
        | if .SessionEnd == [] then del(.SessionEnd) else . end)
    | if .hooks == {} then del(.hooks) else . end
  '';

  # The reactive half of auto-switch: when Claude Code decides to wait for its
  # quota window (a Notification of type quota_auto_resume_fired), tycswap ticks
  # at once instead of at the next timer. Owned by its command, like the
  # SessionEnd hook: a box without the timer drops it again, and the prune
  # also recognises the retired engine's command, so a settings.json from an
  # earlier generation loses a hook that would exec a path no longer there.
  tycswapHook = cfg.installTycswap && cfg.tycswapAutoSwitchInterval != null;
  # Its events go to the journal like the timer's: a switch nobody can attribute is a gap.
  tycswapHookCmd = "${lib.getExe pkgs.tycswap} auto --once --json 2>&1 | ${pkgs.systemd}/bin/systemd-cat -t flakelab-tycswap-hook || true";
  tycswapHookArg = lib.optionalString tycswapHook "--arg tycswapHook ${lib.escapeShellArg tycswapHookCmd}";
  tycswapHookJq = ''
    | .hooks = ((.hooks // {})
        | .Notification = (((.Notification // [])
            | map(select((.hooks // []) | any((.command // "") | test("^/nix/store/[^/ ]+-accounts/bin/accounts auto |^/nix/store/[^/ ]+/bin/(cswap|tycswap) auto ")) | not)))
            + ${
              if tycswapHook then
                ''[{matcher: "quota_auto_resume_fired", hooks: [{type: "command", command: $tycswapHook, timeout: 180}]}]''
              else
                "[]"
            })
        | if .Notification == [] then del(.Notification) else . end)
    | if .hooks == {} then del(.hooks) else . end
  '';

  # A session that `tycswap start` started on a start login at its limit holds
  # tycswap's engine until it is up: this SessionStart hook reports that, and
  # tycswap then moves the shared login on before the session's first request.
  # Without tycswap's variable in the session it does nothing. Owned by its
  # command, like the hooks above.
  tycswapStartedHook = cfg.installTycswap;
  tycswapStartedCmd = "${lib.getExe pkgs.tycswap} start --started";
  tycswapStartedArg = lib.optionalString tycswapStartedHook "--arg tycswapStarted ${lib.escapeShellArg tycswapStartedCmd}";
  tycswapStartedJq = ''
    | .hooks = ((.hooks // {})
        | .SessionStart = (((.SessionStart // [])
            | map(select((.hooks // []) | any((.command // "") | test("^/nix/store/[^/ ]+/bin/tycswap start --started$")) | not)))
            + ${
              if tycswapStartedHook then
                ''[{hooks: [{type: "command", command: $tycswapStarted, timeout: 45}]}]''
              else
                "[]"
            })
        | if .SessionStart == [] then del(.SessionStart) else . end)
    | if .hooks == {} then del(.hooks) else . end
  '';

  # The push when a session waits on you (remote-sessions.md): a
  # Notification hook on the configured types runs `flakelab notify`, which
  # reads the endpoints from the secrets at use time. Owned by its command:
  # the store path of this flake's `notify`, never a bare substring, so a
  # hook of the user's that merely runs something called notify-send stays.
  notifyHook = cfg.notify.enable;
  notifyHookCmd = "${scripts.notify}/bin/notify >/dev/null 2>&1 || true";
  notifyHookArg = lib.optionalString notifyHook "--arg notifyHook ${lib.escapeShellArg notifyHookCmd} --arg notifyMatcher ${lib.escapeShellArg (lib.concatStringsSep "|" cfg.notify.events)}";
  notifyHookJq = ''
    | .hooks = ((.hooks // {})
        | .Notification = (((.Notification // [])
            | map(select((.hooks // []) | any((.command // "") | test("^/nix/store/[^/ ]+-notify/bin/notify( |$)")) | not)))
            + ${
              if notifyHook then
                ''[{matcher: $notifyMatcher, hooks: [{type: "command", command: $notifyHook, timeout: 15}]}]''
              else
                "[]"
            })
        | if .Notification == [] then del(.Notification) else . end)
    | if .hooks == {} then del(.hooks) else . end
  '';

  # Claude Code's own question dialog reaches the phone too: a PermissionRequest
  # hook on AskUserQuestion sends its questions to the inbox and answers the
  # dialog once the phone answered them all (questions.py, DialogHook). The
  # timeout covers the inbox's 25 minutes; the default would stop it after ten.
  # Owned by its command, like the hooks above.
  questionsHook = cfg.questions.enable;
  questionsHookCmd = "${sharedMcp.servers.flakelab-questions.command or ""} --hook";
  questionsHookArg = lib.optionalString questionsHook "--arg questionsHook ${lib.escapeShellArg questionsHookCmd}";
  questionsHookJq = ''
    | .hooks = ((.hooks // {})
        | .PermissionRequest = (((.PermissionRequest // [])
            | map(select((.hooks // []) | any((.command // "") | test("^/nix/store/[^/ ]+-flakelab-questions/bin/flakelab-questions --hook$")) | not)))
            + ${
              if questionsHook then
                ''[{matcher: "AskUserQuestion", hooks: [{type: "command", command: $questionsHook, timeout: 1560}]}]''
              else
                "[]"
            })
        | if .PermissionRequest == [] then del(.PermissionRequest) else . end)
    | if .hooks == {} then del(.hooks) else . end
  '';

  # Written when absent or when it is flakelab's own (an earlier generation's
  # tee script into the retired engine, or the plain plugin command), and
  # flakelab's own is removed once the statusbar plugin is not enabled, so a
  # local override survives while a provisioned box follows this flake; the
  # sort -V glob resolves the newest cached plugin version at statusline time.
  # With the auto-switch timer the command is a store script that also hands
  # its stdin to `tycswap auto --observe` in the background: the session's live
  # rate_limits bring the next tick forward near a bar and its model sets which
  # model limits the default login counts. The 15-second refresh keeps that
  # reading current while only subagents work.
  statuslineMarketplace = marketplaceOf "statusbar";
  claudeStatuslinePlugin = ''bash "$(ls -d ~/.claude/plugins/cache/${statuslineMarketplace}/statusbar/*/ | sort -V | tail -1)statusline-command.sh"'';
  # An observation that ticks journals what the tick decided (a switch, an error, a quarantine);
  # the poll and the no-switch of every 15-second reading stay out, and so does stderr, which a
  # pinned shell repeats on every reading. The subshell gives up the statusline's stdout, or
  # Claude Code would wait for the tick before it draws the line. `start --check` prints one line
  # first when the session runs on the other store than its model's.
  # Native statusline callbacks carry current model/effort even before the first
  # prompt and after a session-only selection change. Keep only that small record:
  # `flakelab sessions --save` restores a session on it; last assistant metadata
  # may already be out of date.
  claudeStatuslineObserve = pkgs.writeShellScript "flakelab-claude-statusline" ''
    input=$(cat)
    printf '%s' "$input" | ${lib.getExe pkgs.python3} ${../../files/scripts/lib/claude_selection.py}
    ${lib.optionalString tycswapHook ''
      (
        events=$(printf '%s' "$input" | ${lib.getExe pkgs.tycswap} auto --observe --json 2>/dev/null |
          ${pkgs.gnugrep}/bin/grep -v -E '"event":"(poll|no-switch|all-exhausted)"')
        [ -n "$events" ] && printf '%s\n' "$events" | ${pkgs.systemd}/bin/systemd-cat -t flakelab-tycswap-observe
      ) >/dev/null 2>&1 &
      printf '%s' "$input" | ${lib.getExe pkgs.tycswap} start --check 2>/dev/null
    ''}
    printf '%s' "$input" | ${claudeStatuslinePlugin}
  '';
  claudeStatuslineArg = lib.optionalString (
    statuslineMarketplace != null
  ) "--arg statusline ${lib.escapeShellArg "${claudeStatuslineObserve}"}";
  claudeStatuslineOurs = ''((.statusLine.command // "") | test("^/nix/store/[^/ ]+-flakelab-claude-statusline$|/statusbar/\\*/ \\| sort -V \\| tail -1\\)statusline-command\\.sh\"$"))'';
  claudeStatuslineJq =
    if statuslineMarketplace != null then
      ''
        | .statusLine = (
            if .statusLine == null or ${claudeStatuslineOurs}
            then {type: "command", command: $statusline}${lib.optionalString tycswapHook " + {refreshInterval: 15}"} else .statusLine end)
      ''
    else
      ''
        | if ${claudeStatuslineOurs} then del(.statusLine) else . end
      '';

  # Without the Playwright keys the server launches a local chrome instead of
  # attaching to Windows Chrome. WhatsApp's are the non-secret halves only: the
  # API key stays in secrets.env.
  claudeEnv = {
    CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY = "1";
    DISABLE_FEEDBACK_COMMAND = "1";
    DISABLE_ERROR_REPORTING = "1";
    # A login that changes under a running session, as tycswap does it, must not
    # stop it: Claude Code 2.1.339 and later then sends nothing until its
    # account dialog is answered.
    CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG = "1";
  }
  // lib.optionalAttrs (isWsl && marketplaceOf "mcp-playwright" != null) {
    PLAYWRIGHT_MCP_EXECUTABLE_PATH = windowsChromePath;
    PLAYWRIGHT_MCP_EXTENSION = "true";
    PLAYWRIGHT_MCP_BROWSER = "chrome";
  }
  //
    lib.optionalAttrs
      (
        marketplaceOf "mcp-whatsapp" != null
        && cfg.sessionVariables ? WHATSAPP_BRIDGE_HOST
        && whatsappMcpDir != null
      )
      {
        WHATSAPP_MCP_DIR = whatsappMcpDir;
        WHATSAPP_BRIDGE_HOST = cfg.sessionVariables.WHATSAPP_BRIDGE_HOST;
        WHATSAPP_MCP_TOOLSETS = "core,send,media";
      }
  // lib.optionalAttrs cfg.openspec.enable {
    OPENSPEC_TELEMETRY = "0";
  };
  claudeEnvRecord = renderedRecord "claude-settings-env" "~/.claude/settings.json env" (
    builtins.attrNames claudeEnv
  );

  claudeMarketplaces = cfg.claudePluginMarketplaces;
  # The marketplaces installClaudePlugins fetched; nix-update reads the same path.
  marketplacesFetched = "${stateDir}/marketplaces-fetched";
  firstMarketplace =
    if claudeMarketplaces == [ ] then null else (builtins.head claudeMarketplaces).name;
  # `plugin install` requires `plugin@marketplace`; bare names are qualified here.
  qualifiedClaudePlugins = map (
    p: if lib.hasInfix "@" p || firstMarketplace == null then p else "${p}@${firstMarketplace}"
  ) claudePlugins;
  # The marketplace a plugin is installed from; null when the plugin is not enabled.
  marketplaceOf =
    p:
    let
      match = lib.findFirst (q: q == p || lib.hasPrefix "${p}@" q) null claudePlugins;
    in
    if match == null then
      null
    else if lib.hasInfix "@" match then
      lib.last (lib.splitString "@" match)
    else
      firstMarketplace;

  # Skipped where a marketplace plugin already provides the server: two whatsapp
  # servers that can send as the user is worse than one.
  declaredServers = builtins.removeAttrs (
    lib.optionalAttrs (cfg.sessionVariables ? GRAFANA_URL && marketplaceOf "mcp-grafana" == null) {
      grafana = grafanaServer // {
        type = "stdio";
      };
    }
    //
      lib.optionalAttrs
        (
          cfg.sessionVariables ? WHATSAPP_BRIDGE_HOST
          && whatsappMcpDir != null
          && marketplaceOf "mcp-whatsapp" == null
        )
        {
          whatsapp = whatsappServer // {
            type = "stdio";
          };
        }
    // lib.mapAttrs (
      name: server:
      server
      // {
        type = "stdio";
      }
      // lib.optionalAttrs (name == "flakelab-questions") {
        env.FLAKELAB_QUESTIONS_AGENT = "claude";
        timeout = 1560000;
      }
    ) sharedMcp.servers
    // cfg.claudeMcpServers
  ) cfg.claudeMcpDisabledServers;
  claudeMcpServers = builtins.removeAttrs declaredServers (
    lib.optional printQuestions "flakelab-questions"
  );
  printConfig = lib.optionalString (printQuestions && declaredServers ? flakelab-questions) (
    toString (
      pkgs.writeText "claude-print.json" (
        builtins.toJSON { mcpServers.flakelab-questions = declaredServers.flakelab-questions; }
      )
    )
  );
  claudeMcpRecord = renderedRecord "claude-mcp-servers" "~/.claude.json mcpServers" (
    builtins.attrNames claudeMcpServers
  );
  # Declared but disabled: out of ~/.claude.json, and in a file `claude --mcp-config` loads for one session.
  claudeMcpOptional = lib.filterAttrs (
    name: _: lib.elem name cfg.claudeMcpDisabledServers
  ) cfg.claudeMcpServers;

  jqPath = ''export PATH="${
    lib.makeBinPath [
      pkgs.jq
      pkgs.coreutils
    ]
  }:$PATH"'';
in
{
  # Both lists at once would install and uninstall the plugin on every activation.
  assertions = [
    {
      assertion = lib.intersectLists qualifiedClaudePlugins claudePluginsAbsent == [ ];
      message = "flakelab.claudePlugins and flakelab.claudePluginsAbsent both name ${lib.concatStringsSep ", " (lib.intersectLists qualifiedClaudePlugins claudePluginsAbsent)}; drop it from one of them.";
    }
  ];

  home.file = lib.optionalAttrs startLauncher {
    ".local/share/flakelab/claude/bin/claude" = {
      executable = true;
      text =
        builtins.replaceStrings
          [
            "#!/usr/bin/env bash"
            "@realpath@"
            "@python@"
            "@picker@"
            "@printConfig@"
            "@tycswap@"
            "@placement@"
            "@questions@"
          ]
          [
            "#!${pkgs.bash}/bin/bash"
            "${pkgs.coreutils}/bin/realpath"
            "${pkgs.python3}/bin/python3"
            "${../../files/scripts/lib/claude-model-picker.py}"
            printConfig
            (lib.optionalString cfg.installTycswap (lib.getExe pkgs.tycswap))
            "${../../files/scripts/lib/placement-helper.sh}"
            (lib.optionalString (sharedMcp.placementHelper != "") "$HOME/${sharedMcp.placementHelper}")
          ]
          (builtins.readFile ../../files/scripts/claude-start-launcher);
    };
  };
  home.sessionPath = lib.mkBefore (lib.optional startLauncher startLauncherDir);
  programs.zsh.initContent = lib.mkAfter (
    lib.optionalString (
      installClaude && cfg.installTycswap
    ) "source ${../../files/scripts/lib/claude-model-prompt.zsh}"
  );
  # .zshenv also prepends npm's bin directory; the launcher must win there too.
  programs.zsh.envExtra = lib.mkAfter (
    lib.optionalString startLauncher ''
      export PATH="${startLauncherDir}:$PATH"
    ''
  );

  xdg.configFile = lib.mapAttrs' (
    name: server:
    lib.nameValuePair "flakelab/claude-mcp/${name}.json" {
      text = builtins.toJSON { mcpServers.${name} = server; };
    }
  ) (lib.optionalAttrs installClaude claudeMcpOptional);

  # The nixpkgs build lags what this environment needs, so bootstrap the official
  # installer once; its auto-updater keeps it current, and nix-ld runs the binary.
  # Given the channel, or a first install starts on stable whatever the settings assert.
  home.activation.installClaudeCode = lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" ] (
    lib.optionalString installClaude ''
      if [ ! -x "$HOME/.local/bin/claude" ]; then
        export PATH="${
          lib.makeBinPath [
            pkgs.curl
            pkgs.bash
            pkgs.coreutils
          ]
        }:$PATH"
        export SSL_CERT_FILE="${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt"
        # pipefail: a failed fetch otherwise pipes an empty script into bash, which exits 0.
        $DRY_RUN_CMD ${pkgs.bash}/bin/bash -o pipefail -c 'curl -fsSL https://claude.ai/install.sh | bash -s ${claudeAutoUpdatesChannel}' || \
          ${flakelabDefer} "Claude Code not installed (offline?). Retry: flakelab update"
      fi
    ''
  );

  # Adds each marketplace over SSH with the seeded key and installs claudePlugins
  # from it; failures warn rather than block. A marketplace added or updated here
  # is named once in marketplaces-fetched, which `flakelab update` clears before
  # its switch, so its replay after the switch skips exactly what this run
  # fetched. The record is never fatal: without it the replay fetches again.
  # Any failure it reports sets _claudePluginsFailed, which holds back the
  # claudePluginsAbsent removals of pruneClaudeMcpPlugins in the same shell.
  home.activation.installClaudePlugins =
    lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" "installClaudeCode" ]
      (
        lib.optionalString (installClaude && claudeMarketplaces != [ ]) ''
          _claude="$HOME/.local/bin/claude"
          _claudePluginsFailed=0
          _pluginsFailed() { _claudePluginsFailed=1; "$@"; }
          ${cloneKeyResolve}
          if [ -x "$_claude" ] && [ -n "$_cloneKey" ]; then
            export PATH="${
              lib.makeBinPath [
                pkgs.git
                pkgs.openssh
                pkgs.coreutils
              ]
            }:$PATH"
            export GIT_SSH_COMMAND="ssh -o StrictHostKeyChecking=accept-new -i $_cloneKey"
            ${sshAgentPreamble}
            mkdir -p "${stateDir}" || true
            _marketplaceFetched() {
              grep -qxF "$1" "${marketplacesFetched}" 2>/dev/null \
                || printf '%s\n' "$1" >> "${marketplacesFetched}" || true
            }
          ${lib.concatMapStringsSep "\n" (m: ''
            if ! "$_claude" plugin marketplace list 2>/dev/null | grep -q ${lib.escapeShellArg m.name}; then
              "$_claude" plugin marketplace add ${lib.escapeShellArg m.url} \
                && _marketplaceFetched ${lib.escapeShellArg m.name} || \
                _pluginsFailed ${
                  if lib.hasPrefix "git@" m.url then
                    sshDefer "claude marketplace ${m.name} not added: claude plugin marketplace add failed; its error precedes this line in the activation log. Retry: flakelab update"
                  else
                    ''${flakelabDefer} "claude marketplace ${m.name} not added: claude plugin marketplace add failed; its error precedes this line in the activation log. Retry: flakelab update"''
                }
            else
              # A registered marketplace never re-fetches itself.
              "$_claude" plugin marketplace update ${lib.escapeShellArg m.name} >/dev/null 2>&1 \
                && _marketplaceFetched ${lib.escapeShellArg m.name} || \
                _pluginsFailed ${flakelabDefer} "claude marketplace ${m.name} not updated. Retry: flakelab update"
            fi'') claudeMarketplaces}
            for _p in ${lib.concatStringsSep " " qualifiedClaudePlugins}; do
              if "$_claude" plugin install "$_p" >/dev/null 2>&1; then
                # install is a no-op on an installed plugin; only update moves it.
                "$_claude" plugin update "$_p" >/dev/null 2>&1 || \
                  _pluginsFailed ${flakelabWarn} "claude plugin $_p not updated."
                # Installed is not loaded; enable exits 1 when already enabled.
                if ! _enabled="$("$_claude" plugin enable "$_p" 2>&1)"; then
                  case "$_enabled" in
                    *"already enabled"*) ;;
                    *) _pluginsFailed ${flakelabWarn} "claude plugin $_p not enabled." ;;
                  esac
                fi
              else
                _pluginsFailed ${flakelabDefer} "claude plugin $_p not installed: marketplace not fetched. Retry: flakelab update"
              fi
            done
          elif [ -x "$_claude" ]; then
            _pluginsFailed ${flakelabDefer} "claude marketplaces not installed: none of ~/.ssh/{${lib.concatStringsSep "," sshKeys}} exists yet. Retry: flakelab update"
          fi
        ''
      );

  # Uninstalls an mcp-* plugin from our marketplaces that claudePlugins no longer
  # names; </dev/null bounds any interactive prompt. Then the claudePluginsAbsent
  # list, held back while installClaudePlugins reported a failure: a plugin it
  # replaces may not be in place yet. Then claude-plugin-orphans: an undeclared
  # plugin its marketplace withdrew, with a note, never a warning.
  home.activation.pruneClaudeMcpPlugins =
    lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" "installClaudePlugins" ]
      (
        lib.optionalString (installClaude && (claudeMarketplaces != [ ] || claudePluginsAbsent != [ ])) ''
          ${jqPath}
          _claude="$HOME/.local/bin/claude"
          _ip="$HOME/.claude/plugins/installed_plugins.json"
          if [ -x "$_claude" ] && [ -f "$_ip" ]; then
            for _m in ${lib.concatMapStringsSep " " (m: lib.escapeShellArg m.name) claudeMarketplaces}; do
              # Assigned separately: a corrupt registry must not read as "nothing to prune".
              if ! _keys="$(jq -r --arg m "@$_m" '.plugins // {} | keys[] | select(endswith($m)) | select(startswith("mcp-"))' "$_ip" 2>/dev/null)"; then
                ${flakelabWarn} "could not read $_ip; skipping the MCP plugin prune."
                continue
              fi
              for _key in $_keys; do
                case " ${lib.concatStringsSep " " qualifiedClaudePlugins} " in
                  *" $_key "*) continue ;;
                esac
                "$_claude" plugin uninstall "$_key" </dev/null >/dev/null 2>&1 || \
                  ${flakelabWarn} "could not uninstall opted-out plugin $_key."
              done
            done
          fi
          ${lib.optionalString (claudePluginsAbsent != [ ]) ''
            _absent=${lib.escapeShellArg (builtins.toJSON claudePluginsAbsent)}
            if [ "''${_claudePluginsFailed:-0}" != 0 ]; then
              ${flakelabDefer} "claudePluginsAbsent: nothing uninstalled while the plugin install above reports a failure; the removal is pending. Retry: flakelab update"
            elif [ -x "$_claude" ]; then
              _absentInstalled=""
              if [ -f "$_ip" ] && ! _absentInstalled="$(jq -r --argjson a "$_absent" '.plugins // {} | to_entries[] | select(.key | IN($a[]))
                  | select(.value | if type == "array" then any(.[]; (.scope // "user") == "user") else true end) | .key' "$_ip" 2>/dev/null)"; then
                ${flakelabWarn} "could not read $_ip; no plugin of claudePluginsAbsent uninstalled."
              else
                # uninstall also drops the plugin's enabledPlugins key.
                for _key in $_absentInstalled; do
                  "$_claude" plugin uninstall --scope user "$_key" </dev/null >/dev/null 2>&1 || \
                    ${flakelabWarn} "could not uninstall $_key, which claudePluginsAbsent lists."
                done
                # A key without an installed plugin, which uninstall refuses.
                _settings="$HOME/.claude/settings.json"
                _stale="$(jq -c --argjson a "$_absent" --arg i "$_absentInstalled" \
                  '[.enabledPlugins // {} | keys[] | select(IN($a[])) | select(IN($i | split("\n")[]) | not)]' "$_settings" 2>/dev/null)" || _stale='[]'
                if [ "$_stale" != '[]' ]; then
                  if jq --argjson s "$_stale" '.enabledPlugins |= with_entries(select(.key | IN($s[]) | not))' \
                      "$_settings" > "$_settings.tmp" && mv "$_settings.tmp" "$_settings"; then
                    # env carries MCP credentials, and the write replaces the inode.
                    chmod 600 "$_settings"
                  else
                    rm -f "$_settings.tmp"
                    ${flakelabWarn} "could not remove the claudePluginsAbsent keys $_stale from enabledPlugins in $_settings."
                  fi
                fi
              fi
            fi
          ''}
          FLAKELAB_CLAUDE_MARKETPLACES=${
            lib.escapeShellArg (lib.concatMapStringsSep " " (m: m.name) claudeMarketplaces)
          } FLAKELAB_CLAUDE_PLUGINS=${lib.escapeShellArg (lib.concatStringsSep " " qualifiedClaudePlugins)} \
            ${pkgs.zsh}/bin/zsh ${../../files/scripts/claude-plugin-orphans} || true
        ''
      );

  # The settings.json policy in one pass: attribution off, feedback and error
  # reporting off with the plugin env, installMethod, the update channel, autoMode,
  # the deny floor and the MCP denylist asserted whole, then the opt-in bundle and statusline.
  # permissions.allow/ask are not here: the marketplace clone they come from is
  # runtime data, so nix-update asserts them after every switch.
  home.activation.claudeSettings =
    lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" "installClaudeCode" ]
      (
        lib.optionalString installClaude ''
          ${jqPath}
          _settings="$HOME/.claude/settings.json"
          _attrs='{"commit":"","pr":"","sessionUrl":false}'
          _env=${lib.escapeShellArg (builtins.toJSON claudeEnv)}
          _deny=${lib.escapeShellArg (builtins.toJSON claudeDeny)}
          _deniedMcp=${
            lib.escapeShellArg (
              builtins.toJSON (map (serverName: { inherit serverName; }) cfg.claudeDeniedMcpServers)
            )
          }
          ${claudeEnvRecord.load}
          mkdir -p "$HOME/.claude"
          # `-s`, not `-f`, so a zero-byte settings.json heals.
          [ -s "$_settings" ] || printf '{}' > "$_settings"
          if jq --argjson a "$_attrs" --argjson e "$_env" --argjson prev "$_prev" --argjson d "$_deny" --argjson dm "$_deniedMcp" --slurpfile am ${claudeAutoModeFile} ${claudeStatePushArg} ${tycswapHookArg} ${tycswapStartedArg} ${notifyHookArg} ${questionsHookArg} ${claudeStatuslineArg} '
            .attribution = ($a + (.attribution // {}))
            | .feedbackSurveyRate = 0
            | .cleanupPeriodDays = ${toString claudeCleanupPeriodDays}
            | .env += $e
            | .env |= reduce ($prev - ($e | keys))[] as $k (.; del(.[$k]))
            | .installMethod = "native"
            | .autoUpdatesChannel = "${claudeAutoUpdatesChannel}"
            | .autoMode = $am[0]
            | .permissions.deny = $d
            | .deniedMcpServers = $dm
            | if .deniedMcpServers == [] then del(.deniedMcpServers) else . end
            ${claudeOutputStyleJq}
            ${claudeAutoMemoryJq}
            ${claudeAgentDefaultsJq}
            ${claudeRemoteControlJq}
            ${claudeStatePushJq}
            ${tycswapHookJq}
            ${tycswapStartedJq}
            ${notifyHookJq}
            ${questionsHookJq}
            ${claudeStatuslineJq}
          ' "$_settings" > "$_settings.tmp" && mv "$_settings.tmp" "$_settings"; then
            ${claudeEnvRecord.save}
          else
            rm -f "$_settings.tmp"
            ${flakelabWarn} "could not update $_settings."
          fi
          # env carries MCP credentials, and the merge replaces the inode.
          chmod 600 "$_settings"
        ''
      );

  # `claude mcp add` refuses an existing name, so converge on the file: declared
  # servers are reasserted, hand-added ones survive, and one an earlier generation
  # declared and this one does not is removed. `+`, not `*`, or an arg dropped
  # from a declaration would linger.
  home.activation.claudeMcpMerge =
    lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" "installClaudeCode" ]
      (
        lib.optionalString installClaude ''
          ${jqPath}
          _claudeJson="$HOME/.claude.json"
          _ours=${lib.escapeShellArg (builtins.toJSON claudeMcpServers)}
          _disabled=${lib.escapeShellArg (builtins.toJSON cfg.claudeMcpDisabledServers)}
          ${claudeMcpRecord.load}
          # Claude rewrites this file constantly: with nothing to add and nothing
          # to take back it is left alone.
          if [ "$_ours" = '{}' ] && { [ ! -s "$_claudeJson" ] || [ "$_disabled$_prev" = '[][]' ]; }; then
            ${claudeMcpRecord.save}
          else
            [ -s "$_claudeJson" ] || echo '{}' > "$_claudeJson"
            _tmp="$(mktemp)"
            if jq --argjson ours "$_ours" --argjson disabled "$_disabled" --argjson prev "$_prev" '
                 .mcpServers = ((.mcpServers // {}) + $ours)
                 | .mcpServers |= reduce (($prev - ($ours | keys)) + $disabled)[] as $name (.; del(.[$name]))' \
                 "$_claudeJson" > "$_tmp" 2>/dev/null && [ -s "$_tmp" ]; then
              # 600: the same file carries Claude's account and OAuth state.
              $DRY_RUN_CMD install -m600 "$_tmp" "$_claudeJson"
              ${claudeMcpRecord.save}
            else
              ${flakelabWarn} "could not merge Claude MCP servers into $_claudeJson."
            fi
            rm -f "$_tmp"
          fi
        ''
      );

  # Nothing here pins Claude or its marketplaces, so the two switches that would
  # stop their self-updates are asserted: the native installer writes
  # autoUpdates=false to fence off the legacy npm updater, and every marketplace
  # but Anthropic's defaults to no auto-update. An absent file stays absent.
  home.activation.claudeAutoUpdates =
    lib.hm.dag.entryAfter
      [
        "writeBoundary"
        "flakelabWarnReset"
        "installClaudeCode"
        "installClaudePlugins"
        "claudeMcpMerge"
      ]
      (
        lib.optionalString installClaude ''
          ${jqPath}
          _tmp="$(mktemp)"
          _claudeJson="$HOME/.claude.json"
          if [ -s "$_claudeJson" ]; then
            if jq '.autoUpdates = true' "$_claudeJson" > "$_tmp" 2>/dev/null && [ -s "$_tmp" ]; then
              $DRY_RUN_CMD install -m600 "$_tmp" "$_claudeJson"
            else
              ${flakelabWarn} "could not enable Claude's auto-updater in $_claudeJson."
            fi
          fi
          ${lib.optionalString (claudeMarketplaces != [ ]) ''
            _known="$HOME/.claude/plugins/known_marketplaces.json"
            if [ -s "$_known" ]; then
              if jq --argjson names ${
                lib.escapeShellArg (builtins.toJSON (map (m: m.name) claudeMarketplaces))
              } \
                   'reduce $names[] as $n (.; if has($n) then .[$n].autoUpdate = true else . end)' \
                   "$_known" > "$_tmp" 2>/dev/null && [ -s "$_tmp" ]; then
                $DRY_RUN_CMD install -m644 "$_tmp" "$_known"
              else
                ${flakelabWarn} "could not enable auto-update for the Claude marketplaces in $_known."
              fi
            fi
          ''}
          rm -f "$_tmp"
        ''
      );

  # The managed block; flakelab.writeManagedBlock keeps what Claude appends outside it.
  home.activation.claudeMd =
    lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" "claudeSettings" ]
      (
        lib.optionalString installClaude (
          flakelab.writeManagedBlock ''"$HOME/.claude/rules/AGENTS.md"'' flakelab.agentInstructions.claude ''
            _old="$HOME/.claude/CLAUDE.md"
            if [ -z "$DRY_RUN_CMD" ] && [ -f "$_old" ] && [ ! -L "$_old" ]; then
              (
                _personal="$(mktemp "$_old.XXXXXX")" || exit 1
                trap 'rm -f "$_personal"' EXIT
                awk -f ${../../files/scripts/lib/unmanaged-instructions.awk} "$_old" > "$_personal" || exit 1
                ${pkgs.diffutils}/bin/cmp -s "$_old" "$_personal" && exit 0
                if [ -s "$_personal" ]; then
                  chmod --reference="$_old" "$_personal" && mv -f "$_personal" "$_old"
                else
                  rm -- "$_old"
                fi
              ) || ${flakelabWarn} "could not retire the managed block from $_old."
            fi
          ''
        )
      );
}
