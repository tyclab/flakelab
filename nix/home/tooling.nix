# Small tool convergences: the npm pin, the Bitwarden CLI endpoint, agy's install, plugin and settings.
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
    renderedRecord
    ;

  # The npm nodejs bundles refuses pre-commit's node-hook install with EALLOWGIT,
  # blocking every commit in a repo with a node hook.
  # renovate: datasource=npm depName=npm
  npmVersion = "12.2.3";

  inherit (cfg) bitwardenServer;

  mcpClients = import ../mcp-clients.nix { inherit pkgs cfg; };
  questionServer = mcpClients.servers.flakelab-questions;
  scripts = import ../scripts.nix { inherit pkgs cfg; };
  inherit (mcpClients) agyPlugin agyPrintQuestions;
  agyQuestions = questionServer // {
    env.FLAKELAB_QUESTIONS_AGENT = "agy";
    timeoutSeconds = 1560;
    tools.ask_question.eager = true;
  };
  # agy has no --mcp-config. Only the print process sees this immutable workspace.
  # Use a distinct plugin name so agy also loads the global flakelab hooks.
  printWorkspace = pkgs.runCommandLocal "agy-print" { } ''
    plugin="$out/.agents/plugins/flprint"
    mkdir -p "$plugin"
    echo '{"name":"flprint","version":"1.0.0"}' > "$plugin/plugin.json"
    echo '${builtins.toJSON { mcpServers.questions = agyQuestions; }}' > "$plugin/mcp_config.json"
  '';
  agyServers =
    lib.optionalAttrs (cfg.questions.enable && !agyPrintQuestions) {
      questions = agyQuestions;
    }
    // lib.optionalAttrs mcpClients.agyHeadless {
      # agy prefixes tool names with mcp_flakelab_<server>_. A prefix over 32 fails strict validation.
      headless = mcpClients.servers.playwright-headless;
    };

  agyBin = "$HOME/.local/share/flakelab/agy/bin";
  # agy's sandbox re-executes agy through nix-ld. Keep the system paths for commands it runs too.
  # agy-workaround https://github.com/google-antigravity/antigravity-cli/issues/1753: the sandbox does
  # not mount its own loader on NixOS, so both read_file rules stand in. Change back when it does: drop both.
  agyAllow = lib.unique (
    cfg.agy.permissions.allow
    ++ [
      "read_file(/nix)"
      "read_file(/run/current-system)"
    ]
    ++ lib.optional cfg.questions.enable "mcp(${mcpClients.agyQuestionServer}/ask_question)"
  );
  agyAsk = lib.unique cfg.agy.permissions.ask;
  # Trust only the precise immutable plugin directory. The rendered record drops
  # its predecessor on the next switch, without trusting user projects or /nix.
  agyFolders = lib.unique (
    cfg.agy.trustedWorkspaces ++ lib.optional agyPrintQuestions (toString printWorkspace)
  );
  agyAllowRecord =
    renderedRecord "agy-permissions-allow" "~/.gemini/antigravity-cli/settings.json permissions.allow"
      agyAllow;
  agyAskRecord =
    renderedRecord "agy-permissions-ask" "~/.gemini/antigravity-cli/settings.json permissions.ask"
      agyAsk;
  agyFoldersRecord =
    renderedRecord "agy-trusted-workspaces" "~/.gemini/antigravity-cli/settings.json trustedWorkspaces"
      agyFolders;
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

  # flakelab.agy.remoteControl, agy.lanePath and agy.grantWorktreeGitDir as a file: lib/agy_lane.py
  # reads it where a lane starts. Herdr runs a lane's launcher in its server's environment, which no
  # wrapper of flakelab sets, so an exported variable would not arrive.
  home.file.".config/flakelab/agy-lane.json" =
    lib.mkIf (cfg.agy.remoteControl || cfg.agy.lanePath != [ ] || !cfg.agy.grantWorktreeGitDir)
      {
        text = builtins.toJSON (
          lib.optionalAttrs cfg.agy.remoteControl { remoteControl = true; }
          // lib.optionalAttrs (cfg.agy.lanePath != [ ]) { path = cfg.agy.lanePath; }
          // lib.optionalAttrs (!cfg.agy.grantWorktreeGitDir) { grantWorktreeGitDir = false; }
        );
      };

  # agy keeps hand-added servers in its own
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
  # Only where it says something: agy.enable alone gives the plugin its hooks and no rule.
  home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md" =
    lib.mkIf (cfg.questions.enable || cfg.agy.instructions)
      {
        source = flakelab.agentInstructions.agy;
      };
  assertions = [
    {
      assertion = !cfg.agy.approvals || cfg.questions.enable;
      message = "flakelab.agy.approvals needs flakelab.questions.enable = true: its hook asks through the question inbox.";
    }
  ];
  # The turn state `flakelab sessions` reads for an agy lane, per agy process and conversation, and the push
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
        # agy.approvals: an MCP call agy would prompt for is decided from the question inbox (questions.py,
        # ToolHook). The timeout outlasts the inbox lifetime of 25 minutes, as the MCP tool's does.
        ${if cfg.agy.approvals then "PreToolUse" else null} = [
          {
            matcher = "call_mcp_tool|mcp_.*";
            hooks = [
              {
                type = "command";
                command = "${questionServer.command} --agy-tool";
                timeout = 1560;
              }
            ];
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
  home.file.".gemini/config/plugins/flakelab/mcp_config.json" = lib.mkIf (agyServers != { }) {
    text = builtins.toJSON { mcpServers = agyServers; };
  };

  # A sandbox can mount the store target of /run/current-system without the symlink.
  # Give only agy the same loader as nix-ld by its store path, including on /proc/self/exe.
  home.file.".local/share/flakelab/agy/bin/agy" = lib.mkIf cfg.agy.enable {
    executable = true;
    text = ''
      #!${pkgs.runtimeShell}
      unset NIX_LD_x86_64_linux
      export NIX_LD=${pkgs.stdenv.cc.bintools.dynamicLinker}
      ${lib.optionalString agyPrintQuestions ''
        print_mode() {
          while (( $# )); do
            case $1 in
              --) break ;;
              -p|--print|--prompt|-p=*|--print=*|--prompt=*) return 0 ;;
              mcp|plugin|plugins|conversations|update|usage|acp|remote-control) return 1 ;;
              --output-format|--input-format|--effort|--mode|--json-schema|--log-file|--print-timeout|-i|--prompt-interactive|--add-dir|--settings|--agent|--model|-r|--resume|--conversation|--project)
                (( $# > 1 )) && shift ;;
            esac
            shift
          done
          return 1
        }
        if print_mode "$@"; then
          set -- --add-dir ${printWorkspace} "$@"
        fi
      ''}
      exec "$HOME/.local/bin/agy" "$@"
    '';
  };
  home.sessionPath = lib.mkBefore (lib.optional cfg.agy.enable agyBin);
  programs.zsh.envExtra = lib.mkAfter (
    lib.optionalString cfg.agy.enable ''
      export PATH="${agyBin}:$PATH"
    ''
  );

  # agy updates itself in the background, as its installer says, so only a missing
  # binary is installed. The installer takes no flag but --dir and ends with a bare
  # `agy install`, which configures the shell profile (known-issues.md). Both steps
  # are time-limited inside the unit's 5 min, so a stall is deferred, not killed.
  home.activation.installAgyCli = lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" ] (
    lib.optionalString cfg.agy.enable ''
      _agyBin="$HOME/.local/bin/agy"
      if [ ! -x "$_agyBin" ]; then
        # ~/.local/bin on PATH, as a login shell has it, for that `agy install`.
        export PATH="${
          lib.makeBinPath [
            pkgs.curl
            pkgs.bash
            pkgs.coreutils
            pkgs.gnused
            pkgs.gnugrep
            pkgs.gnutar
            pkgs.gzip
          ]
        }:$HOME/.local/bin:$PATH"
        export SSL_CERT_FILE="${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt"
        _agyUrl=https://antigravity.google/cli/install.sh
        _agyThen=". Retry: flakelab update, or curl -fsSL $_agyUrl | bash"
        _agyHad=
        if [ -e "$_agyBin" ] || [ -L "$_agyBin" ]; then _agyHad=1; fi
        # Fetched to a file, not piped: a cut-off fetch never reaches bash, and curl's
        # own error (a 404, no DNS) goes into the deferral.
        if ! _agySh="$(mktemp 2>/dev/null)"; then
          _agySh=
          ${flakelabDefer} "agy not installed: no work file for its installer$_agyThen"
        elif ! _agyErr="$($DRY_RUN_CMD curl -fsSL --proto =https --proto-redir =https \
            --connect-timeout 20 --max-time 60 -o "$_agySh" "$_agyUrl" 2>&1)"; then
          ${flakelabDefer} "agy not installed: ''${_agyErr:-its installer could not be fetched}$_agyThen"
        elif ! $DRY_RUN_CMD timeout -k 10 180 bash "$_agySh"; then
          # Stopped inside its copy, it leaves a cut binary that is already executable.
          [ -n "$_agyHad" ] || $DRY_RUN_CMD rm -f "$_agyBin" || true
          ${flakelabDefer} "agy not installed: its installer failed or ran past 3 minutes$_agyThen"
        elif [ -z "$DRY_RUN_CMD" ] && [ ! -x "$_agyBin" ]; then
          if [ -n "$_agyHad" ]; then
            ${flakelabDefer} "agy not installed: ~/.local/bin/agy is there but not executable, and agy's installer leaves it alone. Remove it, then: flakelab update"
          else
            ${flakelabDefer} "agy not installed: its installer left no executable ~/.local/bin/agy$_agyThen"
          fi
        fi
        [ -z "$_agySh" ] || rm -f "$_agySh" || true
      fi
    ''
  );

  # agy rewrites its settings.json itself and keeps keys it does not know. Declared
  # entries are appended where missing; one an earlier generation declared and this
  # one does not is removed; an empty trustedWorkspaces goes, as agy saves only non-default keys.
  home.activation.agySettings = lib.hm.dag.entryAfter [ "writeBoundary" "flakelabWarnReset" ] (
    lib.optionalString cfg.agy.enable ''
      export PATH="${
        lib.makeBinPath [
          pkgs.jq
          pkgs.coreutils
          pkgs.diffutils
          pkgs.util-linux
        ]
      }:$PATH"
      _agyDir="$HOME/.gemini/antigravity-cli"
      _agySettings="$_agyDir/settings.json"
      _agyNew="$_agySettings.flakelab-new"
      # The folder's lock, which `flakelab sessions --start agy` takes for its own merge.
      _agyLock=
      if { [ -d "$_agyDir" ] || { [ -z "$DRY_RUN_CMD" ] && mkdir -p -m 700 "$_agyDir"; }; } \
         && exec {_agyLock}<"$_agyDir"; then
        flock -w 60 "$_agyLock" || { exec {_agyLock}<&-; _agyLock=locked; }
      else
        _agyLock=
      fi
      ${agyAllowRecord.load}
      _agyPrevAllow="$_prev"
      ${agyAskRecord.load}
      _agyPrevAsk="$_prev"
      ${agyFoldersRecord.load}
      _agyPrevFolders="$_prev"
      # Prune lane-added write_file(<git-common-dir>) grants tracked in agy-lane-grants.json when
      # their worktrees are gone or grantWorktreeGitDir is disabled. Nix-declared rules in $allow
      # still win via merge($allow; $prevAllow + $staleLaneGrants).
      _agyLaneGrants="$HOME/.local/state/flakelab/agy-lane-grants.json"
      _agyStaleLaneGrants='[]'
      _agyKeptLaneGrants='{}'
      _agyLaneGrantsChanged=
      if [ -f "$_agyLaneGrants" ] && jq -e 'type == "object"' "$_agyLaneGrants" >/dev/null 2>&1; then
        ${
          if cfg.agy.grantWorktreeGitDir then
            ''
              while IFS= read -r _rule; do
                [ -n "$_rule" ] || continue
                _gitDir="''${_rule#write_file(}"
                _gitDir="''${_gitDir%)}"
                _keptDirs='[]'
                if [ -d "$_gitDir" ]; then
                  while IFS= read -r _wt; do
                    if [ -d "$_wt" ]; then
                      _keptDirs="$(jq -nc --argjson list "$_keptDirs" --arg d "$_wt" '$list + [$d]')"
                    else
                      _agyLaneGrantsChanged=1
                    fi
                  done < <(jq -r --arg r "$_rule" '.[$r] // [] | if type == "array" then .[] | strings else empty end' "$_agyLaneGrants")
                else
                  _agyLaneGrantsChanged=1
                fi
                if [ "$_keptDirs" = '[]' ]; then
                  _agyStaleLaneGrants="$(jq -nc --argjson list "$_agyStaleLaneGrants" --arg r "$_rule" '$list + [$r]')"
                  _agyLaneGrantsChanged=1
                else
                  _agyKeptLaneGrants="$(jq -nc --argjson obj "$_agyKeptLaneGrants" --arg r "$_rule" --argjson dirs "$_keptDirs" '$obj + {($r): $dirs}')"
                fi
              done < <(jq -r 'keys[]' "$_agyLaneGrants")
            ''
          else
            ''
              _agyStaleLaneGrants="$(jq -c 'keys' "$_agyLaneGrants")"
              _agyKeptLaneGrants='{}'
              [ "$_agyStaleLaneGrants" = '[]' ] || _agyLaneGrantsChanged=1
            ''
        }
      fi
      # `-s`, not `-f`, so a zero-byte file heals.
      _agyIn="$_agySettings"
      [ -s "$_agyIn" ] || _agyIn=${pkgs.writeText "empty-object.json" "{}"}
      _agyTmp="$(mktemp)"
      _agyDone=
      if [ "$_agyLock" = locked ]; then
        ${flakelabWarn} "$_agyDir stayed locked by another writer for a minute; flakelab left $_agySettings as it is."
      elif ! jq -s --argjson allow ${lib.escapeShellArg (builtins.toJSON agyAllow)} --argjson prevAllow "$_agyPrevAllow" \
           --argjson staleLaneGrants "$_agyStaleLaneGrants" \
           --argjson ask ${lib.escapeShellArg (builtins.toJSON agyAsk)} --argjson prevAsk "$_agyPrevAsk" \
           --argjson folders ${lib.escapeShellArg (builtins.toJSON agyFolders)} --argjson prevFolders "$_agyPrevFolders" '
           def list: if . == null then [] elif type == "array" then . else error("not a list") end;
           def merge($ours; $prev): (list - ($prev - $ours)) as $kept | $kept + ($ours - $kept);
           if length == 1 and (.[0] | type) == "object" then .[0] else error("not one object") end
           | .permissions.allow |= merge($allow; ($prevAllow + $staleLaneGrants))
           | .permissions.ask |= merge($ask; $prevAsk)
           | if .permissions.ask == [] then del(.permissions.ask) else . end
           | .trustedWorkspaces |= merge($folders; $prevFolders)
           | if .trustedWorkspaces == [] then del(.trustedWorkspaces) else . end
           | ${
             if cfg.agy.allowNonWorkspaceAccess then
               ".allowNonWorkspaceAccess = true"
             else
               "del(.allowNonWorkspaceAccess)"
           }
           ${lib.optionalString cfg.agy.agentDefaults ''| if has("agentMode") and .agentMode != "auto" then .agentMode = "auto" else . end | if .toolPermission == "strict" or .toolPermission == "always-proceed" then del(.toolPermission) else . end''}
           ${lib.optionalString (
             cfg.agy.artifactReviewPolicy != null
           ) "| .artifactReviewPolicy = ${builtins.toJSON cfg.agy.artifactReviewPolicy}"}
         ' "$_agyIn" > "$_agyTmp" 2>/dev/null; then
        ${flakelabWarn} "$_agySettings could not be read as one JSON object whose permissions is an object and whose permissions.allow, permissions.ask and trustedWorkspaces are lists; flakelab left it as it is."
      # An unchanged file is not replaced, so a running agy's save cannot be lost to it.
      elif [ -f "$_agySettings" ] && cmp -s "$_agyTmp" "$_agySettings" \
         && [ "$(stat -c %a "$_agySettings")" = 600 ]; then
        _agyDone=1
      elif $DRY_RUN_CMD mkdir -p -m 700 "$_agyDir" \
         && $DRY_RUN_CMD install -m600 "$_agyTmp" "$_agyNew" \
         && $DRY_RUN_CMD mv -f "$_agyNew" "$_agySettings"; then
        _agyDone=1
      else
        $DRY_RUN_CMD rm -f "$_agyNew" || true
        ${flakelabWarn} "could not write the declared agy rules and folders to $_agySettings."
      fi
      if [ -n "$_agyDone" ]; then
        ${agyAllowRecord.save}
        ${agyAskRecord.save}
        ${agyFoldersRecord.save}
        if [ -n "$_agyLaneGrantsChanged" ] && [ -z "$DRY_RUN_CMD" ]; then
          if [ "$_agyKeptLaneGrants" = '{}' ]; then
            rm -f "$_agyLaneGrants"
          else
            _agyGrantsTmp="$(mktemp)"
            printf '%s\n' "$_agyKeptLaneGrants" > "$_agyGrantsTmp"
            install -m600 "$_agyGrantsTmp" "$_agyLaneGrants.new" && mv -f "$_agyLaneGrants.new" "$_agyLaneGrants"
            rm -f "$_agyGrantsTmp" "$_agyLaneGrants.new"
          fi
        fi
      fi
      case "$_agyLock" in "" | locked) ;; *) exec {_agyLock}<&- ;; esac
      rm -f "$_agyTmp" || true
    ''
  );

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
