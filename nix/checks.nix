# flake.nix's checks.${system}, imported with the flake values they close over.
# One attrset, not a directory of files joined with `//`: a duplicate check name
# stays an evaluation error instead of silently replacing the earlier one.
{
  self,
  pkgs,
  pkgsDev,
  pkgsUnstable,
  nixpkgs,
  system,
  tycswap,
  tycswapWindows,
  t3code,
  t3codeWindows,
  openspecPkg,
  openspecSkills,
  resolveUserData,
  mkSystem,
}:
let
  # One flake check per offline suite, so CI runs them; `make test` runs the same
  # scripts against the working tree. The shebang rewrite is required because the
  # sandbox has no /usr/bin/env, and the suites emit that shebang themselves.
  # The whole tree is copied, not just files/scripts: nix-overlay-generate reads
  # templates/overlay/ and profiles/ out of the checkout it sits in.
  suiteCheck = suiteCheckWith [ ];
  # A suite that runs the real `nix` gets it here, against a dummy store:
  # evaluation needs none, and the sandbox has no daemon to reach.
  suiteCheckWith =
    extraInputs: name:
    pkgs.runCommandLocal "flakelab-check-${name}"
      {
        nativeBuildInputs =
          with pkgs;
          [
            zsh
            git
            jq
            util-linux
            # test-clone-repos generates a throwaway key: the sweep refuses to
            # start unless it can prove the key needs no agent.
            openssh
          ]
          ++ extraInputs;
        NIX_CONFIG = "store = dummy://\nexperimental-features = nix-command";
      }
      ''
        export HOME="$TMPDIR/home"
        mkdir -p "$HOME"
        git config --global user.name "flakelab check"
        git config --global user.email "check@example.invalid"
        git config --global init.defaultBranch main

        cp -r ${self} repo
        chmod -R u+w repo
        find repo/files/scripts -type f -exec \
          sed -i 's|#!/usr/bin/env zsh|#!${pkgs.zsh}/bin/zsh|g' {} +

        set -o pipefail
        zsh repo/files/scripts/test-${name} 2>&1 | tee suite.log

        # A suite missing a tool skips cases and still exits 0, so a dropped
        # nativeBuildInputs entry would be a silent green: skips fail here.
        if grep -q '^  skip (' suite.log; then
          echo "check ${name}: the suite skipped cases — a tool is missing above" >&2
          exit 1
        fi

        touch $out
      '';

  # Checks rather than `nix shell` in CI, so flake.lock pins the linter version and
  # a new upstream rule lands in a reviewed bump. Run from the root for statix.toml.
  nixLintCheck =
    name: tool: command:
    pkgs.runCommandLocal "flakelab-check-${name}" { nativeBuildInputs = [ tool ]; } ''
      cd ${self}
      ${command}
      touch $out
    '';
in
{
  # The pinned switcher builds, and its Windows tray fetches: a tag bump with
  # a stale hash fails here, not on a box's `flakelab update`.
  inherit tycswap;
  tycswap-windows = tycswapWindows;
  # The pinned T3 Code builds, passed in from flake.nix: bare `pkgs.t3code` here is
  # nixpkgs' own, a much older release. Each fails on a stale hash, the CLI on its
  # install check, the Windows app on a payload it does not recognise.
  inherit t3code;
  t3code-windows = t3codeWindows;
  # pwsh runs the policy script's elevated part, which on Windows only an administrator runs.
  nix-t3code-windows = suiteCheckWith [
    pkgs.python3
    pkgs.powershell
  ] "nix-t3code-windows";
  # The pinned OpenSpec CLI builds from its upstream flake and ships the expected skill tree.
  openspec = openspecPkg;
  openspec-skills-source = openspecSkills;
  # Build the same sandbox runtime installed on boxes; patch failures gate CI.
  inherit (pkgsDev) bubblewrap;
  # The distro's pre-commit gives a hook installer no GIT_* of the commit: npm's
  # clone of a node hook wrote its own index over the one being committed.
  pre-commit-installer-env =
    let
      pc = pkgsDev.pre-commit;
      # The interpreter pre-commit was built for: unstable's, not pkgs.python3.
      py = pkgsUnstable.python3.withPackages (
        _: builtins.filter (p: p ? pythonModule) pc.propagatedBuildInputs
      );
    in
    pkgs.runCommandLocal "flakelab-check-pre-commit-installer-env" { } ''
      GIT_INDEX_FILE="$TMPDIR/index" GIT_DIR="$TMPDIR/git" PYTHONPATH=${pc}/${pkgsUnstable.python3.sitePackages} \
        ${py}/bin/python3 -c '
      from pre_commit import lang_base
      from pre_commit.prefix import Prefix
      lang_base.setup_cmd(Prefix("."), ("bash", "-c", "! env | grep -E \"^GIT_(INDEX_FILE|DIR)=\""))
      '
      touch $out
    '';
  # A hook the distro's pre-commit installs names no store path: one that did died
  # with the build it named, and git refused every commit (flake.nix's
  # preCommitOverlay). It runs the pre-commit on PATH, and fails without one.
  pre-commit-hook-path =
    let
      pc = pkgsDev.pre-commit;
    in
    pkgs.runCommandLocal "flakelab-check-pre-commit-hook-path"
      {
        nativeBuildInputs = [
          pkgs.git
          pc
        ];
      }
      ''
        export HOME="$TMPDIR/home"
        mkdir -p "$HOME"
        git init -q "$TMPDIR/repo"
        cd "$TMPDIR/repo"
        pre-commit install -t pre-commit -t pre-push > /dev/null
        for t in pre-commit pre-push; do
          hook=".git/hooks/$t"
          test "$(head -n 1 "$hook")" = '#!/usr/bin/env bash'
          if grep -v '^INSTALL_PYTHON=' "$hook" | grep -q /nix/store; then
            echo "$hook names a store path" >&2
            exit 1
          fi
        done
        printf 'repos: []\n' > .pre-commit-config.yaml
        git add .pre-commit-config.yaml
        ${pkgs.bash}/bin/bash .git/hooks/pre-commit
        if PATH=${pkgs.coreutils}/bin:${pkgs.git}/bin ${pkgs.bash}/bin/bash .git/hooks/pre-commit 2> /dev/null; then
          echo "the hook ran without a pre-commit on PATH" >&2
          exit 1
        fi
        touch $out
      '';
  # The virtualenv binary pre-commit runs for every python hook must create an
  # environment: nixpkgs' virtualenv 21.14.12 lacks the `packaging` it imports at
  # startup, so a cold hook cache died before pip ran (flake.nix's
  # preCommitOverlay). --no-seed keeps the check off the network.
  pre-commit-virtualenv =
    let
      pc = pkgsDev.pre-commit;
      virtualenv = nixpkgs.lib.findFirst (
        p: (p.pname or "") == "virtualenv"
      ) (throw "pre-commit no longer carries virtualenv; retire this check") pc.propagatedBuildInputs;
    in
    pkgs.runCommandLocal "flakelab-check-pre-commit-virtualenv" { } ''
      export HOME="$TMPDIR/home"
      mkdir -p "$HOME"
      ${virtualenv}/bin/virtualenv --no-seed --no-periodic-update "$TMPDIR/venv"
      "$TMPDIR/venv/bin/python" -c 'import sys; assert sys.prefix == sys.argv[1], sys.prefix' "$TMPDIR/venv"
      touch $out
    '';
  # A node hook that sets no language_version is built from the box's node
  # (nix/home/tooling.nix's ~/.nodeenvrc): given the rendered file and pre-commit's
  # arguments, pre-commit's nodeenv and the nodeenv command each build their
  # environment in the sandbox, where a download fails.
  pre-commit-nodeenv =
    let
      sys = self.nixosConfigurations.default.config;
      nodeenv =
        nixpkgs.lib.findFirst (p: (p.pname or "") == "nodeenv")
          (throw "pre-commit no longer carries nodeenv; retire this check")
          pkgsDev.pre-commit.propagatedBuildInputs;
    in
    pkgs.runCommandLocal "flakelab-check-pre-commit-nodeenv"
      {
        rc = sys.home-manager.users.${sys.flakelab.username}.home.file.".nodeenvrc".text;
        passAsFile = [ "rc" ];
        nativeBuildInputs = [ (import ./node.nix pkgs) ];
      }
      ''
        export HOME="$TMPDIR/home"
        mkdir -p "$HOME"
        cp "$rcPath" "$HOME/.nodeenvrc"
        cd "$HOME"
        for nodeenv in ${nodeenv}/bin/nodeenv ${pkgsDev.nodeenv}/bin/nodeenv; do
          env="$(mktemp -d)/env"
          "$nodeenv" --prebuilt --clean-src "$env"
          # The shim's #!/usr/bin/env does not exist in the sandbox.
          [ "$(sh "$env/bin/node" --version)" = "$(node --version)" ]
        done
        touch $out
      '';
  clone-repos = suiteCheck "clone-repos";
  gh-repos = suiteCheck "gh-repos";
  gitchecker = suiteCheck "gitchecker";
  gitcleaner = suiteCheck "gitcleaner";
  gitpublisher = suiteCheck "gitpublisher";
  # The rsync nix-backup runs on the boxes, flake.nix's patch included: the suite's
  # symlink restore fails on an unpatched 3.5.2.
  nix-backup = suiteCheckWith [
    self.nixosConfigurations.default.pkgs.flakelab-rsync
    pkgs.sqlite
  ] "nix-backup";
  # The gitleaks the nix-backup wrapper runs, not test-nix-backup's fake: what
  # the transcript gate keeps and redacts depends on its rules.
  state-gate = suiteCheckWith (with self.nixosConfigurations.default.pkgs; [
    flakelab-rsync
    gitleaks
  ]) "state-gate";
  # No overlay may change what the kernel is built from: a plain NixOS host then
  # compiles its kernel on every update instead of fetching it. An override of
  # rsync did (the kernel build takes rsync), and such a host ran out of disk
  # compiling 6.18. Compared against the same system without any overlay.
  kernel-from-nixpkgs =
    let
      vm = self.nixosConfigurations.proxmox-vm;
      bare = vm.extendModules { modules = [ { nixpkgs.overlays = nixpkgs.lib.mkForce [ ]; } ]; };
      kernel = vm.config.system.build.kernel.drvPath;
    in
    assert kernel == bare.config.system.build.kernel.drvPath;
    pkgs.runCommandLocal "flakelab-check-kernel-from-nixpkgs" { } ''
      touch $out
    '';
  nix-overlay-generate = suiteCheck "nix-overlay-generate";
  # The --help sweep runs `mcp`, a python3 program.
  flakelab-cli = suiteCheckWith [ pkgs.python3 ] "flakelab-cli";
  claude-start = suiteCheckWith [ pkgs.python3 ] "claude-start";
  # One block of cases runs lib/codex_threads.py against its stand-in server.
  claude-sessions = suiteCheckWith [ pkgs.python3 pkgs.tmux ] "claude-sessions";
  # The wake reads each Claude's registry row through lib/claude_inbox.py.
  claude-wake-parked = suiteCheckWith [
    pkgs.jq
    pkgs.gawk
    pkgs.python3
  ] "claude-wake-parked";
  codex-threads = suiteCheckWith [ pkgs.python3 pkgs.tmux ] "codex-threads";
  session-map = suiteCheckWith [ pkgs.python3 ] "session-map";
  agy-lane = suiteCheckWith [ pkgs.python3 ] "agy-lane";
  notify = suiteCheck "notify";
  questions = suiteCheckWith [ pkgs.python3 ] "questions";
  # Both managed blocks against a fixture home: text outside the markers survives
  # two runs, Claude gets every part, Codex the same rules without Claude's
  # permission tiers and the question text its config.toml already carries; a
  # missing ~/.codex, a file without a final newline and a store link are
  # handled, and a home.file for ~/.codex/AGENTS.md is refused by assertion.
  agent-instructions =
    let
      fixture = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab.questions.enable = true;
            flakelab.claudeMdExtra = "## Fixture rules\n\n- fixture-only rule\n";
          }
        ];
      };
      user = fixture.config.flakelab.username;
      hm = fixture.config.home-manager.users.${user};
      activation =
        name:
        pkgs.writeText "agent-instructions-${name}" (
          nixpkgs.lib.replaceStrings [ "$HOME" ] [ "$fixtureHome" ] hm.home.activation.${name}.data
        );
      owned = fixture.extendModules {
        modules = [ { home-manager.users.${user}.home.file.".codex/AGENTS.md".text = "owned"; } ];
      };
      refused = nixpkgs.lib.any (
        a: !a.assertion && nixpkgs.lib.hasInfix "claudeMdExtra" a.message
      ) owned.config.home-manager.users.${user}.assertions;
    in
    assert refused;
    pkgs.runCommandLocal "flakelab-check-agent-instructions" { nativeBuildInputs = [ pkgs.bash ]; } ''
      export fixtureHome="$TMPDIR/home" DRY_RUN_CMD=
      claude="$fixtureHome/.claude/rules/AGENTS.md" codex="$fixtureHome/.codex/AGENTS.md"
      legacy="$fixtureHome/.claude/CLAUDE.md"
      mkdir -p "$fixtureHome/.claude/rules"
      echo 'user line kept' > "$claude"
      printf '%s\n' '<!-- BEGIN managed by flakelab -->' 'old managed line' '<!-- END managed by flakelab -->' > "$legacy"
      printf 'legacy private text' >> "$legacy"
      # No ~/.codex yet: the writer creates it, owner-only.
      bash -euo pipefail ${activation "codexAgentsMd"}
      test "$(stat -c %a "$fixtureHome/.codex")" = 700
      printf 'hand-written codex rule' > "$codex"
      for _ in 1 2; do
        bash -euo pipefail ${activation "claudeMd"}
        bash -euo pipefail ${activation "codexAgentsMd"}
      done
      for f in "$claude" "$codex"; do
        test "$(grep -c '^<!-- BEGIN managed by flakelab -->$' "$f")" = 1
        test "$(grep -c '^<!-- END managed by flakelab -->$' "$f")" = 1
        grep -q '^## Environment$' "$f"
        grep -q '^## Provisioning$' "$f"
        grep -q '^- fixture-only rule$' "$f"
        grep -qF "Never ask for a secret's value; name the key." "$f"
        test "$(tail -n 1 "$f")" = '<!-- END managed by flakelab -->'
        # A part boundary that doubles a blank line shows up as two in a row.
        if awk 'prev == "" && $0 == "" && NR > 1 { found = 1 } { prev = $0 } END { exit !found }' "$f"; then exit 1; fi
      done
      test "$(head -n 1 "$claude")" = 'user line kept'
      printf 'legacy private text' | cmp - "$legacy"
      printf '%s\n' '<!-- BEGIN managed by flakelab -->' 'old managed line' '<!-- END managed by flakelab -->' > "$legacy"
      bash -euo pipefail ${activation "claudeMd"}
      test ! -e "$legacy"
      test "$(head -n 1 "$codex")" = 'hand-written codex rule'
      grep -q '^## Permissions and auto mode$' "$claude"
      grep -q 'AskUserQuestion' "$claude"
      grep -q 'ask_question' "$claude"
      grep -q '^Ask decisions with the native AskUserQuestion dialog, up to four in one call' "$claude"
      grep -q 'ask with flakelab-questions `ask_question`' "$claude"
      if grep -q 'Permissions and auto mode' "$codex"; then exit 1; fi
      if grep -q 'AskUserQuestion' "$codex"; then exit 1; fi
      if grep -q 'ask_question' "$codex"; then exit 1; fi
      # A path another module links into the store: warned about, left alone.
      export CODEX_HOME="$TMPDIR/owned"
      mkdir -p "$CODEX_HOME"
      ln -s ${activation "claudeMd"} "$CODEX_HOME/AGENTS.md"
      bash -euo pipefail ${activation "codexAgentsMd"}
      test -L "$CODEX_HOME/AGENTS.md"
      touch $out
    '';
  # The suite; the launcher as installed, against a fixture account; the
  # account and the headless browser registered in the clients' rendered
  # configuration; and that browser server driven end to end.
  mcp =
    let
      suite = suiteCheckWith [ pkgs.python3 ] "mcp";
      fixtureServer = {
        url = "https://example.invalid/mcp";
        callbackPort = 18871;
      };
      client = import ./mcp-clients.nix {
        inherit pkgs;
        cfg = self.nixosConfigurations.default.config.flakelab // {
          mcpShared = {
            gateway = null;
            servers.fixture = fixtureServer;
          };
          mcpBrowsers.headless = false;
        };
      };
      # The client files and flags `flakelab mcp doctor` reads with agy.enable on.
      agyClient = import ./mcp-clients.nix {
        inherit pkgs;
        cfg = self.nixosConfigurations.default.config.flakelab // {
          agy.enable = true;
          agy.rustMcpServers = [ "helper-fixture" ];
          mcpBrowsers.headless = true;
          questions.enable = true;
          installCodex = true;
          codexSettings.mcp_servers = {
            helper-fixture = {
              url = "https://example.invalid/helper-mcp";
              http_headers_helper = "printf '{}'";
            };
            token-fixture = {
              url = "https://example.invalid/token-mcp";
              bearer_token_env_var = "FIXTURE_KEY";
            };
            null-helper-fixture = {
              url = "https://example.invalid/null-mcp";
              bearer_token_env_var = "FIXTURE_KEY";
              http_headers_helper = null;
            };
            blank-helper-fixture = {
              url = "https://example.invalid/blank-mcp";
              http_headers_helper = " \t";
            };
          };
        };
      };
      fixture = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab.mcpShared = {
              gateway = "operator@devbox";
              servers.fixture = fixtureServer;
            };
            flakelab.mcpBrowsers.headless = true;
            flakelab.questions.enable = true;
            flakelab.codexSettings.mcp_servers.native-fixture = {
              url = "https://example.invalid/native-mcp";
              bearer_token_env_var = "FIXTURE_KEY";
            };
            flakelab.claudeMcpServers.native-fixture = {
              type = "http";
              url = "https://example.invalid/native-mcp";
              headers.Authorization = "Bearer \${FIXTURE_KEY}";
            };
          }
        ];
      };
      hm = fixture.config.home-manager.users.${fixture.config.flakelab.username};
      agyBothHm =
        (fixture.extendModules {
          modules = [
            {
              flakelab.agy.instructions = true;
              flakelab.agy.lanePath = [ "/fixture/plugin/bin" ];
              flakelab.claudeMdExtra = "FIXTURE_AGY_EXTRA_RULE";
            }
          ];
        }).config.home-manager.users.${fixture.config.flakelab.username};
      agyOnlyHm =
        (self.nixosConfigurations.default.extendModules {
          modules = [
            {
              flakelab.agy.instructions = true;
              flakelab.questions.enable = false;
              flakelab.notify.enable = true;
              flakelab.claudeMdExtra = "FIXTURE_AGY_ONLY_RULE";
            }
          ];
        }).config.home-manager.users.${fixture.config.flakelab.username};
      agyEnableHm =
        (self.nixosConfigurations.default.extendModules {
          modules = [
            {
              flakelab.agy.enable = true;
              flakelab.agy.remoteControl = true;
              flakelab.mcpBrowsers.headless = true;
              flakelab.questions.enable = false;
            }
          ];
        }).config.home-manager.users.${fixture.config.flakelab.username};
      headlessOnly =
        (self.nixosConfigurations.default.extendModules {
          modules = [ { flakelab.mcpBrowsers.headless = true; } ];
        }).config.home-manager.users.${fixture.config.flakelab.username}.home.file;
      claudeMerge = pkgs.writeText "mcp-claude-activation" (
        nixpkgs.lib.replaceStrings [ "$HOME" ] [ "$fixtureHome" ] hm.home.activation.claudeMcpMerge.data
      );
      codexSettings = fixture.config.environment.etc."codex/config.toml".source;
      dialogs =
        (fixture.extendModules {
          modules = [
            {
              flakelab.questions.nativeDialogs = true;
              flakelab.agy.enable = true;
              flakelab.installTycswap = false;
            }
          ];
        }).config;
      dialogHome = dialogs.home-manager.users.${dialogs.flakelab.username}.home;
      dialogMerge = pkgs.writeText "mcp-dialog-activation" (
        nixpkgs.lib.replaceStrings [ "$HOME" ] [ "$fixtureHome" ] dialogHome.activation.claudeMcpMerge.data
      );
      headlessShell = fixture.pkgs.playwright-driver.browsersJSON.chromium-headless-shell;
    in
    assert !(headlessOnly.".gemini/config/plugins/flakelab/plugin.json".enable or false);
    assert !(headlessOnly.".gemini/config/plugins/flakelab/mcp_config.json".enable or false);
    pkgs.runCommandLocal "flakelab-check-mcp-installed"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.jq
          pkgs.python3
          pkgs.remarshal
          pkgs.util-linux
        ];
      }
      ''
        test -e ${suite}
        export HOME="$TMPDIR/home"
        mkdir -p "$HOME"
        ${client.launcher}/bin/flakelab-mcp --help > help.txt
        grep -q import-codex help.txt
        ${client.launcher}/bin/flakelab-mcp status | jq -e '. == [{"name":"fixture","credentials":"login-required"}]'
        if ${client.launcher}/bin/flakelab-mcp connect fixture 2> connect.err; then exit 1; fi
        grep -q 'login required' connect.err

        export fixtureHome="$TMPDIR/fixture" DRY_RUN_CMD=
        mkdir -p "$fixtureHome"
        bash -euo pipefail ${claudeMerge}
        jq -e '.mcpServers.fixture | .type == "stdio" and (.command | endswith("/bin/flakelab-mcp")) and .args == ["connect", "fixture"]' "$fixtureHome/.claude.json"
        toml2json ${codexSettings} | jq -e '.mcp_servers.fixture | (.command | endswith("/bin/flakelab-mcp")) and .args == ["connect", "fixture"]'
        jq -e '.mcpServers."flakelab-questions" | .env.FLAKELAB_QUESTIONS_AGENT == "claude" and .timeout == 1560000' "$fixtureHome/.claude.json"
        toml2json ${codexSettings} | jq -e '.mcp_servers."flakelab-questions" | .env.FLAKELAB_QUESTIONS_AGENT == "codex" and .tool_timeout_sec == 1560'
        jq -e '.name == "flakelab" and .version == "1.0.0"' ${
          hm.home.file.".gemini/config/plugins/flakelab/plugin.json".source
        }
        jq -e '.mcpServers.questions | .env.FLAKELAB_QUESTIONS_AGENT == "agy" and .timeoutSeconds == 1560 and .tools.ask_question.eager == true and (.command | endswith("/bin/flakelab-questions"))' ${
          hm.home.file.".gemini/config/plugins/flakelab/mcp_config.json".source
        }
        jq -e '.mcpServers.headless | (.command | endswith("/bin/flakelab-playwright-headless")) and .args == []' ${
          hm.home.file.".gemini/config/plugins/flakelab/mcp_config.json".source
        }
        # agy cancels the tool's dialog, so an interactive agy asks with its own: the plugin's always-on rule says so.
        grep -q '^Ask decisions with your built-in `ask_question` dialog' ${
          hm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }
        grep -q '`mcp_flakelab_questions_ask_question` on the MCP server `flakelab_questions`' ${
          hm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }
        if grep -q '^## Environment' ${
          hm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }; then exit 1; fi
        grep -q '^## Environment' ${
          agyBothHm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }
        grep -q 'FIXTURE_AGY_EXTRA_RULE' ${
          agyBothHm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }
        grep -q '^Ask decisions with your built-in `ask_question` dialog' ${
          agyBothHm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }
        grep -q 'FIXTURE_AGY_ONLY_RULE' ${
          agyOnlyHm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }
        if grep -q 'flakelab_questions' ${
          agyOnlyHm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }; then exit 1; fi
        test "${
          if (agyOnlyHm.home.file.".gemini/config/plugins/flakelab/mcp_config.json".enable or false) then
            "1"
          else
            "0"
        }" = "0"
        # The agy plugin's hooks: the turn state for `flakelab sessions`, and the push only with notify.enable.
        hooks=${hm.home.file.".gemini/config/plugins/flakelab/hooks.json".source}
        jq -e '.flakelab | (.PreInvocation | map(.command) | length == 1 and (.[0] | endswith("/bin/agy-hook")))
          and (.Stop | map(.command) | length == 1 and (.[0] | endswith("/bin/agy-hook")))' "$hooks"
        jq -e '.flakelab.Stop | map(.command) | length == 2 and (.[0] | endswith("/bin/agy-hook")) and (.[1] | endswith("/bin/notify --agy"))' ${
          agyOnlyHm.home.file.".gemini/config/plugins/flakelab/hooks.json".source
        }
        # agy without questions still gets the selected browser and no empty rule file.
        jq -e '.mcpServers | keys == ["headless"]' ${
          agyEnableHm.home.file.".gemini/config/plugins/flakelab/mcp_config.json".source
        }
        jq -e '.flakelab.Stop | length == 1' ${
          agyEnableHm.home.file.".gemini/config/plugins/flakelab/hooks.json".source
        }
        test "${
          if (agyEnableHm.home.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".enable or false) then
            "1"
          else
            "0"
        }" = "0"
        # agy.remoteControl and agy.lanePath: the file lib/agy_lane.py reads where a lane starts. Each
        # option alone writes it with its own key only; without either there is none.
        jq -e '. == {"remoteControl": true}' ${
          agyEnableHm.home.file.".config/flakelab/agy-lane.json".source
        }
        jq -e '. == {"path": ["/fixture/plugin/bin"]}' ${
          agyBothHm.home.file.".config/flakelab/agy-lane.json".source
        }
        test "${
          if (agyOnlyHm.home.file.".config/flakelab/agy-lane.json".enable or false) then "1" else "0"
        }" = "0"
        agyHook="$(jq -r '.flakelab.Stop[0].command' "$hooks")"
        mkdir -p "$TMPDIR/run"
        # Run outside agy: the decision agy's Stop hooks must answer, and no state for a process that is no agy.
        test "$(echo '{"hookEventName": "Stop", "conversationId": "0f1a7316-b4c8-4ae4-a724-884beade03d4", "fullyIdle": true}' \
          | XDG_RUNTIME_DIR="$TMPDIR/run" "$agyHook")" = '{"decision": "stop"}'
        test ! -e "$TMPDIR/run/flakelab-agy"
        test "$(echo 'not json' | XDG_RUNTIME_DIR="$TMPDIR/run" "$agyHook")" = "{}"
        toml2json ${codexSettings} | jq -e '.developer_instructions | contains("the recommendation with its reason on its") and (contains("AskUserQuestion") | not)'
        config="$(grep -o '/nix/store/[^ ]*-flakelab-mcp.json' "$(jq -r .mcpServers.fixture.command "$fixtureHome/.claude.json")")"
        jq -e '.gateway == "operator@devbox" and .servers.fixture.callbackPort == 18871' "$config"
        jq -e '.nativeServers["native-fixture"] | .tokenEnv == "FIXTURE_KEY" and .clientsAgree and .claudeEnabled and .codexEnabled' "$config"
        jq -e '.nativeSecretFile == "/home/${fixture.config.flakelab.username}/.config/flakelab/secrets.env"' "$config"
        jq -e '.agy == {"enable": false, "pluginServers": ["questions", "headless"]} and (.nativeServers["native-fixture"].agyEnabled == false)' "$config"
        jq -e --arg home "/home/${fixture.config.flakelab.username}" '
          .agy == {"enable": true, "pluginServers": ["questions", "headless"]}
          and .nativeClientFiles.agy == $home + "/.gemini/config/mcp_config.json"
          and .nativeClientFiles.agyPlugin == $home + "/.gemini/config/plugins/flakelab/mcp_config.json"
          and .nativeServers["helper-fixture"].agyEnabled == true
          and (.nativeServers["helper-fixture"].bridge | endswith("/bin/flakelab-mcp-bridge"))
          and (.nativeServers["token-fixture"] | has("bridge") | not)
          and .nativeServers["token-fixture"].agyEnabled == false
          and .nativeServers["null-helper-fixture"].agyEnabled == false
          and .nativeServers["blank-helper-fixture"].agyEnabled == false' ${agyClient.settings}

        jq -e '.mcpServers."playwright-headless" | .type == "stdio" and (.command | endswith("/bin/flakelab-playwright-headless")) and .args == []' "$fixtureHome/.claude.json"
        toml2json ${codexSettings} | jq -e '.mcp_servers."playwright-headless".command | endswith("/bin/flakelab-playwright-headless")'
        headless="$(jq -r '.mcpServers."playwright-headless".command' "$fixtureHome/.claude.json")"
        # Switching to native dialogs removes just the managed question registration.
        bash -euo pipefail ${dialogMerge}
        jq -e '.mcpServers | has("flakelab-questions") == false and has("playwright-headless") and has("fixture")' "$fixtureHome/.claude.json"
        toml2json ${
          dialogs.environment.etc."codex/config.toml".source
        } | jq -e '.mcp_servers."flakelab-questions".env.FLAKELAB_QUESTIONS_AGENT == "codex"'
        jq -e '.mcpServers | keys == ["headless"]' ${
          dialogHome.file.".gemini/config/plugins/flakelab/mcp_config.json".source
        }
        grep -q 'mcp_flprint_questions_ask_question' ${
          dialogHome.file.".gemini/config/plugins/flakelab/rules/AGENTS.md".source
        }
        mkdir -p "$HOME/.local/bin"
        printf '%s\n' '#!${pkgs.runtimeShell}' 'printf "%s\n" "$@"' > "$HOME/.local/bin/agy"
        chmod +x "$HOME/.local/bin/agy"
        ln -s agy "$HOME/.local/bin/claude"
        agy=${dialogHome.file.".local/share/flakelab/agy/bin/agy".source}
        claude=${dialogHome.file.".local/share/flakelab/claude/bin/claude".source}
        for opener in xdg-open wslview; do
          printf '%s\n' '#!${pkgs.runtimeShell}' 'exit 1' > "$HOME/.local/bin/$opener"
          chmod +x "$HOME/.local/bin/$opener"
        done
        export PATH="$HOME/.local/bin:$PATH"
        test "$("$agy" -i -p | head -1)" = "-i"
        test "$("$agy" mcp add foo cmd -p | head -1)" = mcp
        test "$("$agy" plugin add -- -p | head -1)" = plugin
        test "$("$agy" --log-file -p | head -1)" = --log-file
        test "$("$agy" -- -p | head -1)" = "--"
        test "$("$claude" --resume id | head -1)" = "--resume"
        "$claude" -p test > argv
        jq -e '.mcpServers."flakelab-questions".env.FLAKELAB_QUESTIONS_AGENT == "claude"' "$(sed -n '1s/^--mcp-config=//p' argv)"
        for flag in -p --print --prompt; do
          "$agy" "$flag" test > argv
          test "$(head -1 argv)" = --add-dir
          test "$(tail -2 argv | head -1)" = "$flag"
          plugin="$(sed -n 2p argv)/.agents/plugins/flprint"
          jq -e '.name == "flprint"' "$plugin/plugin.json"
          jq -e '.mcpServers.questions | .env.FLAKELAB_QUESTIONS_AGENT == "agy" and .timeoutSeconds == 1560 and .tools.ask_question.eager == true' "$plugin/mcp_config.json"
        done
        DRY_RUN_CMD= bash -euo pipefail ${pkgs.writeText "dialog-settings" dialogHome.activation.agySettings.data}
        jq -e --arg dir "$(sed -n 2p argv)" '
          (.trustedWorkspaces | index($dir)) != null and
          (.permissions.allow | index("mcp(flprint_questions/ask_question)")) != null
        ' "$HOME/.gemini/antigravity-cli/settings.json"
        # Hosts launch with the Chromium sandbox on; only this check turns it off,
        # because Ubuntu 23.10+ runners deny the user namespaces it needs.
        config="$(grep -o '/nix/store/[^ ]*-playwright-headless.json' "$headless")"
        jq -e '.browser.launchOptions | has("chromiumSandbox") | not' "$config"
        # Output stays out of the client's working directory.
        jq -e '.outputDir == "/tmp/flakelab-playwright-headless"' "$config"
        if grep -q sandbox "$headless"; then exit 1; fi
        # Nix builds run with ASLR off. On a host with a uprobe on libc setenv,
        # which Chromium calls at every start, the kernel can then fail to place
        # the probe's scratch page and the zygote spins forever. setarch restores
        # ASLR for the test, the way hosts run the server.
        FLAKELAB_MCP_HEADLESS="$headless" FLAKELAB_MCP_HEADLESS_ARGS=--no-sandbox \
          FLAKELAB_MCP_HEADLESS_VERSION=${headlessShell.browserVersion} \
          setarch "$(uname -m)" python3 ${../files/scripts}/lib/test-mcp.py -v HeadlessBrowserTest
        touch "$out"
      '';
  # The dashboard's suite runs the server on loopback and talks to it.
  web = suiteCheckWith [
    pkgs.python3
    pkgs.curl
  ] "web";
  # The compressed-rollout cases make and read .zst files; stdenv has no zstd.
  codex-cleanup = suiteCheckWith [ pkgs.zstd ] "codex-cleanup";
  agy-cleanup = suiteCheckWith [ pkgs.sqlite ] "agy-cleanup";
  # The foreign-owned case fakes a second owner: CI's sandbox has no user namespace.
  lane-cleanup = suiteCheckWith [ pkgs.fakeroot ] "lane-cleanup";
  # The input report reads the lock with `nix eval`, which is under test too.
  nix-update = suiteCheckWith [ pkgs.nix ] "nix-update";
  nix-access-tokens = suiteCheckWith [ pkgs.nix ] "nix-access-tokens";
  claude-plugin-orphans = suiteCheck "claude-plugin-orphans";
  # The native MCP section runs lib/mcp.py, a python3 program.
  nix-doctor = suiteCheckWith [ pkgs.python3 ] "nix-doctor";
  switch-result = suiteCheck "switch-result";
  wsl-init-cgroup = suiteCheck "wsl-init-cgroup";
  xdg-open = suiteCheck "xdg-open";
  # The real service on a private session bus.
  wsl-file-manager = suiteCheckWith [
    (pkgs.python3.withPackages (ps: [ ps.jeepney ]))
    pkgs.dbus
  ] "wsl-file-manager";
  # The hook installer drives `make install-hooks` where a repo has the target.
  activate-hooks = suiteCheckWith [ pkgs.gnumake ] "activate-hooks";
  report-stale-repos = suiteCheck "report-stale-repos";
  report-unswept-clones = suiteCheck "report-unswept-clones";
  nix-provision = suiteCheck "nix-provision";
  nix-tycswap-tray = suiteCheckWith [ pkgs.powershell ] "nix-tycswap-tray";
  # The tycswap pin workflow's script: in .github/scripts, since files/scripts is
  # copied whole into every box and this one runs on GitHub only.
  tycswap-pin =
    pkgs.runCommandLocal "flakelab-check-tycswap-pin" { nativeBuildInputs = [ pkgs.python3 ]; }
      ''
        python3 ${self}/.github/scripts/test_tycswap_pin.py
        touch $out
      '';
  codex-config =
    let
      manifest = builtins.toFile "codex-mcp-fixture.json" (
        builtins.toJSON {
          mcpServers = {
            docs = {
              type = "http";
              url = "https://docs.example.invalid/mcp";
            };
            local = {
              command = "example-mcp";
              env_vars = [ "XDG_RUNTIME_DIR" ];
              tools.inspect = {
                output_token_limit = 512;
                approval_mode = "approve";
              };
            };
          };
        }
      );
      fixture = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab = {
              codexMcpSources = [ manifest ];
              codexAutoReview = true;
              codexReadOnlyTools.docs = [ "search" ];
              codexSettings = {
                model = "fixture-model";
                tui.status_line = [ "git-branch" ];
                permissions.flakelab.filesystem."/fixture/credentials" = "deny";
                apps.fixture.tools.search.approval_mode = "approve";
              };
            };
          }
        ];
      };
      hm = fixture.config.home-manager.users.${fixture.config.flakelab.username};
      settings = fixture.config.environment.etc."codex/config.toml".source;
      enforced = fixture.extendModules {
        modules = [
          {
            flakelab = {
              codexEnforcePermissions = true;
              codexSettings.auto_review.policy = "fixture reviewer policy";
            };
          }
        ];
      };
      enforcedSettings = enforced.config.environment.etc."codex/config.toml".source;
      requirements = enforced.config.environment.etc."codex/requirements.toml".source;
      oldConfig = pkgs.writeText "codex-config" ''model = "fixture-model"'';
      migrate = pkgs.writeText "codex-writable-config-activation" (
        nixpkgs.lib.replaceStrings [ "$HOME" ] [ "$fixtureHome" ]
          hm.home.activation.codexWritableConfig.data
      );
      baseline = self.nixosConfigurations.default.config;
    in
    assert !baseline.home-manager.users.${baseline.flakelab.username}.programs.codex.enable;
    assert hm.programs.codex.package == null;
    assert hm.programs.codex.skills == { };
    assert hm.programs.codex.context == "";
    assert hm.programs.codex.settings == { };
    assert !(hm.home.file ? ".codex/config.toml");
    assert !(baseline.environment.etc ? "codex/config.toml");
    assert fixture.config.flakelab.claudeAutoMode == baseline.flakelab.claudeAutoMode;
    pkgs.runCommandLocal "flakelab-check-codex-config"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.remarshal
          pkgs.jq
        ];
      }
      ''
        toml2json ${settings} > settings.json
        jq -e '
          .model == "fixture-model" and .tui.status_line == ["git-branch"]
          and (.mcp_servers.docs | has("type") | not)
          and .mcp_servers.local.env_vars == ["XDG_RUNTIME_DIR"]
          and .mcp_servers.docs.tools.search.approval_mode == "approve"
          and .mcp_servers.local.default_tools_approval_mode == "prompt"
          and .mcp_servers.local.tools.inspect.output_token_limit == 512
          and .mcp_servers.local.tools.inspect.approval_mode == "prompt"
          and .approvals_reviewer == "auto_review"
          and .default_permissions == "flakelab"
          and .permissions.flakelab.extends == ":workspace"
          and .permissions.flakelab.network.enabled == false
          and .permissions.flakelab.filesystem["/fixture/credentials"] == "deny"
          and .apps._default.approvals_reviewer == "auto_review"
          and .apps._default.default_tools_approval_mode == "prompt"
          and .apps.fixture.tools.search.approval_mode == "approve"
          and (has("sandbox_mode") | not)
          and (has("sandbox_workspace_write") | not)
          and (has("auto_review") | not)
        ' settings.json
        toml2json ${enforcedSettings} | jq -e '
          .default_permissions == "flakelab"
          and (has("permissions") | not)
          and (has("auto_review") | not)
        '
        toml2json ${requirements} | jq -e '
          .allowed_approval_policies == ["on-request"]
          and .allowed_approvals_reviewers == ["auto_review"]
          and .default_permissions == "flakelab"
          and .allowed_permission_profiles == {"flakelab":true, ":read-only":true}
          and .permissions.flakelab.extends == ":workspace"
          and .permissions.flakelab.filesystem["/fixture/credentials"] == "deny"
          and .guardian_policy_config == "fixture reviewer policy"
          and (.rules.prefix_rules | length) == 17
          and (.rules.prefix_rules | all(.decision == "prompt" or .decision == "forbidden"))
          and (.rules.prefix_rules | any(.pattern == [{"token":"git"},{"token":"push"},{"token":"--mirror"}] and .decision == "forbidden"))
        '
        test -s ${hm.home.file.".codex/rules/flakelab.rules".source}
        export fixtureHome="$TMPDIR/codex-home" DRY_RUN_CMD=""
        mkdir -p "$fixtureHome/.codex"
        ln -s ${oldConfig} "$fixtureHome/.codex/config.toml"
        DRY_RUN_CMD=echo bash ${migrate}
        test -L "$fixtureHome/.codex/config.toml"
        test "$(find "$fixtureHome" -type f | wc -l)" -eq 0
        bash ${migrate}
        test ! -L "$fixtureHome/.codex/config.toml"
        test -w "$fixtureHome/.codex/config.toml"
        test "$(stat -c %a "$fixtureHome/.codex/config.toml")" = 600
        cmp ${oldConfig} "$fixtureHome"/.codex/config.toml.before-system-defaults.*
        printf '[projects."/fixture"]\ntrust_level = "trusted"\n' > "$fixtureHome/.codex/config.toml"
        cp "$fixtureHome/.codex/config.toml" expected
        bash ${migrate}
        cmp expected "$fixtureHome/.codex/config.toml"
        export fixtureHome="$TMPDIR/new-codex-home"
        bash ${migrate}
        test -w "$fixtureHome/.codex/config.toml"
        touch $out
      '';
  claude-mcp-exclusion =
    let
      fixture = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab = {
              sessionVariables.WHATSAPP_BRIDGE_HOST = "localhost:8180";
              whatsappMcpDir = "/example/whatsapp-mcp-server";
              claudeMcpDisabledServers = [
                "whatsapp"
                "optional"
              ];
              claudeMcpServers.custom = {
                command = "example-mcp";
              };
              claudeMcpServers.optional = {
                command = "optional-mcp";
              };
            };
          }
        ];
      };
      hm = fixture.config.home-manager.users.${fixture.config.flakelab.username};
      # Isolate the generated activation entry without changing the test
      # process's HOME or accessing any live Claude account files.
      rendered =
        name: sys:
        pkgs.writeText name (
          nixpkgs.lib.replaceStrings [ "$HOME" ] [ "$fixtureHome" ]
            sys.config.home-manager.users.${sys.config.flakelab.username}.home.activation.claudeMcpMerge.data
        );
      entry = rendered "claude-mcp-exclusion-activation" fixture;
      # The generation before: one more declared server.
      earlier = rendered "claude-mcp-earlier-activation" (
        fixture.extendModules {
          modules = [
            {
              flakelab.claudeMcpServers.retired = {
                command = "retired-mcp";
                args = [
                  "--dir"
                  "/example/retired-value"
                ];
              };
            }
          ];
        }
      );
      # A generation that renders no server at all.
      none = rendered "claude-mcp-none-activation" self.nixosConfigurations.default;
    in
    assert nixpkgs.lib.hasInfix "whatsapp" hm.home.activation.claudeMcpMerge.data;
    assert
      builtins.fromJSON hm.xdg.configFile."flakelab/claude-mcp/optional.json".text == {
        mcpServers.optional.command = "optional-mcp";
      };
    pkgs.runCommandLocal "flakelab-check-claude-mcp-exclusion"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.jq
        ];
      }
      ''
        export fixtureHome="$TMPDIR/fixture" DRY_RUN_CMD=
        mkdir -p "$fixtureHome"
        printf '%s\n' '{"account":{"opaque":"sentinel"},"mcpServers":{"whatsapp":{"command":"old"},"manual":{"command":"keep"}}}' > "$fixtureHome/.claude.json"
        bash -euo pipefail ${entry}
        jq -e '.account.opaque == "sentinel" and (.mcpServers | has("whatsapp") | not) and (.mcpServers | has("optional") | not) and .mcpServers.manual.command == "keep" and .mcpServers.custom.command == "example-mcp"' "$fixtureHome/.claude.json"
        cp "$fixtureHome/.claude.json" before.json
        bash -euo pipefail ${entry}
        cmp before.json "$fixtureHome/.claude.json"
        test "$(stat -c %a "$fixtureHome/.claude.json")" = 600

        # fresh <name>: an empty fixture home with the same paths under it.
        fresh() {
          export fixtureHome="$TMPDIR/$1"
          mkdir -p "$fixtureHome"
          claudeJson="$fixtureHome/.claude.json"
          record="$fixtureHome/.local/state/flakelab/activation-rendered/claude-mcp-servers.json"
        }

        echo "a missing record removes nothing"
        fresh no-record
        printf '%s\n' '{"mcpServers":{"retired":{"command":"earlier"}}}' > "$claudeJson"
        bash -euo pipefail ${entry}
        jq -e '.mcpServers | .retired.command == "earlier" and .custom.command == "example-mcp"' "$claudeJson"
        jq -e '. == ["custom"]' "$record"

        echo "a server one generation rendered and the next does not is removed, a hand-added one survives both"
        fresh generations
        printf '%s\n' '{"mcpServers":{"manual":{"command":"keep"}}}' > "$claudeJson"
        bash -euo pipefail ${earlier}
        jq -e '.mcpServers | .retired.command == "retired-mcp" and .manual.command == "keep"' "$claudeJson"
        bash -euo pipefail ${entry}
        jq -e '.mcpServers | (has("retired") | not) and .custom.command == "example-mcp" and .manual.command == "keep"' "$claudeJson"

        echo "the record holds the rendered names, no values, mode 600"
        jq -e '. == ["custom"]' "$record"
        test "$(stat -c %a "$record")" = 600
        bash -euo pipefail ${earlier}
        jq -e '. == ["custom", "retired"]' "$record"
        if grep -q -e retired-mcp -e retired-value -e example-mcp "$record"; then exit 1; fi

        echo "a generation that renders no server removes the last ones rendered"
        bash -euo pipefail ${none}
        jq -e '.mcpServers == {"manual":{"command":"keep"}}' "$claudeJson"
        jq -e '. == []' "$record"

        echo "no server rendered and no ~/.claude.json: none is created"
        fresh none
        bash -euo pipefail ${none}
        test ! -e "$claudeJson"
        touch $out
      '';
  # settings.json is Claude's own file as much as ours, so the rendered claudeSettings
  # entry runs across two generations: the env keys and the statusline the first
  # one wrote and the second no longer renders go, the user's own stay.
  claude-settings-prune =
    let
      later = self.nixosConfigurations.default;
      earlier = later.extendModules {
        modules = [
          {
            flakelab = {
              claudePlugins = [
                "mcp-playwright@fixture-market"
                "mcp-whatsapp@fixture-market"
                "statusbar@fixture-market"
              ];
              sessionVariables.WHATSAPP_BRIDGE_HOST = "bridge.example.invalid:8180";
              whatsappMcpDir = "/example/whatsapp-mcp-server";
            };
          }
        ];
      };
      entry =
        name: sys:
        pkgs.writeText name
          sys.config.home-manager.users.${sys.config.flakelab.username}.home.activation.claudeSettings.data;
      observing = earlier.extendModules {
        modules = [ { flakelab.tycswapAutoSwitchInterval = "2min"; } ];
      };
      shortCleanup = later.extendModules {
        modules = [ { flakelab.claudeCleanupPeriodDays = 7; } ];
      };
      entryEarlier = entry "claude-settings-earlier-activation" earlier;
      entryObserving = entry "claude-settings-observing-activation" observing;
      entryLater = entry "claude-settings-later-activation" later;
      entryShortCleanup = entry "claude-settings-short-cleanup-activation" shortCleanup;
      memoryOff = later.extendModules {
        modules = [ { flakelab.claudeAutoMemory = false; } ];
      };
      entryMemoryOff = entry "claude-settings-memory-off-activation" memoryOff;
      asking = later.extendModules {
        modules = [ { flakelab.questions.enable = true; } ];
      };
      entryAsking = entry "claude-settings-asking-activation" asking;
    in
    pkgs.runCommandLocal "flakelab-check-claude-settings-prune"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.jq
        ];
      }
      ''
        export DRY_RUN_CMD=
        # fresh <name>: an empty HOME with the same paths under it.
        fresh() {
          export HOME="$TMPDIR/$1"
          mkdir -p "$HOME/.claude"
          settings="$HOME/.claude/settings.json"
          record="$HOME/.local/state/flakelab/activation-rendered/claude-settings-env.json"
          warnLog="$HOME/.local/state/flakelab/activation-failures"
        }
        base='["CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG","CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY","DISABLE_ERROR_REPORTING","DISABLE_FEEDBACK_COMMAND"]'

        echo "a missing record removes nothing"
        fresh no-record
        echo '{"env":{"WHATSAPP_MCP_DIR":"/earlier","MY_VAR":"mine"}}' > "$settings"
        bash -euo pipefail ${entryLater}
        jq -e '.cleanupPeriodDays == 30' "$settings" > /dev/null
        jq -e '.env | .WHATSAPP_MCP_DIR == "/earlier" and .MY_VAR == "mine"' "$settings" > /dev/null
        jq -e --argjson b "$base" '. == $b' "$record" > /dev/null

        echo "claudeCleanupPeriodDays sets cleanupPeriodDays"
        fresh short-cleanup
        printf '{}' > "$settings"
        bash -euo pipefail ${entryShortCleanup}
        jq -e '.cleanupPeriodDays == 7' "$settings" > /dev/null

        echo "claudeAutoMemory asserts autoMemoryEnabled; unset, the key stays as the box has it"
        fresh memory
        printf '{}' > "$settings"
        bash -euo pipefail ${entryLater}
        jq -e 'has("autoMemoryEnabled") | not' "$settings" > /dev/null
        echo '{"autoMemoryEnabled":true}' > "$settings"
        bash -euo pipefail ${entryLater}
        jq -e '.autoMemoryEnabled == true' "$settings" > /dev/null
        bash -euo pipefail ${entryMemoryOff}
        jq -e '.autoMemoryEnabled == false' "$settings" > /dev/null
        bash -euo pipefail ${entryLater}
        jq -e '.autoMemoryEnabled == false' "$settings" > /dev/null

        echo "env keys and the statusline one generation rendered and the next does not are removed, the user's survive both"
        fresh generations
        echo '{"env":{"MY_VAR":"mine"}}' > "$settings"
        bash -euo pipefail ${entryEarlier}
        jq -e '.env | .MY_VAR == "mine" and .WHATSAPP_MCP_DIR == "/example/whatsapp-mcp-server" and .PLAYWRIGHT_MCP_EXTENSION == "true"' "$settings" > /dev/null
        echo "the statusline keeps the session's model and effort selection, then runs the plugin"
        jq -e '.statusLine | (.command | test("^/nix/store/[^/ ]+-flakelab-claude-statusline$")) and (has("refreshInterval") | not)' "$settings" > /dev/null
        script=$(jq -r '.statusLine.command' "$settings")
        grep -q -e '-claude_selection\.py$' "$script"
        grep -q 'statusline-command.sh"$' "$script"
        if grep -q tycswap "$script"; then exit 1; fi

        echo "with the auto-switch timer the statusline also feeds tycswap and refreshes every 15 s, and the hook and the observed tick journal their events; without it, the selection and the plugin again"
        bash -euo pipefail ${entryObserving}
        jq -e '.statusLine.command | test("^/nix/store/[^/ ]+-flakelab-claude-statusline$")' "$settings" > /dev/null
        jq -e '.statusLine.refreshInterval == 15' "$settings" > /dev/null
        script=$(jq -r '.statusLine.command' "$settings")
        grep -q '/bin/tycswap auto --observe --json 2>/dev/null |$' "$script"
        grep -q '/bin/systemd-cat -t flakelab-tycswap-observe$' "$script"
        grep -q '/bin/tycswap start --check 2>/dev/null$' "$script"
        grep -q '^) >/dev/null 2>&1 &$' "$script"
        jq -e '[.hooks.Notification[].hooks[].command] | any(test("/bin/tycswap auto --once --json 2>&1 \\| /nix/store/[^/ ]+/bin/systemd-cat -t flakelab-tycswap-hook \\|\\| true$"))' "$settings" > /dev/null
        grep -q 'statusline-command.sh"$' "$script"
        bash -euo pipefail ${entryEarlier}
        jq -e '.statusLine | (.command | test("^/nix/store/[^/ ]+-flakelab-claude-statusline$")) and (has("refreshInterval") | not)' "$settings" > /dev/null
        bash -euo pipefail ${entryLater}
        jq -e --argjson b "$base" '.env | keys == ($b + ["MY_VAR"] | sort)' "$settings" > /dev/null
        jq -e 'has("statusLine") | not' "$settings" > /dev/null
        test ! -e "$warnLog"

        echo "the record holds the rendered names, no values, mode 600"
        jq -e --argjson b "$base" '. == $b' "$record" > /dev/null
        test "$(stat -c %a "$record")" = 600
        bash -euo pipefail ${entryEarlier}
        jq -e --argjson b "$base" '. == ($b + ["PLAYWRIGHT_MCP_BROWSER","PLAYWRIGHT_MCP_EXECUTABLE_PATH","PLAYWRIGHT_MCP_EXTENSION","WHATSAPP_BRIDGE_HOST","WHATSAPP_MCP_DIR","WHATSAPP_MCP_TOOLSETS"])' "$record" > /dev/null
        if grep -q -e bridge.example.invalid -e whatsapp-mcp-server -e chrome.exe -e core,send "$record"; then exit 1; fi

        echo "an env key added by hand after flakelab stopped rendering it survives"
        bash -euo pipefail ${entryLater}
        jq '.env.WHATSAPP_MCP_DIR = "/by-hand"' "$settings" > settings.tmp
        mv settings.tmp "$settings"
        bash -euo pipefail ${entryLater}
        jq -e '.env.WHATSAPP_MCP_DIR == "/by-hand"' "$settings" > /dev/null

        echo "a statusline of the user's own survives both generations"
        fresh own-statusline
        echo '{"statusLine":{"type":"command","command":"my-statusline"}}' > "$settings"
        bash -euo pipefail ${entryEarlier}
        jq -e '.statusLine.command == "my-statusline"' "$settings" > /dev/null
        bash -euo pipefail ${entryLater}
        jq -e '.statusLine.command == "my-statusline"' "$settings" > /dev/null

        echo "questions.enable adds the hook on Claude Code's own question dialog once, and a box without it drops it; the user's own hook on that event stays"
        fresh question-hook
        echo '{"hooks":{"PermissionRequest":[{"matcher":"Bash","hooks":[{"type":"command","command":"mine"}]}]}}' > "$settings"
        bash -euo pipefail ${entryAsking}
        bash -euo pipefail ${entryAsking}
        jq -e '.hooks.PermissionRequest | length == 2 and .[0].hooks[0].command == "mine"' "$settings" > /dev/null
        jq -e '.hooks.PermissionRequest[1] | .matcher == "AskUserQuestion" and (.hooks | length == 1) and .hooks[0].timeout == 1560 and (.hooks[0].command | test("^/nix/store/[^/ ]+-flakelab-questions/bin/flakelab-questions --hook$"))' "$settings" > /dev/null
        bash -euo pipefail ${entryLater}
        jq -e '.hooks.PermissionRequest == [{"matcher":"Bash","hooks":[{"type":"command","command":"mine"}]}]' "$settings" > /dev/null

        echo "a settings.json jq cannot read warns and keeps the record"
        fresh failed-merge
        bash -euo pipefail ${entryEarlier}
        echo 'not-json' > "$settings"
        bash -euo pipefail ${entryLater}
        grep -q 'could not update' "$warnLog"
        grep -qx 'not-json' "$settings"
        jq -e '. | length == 10' "$record" > /dev/null
        touch $out
      '';
  # agy's settings.json is agy's own file as much as ours, so the rendered agySettings
  # entry runs across generations: what one declared and the next does not goes, the
  # user's rules, folders and keys stay.
  agy-settings =
    let
      base = self.nixosConfigurations.default;
      withAgy = agy: base.extendModules { modules = [ { flakelab.agy = agy; } ]; };
      earlier = withAgy {
        enable = true;
        permissions.allow = [
          "command(git status)"
          "mcp(fixture/old_tool)"
        ];
        permissions.ask = [
          "command(git push --force)"
          "command(fixture old ask)"
        ];
        trustedWorkspaces = [
          "/work/a"
          "/work/retired"
        ];
      };
      later = withAgy {
        enable = true;
        permissions.allow = [
          "command(git status)"
          "command(make test)"
          "command(git status)"
        ];
        permissions.ask = [ "command(git push --force)" ];
        trustedWorkspaces = [
          "/work/a"
          "/work/b"
        ];
      };
      bare = withAgy { enable = true; };
      asking = later.extendModules { modules = [ { flakelab.questions.enable = true; } ]; };
      auto = later.extendModules { modules = [ { flakelab.agy.agentDefaults = true; } ]; };
      nonWorkspace = later.extendModules {
        modules = [ { flakelab.agy.allowNonWorkspaceAccess = true; } ];
      };
      reviewPolicy = later.extendModules {
        modules = [ { flakelab.agy.artifactReviewPolicy = "always-proceed"; } ];
      };
      noGitGrant = later.extendModules {
        modules = [ { flakelab.agy.grantWorktreeGitDir = false; } ];
      };
      offAuto = withAgy {
        enable = false;
        agentDefaults = true;
      };
      entry =
        name: sys:
        pkgs.writeText name
          sys.config.home-manager.users.${sys.config.flakelab.username}.home.activation.agySettings.data;
      entryOff = entry "agy-settings-off-activation" base;
      entryBare = entry "agy-settings-bare-activation" bare;
      entryEarlier = entry "agy-settings-earlier-activation" earlier;
      entryLater = entry "agy-settings-later-activation" later;
      entryAsking = entry "agy-settings-asking-activation" asking;
      entryAuto = entry "agy-settings-auto-activation" auto;
      entryReviewPolicy = entry "agy-settings-review-policy-activation" reviewPolicy;
      entryNonWorkspace = entry "agy-settings-non-workspace-activation" nonWorkspace;
      entryNoGitGrant = entry "agy-settings-no-git-grant-activation" noGitGrant;
      entryOffAuto = entry "agy-settings-off-auto-activation" offAuto;
    in
    pkgs.runCommandLocal "flakelab-check-agy-settings"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.jq
          pkgs.util-linux
        ];
      }
      ''
        export DRY_RUN_CMD=
        # fresh <name>: an empty HOME with the same paths under it.
        fresh() {
          export HOME="$TMPDIR/$1"
          mkdir -p "$HOME"
          dir="$HOME/.gemini/antigravity-cli"
          settings="$dir/settings.json"
          rendered="$HOME/.local/state/flakelab/activation-rendered"
          warnLog="$HOME/.local/state/flakelab/activation-failures"
        }
        nix='"read_file(/nix)","read_file(/run/current-system)"'

        echo "agy.enable off: the entry does nothing"
        fresh off
        bash -euo pipefail ${entryOff}
        test ! -e "$HOME/.gemini"
        test ! -e "$HOME/.local"
        mkdir -p "$dir"
        echo '{"permissions":{"allow":["command(ls)"]}}' > "$settings"
        cp "$settings" before.json
        bash -euo pipefail ${entryOff}
        cmp before.json "$settings"

        echo "a missing file heals to the two NixOS rules alone, 0600 in a 0700 folder"
        fresh missing
        bash -euo pipefail ${entryBare}
        jq -e '. == {"permissions":{"allow":['"$nix"']}}' "$settings" > /dev/null
        test "$(stat -c %a "$settings")" = 600
        test "$(stat -c %a "$dir")" = 700
        test "$(ls -A "$dir")" = settings.json

        echo "it waits for the folder's lock, which flakelab sessions takes for its own merge"
        fresh locked
        mkdir -p "$dir"
        flock "$dir" sh -c 'touch held; sleep 1; echo released >> order' &
        until [ -e held ]; do sleep 0.05; done
        bash -euo pipefail ${entryBare}
        echo activated >> order
        wait
        test "$(cat order)" = "$(printf 'released\nactivated')"
        jq -e '. == {"permissions":{"allow":['"$nix"']}}' "$settings" > /dev/null

        echo "an empty file heals the same way"
        fresh empty
        mkdir -p "$dir"
        : > "$settings"
        bash -euo pipefail ${entryBare}
        jq -e '. == {"permissions":{"allow":['"$nix"']}}' "$settings" > /dev/null

        echo "declared rules and folders are appended in order, once; the user's rules, folders and keys stay; mode 0600"
        fresh generations
        mkdir -p "$dir"
        user='"$schema":"https://example.invalid/settings.json","colorScheme":"tokyo night","futureKey":{"nested":[1,2]}'
        echo "{$user"',"permissions":{"allow":["command(ls)","command(git status)"],"ask":["command(rm)"],"deny":["read_file(/etc/shadow)"]},"trustedWorkspaces":["/home/user/mine","/work/a"]}' > "$settings"
        chmod 644 "$settings"
        echo token > "$dir/antigravity-oauth-token"
        cp "$dir/antigravity-oauth-token" token.before
        bash -euo pipefail ${entryEarlier}
        inode="$(stat -c %i "$settings")"
        bash -euo pipefail ${entryEarlier}
        test "$(stat -c %i "$settings")" = "$inode"
        jq -e '.permissions.allow == ["command(ls)","command(git status)","mcp(fixture/old_tool)",'"$nix"']' "$settings" > /dev/null
        jq -e '.permissions.ask == ["command(rm)","command(git push --force)","command(fixture old ask)"]' "$settings" > /dev/null
        jq -e '.trustedWorkspaces == ["/home/user/mine","/work/a","/work/retired"]' "$settings" > /dev/null
        test "$(stat -c %a "$settings")" = 600
        jq -e '. == ["command(git status)","mcp(fixture/old_tool)",'"$nix"']' "$rendered/agy-permissions-allow.json" > /dev/null
        jq -e '. == ["command(git push --force)","command(fixture old ask)"]' "$rendered/agy-permissions-ask.json" > /dev/null
        jq -e '. == ["/work/a","/work/retired"]' "$rendered/agy-trusted-workspaces.json" > /dev/null

        echo "a rule and a folder the earlier generation declared and the later one does not are removed; the user's stay"
        bash -euo pipefail ${entryLater}
        echo "{$user"',"permissions":{"allow":["command(ls)","command(git status)",'"$nix"',"command(make test)"],"ask":["command(rm)","command(git push --force)"],"deny":["read_file(/etc/shadow)"]},"trustedWorkspaces":["/home/user/mine","/work/a","/work/b"]}' | jq -S . > want.json
        jq -S . "$settings" > got.json
        diff -u want.json got.json
        cmp token.before "$dir/antigravity-oauth-token"
        test "$(ls -A "$dir" | sort | tr '\n' ' ')" = "antigravity-oauth-token settings.json "
        test ! -e "$warnLog"

        echo "a missing record removes nothing"
        fresh no-record
        mkdir -p "$dir"
        echo '{"permissions":{"allow":["mcp(fixture/old_tool)"]},"trustedWorkspaces":["/work/retired"]}' > "$settings"
        bash -euo pipefail ${entryLater}
        jq -e '.permissions.allow[0] == "mcp(fixture/old_tool)" and .trustedWorkspaces[0] == "/work/retired"' "$settings" > /dev/null

        echo "the question rule comes with questions.enable only; a list left empty goes"
        fresh asking
        bash -euo pipefail ${entryAsking}
        jq -e '.permissions.allow == ["command(git status)","command(make test)",'"$nix"',"mcp(flakelab_questions/ask_question)"]' "$settings" > /dev/null
        bash -euo pipefail ${entryLater}
        jq -e '.permissions.allow == ["command(git status)","command(make test)",'"$nix"'] and .trustedWorkspaces == ["/work/a","/work/b"]' "$settings" > /dev/null
        bash -euo pipefail ${entryBare}
        jq -e '. == {"permissions":{"allow":['"$nix"']}}' "$settings" > /dev/null

        echo "agy.agentDefaults sets auto mode over the user's, as claudeAgentDefaults does; off, agentMode is left alone"
        fresh auto
        mkdir -p "$dir"
        echo '{"agentMode":"plan","colorScheme":"tokyo night"}' > "$settings"
        bash -euo pipefail ${entryLater}
        jq -e '.agentMode == "plan"' "$settings" > /dev/null
        bash -euo pipefail ${entryAuto}
        jq -e '.agentMode == "auto" and .colorScheme == "tokyo night"' "$settings" > /dev/null
        bash -euo pipefail ${entryLater}
        jq -e '.agentMode == "auto"' "$settings" > /dev/null
        for other in '""' null false; do
          echo "{\"agentMode\":$other}" > "$settings"
          bash -euo pipefail ${entryAuto}
          jq -e '.agentMode == "auto"' "$settings" > /dev/null
        done

        echo "agy.agentDefaults removes toolPermission overrides (strict, always-proceed) and leaves non-overriding values alone"
        for override in strict always-proceed; do
          echo "{\"toolPermission\":\"$override\",\"colorScheme\":\"tokyo night\"}" > "$settings"
          bash -euo pipefail ${entryLater}
          jq -e --arg v "$override" '.toolPermission == $v' "$settings" > /dev/null
          bash -euo pipefail ${entryAuto}
          jq -e '(has("toolPermission") | not) and .colorScheme == "tokyo night"' "$settings" > /dev/null
        done
        for benign in request-review proceed-in-sandbox; do
          echo "{\"toolPermission\":\"$benign\",\"colorScheme\":\"tokyo night\"}" > "$settings"
          bash -euo pipefail ${entryAuto}
          jq -e --arg v "$benign" '.toolPermission == $v' "$settings" > /dev/null
          inode="$(stat -c %i "$settings")"
          bash -euo pipefail ${entryAuto}
          test "$(stat -c %i "$settings")" = "$inode"
        done

        echo "unset is auto to agy, which drops an explicit auto at its start: the file as agy saves it is not rewritten"
        fresh auto-unset
        bash -euo pipefail ${entryAuto}
        jq -e 'has("agentMode") | not' "$settings" > /dev/null
        cp "$settings" before.json
        inode="$(stat -c %i "$settings")"
        bash -euo pipefail ${entryAuto}
        cmp before.json "$settings"
        test "$(stat -c %i "$settings")" = "$inode"

        echo "agy.agentDefaults without agy.enable does nothing"
        fresh off-auto
        bash -euo pipefail ${entryOffAuto}
        test ! -e "$HOME/.gemini"

        echo "agy.allowNonWorkspaceAccess converges out-of-band drift to false (absent) by default and sets true when enabled"
        fresh non-workspace
        mkdir -p "$dir"
        echo '{"allowNonWorkspaceAccess":true,"colorScheme":"tokyo night"}' > "$settings"
        bash -euo pipefail ${entryLater}
        jq -e '(has("allowNonWorkspaceAccess") | not) and .colorScheme == "tokyo night"' "$settings" > /dev/null
        inode="$(stat -c %i "$settings")"
        bash -euo pipefail ${entryLater}
        test "$(stat -c %i "$settings")" = "$inode"
        bash -euo pipefail ${entryNonWorkspace}
        jq -e '.allowNonWorkspaceAccess == true' "$settings" > /dev/null
        bash -euo pipefail ${entryLater}
        jq -e 'has("allowNonWorkspaceAccess") | not' "$settings" > /dev/null

        echo "agy.artifactReviewPolicy sets the declared value and leaves agy's own while null"
        fresh review-policy
        mkdir -p "$dir"
        echo '{"artifactReviewPolicy":"agent-decides","colorScheme":"tokyo night"}' > "$settings"
        bash -euo pipefail ${entryLater}
        jq -e '.artifactReviewPolicy == "agent-decides"' "$settings" > /dev/null
        bash -euo pipefail ${entryReviewPolicy}
        jq -e '.artifactReviewPolicy == "always-proceed" and .colorScheme == "tokyo night"' "$settings" > /dev/null

        echo "agySettings prunes dead tracked lane grants and retracts all tracked grants when grantWorktreeGitDir is false"
        fresh lane-grants
        mkdir -p "$dir" "$HOME/.local/state/flakelab" "$TMPDIR/live-git" "$TMPDIR/live-wt"
        liveRule="write_file($TMPDIR/live-git)"
        deadRule="write_file($TMPDIR/dead-git)"
        jq -nc --arg live "$liveRule" --arg dead "$deadRule" \
          '{permissions:{allow:["command(ls)",$live,$dead]}}' > "$settings"
        jq -nc --arg live "$liveRule" --arg dead "$deadRule" --arg lwt "$TMPDIR/live-wt" --arg dwt "$TMPDIR/dead-wt" \
          '{($live):[$lwt],($dead):[$dwt]}' > "$HOME/.local/state/flakelab/agy-lane-grants.json"
        bash -euo pipefail ${entryLater}
        jq -e --arg live "$liveRule" --arg dead "$deadRule" \
          '(.permissions.allow | index($live) != null) and (.permissions.allow | index($dead) == null) and (.permissions.allow | index("command(ls)") != null)' \
          "$settings" > /dev/null
        jq -e --arg live "$liveRule" --arg dead "$deadRule" \
          'has($live) and (has($dead) | not)' "$HOME/.local/state/flakelab/agy-lane-grants.json" > /dev/null
        bash -euo pipefail ${entryNoGitGrant}
        jq -e --arg live "$liveRule" \
          '(.permissions.allow | index($live) == null) and (.permissions.allow | index("command(ls)") != null)' \
          "$settings" > /dev/null
        test ! -e "$HOME/.local/state/flakelab/agy-lane-grants.json"

        echo "null counts as none"
        fresh null
        mkdir -p "$dir"
        echo '{"permissions":{"allow":null},"trustedWorkspaces":null}' > "$settings"
        bash -euo pipefail ${entryLater}
        jq -e '.permissions.allow == ["command(git status)","command(make test)",'"$nix"'] and .trustedWorkspaces == ["/work/a","/work/b"]' "$settings" > /dev/null

        echo "a file that is not one JSON object with list values is left byte-identical, with a warning, and the records kept"
        fresh invalid
        bash -euo pipefail ${entryEarlier}
        for bad in 'not-json' '[1,2]' '{} {}' '{"permissions":{"allow":"command(ls)"}}' '{"permissions":{"ask":"command(rm)"}}' '{"trustedWorkspaces":{"a":1}}' \
          '{"permissions":{"allow":false}}' '{"trustedWorkspaces":false}' '{"permissions":false}' '{"permissions":[]}'; do
          printf '%s' "$bad" > "$settings"
          cp "$settings" before.json
          rm -f "$warnLog"
          bash -euo pipefail ${entryLater}
          cmp before.json "$settings"
          grep -q 'could not be read as one JSON object' "$warnLog"
        done
        jq -e '. == ["command(git status)","mcp(fixture/old_tool)",'"$nix"']' "$rendered/agy-permissions-allow.json" > /dev/null
        jq -e '. == ["command(git push --force)","command(fixture old ask)"]' "$rendered/agy-permissions-ask.json" > /dev/null
        jq -e '. == ["/work/a","/work/retired"]' "$rendered/agy-trusted-workspaces.json" > /dev/null
        test "$(ls -A "$dir")" = settings.json

        echo "a failed write warns, leaves the file and the records, and does not stop the activation"
        fresh unwritable
        bash -euo pipefail ${entryEarlier}
        cp "$settings" before.json
        touch "$dir/settings.json.flakelab-new"
        chmod 500 "$dir"
        tmpsBefore="$(find "$TMPDIR" -maxdepth 1 -name 'tmp.*' | wc -l)"
        bash -euo pipefail ${entryLater}
        chmod 700 "$dir"
        test "$(find "$TMPDIR" -maxdepth 1 -name 'tmp.*' | wc -l)" = "$tmpsBefore"
        cmp before.json "$settings"
        grep -q 'could not write the declared agy rules' "$warnLog"
        jq -e '. == ["/work/a","/work/retired"]' "$rendered/agy-trusted-workspaces.json" > /dev/null

        echo "a dry run writes nothing"
        fresh dry
        DRY_RUN_CMD=echo bash -euo pipefail ${entryLater} > dry.log
        test ! -e "$HOME/.gemini"
        test ! -e "$rendered"
        bash -euo pipefail ${entryEarlier}
        cp "$settings" before.json
        cp "$rendered/agy-permissions-allow.json" record.before
        DRY_RUN_CMD=echo bash -euo pipefail ${entryLater} > dry.log
        cmp before.json "$settings"
        cmp record.before "$rendered/agy-permissions-allow.json"
        touch $out
      '';
  # A plugin's settings.json env follows the plugin however claudePlugins spells it:
  # gated on the bare name, `mcp-playwright@<m>` installed the plugin without the
  # env, and the server started a local chrome. The prune entry, run against a stub
  # claude, removes an undeclared plugin the catalogue withdrew, never a declared one,
  # and a claudePluginsAbsent plugin only after an install step without a failure.
  claude-plugins =
    let
      hmOf =
        attrs:
        let
          sys =
            (self.nixosConfigurations.default.extendModules {
              modules = [
                {
                  flakelab = {
                    sessionVariables.WHATSAPP_BRIDGE_HOST = "bridge.example.invalid:8180";
                    whatsappMcpDir = "/example/whatsapp-mcp-server";
                  }
                  // attrs;
                }
              ];
            }).config;
        in
        sys.home-manager.users.${sys.flakelab.username};
      activation = attrs: name: (hmOf attrs).home.activation.${name}.data;
      market = [
        {
          name = "fixture-market";
          url = "https://example.invalid/fixture-market.git";
        }
      ];
      settings =
        plugins:
        activation {
          claudePluginMarketplaces = market;
          claudePlugins = plugins;
        } "claudeSettings";
      playwright = nixpkgs.lib.hasInfix ''"PLAYWRIGHT_MCP_EXTENSION":"true"'';
      whatsapp = nixpkgs.lib.hasInfix ''"WHATSAPP_MCP_DIR":"/example/whatsapp-mcp-server"'';
      prune = pkgs.writeText "claude-plugins-prune-activation" (
        activation {
          claudePluginMarketplaces = market;
          claudePlugins = [
            "agents"
            "mcp-x"
          ];
        } "pruneClaudeMcpPlugins"
      );
      absentList = [
        "retired@other-market"
        "dropped@other-market"
      ];
      # Both entries in one shell, as activation runs them.
      absent = pkgs.writeText "claude-plugins-absent-activation" (
        nixpkgs.lib.concatMapStringsSep "\n"
          (activation {
            claudePluginMarketplaces = market;
            claudePlugins = [ "agents" ];
            claudePluginsAbsent = absentList;
          })
          [
            "installClaudePlugins"
            "pruneClaudeMcpPlugins"
          ]
      );
      # A box that declares no marketplace still removes the listed plugins.
      absentOnly = pkgs.writeText "claude-plugins-absent-only-activation" (
        activation { claudePluginsAbsent = absentList; } "pruneClaudeMcpPlugins"
      );
      claudeStub = pkgs.writeShellScript "claude-stub" ''
        printf '%s\n' "$*" >> "$HOME/calls"
        case "$*" in
          "plugin marketplace list") echo fixture-market ;;
          "plugin marketplace update "*) [ ! -e "$HOME/fail-update" ] ;;
        esac
      '';
    in
    # Declared and kept absent at once would install and uninstall on every run.
    assert nixpkgs.lib.any (a: !a.assertion && nixpkgs.lib.hasInfix "retired@other-market" a.message)
      (hmOf {
        claudePlugins = [ "retired@other-market" ];
        claudePluginsAbsent = absentList;
      }).assertions;
    assert playwright (settings [ "mcp-playwright" ]);
    assert playwright (settings [ "mcp-playwright@fixture-market" ]);
    assert !(playwright (settings [ "agents@fixture-market" ]));
    # A bare name with no marketplace to resolve against is never installed.
    assert !(playwright (activation { claudePlugins = [ "mcp-playwright" ]; } "claudeSettings"));
    assert whatsapp (settings [ "mcp-whatsapp@fixture-market" ]);
    assert !(whatsapp (settings [ "agents@fixture-market" ]));
    pkgs.runCommandLocal "flakelab-check-claude-plugins" { nativeBuildInputs = [ pkgs.bash ]; } ''
      export HOME="$TMPDIR/home"
      mkdir -p "$HOME/.local/bin" "$HOME/.claude/plugins/marketplaces/fixture-market/.claude-plugin"
      printf '#!%s\n%s\n' "$(command -v bash)" 'printf "%s\n" "$*" >> "$HOME/calls"' > "$HOME/.local/bin/claude"
      chmod +x "$HOME/.local/bin/claude"
      echo '{"plugins":[{"name":"mcp-x"},{"name":"mcp-old"}]}' \
        > "$HOME/.claude/plugins/marketplaces/fixture-market/.claude-plugin/marketplace.json"
      echo '{"version":2,"plugins":{"agents@fixture-market":[{"scope":"user"}],"gone@fixture-market":[{"scope":"user"}],"mcp-x@fixture-market":[{"scope":"user"}],"mcp-old@fixture-market":[{"scope":"user"}]}}' \
        > "$HOME/.claude/plugins/installed_plugins.json"
      bash -euo pipefail ${prune} > out
      # The opt-out takes the undeclared mcp-old, the orphan pass the withdrawn gone;
      # agents, withdrawn but declared, stays for the installer.
      test "$(cat "$HOME/calls")" = "$(printf '%s\n' 'plugin uninstall mcp-old@fixture-market' 'plugin uninstall --scope user --keep-data gone@fixture-market')"
      grep -q 'uninstalled gone@fixture-market' out
      test ! -e "$HOME/.local/state/flakelab/activation-failures"

      # absentHome <name>: a listed plugin installed in user scope, and an
      # enabledPlugins key for a listed one that is not installed.
      absentHome() {
        export HOME="$TMPDIR/$1"
        mkdir -p "$HOME/.local/bin" "$HOME/.ssh" "$HOME/.claude/plugins"
        install -m755 ${claudeStub} "$HOME/.local/bin/claude"
        touch "$HOME/.ssh/id_ed25519"
        echo '{"version":2,"plugins":{"agents@fixture-market":[{"scope":"user"}],"retired@other-market":[{"scope":"user"}]}}' \
          > "$HOME/.claude/plugins/installed_plugins.json"
        echo '{"enabledPlugins":{"retired@other-market":true,"dropped@other-market":true,"kept@other-market":false}}' \
          > "$HOME/.claude/settings.json"
      }

      echo "after an install step without a failure a listed plugin is uninstalled, a listed key without a plugin leaves enabledPlugins"
      absentHome absent-clean
      bash -euo pipefail ${absent} > out
      grep -qx 'plugin uninstall --scope user retired@other-market' "$HOME/calls"
      test "$(grep -c '^plugin uninstall' "$HOME/calls")" = 1
      ${pkgs.jq}/bin/jq -e '.enabledPlugins == {"retired@other-market":true,"kept@other-market":false}' "$HOME/.claude/settings.json" > /dev/null
      test ! -e "$HOME/.local/state/flakelab/activation-failures"
      test ! -e "$HOME/.local/state/flakelab/activation-deferred"

      echo "a failed marketplace update removes nothing on the list and says the removal is pending"
      absentHome absent-failed
      touch "$HOME/fail-update"
      bash -euo pipefail ${absent} > out 2>&1
      if grep -q '^plugin uninstall' "$HOME/calls"; then exit 1; fi
      grep -q 'claudePluginsAbsent.*pending' "$HOME/.local/state/flakelab/activation-deferred"
      ${pkgs.jq}/bin/jq -e '.enabledPlugins | has("dropped@other-market")' "$HOME/.claude/settings.json" > /dev/null

      echo "a box without a declared marketplace still removes the listed plugins"
      absentHome absent-only
      bash -euo pipefail ${absentOnly} > out
      test "$(cat "$HOME/calls")" = 'plugin uninstall --scope user retired@other-market'
      ${pkgs.jq}/bin/jq -e '.enabledPlugins | has("dropped@other-market") | not' "$HOME/.claude/settings.json" > /dev/null
      touch $out
    '';
  # Remote Control follows claudeRemoteControl alone: the agent bundle writes
  # the permission mode and nothing of Remote Control, so a box can have
  # either without the other. Both entries run against a settings.json the
  # user set the four vars in.
  claude-remote-control =
    let
      activation =
        attrs:
        let
          sys =
            (self.nixosConfigurations.default.extendModules { modules = [ { flakelab = attrs; } ]; }).config;
        in
        sys.home-manager.users.${sys.flakelab.username}.home.activation.claudeSettings.data;
      agentOnly = activation { claudeAgentDefaults = true; };
      remoteControlOnly = activation { claudeRemoteControl = true; };
      neither = activation { };
    in
    assert nixpkgs.lib.hasInfix ''.permissions.defaultMode = "auto"'' agentOnly;
    assert !nixpkgs.lib.hasInfix "remoteControlAtStartup" agentOnly;
    assert nixpkgs.lib.hasInfix ".remoteControlAtStartup = true" remoteControlOnly;
    assert !nixpkgs.lib.hasInfix "defaultMode" remoteControlOnly;
    assert !nixpkgs.lib.hasInfix "remoteControlAtStartup" neither;
    assert !nixpkgs.lib.hasInfix "defaultMode" neither;
    pkgs.runCommandLocal "flakelab-check-claude-remote-control"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.jq
        ];
      }
      ''
        export DRY_RUN_CMD=
        # fresh <name>: an empty HOME whose settings.json carries the four vars.
        fresh() {
          export HOME="$TMPDIR/$1"
          mkdir -p "$HOME/.claude"
          settings="$HOME/.claude/settings.json"
          echo '{"env":{"DISABLE_TELEMETRY":"1","DO_NOT_TRACK":"1","CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1","DISABLE_GROWTHBOOK":"1"}}' > "$settings"
        }
        vars='["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC","DISABLE_GROWTHBOOK","DISABLE_TELEMETRY","DO_NOT_TRACK"]'

        echo "the agent bundle alone: auto mode, no Remote Control, the four vars stay"
        fresh agent-only
        bash -euo pipefail ${pkgs.writeText "claude-agent-only-activation" agentOnly}
        jq -e '.permissions.defaultMode == "auto" and .skipAutoPermissionPrompt == true' "$settings" > /dev/null
        jq -e 'has("remoteControlAtStartup") | not' "$settings" > /dev/null
        jq -e --argjson v "$vars" '[.env[$v[]]] == ["1","1","1","1"]' "$settings" > /dev/null

        echo "claudeRemoteControl alone: Remote Control, the four vars go, no auto mode"
        fresh remote-control-only
        bash -euo pipefail ${pkgs.writeText "claude-remote-control-only-activation" remoteControlOnly}
        jq -e '.remoteControlAtStartup == true' "$settings" > /dev/null
        jq -e --argjson v "$vars" '[.env | has($v[])] == [false,false,false,false]' "$settings" > /dev/null
        jq -e '(.permissions | has("defaultMode") | not) and (has("skipAutoPermissionPrompt") | not)' "$settings" > /dev/null
        touch $out
      '';
  statix = nixLintCheck "statix" pkgs.statix "statix check .";
  deadnix = nixLintCheck "deadnix" pkgs.deadnix "deadnix --fail .";

  # The inline-profile-attrset branch, which the offline suites structurally
  # cannot reach: suiteCheck gives them no `nix`.
  profiles-merge =
    let
      merged = resolveUserData {
        profiles = [
          "example"
          {
            gitlabGroups = [ "inline-group" ];
            profileCliTools = [ "inline-tool" ];
          }
        ];
      };
      # `seq`, not `deepSeq`, on a rejection: the guard must fire with no field forced.
      evals =
        force: profile:
        (builtins.tryEval (force (resolveUserData { profiles = [ profile ]; }) null)).success;
      viaMkSystem =
        profile:
        (builtins.tryEval (builtins.seq (mkSystem (import ./users // { profiles = [ profile ]; })) null))
        .success;
      typo = {
        gitlabGroup = [ "typo-group" ];
      };
    in
    assert
      merged.gitlabGroups == [
        "example-group"
        "inline-group"
      ];
    assert
      merged.profileCliTools == [
        "ansible"
        "inline-tool"
      ];
    assert !(evals builtins.seq typo);
    assert !(viaMkSystem typo);
    assert viaMkSystem "example";
    assert builtins.all (evals builtins.deepSeq) (builtins.attrNames (import ../profiles));
    assert evals builtins.deepSeq {
      teamCliTools = [ "legacy-tool" ];
      customAliases.ll = "ls -l";
      sessionVariables.EDITOR = "vi";
    };
    pkgs.runCommandLocal "flakelab-check-profiles-merge" { } "touch $out";

  # profileCliTools from a selected profile, which the default system never has:
  # pkgs.<name> as the fallback, profileCliMap for a rename, and the abort on a
  # name that is no package. `path` would pass home.packages' own type check.
  profile-cli-tools =
    let
      hm =
        tools:
        let
          sys =
            (mkSystem (
              import ./users
              // {
                profiles = [
                  "example"
                  { profileCliTools = tools; }
                ];
              }
            )).config;
        in
        sys.home-manager.users.${sys.flakelab.username};
      installed = tools: map (p: p.pname or p.name) (hm tools).home.packages;
      plugins = tools: (hm tools).programs.zsh.oh-my-zsh.plugins;
      aborts = tools: !(builtins.tryEval (builtins.deepSeq (installed tools) null)).success;
      names = installed [
        "hello"
        "helm"
      ];
    in
    # example's ansible, and hello, are the nixpkgs attributes of those names.
    assert builtins.elem "ansible-core" names;
    assert builtins.elem "hello" names;
    # The map sends helm to the Kubernetes CLI, not to pkgs.helm, a synthesizer.
    assert builtins.elem "kubernetes-helm" names;
    assert !(builtins.elem "helm" names);
    # Kubernetes tools come only from a profile, and their oh-my-zsh plugins follow them.
    assert !(builtins.elem "kubectl" (installed [ ]));
    assert !(builtins.elem "kubectl" (plugins [ ]));
    assert !(builtins.elem "helm" (plugins [ ]));
    assert builtins.elem "kubectl" (installed [ "kubectl" ]);
    assert builtins.elem "kubectl" (plugins [ "kubectl" ]);
    assert builtins.elem "helm" (plugins [ "kubernetes-helm" ]);
    assert builtins.elem "helm" (plugins [ "helm" ]);
    assert aborts [ "ansibel" ];
    assert aborts [ "lib" ];
    assert aborts [ "callPackage" ];
    assert aborts [ "path" ];
    assert aborts [ "nodePackages" ];
    pkgs.runCommandLocal "flakelab-check-profile-cli-tools" { } "touch $out";

  # The home python3 imports yaml, it is the only python3 in the home packages, an
  # overlay's own pkgs.python3 beside it does not collide, and a venv made from it
  # (venv, uv venv) starts without PyYAML: the library must not leak into project venvs.
  python3-pyyaml =
    let
      system = self.nixosConfigurations.default;
      sys = system.config;
      pythons = builtins.filter (
        p: nixpkgs.lib.hasPrefix "python3-" (p.name or "")
      ) sys.home-manager.users.${sys.flakelab.username}.home.packages;
      py = builtins.head pythons;
      # home.path is this buildEnv; building it is the collision test.
      beside = pkgs.buildEnv {
        name = "flakelab-check-python3-beside";
        paths = [
          py
          system.pkgs.python3
        ];
      };
    in
    assert builtins.length pythons == 1;
    pkgs.runCommandLocal "flakelab-check-python3-pyyaml" { nativeBuildInputs = [ system.pkgs.uv ]; } ''
      test -x ${beside}/bin/python3
      ${py}/bin/python3 -c 'import yaml; assert yaml.safe_load("a: 1") == {"a": 1}'
      ${py}/bin/python3 -m venv --without-pip "$TMPDIR/venv"
      HOME="$TMPDIR" UV_CACHE_DIR="$TMPDIR/uv-cache" UV_PYTHON_DOWNLOADS=never \
        uv venv -q --python ${py}/bin/python3 "$TMPDIR/uv-venv"
      # The probe must run and find no yaml: a venv that cannot start fails too.
      for v in venv uv-venv; do
        "$TMPDIR/$v/bin/python" -c 'import importlib.util as u, sys; sys.exit(u.find_spec("yaml") is not None)' || {
          echo "a $v made from the home python3 imports yaml, or does not start" >&2
          exit 1
        }
      done
      touch $out
    '';

  # Herdr is gone. An overlay that still sets one of its options fails evaluation, as a
  # userData key and through the modules escape hatch, and the flake exports no
  # herdr-core. With the dashboard and agy on, neither system's build graph names a
  # Herdr store path (herdr-core, herdr-app, herdr-app-windows, Herdr's files or a
  # flakelab unit or wrapper of Herdr's). The graph is every derivation the system's
  # closure can come from, and the store paths those name are every source and output
  # in it: the builder walks the .drv files, which are in the sandbox as the closure of
  # the top one, so neither system is built.
  no-herdr =
    let
      removed = {
        sessionsBackend = "tmux";
        installHerdrCore = false;
        installHerdrWindowsApp = false;
        herdrPrograms = { };
      };
      viaUserData =
        userData: (builtins.tryEval (builtins.seq (mkSystem (import ./users // userData)) null)).success;
      viaModule =
        flakelab:
        (builtins.tryEval (
          builtins.seq
            (self.nixosConfigurations.default.extendModules {
              modules = [ { inherit flakelab; } ];
            }).config
            null
        )).success;
      drvOf =
        system:
        builtins.unsafeDiscardOutputDependency
          (system.extendModules {
            modules = [
              {
                flakelab.web.enable = nixpkgs.lib.mkForce true;
                flakelab.agy.enable = nixpkgs.lib.mkForce true;
              }
            ];
          }).config.system.build.toplevel.drvPath;
    in
    assert viaUserData { };
    assert viaModule { };
    assert builtins.all (name: !(viaUserData { ${name} = removed.${name}; })) (
      builtins.attrNames removed
    );
    assert builtins.all (name: !(viaModule { ${name} = removed.${name}; })) (
      builtins.attrNames removed
    );
    assert !(self.packages.${system} ? herdr-core);
    pkgs.runCommandLocal "flakelab-check-no-herdr" { } ''
      for g in wsl:${drvOf self.nixosConfigurations.default} vm:${drvOf self.nixosConfigurations.proxmox-vm}; do
        name=''${g%%:*}
        echo "''${g#*:}" > frontier
        : > seen
        while [ -s frontier ]; do
          sort -u -o seen seen frontier
          # A derivation that cannot be read fails the walk (cat); grep's 1 is only "no match".
          xargs cat < frontier > text
          { grep -oE '/nix/store/[0-9a-z]{32}-[^"]+\.drv' text || [ $? -eq 1 ]; } | sort -u | comm -23 - seen > next
          mv next frontier
        done
        for unit in claude-sessions flakelab-web.service; do
          grep -qE "^/nix/store/[0-9a-z]{32}-$unit\.drv$" seen || {
            echo "$name: $unit is not in the graph" >&2
            exit 1
          }
        done
        xargs cat < seen > text
        { grep -oiE '/nix/store/[0-9a-z]{32}-[-+._?=0-9a-z]*herdr[-+._?=0-9a-z]*' text || [ $? -eq 1 ]; } > herdr
        if [ -s herdr ]; then
          sort -u herdr
          echo "$name: Herdr is in the graph" >&2
          exit 1
        fi
        echo "$name: $(wc -l < seen) derivations, no Herdr"
      done
      touch "$out"
    '';

  # The target seam: the two systems must differ exactly as nix/targets/ says,
  # and both must still evaluate.
  targets =
    let
      wsl = self.nixosConfigurations.default.config;
      vm = self.nixosConfigurations.proxmox-vm.config;
      hasPkg =
        cfg: name: builtins.any (p: (p.pname or p.name or "") == name) cfg.environment.systemPackages;
      webOn =
        system: bind:
        (system.extendModules {
          modules = [
            {
              flakelab.web = {
                enable = nixpkgs.lib.mkForce true;
                bind = nixpkgs.lib.mkForce bind;
              };
            }
          ];
        }).config;
      webOnTunnel = webOn self.nixosConfigurations.proxmox-vm "192.0.2.2";
      webOnLoopback = webOn self.nixosConfigurations.proxmox-vm "127.0.0.1";
      webOnTunnelWsl = webOn self.nixosConfigurations.default "192.0.2.2";
      zoneSet =
        (self.nixosConfigurations.default.extendModules {
          modules = [ { time.timeZone = "Europe/Berlin"; } ];
        }).config;
      tmpAged =
        system: (system.extendModules { modules = [ { flakelab.tmpCleanupPeriodDays = 7; } ]; }).config;
      wslTmpAged = tmpAged self.nixosConfigurations.default;
      tmpRuleElsewhere =
        cfg:
        builtins.any (rule: builtins.match "[^ ]+ +/tmp( .*)?" rule != null) cfg.systemd.tmpfiles.rules
        || builtins.any (file: file ? "/tmp") (builtins.attrValues cfg.systemd.tmpfiles.settings);
      xSocketMount = "tmp-.X11\\x2dunix-X0.mount";
      wslWithTmp =
        module: (self.nixosConfigurations.default.extendModules { modules = [ module ]; }).config;
      separateTmp = [
        (wslWithTmp { boot.tmp.useTmpfs = true; })
        (wslWithTmp {
          fileSystems."/tmp" = {
            device = "/dev/disk/by-label/tmp";
            fsType = "ext4";
          };
        })
        (wslWithTmp {
          systemd.mounts = [
            {
              what = "tmpfs";
              where = "/tmp";
              type = "tmpfs";
              wantedBy = [ "local-fs.target" ];
            }
          ];
        })
      ];
    in
    assert wsl.flakelab.target == "wsl";
    assert wsl.wsl.enable;
    assert hasPkg wsl "xdg-open";
    assert vm.flakelab.target == "proxmox-vm";
    assert !(vm ? wsl);
    assert !(hasPkg vm "xdg-open");
    # The session bus offers the file-manager service on wsl only.
    assert builtins.elem "org.freedesktop.FileManager1.service" (
      map (p: p.name or "") wsl.services.dbus.packages
    );
    assert
      !(builtins.elem "org.freedesktop.FileManager1.service" (
        map (p: p.name or "") vm.services.dbus.packages
      ));
    # The boot step that chooses systemd's cgroup exists on wsl only, and runs
    # the wrapper that pins its PATH.
    assert nixpkgs.lib.hasSuffix "/bin/flakelab-wsl-init-cgroup"
      wsl.system.activationScripts.flakelab-wsl-init-cgroup.text;
    assert !(vm.system.activationScripts ? flakelab-wsl-init-cgroup);
    assert builtins.elem xSocketMount wsl.systemd.suppressedSystemUnits;
    assert builtins.all (
      cfg:
      !(builtins.elem xSocketMount cfg.systemd.suppressedSystemUnits)
      && cfg.systemd.units.${xSocketMount}.enable
    ) separateTmp;
    assert !(vm.systemd.units ? ${xSocketMount});
    # tmpCleanupPeriodDays unset keeps systemd's packaged tmp.conf. Set, the wsl
    # target replaces that file by name (NixOS then drops the packaged one) and no
    # other rule names /tmp; proxmox-vm ignores it.
    assert !(wsl.environment.etc ? "tmpfiles.d/tmp.conf");
    assert
      wslTmpAged.environment.etc."tmpfiles.d/tmp.conf".text == ''
        q /tmp 1777 root root cmM:7d
        q /var/tmp 1777 root root 30d
      '';
    assert builtins.elem "tmpfiles.d/tmp.conf" wslTmpAged.system.build.etc.passthru.targets;
    assert !(tmpRuleElsewhere wsl) && !(tmpRuleElsewhere wslTmpAged);
    assert
      (tmpAged self.nixosConfigurations.proxmox-vm).system.build.toplevel.drvPath
      == vm.system.build.toplevel.drvPath;
    # fstrim.service never passes its ConditionVirtualization=!container on wsl.
    assert !wsl.services.fstrim.enable;
    assert vm.services.fstrim.enable;
    assert vm.services.cloud-init.enable;
    # default_user must arrive alongside the module's own system_info defaults.
    assert vm.services.cloud-init.settings.system_info.default_user.name == vm.flakelab.username;
    assert vm.services.cloud-init.settings.system_info.distro == "nixos";
    assert vm.services.qemuGuest.enable;
    assert vm.users.users.${vm.flakelab.username}.isNormalUser;
    assert !vm.services.openssh.settings.PasswordAuthentication;
    # The dashboard's port is open only for a bind off loopback, and only on the VM:
    # the guest's firewall leaves sshd alone, and wsl cannot open a port from inside.
    assert !(builtins.elem vm.flakelab.web.port vm.networking.firewall.allowedTCPPorts);
    assert builtins.elem webOnTunnel.flakelab.web.port webOnTunnel.networking.firewall.allowedTCPPorts;
    assert
      !(builtins.elem webOnLoopback.flakelab.web.port webOnLoopback.networking.firewall.allowedTCPPorts);
    assert
      !(builtins.elem webOnTunnelWsl.flakelab.web.port webOnTunnelWsl.networking.firewall.allowedTCPPorts);
    # WSL links /etc/localtime to /usr/share/zoneinfo/<Windows zone>, which NixOS
    # keeps under /etc/zoneinfo; a time.timeZone the overlay sets wins.
    assert wsl.time.timeZone == null;
    assert wsl.wsl.wslConf.time.useWindowsTimezone;
    assert nixpkgs.lib.hasInfix "/bin/ln -s /etc/zoneinfo /usr/share/zoneinfo"
      wsl.system.activationScripts.flakelab-wsl-zoneinfo.text;
    assert !zoneSet.wsl.wslConf.time.useWindowsTimezone;
    assert
      !(nixpkgs.lib.hasInfix "/bin/ln " zoneSet.system.activationScripts.flakelab-wsl-zoneinfo.text);
    assert nixpkgs.lib.hasInfix "/bin/rm /usr/share/zoneinfo"
      zoneSet.system.activationScripts.flakelab-wsl-zoneinfo.text;
    assert !(vm.system.activationScripts ? flakelab-wsl-zoneinfo);
    # A release asset cannot carry the home-manager closure.
    assert self.packages.${system}.proxmoxImage.passthru.config.home-manager.users == { };
    # Forcing the drvPath evaluates every module of both systems, and builds neither.
    assert builtins.isString wsl.system.build.toplevel.drvPath;
    assert builtins.isString vm.system.build.toplevel.drvPath;
    pkgs.runCommandLocal "flakelab-check-targets" { } "touch $out";

  # The browser terminal is gone. An overlay that still sets one of its options
  # fails evaluation, and with the dashboard on, neither system's build graph
  # holds ttyd or its unit. The graph is every derivation the system's closure
  # can come from: the builder walks the .drv files, which are in the sandbox
  # as the closure of the top one, so neither system is built.
  # exportReferencesGraph would not do: it adds every derivation's outputs.
  web-no-terminal =
    let
      evals =
        web:
        (builtins.tryEval
          (mkSystem (
            import ./users
            // {
              web = {
                enable = true;
              }
              // web;
            }
          )).config.flakelab.web.enable
        ).success;
      drvOf =
        system:
        builtins.unsafeDiscardOutputDependency
          (system.extendModules {
            modules = [ { flakelab.web.enable = nixpkgs.lib.mkForce true; } ];
          }).config.system.build.toplevel.drvPath;
    in
    assert evals { };
    assert !(evals { terminal = true; });
    assert !(evals { terminal = false; });
    assert !(evals { tmuxSession = "agents"; });
    pkgs.runCommandLocal "flakelab-check-web-no-terminal" { } ''
      # cat fails the pipeline on a .drv it cannot read; grep's 1 is only a frontier of leaves.
      walk() { # <store dir> <top .drv>: every .drv reachable from the top one, into ./seen
        echo "$2" > frontier
        : > seen
        while [ -s frontier ]; do
          sort -u -o seen seen frontier
          xargs -r cat -- < frontier | { grep -ohE "$1/[0-9a-z]{32}-[^\"]+\.drv" || [ $? = 1 ]; } |
            sort -u | comm -23 - seen > next || return 1
          mv next frontier
        done
      }
      # A synthetic graph: the walk follows every edge, ends on a frontier of leaves, and fails
      # on a .drv it cannot read instead of passing with the part of the graph it got.
      s="$TMPDIR/store"
      mkdir "$s"
      p() { echo "$s/$(printf '%032d' 0 | tr 0 "$1")-$1.drv"; }
      drv() { # <file> <input .drv>...
        local f="$1" d inputs=""
        shift
        for d; do inputs="$inputs(\"$d\",[\"out\"]),"; done
        printf 'Derive([("out","/out","","")],[%s],[],"x","/bin/sh",[],[])' "$inputs" > "$f"
      }
      drv "$(p c)"
      drv "$(p b)" "$(p c)"
      drv "$(p a)" "$(p b)" "$(p c)"
      drv "$(p d)" "$(p e)"
      walk "$s" "$(p a)"
      printf '%s\n' "$(p a)" "$(p b)" "$(p c)" | cmp - seen
      if (walk "$s" "$(p d)"); then
        echo "a .drv the walk cannot read left it a success" >&2
        exit 1
      fi
      for g in wsl:${drvOf self.nixosConfigurations.default} vm:${drvOf self.nixosConfigurations.proxmox-vm}; do
        name=''${g%%:*}
        walk /nix/store "''${g#*:}" || {
          echo "$name: the graph could not be read whole" >&2
          exit 1
        }
        grep -qE '^/nix/store/[0-9a-z]{32}-flakelab-web\.service\.drv$' seen || {
          echo "$name: the dashboard's unit is not in the graph" >&2
          exit 1
        }
        if grep -E '^/nix/store/[0-9a-z]{32}-(flakelab-)?ttyd([-.]|$)' seen; then
          echo "$name: ttyd is in the graph" >&2
          exit 1
        fi
        echo "$name: $(wc -l < seen) derivations, no ttyd"
      done
      touch "$out"
    '';

  # T3 Code's three options: off, neither package is in either system; each option adds
  # only its own part; proxmox-vm refuses the Windows app; the rest of the home is unchanged.
  t3code-options =
    let
      inherit (nixpkgs) lib;
      wslSys = self.nixosConfigurations.default;
      vmSys = self.nixosConfigurations.proxmox-vm;
      withT3 = sys: options: sys.extendModules { modules = [ { flakelab = options; } ]; };
      # Both packages made to throw: a system that still evaluates references neither.
      poisoned =
        sys:
        sys.extendModules {
          modules = [
            {
              nixpkgs.overlays = lib.mkAfter [
                (_: _: {
                  t3code = throw "t3code is in a system that did not ask for it";
                  t3codeWindows = throw "t3codeWindows is in a system that did not ask for it";
                })
              ];
            }
          ];
        };
      drv = sys: sys.config.system.build.toplevel.drvPath;
      hm = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      hasT3 = sys: builtins.any (p: (p.drvPath or "") == t3code.drvPath) (hm sys).home.packages;
      # Every other package of the home. The flakelab CLI's wrappers name the options, and
      # hm-session-vars.sh carries the telemetry variable, asserted on its own below.
      others =
        sys:
        map (p: p.drvPath) (
          builtins.filter (
            p:
            !(builtins.elem (p.name or "") [
              "flakelab"
              "hm-session-vars.sh"
            ])
            && p.drvPath != t3code.drvPath
          ) (hm sys).home.packages
        );
      telemetryVar = sys: (hm sys).home.sessionVariables.T3CODE_TELEMETRY_ENABLED or null;
      telemetryLine =
        sys: lib.hasInfix "export T3CODE_TELEMETRY_ENABLED=false" (hm sys).programs.zsh.envExtra;
      scriptsOf =
        sys:
        import ./scripts.nix {
          inherit (sys) pkgs;
          cfg = sys.config.flakelab;
        };
      wrapper = sys: name: (scriptsOf sys).${name}.text;
      windowsPackage =
        sys:
        lib.hasInfix "FLAKELAB_T3CODE_WINDOWS_PACKAGE=${builtins.unsafeDiscardStringContext t3codeWindows.outPath}\n" (
          wrapper sys "nix-t3code-windows"
        );
      noWindowsPackage =
        sys: lib.hasInfix "FLAKELAB_T3CODE_WINDOWS_PACKAGE=''\n" (wrapper sys "nix-t3code-windows");
      telemetryOptIn =
        sys: lib.hasInfix "FLAKELAB_T3CODE_TELEMETRY=1\n" (wrapper sys "nix-t3code-windows");
      # T3 Code's managed policy: the /etc file, and the same store file handed to the
      # Windows sync where the app is on.
      policyFile = sys: sys.config.environment.etc."t3code/policy.json".source;
      policy = sys: builtins.fromJSON (policyFile sys).text;
      windowsPolicy =
        sys:
        lib.hasInfix "FLAKELAB_T3CODE_POLICY=${builtins.unsafeDiscardStringContext (policyFile sys).outPath}\n" (
          wrapper sys "nix-t3code-windows"
        );
      noWindowsPolicy =
        sys: lib.hasInfix "FLAKELAB_T3CODE_POLICY=''\n" (wrapper sys "nix-t3code-windows");
      only = allowed: attrs: lib.subtractLists allowed (builtins.attrNames attrs) == [ ];
      # T3 Code 0.1.17's ManagedPolicyDocument, decoded with excess keys refused: a key
      # outside it, or a wrong type, keeps the app from starting.
      schemaValid =
        doc:
        only [ "schemaVersion" "organization" "supportUrl" "settings" "limits" ] doc
        && doc.schemaVersion == 1
        && builtins.isString doc.organization
        && lib.trim doc.organization != ""
        && only [
          "maxRuntimeMode"
          "clients"
          "connect"
          "webhookTasks"
          "telemetry"
          "browserCookieImport"
          "previewTunnel"
          "worktreeLayoutCommands"
          "linkedEnvironments"
          "providers"
          "updates"
        ] doc.limits
        && builtins.isBool (doc.limits.telemetry or false)
        && only [ "mode" "feedUrl" "allowNightly" ] doc.limits.updates
        && builtins.elem doc.limits.updates.mode [
          "auto"
          "off"
        ];
      # Self-update off always; telemetry off exactly while t3codeTelemetry is.
      policyFor =
        sys: telemetryOff:
        schemaValid (policy sys)
        && (policy sys).limits.updates == { mode = "off"; }
        && ((policy sys).limits ? telemetry) == telemetryOff
        && ((policy sys).limits.telemetry or false) == false;
      cli = withT3 wslSys { installT3Code = true; };
      desktop = withT3 wslSys { installT3CodeWindowsApp = true; };
      both = withT3 wslSys {
        installT3Code = true;
        installT3CodeWindowsApp = true;
      };
      telemetry = withT3 wslSys {
        installT3Code = true;
        installT3CodeWindowsApp = true;
        t3codeTelemetry = true;
      };
      vmCli = withT3 vmSys { installT3Code = true; };
      vmDesktop = withT3 vmSys { installT3CodeWindowsApp = true; };
    in
    # Off by default: the systems evaluate to the same derivation with both packages poisoned.
    assert drv (poisoned wslSys) == drv wslSys;
    assert drv (poisoned vmSys) == drv vmSys;
    assert !(hasT3 wslSys) && telemetryVar wslSys == null && !(telemetryLine wslSys);
    assert noWindowsPackage wslSys && noWindowsPackage vmSys;
    assert lib.hasInfix "FLAKELAB_INSTALL_T3CODE=false\n" (wrapper wslSys "nix-doctor");
    # The CLI alone: the package, telemetry off in both shells, no Windows app.
    assert hasT3 cli && telemetryVar cli == "false" && telemetryLine cli;
    # The poison works: a system that does use a package fails with it.
    assert noWindowsPackage cli && !(builtins.tryEval (drv (poisoned cli))).success;
    assert !(builtins.tryEval (drv (poisoned desktop))).success;
    assert lib.hasInfix "FLAKELAB_INSTALL_T3CODE=true\n" (wrapper cli "nix-doctor");
    # The Windows app alone: synced from the pinned package, and nothing in the distro's shells.
    assert !(hasT3 desktop) && telemetryVar desktop == null && !(telemetryLine desktop);
    assert windowsPackage desktop && !(telemetryOptIn desktop);
    # Both, and telemetry allowed: no variable is set, and the launcher leaves it out.
    assert hasT3 both && windowsPackage both && telemetryVar both == "false";
    assert hasT3 telemetry && telemetryVar telemetry == null && !(telemetryLine telemetry);
    assert telemetryOptIn telemetry;
    # The managed policy: none while both are off; in /etc with either (the Windows app's
    # WSL backend reads the distro's), and the same file for Windows where the app is on.
    assert !(wslSys.config.environment.etc ? "t3code/policy.json") && noWindowsPolicy wslSys;
    assert policyFor cli true && noWindowsPolicy cli;
    assert policyFor desktop true && windowsPolicy desktop;
    assert policyFor both true && windowsPolicy both;
    assert policyFor telemetry false && windowsPolicy telemetry;
    # The CLI is fine on any target; the Windows app needs a Windows host.
    assert hasT3 vmCli && builtins.isString (drv vmCli);
    assert policyFor vmCli true && noWindowsPolicy vmCli;
    assert !(builtins.tryEval (drv vmDesktop)).success;
    # The agent wrappers, tycswap, the PATH order and flakelab sessions stay as they were.
    assert others both == others wslSys && others telemetry == others wslSys;
    assert (hm both).home.sessionPath == (hm wslSys).home.sessionPath;
    assert (scriptsOf both).claude-sessions.drvPath == (scriptsOf wslSys).claude-sessions.drvPath;
    pkgs.runCommandLocal "flakelab-check-t3code-options" { } ''
      # On PATH the package puts `t3` and nothing else, so it shadows no other command.
      test "$(ls ${t3code}/bin)" = t3
      touch $out
    '';

  # The activation record flakelab-switch-result reads: the snippet must run last
  # in both systems, and the generated text - run under the activation script's
  # own ERR trap - must record a failure before it, a clean run, and survive a
  # directory it cannot write without failing the activation itself.
  activation-result =
    let
      lastSnippet =
        cfg:
        let
          lines = builtins.filter builtins.isString (builtins.split "\n" cfg.system.activationScripts.script);
          heads = builtins.filter (l: builtins.match "#### Activation script snippet .*" l != null) lines;
        in
        builtins.elemAt heads (builtins.length heads - 1);
      head = "#### Activation script snippet flakelab-activation-result:";
      wsl = self.nixosConfigurations.default.config;
      vm = self.nixosConfigurations.proxmox-vm.config;
      snippet = pkgs.writeText "flakelab-activation-result" wsl.system.activationScripts.flakelab-activation-result.text;
    in
    assert lastSnippet wsl == head;
    assert lastSnippet vm == head;
    pkgs.runCommandLocal "flakelab-check-activation-result" { nativeBuildInputs = [ pkgs.bash ]; } ''
      set -u
      run() { # <run dir> <preceding snippet>
        sed "s|/run/flakelab|$1|g" ${snippet} > snippet.sh
        bash -c "_status=0; trap '_status=1 _localstatus=\$?' ERR; systemConfig=$PWD/sys; $2; source ./snippet.sh; exit \$_status"
      }
      mkdir sys
      want_init="$(s="$(< /proc/1/stat)"; s="''${s##*) }"; set -- $s; echo "''${20}")"

      mkdir ok; run "$PWD/ok" true || { echo "a clean activation exited non-zero" >&2; exit 1; }
      grep -qx 'status=0' ok/activation || { echo "clean run not recorded as 0" >&2; exit 1; }
      grep -qx "system=$PWD/sys" ok/activation || { echo "system not recorded" >&2; exit 1; }
      grep -qx "init=$want_init" ok/activation || { echo "init start not recorded" >&2; cat ok/activation >&2; exit 1; }

      mkdir bad; if run "$PWD/bad" false; then echo "a failed snippet before it did not fail the activation" >&2; exit 1; fi
      grep -qx 'status=1' bad/activation || { echo "the earlier failure not recorded" >&2; exit 1; }

      mkdir ro; chmod 500 ro
      run "$PWD/ro/sub" true 2> ro.err || { echo "an unwritable record failed the activation" >&2; exit 1; }
      grep -q 'could not record' ro.err || { echo "an unwritable record went unreported" >&2; exit 1; }
      touch $out
    '';

  # Claude and its marketplaces update themselves; nothing here pins them, so
  # the switches that could stop them are asserted. The rendered
  # claudeAutoUpdates entry runs against absent, populated and malformed state.
  claude-auto-updates =
    let
      fixture = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab.claudePluginMarketplaces = [
              {
                name = "fixture-market";
                url = "git@example.invalid:group/fixture-market.git";
              }
            ];
          }
        ];
      };
      hm = fixture.config.home-manager.users.${fixture.config.flakelab.username};
      entry = pkgs.writeText "claude-auto-updates-activation" hm.home.activation.claudeAutoUpdates.data;
    in
    pkgs.runCommandLocal "flakelab-check-claude-auto-updates"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.jq
        ];
      }
      ''
        export HOME="$TMPDIR/home" DRY_RUN_CMD=
        mkdir -p "$HOME/.claude/plugins"
        claudeJson="$HOME/.claude.json"
        known="$HOME/.claude/plugins/known_marketplaces.json"
        warnLog="$HOME/.local/state/flakelab/activation-failures"
        activate() { bash -euo pipefail ${entry}; }

        echo "absent state files stay absent"
        activate
        test ! -e "$claudeJson"
        test ! -e "$known"
        test ! -e "$warnLog"

        echo "the native installer's autoUpdates=false is switched on, the rest kept"
        echo '{"installMethod":"native","autoUpdates":false,"autoUpdatesProtectedForNative":true,"keep":1}' > "$claudeJson"
        echo '{"fixture-market":{"source":{"source":"git","url":"git@example.invalid:group/fixture-market.git"},"lastUpdated":"x"},"other":{"source":{"source":"github","repo":"o/r"}}}' > "$known"
        activate
        jq -e '.autoUpdates == true and .keep == 1 and .installMethod == "native"' "$claudeJson" > /dev/null
        test "$(stat -c %a "$claudeJson")" = 600
        jq -e '.["fixture-market"] | .autoUpdate == true and .lastUpdated == "x"' "$known" > /dev/null
        jq -e '.other | has("autoUpdate") | not' "$known" > /dev/null
        test ! -e "$warnLog"

        echo "a malformed marketplace registry warns and is left alone"
        echo 'not-json' > "$known"
        activate
        grep -qx 'not-json' "$known"
        grep -q 'could not enable auto-update for the Claude marketplaces' "$warnLog"

        touch $out
      '';

  # installClaudePlugins names each marketplace it fetched, for the replay after
  # `flakelab update`'s switch to skip. The rendered entry runs against a stub
  # claude: a name is recorded only once its add or update succeeded, once across
  # runs, and a record it cannot write fails nothing.
  claude-marketplaces-fetched =
    let
      fixture = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab.claudePluginMarketplaces =
              map
                (name: {
                  inherit name;
                  url = "https://example.invalid/${name}.git";
                })
                [
                  "fresh"
                  "known"
                  "broken-add"
                  "broken-update"
                ];
          }
        ];
      };
      hm = fixture.config.home-manager.users.${fixture.config.flakelab.username};
      entry = pkgs.writeText "claude-plugins-activation" hm.home.activation.installClaudePlugins.data;
    in
    pkgs.runCommandLocal "flakelab-check-claude-marketplaces-fetched"
      { nativeBuildInputs = [ pkgs.bash ]; }
      ''
        export HOME="$TMPDIR/home" DRY_RUN_CMD=
        mkdir -p "$HOME/.local/bin" "$HOME/.ssh"
        touch "$HOME/.ssh/${builtins.head fixture.config.flakelab.sshKeys}"
        # Lists known and broken-update as registered; fails whatever names broken.
        printf '#!%s\n%s\n' "$(command -v bash)" '
          case "$*" in
            "plugin marketplace list") printf "%s\n" known broken-update ;;
            *broken*) exit 1 ;;
          esac' > "$HOME/.local/bin/claude"
        chmod +x "$HOME/.local/bin/claude"
        state="$HOME/.local/state/flakelab"
        activate() { bash -euo pipefail ${entry}; }

        echo "only a marketplace whose add or update succeeded is recorded"
        activate
        test "$(cat "$state/marketplaces-fetched")" = "$(printf '%s\n' fresh known)"
        grep -q 'broken-add not added' "$state/activation-deferred"
        grep -q 'broken-update not updated' "$state/activation-deferred"

        echo "a second run records nothing twice"
        activate
        test "$(cat "$state/marketplaces-fetched")" = "$(printf '%s\n' fresh known)"

        echo "a record it cannot write fails nothing, and defers only what failed to fetch"
        rm -rf "$state"
        touch "$state"
        activate 2> err
        grep -q 'DEFERRED: claude marketplace broken-add not added' err
        grep -q 'DEFERRED: claude marketplace broken-update not updated' err
        if grep -Eq 'DEFERRED: .*(fresh|known)' err; then exit 1; fi

        touch $out
      '';

  # The CLI installers fetch a script and pipe it into a shell. Without pipefail a
  # failed fetch hands the shell an empty script, which exits 0: nothing installed,
  # nothing deferred, and the health check then fails on the missing binary. Each
  # rendered entry runs here as an offline switch, whose failures must all be
  # deferred - a flakelab-warn entry fails the rebuild.
  cli-installers =
    let
      sys = self.nixosConfigurations.default.config;
      hm = sys.home-manager.users.${sys.flakelab.username};
      bwrap = self.nixosConfigurations.default.pkgs.bubblewrap;
      entry = name: pkgs.writeText "${name}-activation" hm.home.activation.${name}.data;
      latest =
        (self.nixosConfigurations.default.extendModules {
          modules = [ { flakelab.claudeAutoUpdatesChannel = "latest"; } ];
        }).config;
      latestClaude =
        pkgs.writeText "installClaudeCode-latest-activation"
          latest.home-manager.users.${sys.flakelab.username}.home.activation.installClaudeCode.data;
      packagesFor =
        claude: codex:
        let
          inherit
            (self.nixosConfigurations.default.extendModules {
              modules = [
                {
                  flakelab.installClaude = claude;
                  flakelab.installCodex = codex;
                }
              ];
            })
            config
            ;
        in
        config.home-manager.users.${config.flakelab.username}.home.packages;
      claudeOnly = packagesFor true false;
      codexOnly = packagesFor false true;
      neither = packagesFor false false;
      agyHome =
        let
          inherit
            (self.nixosConfigurations.default.extendModules {
              modules = [ { flakelab.agy.enable = true; } ];
            })
            config
            ;
        in
        config.home-manager.users.${config.flakelab.username}.home;
      agyEntry = pkgs.writeText "installAgyCli-activation" agyHome.activation.installAgyCli.data;
      agyLauncher = ".local/share/flakelab/agy/bin/agy";
    in
    assert hm.home.activation.installAgyCli.data == "";
    assert !(hm.home.file ? ${agyLauncher});
    assert agyHome.file.${agyLauncher}.executable;
    assert builtins.elem "$HOME/${builtins.dirOf agyLauncher}" agyHome.sessionPath;
    # Sandbox executables must be on PATH even when only one client is installed.
    assert bwrap == pkgsDev.bubblewrap;
    assert builtins.elem bwrap hm.home.packages;
    assert builtins.elem pkgs.socat hm.home.packages;
    assert builtins.elem bwrap claudeOnly;
    assert builtins.elem pkgs.socat claudeOnly;
    assert builtins.elem bwrap codexOnly;
    assert !(builtins.elem pkgs.socat codexOnly);
    assert !(builtins.elem bwrap neither);
    assert !(builtins.elem pkgs.socat neither);
    pkgs.runCommandLocal "flakelab-check-cli-installers" { nativeBuildInputs = [ pkgs.bash ]; } ''
      set -u
      export DRY_RUN_CMD=
      # fresh <name>: an empty HOME to activate against.
      fresh() {
        export HOME="$TMPDIR/$1"
        mkdir -p "$HOME/.local/bin"
      }
      activate() { bash -euo pipefail "$1"; }
      # stub <name> <script body>: an installed CLI.
      stub() {
        printf '#!%s\n%s\n' "$(command -v bash)" "$2" > "$HOME/.local/bin/$1"
        chmod +x "$HOME/.local/bin/$1"
      }
      deferred() { grep -q -- "$1" "$HOME/.local/state/flakelab/activation-deferred"; }
      nothingDeferred() { test ! -e "$HOME/.local/state/flakelab/activation-deferred"; }
      noWarn() { test ! -e "$HOME/.local/state/flakelab/activation-failures"; }
      # Offline on a builder without the sandbox too: a failing curl, exported so
      # the entry's inner bash takes it over the store curl on its PATH.
      offline() { curl() { echo "curl: (6) Could not resolve host: chatgpt.com" >&2; return 6; }; export -f curl; }
      # fetches <installer line>…: curl records its arguments in ~/curl-args and writes
      # the lines as the installer to its -o file.
      fetches() {
        printf '%s\n' "$@" > "$TMPDIR/installer"
        curl() { printf '%s\n' "$@" > "$HOME/curl-args"; while [ "$1" != -o ]; do shift; done; cp "$TMPDIR/installer" "$2"; }
        export -f curl
      }
      offline

      echo "claude: an offline first install is deferred"
      fresh claude-absent
      activate ${entry "installClaudeCode"}
      test ! -e "$HOME/.local/bin/claude"
      deferred "Claude Code not installed"
      noWarn

      # installs <channel> <entry>: a stand-in installer, fed to `bash -s <channel>`,
      # records the argument it was given.
      installs() {
        fresh "claude-$1"
        curl() { printf '%s\n' 'printf "%s\n" "$1" > "$HOME/installer-channel"' 'touch "$HOME/.local/bin/claude" && chmod +x "$HOME/.local/bin/claude"'; }
        export -f curl
        activate "$2"
        offline
        test -x "$HOME/.local/bin/claude"
        test "$(cat "$HOME/installer-channel")" = "$1"
        nothingDeferred
        noWarn
      }
      echo "claude: a first install starts on the channel the settings assert"
      installs ${sys.flakelab.claudeAutoUpdatesChannel} ${entry "installClaudeCode"}
      installs latest ${latestClaude}

      echo "codex: an offline first install is deferred"
      fresh codex-absent
      activate ${entry "installCodexCli"}
      test ! -e "$HOME/.local/bin/codex"
      deferred "Codex CLI not installed: curl: (6) Could not resolve host"
      noWarn

      echo "codex: an offline update is deferred and keeps the installed CLI"
      fresh codex-stale
      stub codex 'echo stale'
      activate ${entry "installCodexCli"}
      test "$("$HOME/.local/bin/codex")" = stale
      deferred "Codex CLI not updated: curl: (6) Could not resolve host"
      noWarn

      echo "codex: a failing installer is deferred as that, not as a fetch"
      fresh codex-broken
      stub codex 'echo stale'
      fetches 'exit 3'
      activate ${entry "installCodexCli"}
      offline
      test "$("$HOME/.local/bin/codex")" = stale
      deferred "Codex CLI not updated: its installer failed"
      noWarn

      # The fetch returns a stand-in installer that records what the real one
      # would be run with.
      echo "codex: the installer runs unprompted, with ~/.local/bin on PATH"
      fresh codex-online
      fetches \
        'printf "%s\n" "$PATH" > "$HOME/installer-path"' \
        'printf "%s\n" "''${CODEX_NON_INTERACTIVE-}" > "$HOME/installer-prompt"' \
        'touch "$HOME/.local/bin/codex" && chmod +x "$HOME/.local/bin/codex"'
      activate ${entry "installCodexCli"}
      offline
      test -x "$HOME/.local/bin/codex"
      case ":$(cat "$HOME/installer-path"):" in *":$HOME/.local/bin:"*) ;; *) exit 1 ;; esac
      test "$(cat "$HOME/installer-prompt")" = 1
      nothingDeferred
      noWarn

      echo "agy: an offline first install is deferred with curl's error"
      fresh agy-absent
      activate ${agyEntry}
      test ! -e "$HOME/.local/bin/agy"
      deferred "agy not installed: curl: (6) Could not resolve host"
      noWarn

      echo "agy: a failing installer is deferred as that, not as a fetch"
      fresh agy-broken
      fetches 'exit 3'
      activate ${agyEntry}
      offline
      test ! -e "$HOME/.local/bin/agy"
      deferred "agy not installed: its installer failed"
      noWarn

      # The installer refuses every flag but --dir, so it runs bare.
      echo "agy: a first install runs the official installer bare, with ~/.local/bin on PATH"
      fresh agy-online
      fetches \
        'printf "%s\n" "$#" > "$HOME/installer-args"' \
        'printf "%s\n" "$PATH" > "$HOME/installer-path"' \
        'touch "$HOME/.local/bin/agy" && chmod +x "$HOME/.local/bin/agy"'
      activate ${agyEntry}
      offline
      test -x "$HOME/.local/bin/agy"
      grep -qx https://antigravity.google/cli/install.sh "$HOME/curl-args"
      test "$(cat "$HOME/installer-args")" = 0
      case ":$(cat "$HOME/installer-path"):" in *":$HOME/.local/bin:"*) ;; *) exit 1 ;; esac
      nothingDeferred
      noWarn

      echo "agy: the installer is fetched over https only, redirects included, time-limited"
      tr '\n' ' ' < "$HOME/curl-args" > "$HOME/curl-line"
      grep -q -- '--proto =https --proto-redir =https' "$HOME/curl-line"
      grep -q -- '--connect-timeout [0-9]' "$HOME/curl-line"
      grep -q -- '--max-time [0-9]' "$HOME/curl-line"

      echo "agy: installed, it is left to update itself"
      rm "$HOME/curl-args"
      fetches 'touch "$HOME/installer-ran"'
      activate ${agyEntry}
      offline
      test ! -e "$HOME/curl-args"
      test ! -e "$HOME/installer-ran"
      nothingDeferred
      noWarn

      echo "agy: a foreign ELF re-executes itself without /run/current-system"
      fresh agy-launcher
      mkdir -p "$HOME/${builtins.dirOf agyLauncher}"
      cp ${agyHome.file.${agyLauncher}.source} "$HOME/${agyLauncher}"
      cp ${pkgs.bash}/bin/bash "$HOME/.local/bin/agy"
      chmod u+wx "$HOME/.local/bin/agy" "$HOME/${agyLauncher}"
      ${pkgs.patchelf}/bin/patchelf --set-interpreter ${sys.programs.nix-ld.package}/libexec/nix-ld "$HOME/.local/bin/agy"
      NIX_LD=/missing NIX_LD_x86_64_linux=/missing NIX_LD_LIBRARY_PATH=/extra \
        "$HOME/${agyLauncher}" -ec '
          test "$NIX_LD" = "${pkgs.stdenv.cc.bintools.dynamicLinker}"
          test "$NIX_LD_LIBRARY_PATH" = /extra
          test "$1" = "two words"
          exec /proc/self/exe -c "exit 0"
        ' agy "two words"

      echo "agy: an installer that exits 0 and installs nothing is deferred"
      fresh agy-noop
      fetches 'echo "Notice: nothing to do"'
      activate ${agyEntry}
      offline
      test ! -e "$HOME/.local/bin/agy"
      deferred "agy not installed: its installer left no executable"
      noWarn

      # The real installer exits 0 at once when any file is at its path.
      echo "agy: a file there that is not executable counts as missing, and is left for the operator"
      fresh agy-stub
      printf 'cut short' > "$HOME/.local/bin/agy"
      fetches '[ -f "$HOME/.local/bin/agy" ] && exit 0' 'exit 3'
      activate ${agyEntry}
      offline
      test "$(cat "$HOME/.local/bin/agy")" = "cut short"
      deferred "agy not installed: ~/.local/bin/agy is there but not executable"
      noWarn

      echo "agy: an installer stopped by its time limit is deferred, and the binary it cut is removed"
      fresh agy-stalled
      fetches 'exit 0'
      timeout() {
        printf '%s\n' "$@" > "$HOME/timeout-args"
        printf 'cut' > "$HOME/.local/bin/agy" && chmod +x "$HOME/.local/bin/agy"
        return 124
      }
      export -f timeout
      activate ${agyEntry}
      unset -f timeout
      offline
      test ! -e "$HOME/.local/bin/agy"
      grep -qx bash "$HOME/timeout-args"
      deferred "agy not installed: its installer failed or ran past"
      noWarn

      echo "agy: no work file for the installer is deferred, not an aborted activation"
      fresh agy-no-tmp
      mktemp() { return 1; }
      export -f mktemp
      activate ${agyEntry}
      unset -f mktemp
      deferred "agy not installed: no work file"
      noWarn

      touch $out
    '';

  # Both backup units must keep the escape hatch in both sections. Forced on,
  # or the units would not render and the check would pass vacuously. The state
  # sync also stands without the daily pass, its SessionEnd push follows it
  # (written while it is scheduled, absent while it is not), and the session
  # autosave is on by default with neither.
  state-sync-decouple =
    let
      forced = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab = {
              backupAutostart = nixpkgs.lib.mkForce true;
              stateRoot = nixpkgs.lib.mkForce "/tmp/flakelab-check-state";
              stateSyncInterval = nixpkgs.lib.mkForce "30min";
            };
          }
        ];
      };
      hm = forced.config.home-manager.users.${forced.config.flakelab.username};
      units = hm.systemd.user.services;
      syncOnly = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab = {
              backupAutostart = nixpkgs.lib.mkForce false;
              stateRoot = nixpkgs.lib.mkForce "/tmp/flakelab-check-state";
              stateSyncInterval = nixpkgs.lib.mkForce "5min";
            };
          }
        ];
      };
      hmSync = syncOnly.config.home-manager.users.${syncOnly.config.flakelab.username};
      plain = self.nixosConfigurations.default.config;
      hmPlain = plain.home-manager.users.${plain.flakelab.username};
      # Both halves: the command handed to jq, and the fragment that writes it.
      pushes =
        h:
        let
          inherit (h.home.activation.claudeSettings) data;
        in
        nixpkgs.lib.hasInfix "--no-block flakelab-state-sync.service" data
        && nixpkgs.lib.hasInfix "command: $push" data;
    in
    assert units.flakelab-backup.Unit."X-RestartIfChanged" == false;
    assert units.flakelab-backup.Service."X-RestartIfChanged" == false;
    assert units.flakelab-state-sync.Unit."X-RestartIfChanged" == false;
    assert units.flakelab-state-sync.Service."X-RestartIfChanged" == false;
    assert units.flakelab-state-sync.Service.Type == "oneshot";
    assert hm.systemd.user.timers.flakelab-state-sync.Timer.OnUnitActiveSec == "30min";
    assert hmSync.systemd.user.services ? flakelab-state-sync;
    assert !(hmSync.systemd.user.services ? flakelab-backup);
    assert !(hmSync.systemd.user.timers ? flakelab-backup);
    assert hmSync.systemd.user.timers.flakelab-state-sync.Timer.OnUnitActiveSec == "5min";
    assert pushes hmSync;
    assert !(pushes hmPlain);
    assert
      hmPlain.systemd.user.services.flakelab-sessions-autosave.Service."X-RestartIfChanged" == false;
    assert hmPlain.systemd.user.timers.flakelab-sessions-autosave.Timer.OnUnitActiveSec == "5min";
    pkgs.runCommandLocal "flakelab-check-state-sync-decouple" { } "touch $out";

  # The state root under Syncthing: stateRoot is the one folder, shared with the
  # hub under the password file, which a oneshot writes before syncthing-init reads it.
  state-syncthing =
    let
      box = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab = {
              stateRoot = nixpkgs.lib.mkForce "/home/check/flakelab-state";
              sopsSecretsFile = nixpkgs.lib.mkForce ./secrets.nix;
              stateSyncthing = {
                hubDeviceId = "AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG-HHHHHHH";
                hubName = "hub";
                passwordEnvKey = "CHECK_STATE_PASSWORD";
              };
            };
          }
        ];
      };
      # configDir on a backup-excluded disk: made for the user, and waited for.
      offHome = box.extendModules {
        modules = [ { flakelab.stateSyncthing.configDir = "/var/lib/check-secrets/syncthing"; } ];
      };
      # The fixture keeps no transcripts (the default); this one does.
      transcripts = box.extendModules {
        modules = [ { flakelab.stateTranscripts = true; } ];
      };
      # A trusted second device beside the encrypted hub: it takes the folder in plaintext.
      trusted = box.extendModules {
        modules = [
          {
            flakelab.stateSyncthing.trustedHub = {
              name = "hub2";
              deviceId = "HHHHHHH-GGGGGGG-FFFFFFF-EEEEEEE-DDDDDDD-CCCCCCC-BBBBBBB-AAAAAAA";
              addresses = [
                "tcp://hub2.example:22000"
                "dynamic"
              ];
            };
          }
        ];
      };
      trustedFolder = trusted.config.services.syncthing.settings.folders.flakelab-state;
      # A trusted device under the hub's name or ID would mix into the encrypted hub's entry.
      clash = trusted.extendModules {
        modules = [ { flakelab.stateSyncthing.trustedHub.name = nixpkgs.lib.mkForce "hub"; } ];
      };
      clashId = trusted.extendModules {
        modules = [
          {
            flakelab.stateSyncthing.trustedHub.deviceId = nixpkgs.lib.mkForce box.config.flakelab.stateSyncthing.hubDeviceId;
          }
        ];
      };
      refused =
        sys:
        nixpkgs.lib.any (
          a: !a.assertion && nixpkgs.lib.hasInfix "trustedHub" a.message
        ) sys.config.assertions;
      inherit (box.config.services) syncthing;
      folder = syncthing.settings.folders.flakelab-state;
      pw = box.config.systemd.services.flakelab-syncthing-password;
      plain = self.nixosConfigurations.default.config;
      initScript = sys: "${sys.config.systemd.services.syncthing-init.serviceConfig.ExecStart}";
    in
    assert syncthing.enable;
    assert syncthing.user == plain.flakelab.username;
    assert syncthing.guiAddress == "127.0.0.1:8384";
    assert folder.path == "/home/check/flakelab-state";
    assert
      (builtins.head folder.devices).encryptionPasswordFile
      == "/run/flakelab-syncthing/flakelab-state.password";
    assert builtins.elem "syncthing-init.service" pw.requiredBy;
    assert builtins.elem "syncthing-init.service" pw.before;
    assert nixpkgs.lib.hasInfix "flakelab-syncthing-password-read /run/secrets/flakelab-env" pw.script;
    assert !plain.services.syncthing.enable;
    assert
      syncthing.configDir
      == "${box.config.users.users.${plain.flakelab.username}.home}/.config/syncthing";
    assert offHome.config.services.syncthing.configDir == "/var/lib/check-secrets/syncthing";
    assert
      offHome.config.services.syncthing.databaseDir
      == "${box.config.users.users.${plain.flakelab.username}.home}/.local/state/syncthing";
    assert builtins.elem "d /var/lib/check-secrets/syncthing 0700 ${plain.flakelab.username} users -"
      offHome.config.systemd.tmpfiles.rules;
    assert builtins.elem "/var/lib/check-secrets/syncthing"
      offHome.config.systemd.services.syncthing.unitConfig.RequiresMountsFor;
    assert !box.config.flakelab.stateTranscripts;
    assert transcripts.config.services.syncthing.settings.folders.flakelab-state.ignorePatterns == [ ];
    # Unset, the hub is the only device; set, the trusted one joins without the password.
    assert builtins.attrNames syncthing.settings.devices == [ "hub" ];
    assert builtins.length folder.devices == 1;
    assert
      builtins.attrNames trusted.config.services.syncthing.settings.devices == [
        "hub"
        "hub2"
      ];
    assert
      trusted.config.services.syncthing.settings.devices.hub2.addresses == [
        "tcp://hub2.example:22000"
        "dynamic"
      ];
    assert
      map (d: d.name or d) trustedFolder.devices == [
        "hub"
        "hub2"
      ];
    # A bare device name: an attrset entry would get the submodule's
    # encryptionPasswordFile = null, which syncthing-init cannot render.
    assert builtins.isString (builtins.elemAt trustedFolder.devices 1);
    assert
      (builtins.head trustedFolder.devices).encryptionPasswordFile
      == "/run/flakelab-syncthing/flakelab-state.password";
    assert !(refused trusted);
    assert refused clash;
    assert refused clashId;
    # The reader the unit runs, against a render shaped like sops writes it:
    # CRLF endings, a key that is a prefix of the wanted one, two definitions.
    # Then the ignore list each syncthing-init posts, through a real Syncthing
    # over a state root laid out as the sync writes it.
    pkgs.runCommandLocal "flakelab-check-state-syncthing"
      {
        inherit (pw) script;
        passAsFile = [ "script" ];
        nativeBuildInputs = [
          pkgs.syncthing
          pkgs.curl
          pkgs.jq
        ];
        initOff = initScript box;
        initOn = initScript transcripts;
        initTrusted = initScript trusted;
      }
      ''
        reader="$(grep -o '/nix/store/[^ ]*-flakelab-syncthing-password-read' "$scriptPath" | head -n 1)"
        printf 'OTHER=x\r\nCHECK_STATE_PASSWORD_OLD=stale\r\nCHECK_STATE_PASSWORD=first=value\r\nCHECK_STATE_PASSWORD=second\r\n' > render
        test "$("$reader" render)" = 'first=value'
        printf 'OTHER=x\n' > empty
        test -z "$("$reader" empty)"

        posted() { sed -n "s|^curl -d '\(.*\)' -X POST .*/rest/db/ignores?folder=flakelab-state\$|\1|p" "$1"; }
        off="$(posted "$initOff")"
        on="$(posted "$initOn")"
        test -n "$off"
        test "$on" = '{"ignore":[]}'

        # The folder syncthing-init posts with trustedHub: the hub's entry carries the
        # password file, which jq swaps for the password; the trusted device's is its
        # ID alone, so Syncthing shares the folder with it in plaintext.
        folder="$(grep -o '/nix/store/[^ ]*-dirs-flakelab-state-conf-pre-secrets.json' "$initTrusted" | head -n 1)"
        test "$(jq -c '[.devices[] | keys]' "$folder")" = '[["deviceId","encryptionPasswordFile","name"],["deviceId"]]'
        test "$(jq -r '.devices[1].deviceId' "$folder")" = HHHHHHH-GGGGGGG-FFFFFFF-EEEEEEE-DDDDDDD-CCCCCCC-BBBBBBB-AAAAAAA

        root="$TMPDIR/root" slug=-home-check-git-x sid=0b5c2a4e-1d2f-4a3b-9c8d-7e6f5a4b3c2d
        kept=(
          shell/.zsh_history_merged
          "claude/projects/$slug/memory/MEMORY.md"
          "claude/projects/$slug/memory-tombstones/gone.md"
          claude/sessions/check.json
          codex/memories/MEMORY.md
          .flakelab-state-gate/decisions.jsonl
          .flakelab-state-manifests/check
        )
        dropped=(
          "claude/projects/$slug/$sid.jsonl"
          "claude/projects/$slug/$sid.sync-conflict-20261031-131000-ABCDEFG.jsonl"
          "claude/projects/$slug/$sid/subagents/agent-a1.jsonl"
          "claude/projects/$slug/$sid/subagents/agent-a1.meta.json"
          "claude/projects/$slug/$sid/tool-results/toolu_01.txt"
          "claude/diverged/$slug/$sid.jsonl"
          "codex/sessions/2026/10/31/rollout-$sid.jsonl"
          "codex/diverged/2026/10/31/rollout-$sid.jsonl"
          "agy/conversations/$sid.jsonl"
          "agy/diverged/$sid.20261031T131000-check.jsonl"
        )
        for f in "''${kept[@]}" "''${dropped[@]}"; do
          mkdir -p "$root/''${f%/*}"
          echo x > "$root/$f"
        done

        export HOME="$TMPDIR/home" STNODEFAULTFOLDER=1 STNOUPGRADE=1
        syncthing generate --home="$HOME" --no-port-probing > /dev/null
        sed -i -e 's|<listenAddress>default</listenAddress>|<listenAddress>tcp://127.0.0.1:0</listenAddress>|' \
          -e 's|Enabled>true</|Enabled>false</|' "$HOME/config.xml"
        key="$(sed -n 's|.*<apikey>\(.*\)</apikey>.*|\1|p' "$HOME/config.xml")"
        sock="$TMPDIR/gui.sock"
        api() { curl -fsS --unix-socket "$sock" -H "X-API-Key: $key" "$@"; }
        # The files in the folder's index against the expected list; a diff on a miss.
        indexed() {
          diff -u <(printf '%s\n' "$@" | sort) <(api "http://st/rest/db/browse?folder=s&levels=20" \
            | jq -r 'def w(p): .[] | (p + .name) as $n | if .children then .children | w($n + "/") else $n end; w("")' \
            | sort)
        }
        (
          syncthing serve --home="$HOME" --no-browser --no-restart --gui-address="unix://$sock" > syncthing.log 2>&1 &
          pid=$!
          trap 'rc=$?; kill $pid; wait $pid || true; [ $rc = 0 ] || cat syncthing.log' EXIT
          for _ in $(seq 300); do api http://st/rest/noauth/health > /dev/null 2>&1 && break; sleep 0.1; done
          # Paused until its ignores are in, so the first scan already applies them.
          api -X POST -d "{\"id\":\"s\",\"path\":\"$root\",\"paused\":true,\"fsWatcherEnabled\":false}" http://st/rest/config/folders
          api -X POST -d "$off" "http://st/rest/db/ignores?folder=s" > /dev/null
          api -X PATCH -d '{"paused":false}' http://st/rest/config/folders/s
          for _ in $(seq 300); do api -X POST "http://st/rest/db/scan?folder=s" 2> /dev/null && break; sleep 0.1; done
          # Transcripts off: the transcript trees are not in the index; memory,
          # history, decisions and manifests are.
          indexed "''${kept[@]}"
          # Back on: the empty list deletes .stignore and the trees come back.
          api -X POST -d "$on" "http://st/rest/db/ignores?folder=s" > /dev/null
          test ! -e "$root/.stignore"
          api -X POST "http://st/rest/db/scan?folder=s"
          indexed "''${kept[@]}" "''${dropped[@]}"
        )
        touch "$out"
      '';

  # A program's OSC 52 copy inside a nested tmux, the session on a box reached
  # over ssh from another tmux, lands in the outer tmux, which passes it on to
  # its terminal. With the default set-clipboard (external) both drop it.
  tmux-clipboard =
    let
      sys = self.nixosConfigurations.default.config;
      hm = sys.home-manager.users.${sys.flakelab.username};
      conf = hm.xdg.configFile."tmux/tmux.conf".source;
    in
    pkgs.runCommandLocal "flakelab-check-tmux-clipboard" { nativeBuildInputs = [ pkgs.tmux ]; } ''
      export HOME=$TMPDIR TMUX_TMPDIR=$TMPDIR
      inner="sleep 1; printf '\033]52;c;Y29waWVk\a'; sleep 30"
      tmux -L outer -f ${conf} new-session -d -x 120 -y 30 \
        "TERM=tmux-256color tmux -L inner -f ${conf} new-session \"$inner\""
      for _ in $(seq 100); do
        [ "$(tmux -L outer show-buffer 2>/dev/null)" = copied ] && break
        sleep 0.1
      done
      got="$(tmux -L outer show-buffer 2>/dev/null || true)"
      tmux -L inner kill-server 2>/dev/null || true
      tmux -L outer kill-server 2>/dev/null || true
      [ "$got" = copied ] || { echo "the copy never reached the outer tmux (got: '$got')"; exit 1; }
      touch $out
    '';

  # Keys, cleartext secrets and the backup payload live BESIDE the overlay: nix
  # copies the overlay directory whole into the world-readable store on every
  # command it is given, and no .gitignore stops that. The default has to stay
  # outside repoPath, and an overlay that points backupRoot back inside must
  # fail to evaluate rather than quietly undo it.
  payload-outside-overlay =
    let
      sys = self.nixosConfigurations.default;
      cfg = sys.config.flakelab;
      scriptsOf =
        c:
        import ./scripts.nix {
          inherit (sys) pkgs;
          cfg = c;
        };
      inside = root: builtins.tryEval (scriptsOf (cfg // { backupRoot = root; })).nix-backup.drvPath;
    in
    assert !(inside "${cfg.repoPath}/files/config").success;
    assert !(inside cfg.repoPath).success;
    assert (inside "${cfg.repoPath}-elsewhere").success;
    pkgs.runCommandLocal "flakelab-check-payload-outside-overlay" { } ''
      grep -q '^export FLAKELAB_BACKUP_ROOT=${cfg.repoPath}-payload$' \
        ${(scriptsOf cfg).nix-backup}/bin/nix-backup
      touch $out
    '';

  # `flakelab clone` takes no options, and says so: an ignored --help started
  # the whole fetch-and-rebase sweep. Both shapes of the generated script, the
  # one with groups to sweep and the one with nothing configured.
  clone-args =
    let
      sys = self.nixosConfigurations.default;
      cfg = sys.config.flakelab;
      cloneOf =
        c:
        (import ./scripts.nix {
          inherit (sys) pkgs;
          cfg = c;
        }).nix-clone-repos;
      withWork = cloneOf (cfg // { gitlabGroups = [ "example/group" ]; });
      withGithub = cloneOf (
        cfg
        // {
          cloneGithub = true;
          githubOwners = [ "example-owner" ];
        }
      );
      githubOff = cloneOf (cfg // { githubOwners = [ "example-owner" ]; });
      noWork = cloneOf (
        cfg
        // {
          gitlabGroups = [ ];
          repos = [ ];
        }
      );
      withSops = cloneOf (
        cfg
        // {
          gitlabGroups = [ "example/group" ];
          sopsSecretsFile = ../statix.toml;
        }
      );
    in
    pkgs.runCommandLocal "flakelab-check-clone-args" { } ''
      for s in ${withWork}/bin/nix-clone-repos ${withGithub}/bin/nix-clone-repos ${githubOff}/bin/nix-clone-repos ${noWork}/bin/nix-clone-repos; do
        "$s" --help > out
        grep -q '^Usage: flakelab clone$' out
        rc=0
        "$s" --dry-run 2> err || rc=$?
        test "$rc" = 2
        grep -q "takes no arguments (got '--dry-run')" err
      done
      grep -q 'gh-repos --owner example-owner' ${withGithub}/bin/nix-clone-repos
      ! grep -q 'gh-repos' ${githubOff}/bin/nix-clone-repos
      # Groups and no token: exit 3 before any listing, naming where the token goes.
      mkdir -p home/.ssh
      touch home/.ssh/${builtins.head cfg.sshKeys}
      rc=0
      env -u GITLAB_TOKEN HOME="$PWD/home" ${withWork}/bin/nix-clone-repos 2> err || rc=$?
      test "$rc" = 3
      grep -q 'GITLAB_TOKEN is not set' err
      grep -q 'Add it to ~/.config/flakelab/secrets.env' err
      grep -q 'Add it to the sops secrets file' ${withSops}/bin/nix-clone-repos
      touch $out
    '';

  # The launcher is separate from the installer's self-updating binary, only
  # enabled with both tools. It wins over npm and the native install on PATH.
  claude-start-launcher =
    let
      inherit (nixpkgs) lib;
      ext =
        attrs: self.nixosConfigurations.default.extendModules { modules = [ { flakelab = attrs; } ]; };
      hmOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      hm = hmOf self.nixosConfigurations.default;
      noClaude = hmOf (ext {
        installClaude = false;
      });
      noTycswap = hmOf (ext {
        installTycswap = false;
      });
      # The launcher without tycswap: the print questions alone render it.
      questionsOnly = hmOf (ext {
        installTycswap = false;
        questions.enable = true;
        questions.nativeDialogs = true;
      });
      asking = hmOf (ext {
        questions.enable = true;
      });
      key = ".local/share/flakelab/claude/bin/claude";
      dir = "$HOME/.local/share/flakelab/claude/bin";
      tycswapDir = "$HOME/.local/share/flakelab/tycswap/bin";
      launcher = hm.home.file.${key};
    in
    assert launcher.executable;
    assert !(hm.home.file ? ".local/bin/claude");
    assert !(noClaude.home.file ? ${key});
    assert !(noTycswap.home.file ? ${key});
    assert builtins.head hm.home.sessionPath == dir;
    assert !(lib.elem dir noClaude.home.sessionPath);
    assert !(lib.elem dir noTycswap.home.sessionPath);
    assert !(lib.hasInfix dir noClaude.programs.zsh.envExtra);
    assert !(lib.hasInfix dir noTycswap.programs.zsh.envExtra);
    assert !(lib.hasInfix tycswapDir noTycswap.programs.zsh.envExtra);
    assert lib.hasInfix "claude-model-prompt.zsh" hm.programs.zsh.initContent;
    assert !(lib.hasInfix "claude-model-prompt.zsh" noClaude.programs.zsh.initContent);
    assert !(lib.hasInfix "claude-model-prompt.zsh" noTycswap.programs.zsh.initContent);
    pkgs.runCommandLocal "flakelab-check-claude-start-launcher"
      {
        nativeBuildInputs = [
          pkgs.zsh
          pkgs.python3
        ];
      }
      ''
        export HOME="$TMPDIR/home"
        mkdir -p "$HOME/${builtins.dirOf key}" "$HOME/.local/bin" "$HOME/.npm-global/bin"
        cp ${launcher.source} "$HOME/${key}"
        chmod +x "$HOME/${key}"
        touch "$HOME/.local/bin/claude" "$HOME/.npm-global/bin/claude"
        chmod +x "$HOME/.local/bin/claude" "$HOME/.npm-global/bin/claude"
        printf '%s' ${lib.escapeShellArg hm.programs.zsh.envExtra} > zshenv
        got=$(PATH="$HOME/.local/bin:$PATH" zsh -fc '. ./zshenv; command -v claude')
        test "$got" = "$HOME/${key}"
        # A zsh in a session from before an update inherits an older tycswap first.
        mkdir -p older "${tycswapDir}"
        ln -s ${lib.getExe tycswap} "${tycswapDir}/tycswap"
        touch older/tycswap
        chmod +x older/tycswap
        diff <(printf '%s\n' "${dir}" "${tycswapDir}/tycswap" "$HOME/${key}") \
          <(PATH="$PWD/older:$HOME/.local/bin:$PATH" zsh -fc '. ./zshenv; print -r -- $path[1]; command -v tycswap claude')
        printf '%s' ${lib.escapeShellArg noTycswap.programs.zsh.envExtra} > zshenv
        test "$(PATH="$PWD/older:$PATH" zsh -fc '. ./zshenv; command -v tycswap')" = "$PWD/older/tycswap"
        # Such a session's TYCSWAP_PLACEMENT_BROKER names an earlier question helper too.
        entry="$HOME/.local/share/flakelab/questions/bin/flakelab-questions"
        earlier=/nix/store/${lib.fixedWidthString 32 "0" ""}-flakelab-questions/bin/flakelab-questions
        # broker <expected> [<inherited value>]: what a zsh has after ./zshenv, and hands to its children.
        broker() {
          diff <(printf '%s\n' "$1") \
            <(env "''${@:2}" zsh -fc '. ./zshenv; python3 -c "import os; print(os.environ.get(\"TYCSWAP_PLACEMENT_BROKER\", \"none\"))"')
        }
        printf '%s' ${lib.escapeShellArg asking.programs.zsh.envExtra} > zshenv
        broker "$entry" TYCSWAP_PLACEMENT_BROKER="$earlier"
        for own in "$entry" /fixture/questions "" "/fixture$earlier" "$earlier-own"; do
          broker "$own" TYCSWAP_PLACEMENT_BROKER="$own"
        done
        broker none
        # Without the questions, and without tycswap, no value is changed.
        for zshenv in ${lib.escapeShellArg hm.programs.zsh.envExtra} ${lib.escapeShellArg questionsOnly.programs.zsh.envExtra}; do
          printf '%s' "$zshenv" > zshenv
          if grep -E 'PLACEMENT|placement|flakelab-questions' zshenv; then exit 1; fi
          broker "$earlier" TYCSWAP_PLACEMENT_BROKER="$earlier"
        done
        grep -q '^# tycswap-start-launcher$' "$got"
        test "$(head -n1 "$got")" = '#!${pkgs.bash}/bin/bash'
        grep -q '${pkgs.coreutils}/bin/realpath' "$got"
        grep -qxF '  exec "${lib.getExe tycswap}" start -- "$@"' "$got"
        grep -qxF 'if [[ -n "" ]]; then' ${questionsOnly.home.file.${key}.source}
        if grep -q '/bin/tycswap' ${questionsOnly.home.file.${key}.source}; then exit 1; fi
        export FLAKELAB_TEST_TYCSWAP=${lib.getExe tycswap}
        FLAKELAB_TEST_CLAUDE_LAUNCHER="$got" python3 ${self}/files/scripts/lib/test-claude-start.py \
          ClaudeStartTests.test_another_tycswap_first_on_path_is_not_run \
          ClaudeStartTests.test_no_tycswap_on_path_starts_through_the_installed_one \
          PickerTests.test_next_start_is_read_and_a_choice_started_with_the_installed_tycswap \
          PickerTests.test_one_key_or_enter_selects_once_and_rereads_the_configured_model \
          PickerTests.test_resume_asks_and_hands_the_choice_to_tycswap_start
        touch "$out"
      '';

  # The PATH `flakelab sessions` gives a window and the tmux server it starts: the pinned
  # tools in their order, tycswap through the folder under the home, then the caller's.
  # The real wrapper starts a real window on a server of its own; the stand-in Claude
  # says what it resolves there, and again once the folder's link names a newer tycswap.
  sessions-tycswap-path =
    let
      inherit (nixpkgs) lib;
      ext = module: self.nixosConfigurations.default.extendModules { modules = [ module ]; };
      fake =
        version:
        pkgs.writeShellScriptBin "tycswap" ''
          echo "tycswap ${version}"
        '';
      noTycswap = ext { flakelab.installTycswap = false; };
      newer = ext { nixpkgs.overlays = lib.mkAfter [ (_final: _prev: { tycswap = fake "99.0.0"; }) ]; };
      filesOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username}.home.file;
      sessionsOf =
        sys:
        (import ./scripts.nix {
          inherit (sys) pkgs;
          cfg = sys.config.flakelab;
        }).claude-sessions;
      key = ".local/share/flakelab/tycswap/bin/tycswap";
      pinned = lib.makeBinPath [
        pkgs.zsh
        pkgs.coreutils
        pkgs.procps
        pkgs.gnugrep
        pkgs.gawk
        pkgs.jq
        pkgs.tmux
        pkgs.python3
        pkgs.git
      ];
    in
    assert (filesOf self.nixosConfigurations.default).${key}.source == lib.getExe tycswap;
    assert !(filesOf noTycswap ? ${key});
    pkgs.runCommandLocal "flakelab-check-sessions-tycswap-path" { nativeBuildInputs = [ pkgs.tmux ]; }
      ''
        export HOME="$TMPDIR/home"
        claude="$HOME/.local/share/flakelab/claude/bin/claude"
        mkdir -p "$HOME/${builtins.dirOf key}" "$(dirname "$claude")"
        ln -s ${(filesOf self.nixosConfigurations.default).${key}.source} "$HOME/${key}"
        cat > "$claude" <<'EOF'
        #!${pkgs.runtimeShell}
        { printf '%s\n' "$PATH"; command -v tycswap && tycswap --version; } > start.part
        mv start.part start
        until [ -e updated ]; do sleep 0.1; done
        tycswap --version > after.part
        mv after.part after
        EOF
        chmod +x "$claude"
        trap 'for dir in "$TMPDIR"/*/tmux-*; do tmux -S "$dir/default" kill-server 2>/dev/null || true; done' EXIT

        # window <name> <sessions wrapper> <caller's PATH>: a window, on the tmux server of that name.
        window() {
          mkdir -p "$TMPDIR/$1"
          env -i HOME="$HOME" LC_ALL=C.UTF-8 SHELL=${pkgs.runtimeShell} TMUX_TMPDIR="$TMPDIR/$1" PATH="$3" \
            "$2/bin/claude-sessions" --start claude "$TMPDIR/$1" --detach
          appears "$TMPDIR/$1/start"
          TMUX_TMPDIR="$TMPDIR/$1" tmux show-environment -g PATH > "$TMPDIR/$1/server"
        }
        appears() {
          for _ in $(seq 100); do [ ! -e "$1" ] || return 0; sleep 0.1; done
          echo "no $1 within 10 s" >&2
          return 1
        }
        # gets <name> <PATH> [<tycswap> <version>]: what the window was given; serves <name> <PATH>: and its server.
        gets() { diff <(printf '%s\n' "''${@:2}") "$TMPDIR/$1/start"; }
        serves() { diff <(printf 'PATH=%s\n' "$2") "$TMPDIR/$1/server"; }

        service=${pkgs.coreutils}/bin
        terminal=$HOME/.npm-global/bin:${tycswap}/bin:$service
        older=${fake "0.1.0"}/bin:$service
        launcher="$HOME/.local/share/flakelab/claude/bin:$HOME/.local/bin"
        for caller in service terminal older; do
          window "$caller" ${sessionsOf self.nixosConfigurations.default} "''${!caller}"
          path="${pinned}:$HOME/${builtins.dirOf key}:$launcher:''${!caller}"
          gets "$caller" "$path" "$HOME/${key}" "$(${lib.getExe tycswap} --version)"
          serves "$caller" "$path"
        done
        window none ${sessionsOf noTycswap} "$service"
        gets none "${pinned}:$launcher:$service"
        serves none "${pinned}:$launcher:$service"

        # A further window on a server that runs since before an update.
        mkdir "$TMPDIR/running"
        env -i HOME="$HOME" LC_ALL=C.UTF-8 SHELL=${pkgs.runtimeShell} TMUX_TMPDIR="$TMPDIR/running" PATH="$older" \
          ${lib.getExe pkgs.tmux} new-session -d -s agents
        window running ${sessionsOf self.nixosConfigurations.default} "$service"
        gets running "${pinned}:$HOME/${builtins.dirOf key}:$launcher:$service" \
          "$HOME/${key}" "$(${lib.getExe tycswap} --version)"
        serves running "$older"

        ln -sfn ${(filesOf newer).${key}.source} "$HOME/${key}"
        for caller in service terminal older running; do
          touch "$TMPDIR/$caller/updated"
          appears "$TMPDIR/$caller/after"
          test "$(cat "$TMPDIR/$caller/after")" = "tycswap 99.0.0"
        done
        touch "$TMPDIR/none/updated"
        touch "$out"
      '';

  # The question helper that tycswap asks a start's question through, named by a folder entry
  # that follows updates. The real sessions wrapper opens real windows, where the rendered
  # launcher starts a stand-in tycswap: it says which helper it got, and runs that helper once
  # the entry's link names a newer one.
  sessions-questions-path =
    let
      inherit (nixpkgs) lib;
      fake = pkgs.writeShellScriptBin "tycswap" ''
        printf '%s\n' "''${TYCSWAP_PLACEMENT_BROKER-none}" > start.part
        mv start.part start
        until [ -e updated ]; do sleep 0.1; done
        "$TYCSWAP_PLACEMENT_BROKER" > after.part
        mv after.part after
      '';
      ext =
        attrs:
        self.nixosConfigurations.default.extendModules {
          modules = [
            { flakelab = attrs; }
            { nixpkgs.overlays = lib.mkAfter [ (_final: _prev: { tycswap = fake; }) ]; }
          ];
        };
      on = ext { questions.enable = true; };
      off = ext { questions.enable = false; };
      noTycswap = ext {
        installTycswap = false;
        questions.enable = true;
        questions.nativeDialogs = true;
      };
      hmOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      brokerOf = sys: (hmOf sys).home.sessionVariables.TYCSWAP_PLACEMENT_BROKER or null;
      argsOf = sys: {
        inherit (sys) pkgs;
        cfg = sys.config.flakelab;
      };
      sessionsOf = sys: "${(import ./scripts.nix (argsOf sys)).claude-sessions}/bin/claude-sessions";
      launcherOf = sys: (hmOf sys).home.file.".local/share/flakelab/claude/bin/claude".source;
      helper = (import ./mcp-clients.nix (argsOf on)).servers.flakelab-questions.command;
      newer = pkgs.writeShellScript "flakelab-questions" "echo newer";
      key = ".local/share/flakelab/questions/bin/flakelab-questions";
    in
    assert (hmOf on).home.file.${key}.source == helper;
    assert brokerOf on == "${(hmOf on).home.homeDirectory}/${key}";
    assert lib.all (sys: !((hmOf sys).home.file ? ${key}) && brokerOf sys == null) [
      off
      noTycswap
    ];
    pkgs.runCommandLocal "flakelab-check-sessions-questions-path" { nativeBuildInputs = [ pkgs.tmux ]; }
      ''
        if grep -F '${helper}' ${sessionsOf on} ${launcherOf on}; then exit 1; fi
        if grep -F TYCSWAP_PLACEMENT_BROKER ${sessionsOf off} ${sessionsOf noTycswap}; then exit 1; fi
        if grep -F '${key}' ${launcherOf off} ${launcherOf noTycswap}; then exit 1; fi

        trap 'for dir in "$TMPDIR"/*/tmux-*; do tmux -S "$dir/default" kill-server 2>/dev/null || true; done' EXIT
        # box <name> <launcher>: a home with that launcher, a native Claude and the helper's link.
        box() {
          mkdir -p "$TMPDIR/$1/.local/share/flakelab/claude/bin" "$TMPDIR/$1/.local/bin" "$TMPDIR/$1/${builtins.dirOf key}"
          cp "$2" "$TMPDIR/$1/.local/share/flakelab/claude/bin/claude"
          chmod +x "$TMPDIR/$1/.local/share/flakelab/claude/bin/claude"
          ln -s ${pkgs.coreutils}/bin/true "$TMPDIR/$1/.local/bin/claude"
          ln -s ${helper} "$TMPDIR/$1/${key}"
        }
        appears() {
          for _ in $(seq 100); do [ ! -e "$1" ] || return 0; sleep 0.1; done
          echo "no $1 within 10 s" >&2
          return 1
        }
        # window <name> <box> <sessions wrapper> <expected> [<caller's variable>]
        window() {
          mkdir -p "$TMPDIR/$1"
          env -i HOME="$TMPDIR/$2" LC_ALL=C.UTF-8 SHELL=${pkgs.runtimeShell} TMUX_TMPDIR="$TMPDIR/$1" \
            PATH=${pkgs.coreutils}/bin "''${@:5}" "$3" --start claude "$TMPDIR/$1" --detach
          appears "$TMPDIR/$1/start"
          diff <(printf '%s\n' "$4") "$TMPDIR/$1/start"
        }
        earlier=/nix/store/${lib.fixedWidthString 32 "0" ""}-flakelab-questions/bin/flakelab-questions
        box on ${launcherOf on}
        box off ${launcherOf off}
        entry="$TMPDIR/on/${key}"
        window service on ${sessionsOf on} "$entry"
        window session on ${sessionsOf on} "$entry" TYCSWAP_PLACEMENT_BROKER="$entry"
        window earlier on ${sessionsOf on} "$entry" TYCSWAP_PLACEMENT_BROKER="$earlier"
        window own on ${sessionsOf on} /fixture/questions TYCSWAP_PLACEMENT_BROKER=/fixture/questions
        # A server that already runs without the variable: only the sessions command hands it on.
        mkdir "$TMPDIR/running"
        env -i HOME="$TMPDIR/on" LC_ALL=C.UTF-8 SHELL=${pkgs.runtimeShell} TMUX_TMPDIR="$TMPDIR/running" \
          PATH=${pkgs.coreutils}/bin ${lib.getExe pkgs.tmux} new-session -d -s agents
        window running on ${sessionsOf on} "$entry"
        if TMUX_TMPDIR="$TMPDIR/running" tmux show-environment -g TYCSWAP_PLACEMENT_BROKER; then exit 1; fi
        window none off ${sessionsOf off} none
        window kept off ${sessionsOf off} "$earlier" TYCSWAP_PLACEMENT_BROKER="$earlier"

        ln -sfn ${newer} "$entry"
        for name in service session earlier running; do
          touch "$TMPDIR/$name/updated"
          appears "$TMPDIR/$name/after"
          test "$(cat "$TMPDIR/$name/after")" = newer
        done
        touch "$out"
      '';

  # The dashboard outlives updates: the real wrapper's running server runs the tycswap
  # that the folder's link names, for the account list and for a switch, also once the
  # link names a newer one. Without tycswap installed it runs the package's.
  dashboard-tycswap-path =
    let
      inherit (nixpkgs) lib;
      webOf =
        sys:
        (import ./scripts.nix {
          inherit (sys) pkgs;
          cfg = sys.config.flakelab;
        }).web;
      web = "${webOf self.nixosConfigurations.default}/bin/web";
      noTycswap = self.nixosConfigurations.default.extendModules {
        modules = [ { flakelab.installTycswap = false; } ];
      };
      fake =
        version:
        pkgs.writeShellScript "tycswap" ''
          printf '{"ran":"%s %s"}' ${version} "$*"
        '';
    in
    pkgs.runCommandLocal "flakelab-check-dashboard-tycswap-path"
      {
        nativeBuildInputs = [
          pkgs.curl
          pkgs.jq
        ];
      }
      ''
        grep -qxF 'export FLAKELAB_WEB_TYCSWAP=${lib.getExe tycswap}' ${webOf noTycswap}/bin/web
        if grep -qF '${tycswap}' ${web}; then exit 1; fi
        export HOME="$TMPDIR/home"
        folder="$HOME/.local/share/flakelab/tycswap/bin"
        mkdir -p "$folder"
        ln -s ${fake "1.0.0"} "$folder/tycswap"
        ${web} &
        trap 'kill %1' EXIT
        curl -sS --retry 50 --retry-delay 1 --retry-connrefused http://127.0.0.1:8321/api/health
        api() { curl -sS -H "Authorization: Bearer $(cat "$HOME/.local/state/flakelab/web/token")" "''${@:2}" "http://127.0.0.1:8321/api/$1"; }
        runs() {
          test "$(api state | jq -r .accounts.ran)" = "$1 list --json"
          test "$(api switch -d '{"entry":"2"}' | jq -r '.call.stdout | fromjson.ran')" = "$1 switch 2"
        }
        runs 1.0.0
        ln -sfn ${fake "2.0.0"} "$folder/tycswap"
        runs 2.0.0
        touch "$out"
      '';

  # `flakelab doctor` through the real command and the rendered .zshenv, which puts the
  # tycswap folder on the router's PATH: the installed tycswap is checked, and the one the
  # caller's PATH names is told apart from it.
  doctor-tycswap-path =
    let
      inherit (nixpkgs) lib;
      sys = self.nixosConfigurations.default;
      hm = sys.config.home-manager.users.${sys.config.flakelab.username};
      cli =
        (import ./cli.nix {
          inherit (sys) pkgs;
          cfg = sys.config.flakelab;
        }).flakelab;
      key = ".local/share/flakelab/tycswap/bin/tycswap";
      fake =
        name:
        pkgs.writeShellScriptBin name ''
          echo "${name} 0.1.0"
        '';
    in
    pkgs.runCommandLocal "flakelab-check-doctor-tycswap-path" { } ''
      export HOME="$TMPDIR/home"
      mkdir -p "$HOME/${builtins.dirOf key}"
      ln -s ${hm.home.file.${key}.source} "$HOME/${key}"
      printf '%s' ${lib.escapeShellArg hm.programs.zsh.envExtra} > "$HOME/.zshenv"
      version="[ OK ] $(${lib.getExe tycswap} --version)"
      warning="[WARN] this shell's tycswap is not the installed one:"
      # doctor <name> <folder on the caller's PATH>: the Switcher section, in the file <name>.
      doctor() {
        env -i HOME="$HOME" PATH="$2:${pkgs.coreutils}/bin" ${cli}/bin/flakelab doctor > "$1.all" 2>&1 < /dev/null || true
        awk '/^==> /{on = $0 == "==> Switcher"} on' "$1.all" > "$1"
      }
      doctor older ${fake "tycswap"}/bin &
      doctor oldname ${fake "cswap"}/bin &
      doctor folder "$HOME/${builtins.dirOf key}" &
      doctor profile ${tycswap}/bin &
      doctor none ${pkgs.coreutils}/bin &
      wait
      head -n 20 older oldname folder profile none
      for case in older oldname folder profile; do grep -qF "$version" "$case"; done
      grep -qF "$warning tycswap 0.1.0 (${fake "tycswap"}/bin/tycswap)" older
      grep -qF "$warning cswap 0.1.0 (${fake "cswap"}/bin/cswap)" oldname
      if grep -F "$warning" folder profile; then exit 1; fi
      grep -qF '[FAIL] tycswap not on PATH' none
      touch "$out"
    '';

  # The auto-switch timer is tycswap's `tycswap auto --once` on a user timer,
  # present only when an interval is set and the binary is installed; the
  # quota hook follows the same switch. The global compinit stays off
  # (oh-my-zsh runs one).
  tycswap-timer =
    let
      inherit (nixpkgs) lib;
      ext =
        attrs: self.nixosConfigurations.default.extendModules { modules = [ { flakelab = attrs; } ]; };
      hmOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      timersOf = sys: (hmOf sys).systemd.user.timers;
      settingsOf = sys: (hmOf sys).home.activation.claudeSettings.data;
      doctorOf =
        sys:
        (import ./scripts.nix {
          inherit (sys) pkgs;
          cfg = sys.config.flakelab;
        }).nix-doctor;
      on = ext { tycswapAutoSwitchInterval = "5min"; };
      bad = ext {
        installTycswap = false;
        tycswapAutoSwitchInterval = "2min";
      };
      app = ext { tycswapAppPort = 7337; };
      managedApp = ext {
        tycswapAppPort = 7337;
        tycswapAutoSwitchInterval = "2min";
      };
      badApp = ext {
        installTycswap = false;
        tycswapAppPort = 7337;
      };
      # A statusline is rendered only with a statusbar plugin; this system has one.
      statusline = ext {
        claudePluginMarketplaces = [
          {
            name = "tools";
            url = "https://example.invalid/tools.git";
          }
        ];
        claudePlugins = [ "statusbar@tools" ];
      };
    in
    assert
      !(builtins.hasAttr "flakelab-tycswap-autoswitch" (timersOf self.nixosConfigurations.default));
    assert (timersOf on).flakelab-tycswap-autoswitch.Timer.OnUnitActiveSec == "5min";
    assert
      builtins.match ".*/bin/(cswap|tycswap) auto --once --json" (
        lib.concatStringsSep " " (
          lib.toList (hmOf on).systemd.user.services.flakelab-tycswap-autoswitch.Service.ExecStart
        )
      ) != null;
    # After every tick the parked-session waker runs, its failure never failing the tick.
    assert
      builtins.match "-.*/bin/claude-wake-parked" (
        lib.concatStringsSep " " (
          lib.toList (hmOf on).systemd.user.services.flakelab-tycswap-autoswitch.Service.ExecStartPost
        )
      ) != null;
    assert lib.any (a: !a.assertion && lib.hasInfix "tycswapAutoSwitchInterval" a.message)
      (hmOf bad).assertions;
    # The headless app for the Windows tray: absent by default, on the named
    # port when set, restarted by the activation (no X-RestartIfChanged).
    assert
      !(builtins.hasAttr "flakelab-tycswap-app" (hmOf self.nixosConfigurations.default)
      .systemd.user.services);
    assert
      builtins.match ".*/bin/tycswap app --headless --port 7337 --no-update-check" (
        lib.concatStringsSep " " (
          lib.toList (hmOf app).systemd.user.services.flakelab-tycswap-app.Service.ExecStart
        )
      ) != null;
    assert !((hmOf app).systemd.user.services.flakelab-tycswap-app.Service ? "X-RestartIfChanged");
    assert (hmOf app).systemd.user.services.flakelab-tycswap-app.Service.Environment == [ ];
    assert builtins.elem "TYCSWAP_AUTO_MANAGED_BY=flakelab-tycswap-autoswitch.timer"
      (hmOf managedApp).systemd.user.services.flakelab-tycswap-app.Service.Environment;
    assert lib.any (a: !a.assertion && lib.hasInfix "tycswapAppPort" a.message)
      (hmOf badApp).assertions;
    # tycswap's own log is followed into the journal wherever tycswap is installed.
    assert
      (hmOf self.nixosConfigurations.default).systemd.user.services.flakelab-tycswap-log.Service.Restart
      == "always";
    assert !(builtins.hasAttr "flakelab-tycswap-log" (hmOf bad).systemd.user.services);
    # The timer schedules, the user decides: the activation seeds "on" only with the timer.
    assert lib.hasInfix "auto on --if-unset" (hmOf on).home.activation.tycswapAutoDefault.data;
    assert
      !(builtins.hasAttr "tycswapAutoDefault" (hmOf self.nixosConfigurations.default).home.activation);
    assert lib.hasInfix "--arg tycswapHook" (settingsOf on);
    assert !(lib.hasInfix "--arg tycswapHook" (settingsOf self.nixosConfigurations.default));
    assert lib.hasInfix "-accounts/bin/accounts auto " (settingsOf on);
    # A started session reports to tycswap wherever tycswap is installed.
    assert lib.hasInfix "/bin/tycswap start --started" (settingsOf self.nixosConfigurations.default);
    assert !(lib.hasInfix "--arg tycswapStarted" (settingsOf bad));
    # The statusline is the selection writer's script on every backend; the
    # claude-settings check reads that it runs the plugin.
    assert lib.hasInfix "--arg statusline /nix/store/" (settingsOf statusline);
    assert lib.hasInfix "-flakelab-claude-statusline " (settingsOf statusline);
    assert !self.nixosConfigurations.default.config.programs.zsh.enableGlobalCompInit;
    pkgs.runCommandLocal "flakelab-check-tycswap-timer" { } ''
      follower=${lib.concatStringsSep " " (lib.toList (hmOf self.nixosConfigurations.default).systemd.user.services.flakelab-tycswap-log.Service.ExecStart)}
      grep -q '/bin/tail -F -n 0 "$HOME/.local/share/tycswap/tycswap.log" |' "$follower"
      levels=$(grep -o '/nix/store/[^ ]*-flakelab-tycswap-log-levels' "$follower")
      got=$(printf '%s\n' '2026-01-01 00:00:00,000 - INFO - Switched from account 1 to 2' \
        '2026-01-01 00:00:01,000 - WARNING - Usage fetch failed for account 2: http-429' \
        '2026-01-01 00:00:02,000 - ERROR - boom' 'a line without a level' | "$levels")
      want=$(printf '%s\n' '<6>2026-01-01 00:00:00,000 - INFO - Switched from account 1 to 2' \
        '<4>2026-01-01 00:00:01,000 - WARNING - Usage fetch failed for account 2: http-429' \
        '<3>2026-01-01 00:00:02,000 - ERROR - boom' '<6>a line without a level')
      test "$got" = "$want"
      grep -q '^export FLAKELAB_TYCSWAP_AUTOSWITCH=false$' ${doctorOf self.nixosConfigurations.default}/bin/nix-doctor
      grep -q '^export FLAKELAB_TYCSWAP_AUTOSWITCH=true$' ${doctorOf on}/bin/nix-doctor
      grep -q '^export FLAKELAB_INSTALL_TYCSWAP=true$' ${doctorOf on}/bin/nix-doctor
      touch $out
    '';

  # tycswap's spend view reads the transcript archive at TYCSWAP_SPEND_ARCHIVE_DIR, the state
  # root: in the app unit, the session variables and .zshenv only with installTycswap, an
  # absolute stateRoot and stateTranscripts. Without them the app and .zshenv drop an
  # inherited value.
  tycswap-spend-archive =
    let
      inherit (nixpkgs) lib;
      ext =
        attrs: self.nixosConfigurations.default.extendModules { modules = [ { flakelab = attrs; } ]; };
      hmOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      appOf = sys: (hmOf sys).systemd.user.services.flakelab-tycswap-app.Service;
      unitOf = sys: (hmOf sys).xdg.configFile."systemd/user/flakelab-tycswap-app.service".source;
      root = "/srv/flakelab state/100% done";
      archive = {
        stateRoot = root;
        stateTranscripts = true;
      };
      entry = ''"TYCSWAP_SPEND_ARCHIVE_DIR=/srv/flakelab state/100%% done"'';
      line = "export TYCSWAP_SPEND_ARCHIVE_DIR=${lib.escapeShellArg root}";
      inShells =
        sys:
        ((hmOf sys).home.sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR or null) == root
        && builtins.elem line (lib.splitString "\n" (hmOf sys).programs.zsh.envExtra);
      inNoShell =
        sys:
        !((hmOf sys).home.sessionVariables ? TYCSWAP_SPEND_ARCHIVE_DIR)
        && !(lib.hasInfix "export TYCSWAP_SPEND_ARCHIVE_DIR" (hmOf sys).programs.zsh.envExtra);
      unsetInApp =
        sys:
        !(lib.any (lib.hasInfix "TYCSWAP_SPEND_ARCHIVE_DIR") (appOf sys).Environment)
        && (appOf sys).UnsetEnvironment == [ "TYCSWAP_SPEND_ARCHIVE_DIR" ];
      named =
        sys:
        lib.any (a: !a.assertion && lib.hasInfix "TYCSWAP_SPEND_ARCHIVE_DIR" a.message)
          (hmOf sys).assertions;
      app = ext (archive // { tycswapAppPort = 7337; });
      managedApp = ext (
        archive
        // {
          tycswapAppPort = 7337;
          tycswapAutoSwitchInterval = "2min";
        }
      );
      shellOnly = ext archive;
      noTycswap = ext (archive // { installTycswap = false; });
      noRoot = ext {
        stateTranscripts = true;
        tycswapAppPort = 7337;
      };
      relativeRoot = ext (
        archive
        // {
          stateRoot = "flakelab-state";
          tycswapAppPort = 7337;
        }
      );
      noTranscripts = ext {
        stateRoot = root;
        tycswapAppPort = 7337;
      };
      overlaySet = ext (archive // { sessionVariables.TYCSWAP_SPEND_ARCHIVE_DIR = "/elsewhere"; });
      # Each policy-off box's envExtra, the text its .zshenv runs, started with an inherited value.
      offShells = {
        inherit
          noTycswap
          noRoot
          relativeRoot
          noTranscripts
          ;
        default = self.nixosConfigurations.default;
      };
    in
    # (a) The app with the timer off and on; the managed-by entry stays.
    assert (appOf app).Environment == [ entry ] && (appOf app).UnsetEnvironment == [ ];
    assert
      (appOf managedApp).Environment == [
        "TYCSWAP_AUTO_MANAGED_BY=flakelab-tycswap-autoswitch.timer"
        entry
      ];
    assert inShells app && inShells managedApp;
    # (b) No app unit, the shells still export it for the CLI.
    assert !((hmOf shellOnly).systemd.user.services ? flakelab-tycswap-app);
    assert inShells shellOnly;
    # (c) to (e): without tycswap, an absolute stateRoot or stateTranscripts, nowhere.
    assert inNoShell noTycswap && !((hmOf noTycswap).systemd.user.services ? flakelab-tycswap-app);
    assert inNoShell noRoot && unsetInApp noRoot;
    assert inNoShell relativeRoot && unsetInApp relativeRoot;
    assert inNoShell noTranscripts && unsetInApp noTranscripts;
    assert inNoShell self.nixosConfigurations.default;
    # (g) The overlay cannot set it; flakelab's own setting passes its assertion.
    assert named overlaySet;
    assert !(named app);
    # (f) The shells and systemd read the escaped value back as the root.
    pkgs.runCommandLocal "flakelab-check-tycswap-spend-archive"
      {
        nativeBuildInputs = [ pkgs.systemd ];
      }
      ''
        printf '%s\n' ${lib.escapeShellArg ((hmOf app).lib.shell.export "TYCSWAP_SPEND_ARCHIVE_DIR" root)} > session.sh
        printf '%s\n' ${lib.escapeShellArg line} > zshenv
        for f in ./session.sh ./zshenv; do
          got=$(env -i ${pkgs.zsh}/bin/zsh -fc '. "$1"; print -r -- "$TYCSWAP_SPEND_ARCHIVE_DIR"' zsh "$f")
          test "$got" = ${lib.escapeShellArg root}
        done
        # A shell started from an old tmux server or parent shell inherits the archive: .zshenv
        # replaces it where the policy is on and drops it where it is off.
        export HOME="$TMPDIR/home"
        inherited() { # <.zshenv text>: the archive a shell carrying a stale one ends up with
          printf '%s' "$1" > inherited.zshenv
          env -i HOME="$HOME" TYCSWAP_SPEND_ARCHIVE_DIR=/stale/archive ${pkgs.zsh}/bin/zsh -fc \
            '. ./inherited.zshenv; print -r -- "''${TYCSWAP_SPEND_ARCHIVE_DIR-unset}"'
        }
        test "$(inherited ${lib.escapeShellArg (hmOf app).programs.zsh.envExtra})" = ${lib.escapeShellArg root}
        ${lib.concatStrings (
          lib.mapAttrsToList (name: sys: ''
            got=$(inherited ${lib.escapeShellArg (hmOf sys).programs.zsh.envExtra})
            if [ "$got" != unset ]; then
              echo "${name}: the policy is off and a new shell passes on the archive $got" >&2
              exit 1
            fi
          '') offShells
        )}
        grep -qxF 'Environment=${entry}' ${unitOf managedApp}
        grep -qxF 'UnsetEnvironment=TYCSWAP_SPEND_ARCHIVE_DIR' ${unitOf noTranscripts}
        # A user manager's verify needs a runtime directory. The same entry unquoted is what
        # systemd would split: its rejection shows the verify ran.
        export XDG_RUNTIME_DIR="$TMPDIR/run"
        mkdir -p "$HOME" "$XDG_RUNTIME_DIR"
        sed 's|^Environment="\(TYCSWAP_SPEND_ARCHIVE_DIR=.*\)"$|Environment=\1|' ${unitOf managedApp} > unquoted.service
        systemd-analyze --user verify --man=no ./unquoted.service > verify.log 2>&1 || true
        grep -q 'Invalid environment assignment' verify.log
        for unit in ${unitOf managedApp} ${unitOf noTranscripts}; do
          systemd-analyze --user verify --man=no "$unit" > verify.log 2>&1 || true
          if grep -i environment verify.log; then
            echo "systemd rejects an environment line of $unit" >&2
            exit 1
          fi
        done
        touch $out
      '';

  # The prompt's git segment is oh-my-zsh's git_prompt_info, which a theme
  # colours: rendered here with the configured one (synchronously; the prompt
  # itself fills it in asynchronously). An overlay's theme still wins.
  zsh-git-prompt =
    let
      hmOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      omz = (hmOf self.nixosConfigurations.default).programs.zsh.oh-my-zsh;
      other = self.nixosConfigurations.default.extendModules {
        modules = [ { home-manager.sharedModules = [ { programs.zsh.oh-my-zsh.theme = "agnoster"; } ]; } ];
      };
    in
    assert (hmOf other).programs.zsh.oh-my-zsh.theme == "agnoster";
    pkgs.runCommandLocal "flakelab-check-zsh-git-prompt"
      {
        nativeBuildInputs = [
          pkgs.zsh
          pkgs.git
        ];
      }
      ''
        export HOME=$TMPDIR
        git init -q -b main "$TMPDIR/repo"
        cd "$TMPDIR/repo"
        got="$(ZSH=${omz.package}/share/oh-my-zsh ZSH_THEME=${omz.theme} zsh -fc '
          DISABLE_AUTO_UPDATE=true ZSH_DISABLE_COMPFIX=true ZSH_CACHE_DIR=$TMPDIR/omz
          zstyle ":omz:alpha:lib:git" async-prompt no
          source $ZSH/oh-my-zsh.sh
          print -rn -- "$(git_prompt_info)"')"
        case "$got" in *'git:('*main*) ;; *) echo "no git segment: '$got'"; exit 1 ;; esac
        case "$got" in *'%{'*) ;; *) echo "the git segment is uncoloured: '$got'"; exit 1 ;; esac
        touch $out
      '';

  # The KUBECONFIG block of the rendered ~/.zshrc, run as written: it extends an
  # existing value instead of replacing it, and never lists a path twice.
  kubeconfig-env =
    let
      sys = self.nixosConfigurations.default.config;
      zshrc = sys.home-manager.users.${sys.flakelab.username}.home.file."./.zshrc".text;
    in
    pkgs.runCommandLocal "flakelab-check-kubeconfig-env" { nativeBuildInputs = [ pkgs.zsh ]; } ''
      set -eu
      printf '%s' ${nixpkgs.lib.escapeShellArg zshrc} > zshrc
      sed -n '/^# Every ~\/.kube\/\*.yaml/,/^}$/p' zshrc > block.zsh
      grep -q 'export KUBECONFIG' block.zsh
      export HOME="$TMPDIR/home"
      mkdir -p "$HOME/.kube"
      : > "$HOME/.kube/a.yaml"; : > "$HOME/.kube/b.yaml"
      k=$HOME/.kube
      expect() {
        if [ "$1" != "$2" ]; then echo "$3: got '$1', want '$2'" >&2; exit 1; fi
      }
      expect "$(env -u KUBECONFIG zsh -fc '. ./block.zsh; print -r -- $KUBECONFIG')" \
        "$k/config:$k/a.yaml:$k/b.yaml" "unset"
      expect "$(KUBECONFIG="/own:$k/a.yaml" zsh -fc '. ./block.zsh; print -r -- $KUBECONFIG')" \
        "/own:$k/a.yaml:$k/b.yaml" "an existing value is kept and extended"
      expect "$(KUBECONFIG= zsh -fc '. ./block.zsh; print -r -- $KUBECONFIG')" \
        "$k/config:$k/a.yaml:$k/b.yaml" "an empty value counts as unset"
      expect "$(env -u KUBECONFIG zsh -fc '. ./block.zsh; print -r -- ''${+f}')" \
        "0" "the loop variable does not leak"
      expect "$(env -u KUBECONFIG zsh -fc '. ./block.zsh; . ./block.zsh; print -r -- $KUBECONFIG')" \
        "$k/config:$k/a.yaml:$k/b.yaml" "a nested shell adds nothing"
      rm "$k"/*.yaml
      expect "$(env -u KUBECONFIG zsh -fc '. ./block.zsh; print -r -- $KUBECONFIG')" \
        "$k/config" "no yaml files"
      touch "$out"
    '';

  # flakelab-prune keeps the release `current` names, absolute or relative, and
  # leaves a package whose link dangles alone. A uv cache it cannot prune fails the
  # unit and names why: the process holding the cache's lock, or a folder it cannot
  # write (root's __pycache__ on GamerTyc, 2026-11-20 to 22, behind `|| true`). Of what
  # Claude Code replaced it takes a trashed skill after a day and a plugin version once
  # no claude process is older than its marker.
  prune =
    let
      sys = self.nixosConfigurations.default.config;
      svc = sys.home-manager.users.${sys.flakelab.username}.systemd.user.services.flakelab-prune;
      prune = builtins.head svc.Service.ExecStart;
    in
    pkgs.runCommandLocal "flakelab-check-prune" { nativeBuildInputs = [ pkgs.util-linux ]; } ''
      set -eu
      export HOME="$TMPDIR/home"
      p="$HOME/.codex/packages"
      mkdir -p "$p"/a/releases/1 "$p"/a/releases/2 "$p"/b/releases/1 "$p"/b/releases/2 "$p"/c/releases/1
      mkdir -p "$p"/d/releases/1 "$p"/d/releases/2 "$p"/d/releases/3
      ln -s "$p/a/releases/2" "$p/a/current"
      ln -s releases/1 "$p/b/current"
      ln -s "$p/c/releases/gone" "$p/c/current"
      ln -s releases/3 "$p/d/current"
      # A session still running an older release: a copy of bash as its codex.
      cp ${pkgs.bash}/bin/bash "$p/d/releases/1/codex"
      "$p/d/releases/1/codex" -c 'sleep 60; :' &
      running=$!
      ${prune}
      kill "$running"
      expect() {
        if [ "$1" != "$2" ]; then echo "$3: got '$1', want '$2'" >&2; exit 1; fi
      }
      expect "$(ls "$p/a/releases")" "2" "an absolute current link"
      expect "$(ls "$p/b/releases")" "1" "a relative current link"
      expect "$(ls "$p/c/releases")" "1" "a dangling current link"
      expect "$(ls "$p/d/releases" | tr '\n' ' ')" "1 3 " "a release a process still runs"

      # The uv cache the script finds through `uv cache dir`, with the tag uv writes
      # into every cache it opens: since 0.14.0 it prunes no filled folder without one.
      cache="$HOME/.cache/uv"
      mkdir -p "$cache"
      printf 'Signature: 8a477f597d28d172789f06886806bc55' > "$cache/CACHEDIR.TAG"
      export UV_LOCK_TIMEOUT=1
      echo "a held uv cache fails the run and names its holder"
      # -o: only flock holds the lock, so killing it frees the cache.
      flock -o -s "$cache/.lock" sleep 60 &
      holder=$!
      while flock -n -x "$cache/.lock" true; do sleep 0.1; done
      rc=0
      ${prune} 2> held.err || rc=$?
      kill "$holder"
      expect "$rc" "1" "exit status with the cache held"
      grep -q "^flakelab-prune: the uv cache is held by pid $holder: flock -o -s $cache/.lock sleep 60" held.err \
        || { cat held.err >&2; echo "the holder is not named" >&2; exit 1; }

      echo "a folder it cannot write fails the run and is named"
      mkdir -p "$cache/archive-v0/entry/__pycache__"
      touch "$cache/archive-v0/entry/__pycache__/oid.pyc"
      chmod 555 "$cache/archive-v0/entry/__pycache__"
      rc=0
      ${prune} 2> stuck.err || rc=$?
      chmod 755 "$cache/archive-v0/entry/__pycache__"
      expect "$rc" "1" "exit status with an unwritable folder"
      grep -q "^flakelab-prune: 1 folder(s) in the uv cache are not writable for $(id -un), the first $cache/archive-v0/entry/__pycache__ " stuck.err \
        || { cat stuck.err >&2; echo "the unwritable folder is not named" >&2; exit 1; }

      echo "with both gone it prunes and succeeds"
      ${prune}
      expect "$(ls "$cache/archive-v0" 2> /dev/null)" "" "the unused entry"

      echo "the build cache loses entries unused for a week and keeps its top level"
      bc="$HOME/.buildcache"
      mkdir -p "$bc/0a" "$bc/1b"
      touch "$bc/0a/used"
      touch -d '9 days ago' "$bc/0a/stale" "$bc/1b/stale" "$bc/config" "$bc/.sconsign.dblite"
      ${prune}
      expect "$(cd "$bc" && find . -type f | sort | tr '\n' ' ')" "./.sconsign.dblite ./0a/used ./config " "the build cache"

      echo "an npx folder goes once nothing in it changed for a week and no process uses it"
      npx="$HOME/.npm/_npx"
      for f in old arg cwd; do
        mkdir -p "$npx/$f/node_modules/.bin"
        # npm unpacks a package with the mtimes its tarball carries.
        touch -d '1985-10-26 08:15' "$npx/$f/node_modules/.bin/x" "$npx/$f/node_modules/.bin" "$npx/$f/node_modules" "$npx/$f"
      done
      ${prune}
      expect "$(ls "$npx" | tr '\n' ' ')" "arg cwd old " "folders unpacked this week"
      # `; :` keeps sh from exec'ing sleep, which would drop the argument.
      sh -c 'sleep 60; :' "$npx/arg/node_modules/.bin/x" &
      byArg=$!
      (cd "$npx/cwd" && exec sleep 60) &
      byCwd=$!
      until tr '\0' '\n' < "/proc/$byArg/cmdline" | grep -q -F "$npx/arg/"; do sleep 0.1; done
      until [ "$(readlink "/proc/$byCwd/cwd")" = "$npx/cwd" ]; do sleep 0.1; done
      # A ctime cannot be set back, so the clock moves forward instead.
      FLAKELAB_NOW=$(($(date +%s) + 8 * 86400)) ${prune}
      kill "$byArg" "$byCwd"
      expect "$(ls "$npx" | tr '\n' ' ')" "arg cwd " "a week on, the folders a process names or runs in"

      echo "a skill Claude Code replaced goes after a day"
      claude="$HOME/.claude"
      mkdir -p "$claude/skills/.trash/old/skill" "$claude/skills/.trash/new/skill" "$claude/skills/synced/bucket/skill"
      touch -d '2 days ago' "$claude/skills/.trash/old" "$claude/skills/synced/bucket"
      echo "a replaced plugin version goes unless the install list names it, and a stale clone with it"
      pc="$claude/plugins/cache"
      mkdir -p "$pc/m/p/replaced" "$pc/m/p/current" "$pc/m/p/installed" "$pc/m/removed/1" "$pc/temp_git_old" "$pc/temp_git_new"
      touch -d '2 days ago' "$pc/m/p/replaced/.orphaned_at" "$pc/m/p/installed/.orphaned_at" "$pc/m/removed/1/.orphaned_at" "$pc/temp_git_old"
      printf '{"plugins":{"p@m":[{"installPath":"%s"}]}}\n' "$pc/m/p/installed" > "$claude/plugins/installed_plugins.json"
      ${prune}
      expect "$(ls "$claude/skills/.trash")" "new" "the skill trash"
      expect "$(ls "$claude/skills/synced")" "bucket" "the synced skills"
      expect "$(cd "$pc" && find . -mindepth 1 -maxdepth 3 -type d | sort | tr '\n' ' ')" "./m ./m/p ./m/p/current ./m/p/installed ./temp_git_new " "the plugin cache"

      echo "a version replaced under a running session stays until that session ends"
      # A copy of bash as the session's claude; `; :` keeps it from exec'ing sleep.
      cp ${pkgs.bash}/bin/bash "$TMPDIR/claude"
      "$TMPDIR/claude" -c 'sleep 60; :' &
      session=$!
      sleep 2
      mkdir -p "$pc/m/p/loaded" "$pc/m/p/older"
      touch "$pc/m/p/loaded/.orphaned_at"
      touch -d '2 days ago' "$pc/m/p/older/.orphaned_at"
      ${prune}
      expect "$(ls "$pc/m/p" | tr '\n' ' ')" "current installed loaded " "with the session running"
      kill "$session"
      wait "$session" || true
      sleep 2
      ${prune}
      expect "$(ls "$pc/m/p" | tr '\n' ' ')" "current installed " "with the session gone"
      touch "$out"
    '';

  # The Codex cleanup timer exists only with codexCleanupPeriodDays, which needs the
  # transcripts in a state root to measure against; its service hands the script the
  # window and the root, with zstd, jq and gawk on the pinned PATH. nix-backup gets the same
  # window for the Codex pull leg, and none without the option.
  codex-cleanup-timer =
    let
      inherit (nixpkgs) lib;
      ext =
        attrs: self.nixosConfigurations.default.extendModules { modules = [ { flakelab = attrs; } ]; };
      hmOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      on = ext {
        codexCleanupPeriodDays = 7;
        stateRoot = "/tmp/flakelab-check-state";
        stateTranscripts = true;
      };
      noTranscripts = ext {
        codexCleanupPeriodDays = 7;
        stateRoot = "/tmp/flakelab-check-state";
      };
      noWindow = ext {
        stateRoot = "/tmp/flakelab-check-state";
        stateTranscripts = true;
      };
      backupOf =
        sys:
        (import ./scripts.nix {
          inherit (sys) pkgs;
          cfg = sys.config.flakelab;
        }).nix-backup;
      timer = (hmOf on).systemd.user.timers.flakelab-codex-cleanup;
      service = (hmOf on).systemd.user.services.flakelab-codex-cleanup;
      wrapper = builtins.head service.Service.ExecStart;
    in
    assert (hmOf on).systemd.user.timers ? flakelab-codex-cleanup;
    assert !((hmOf self.nixosConfigurations.default).systemd.user.timers ? flakelab-codex-cleanup);
    assert !((hmOf self.nixosConfigurations.default).systemd.user.services ? flakelab-codex-cleanup);
    assert timer.Timer.OnCalendar == "daily";
    assert timer.Timer.Persistent;
    assert timer.Timer.RandomizedDelaySec == "1h";
    assert service.Service.Type == "oneshot";
    assert service.Unit."X-RestartIfChanged" == false;
    assert lib.any (
      a: !a.assertion && lib.hasInfix "codexCleanupPeriodDays" a.message
    ) (hmOf noTranscripts).assertions;
    assert lib.all (a: a.assertion || !lib.hasInfix "codexCleanupPeriodDays" a.message)
      (hmOf on).assertions;
    pkgs.runCommandLocal "flakelab-check-codex-cleanup-timer" { } ''
      grep -q '^export CODEX_CLEANUP_PERIOD_DAYS=7$' ${wrapper}
      grep -q '^export FLAKELAB_STATE_ROOT=/tmp/flakelab-check-state$' ${wrapper}
      grep -q -- '-zstd-[^/:]*/bin' ${wrapper}
      grep -q -- '-jq-[^/:]*/bin' ${wrapper}
      grep -q -- '-gawk-[^/:]*/bin' ${wrapper}
      grep -q -- '-scripts/codex-cleanup "\$@"$' ${wrapper}
      grep -q '^ *export CODEX_CLEANUP_PERIOD_DAYS=7$' ${backupOf on}/bin/nix-backup
      if grep -q CODEX_CLEANUP_PERIOD_DAYS ${backupOf noWindow}/bin/nix-backup; then
        echo "nix-backup exports a Codex pull window without codexCleanupPeriodDays" >&2
        exit 1
      fi
      touch $out
    '';

  # agy.approvals adds the PreToolUse hook on MCP tool calls to agy's flakelab plugin, only then,
  # and needs the question inbox.
  agy-approvals-hook =
    let
      inherit (nixpkgs) lib;
      base = self.nixosConfigurations.default;
      hmOf =
        attrs:
        let
          sys = base.extendModules { modules = [ { flakelab = attrs; } ]; };
        in
        sys.config.home-manager.users.${sys.config.flakelab.username};
      # The text names store paths; only its shape is read here.
      hooksOf =
        attrs:
        (builtins.fromJSON (
          builtins.unsafeDiscardStringContext
            (hmOf attrs).home.file.".gemini/config/plugins/flakelab/hooks.json".text
        )).flakelab;
      on = hooksOf {
        questions.enable = true;
        agy.approvals = true;
      };
      entry = builtins.head on.PreToolUse;
      handler = builtins.head entry.hooks;
      named =
        attrs: lib.any (a: !a.assertion && lib.hasInfix "agy.approvals" a.message) (hmOf attrs).assertions;
    in
    assert !((hooksOf { questions.enable = true; }) ? PreToolUse);
    assert builtins.length on.PreToolUse == 1 && builtins.length entry.hooks == 1;
    assert entry.matcher == "call_mcp_tool|mcp_.*";
    assert lib.hasSuffix "/bin/flakelab-questions --agy-tool" handler.command;
    assert handler.type == "command" && handler.timeout == 1560;
    assert named { agy.approvals = true; };
    assert
      !named {
        questions.enable = true;
        agy.approvals = true;
      };
    pkgs.runCommandLocal "flakelab-check-agy-approvals-hook" { } "touch $out";

  # The agy cleanup timer exists only with agy.enable and agy.cleanupPeriodDays, which
  # needs the transcripts in a state root to measure against; its service hands the
  # script the window and the root, with jq and gawk on the pinned PATH and agy's own
  # ~/.local/bin after it.
  agy-cleanup-timer =
    let
      inherit (nixpkgs) lib;
      ext =
        attrs: self.nixosConfigurations.default.extendModules { modules = [ { flakelab = attrs; } ]; };
      hmOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      agy = {
        enable = true;
        cleanupPeriodDays = 7;
      };
      on = ext {
        inherit agy;
        stateRoot = "/tmp/flakelab-check-state";
        stateTranscripts = true;
      };
      noAgy = ext {
        agy.cleanupPeriodDays = 7;
        stateRoot = "/tmp/flakelab-check-state";
        stateTranscripts = true;
      };
      noTranscripts = ext {
        inherit agy;
        stateRoot = "/tmp/flakelab-check-state";
      };
      timer = (hmOf on).systemd.user.timers.flakelab-agy-cleanup;
      service = (hmOf on).systemd.user.services.flakelab-agy-cleanup;
      wrapper = builtins.head service.Service.ExecStart;
    in
    assert (hmOf on).systemd.user.timers ? flakelab-agy-cleanup;
    assert !((hmOf self.nixosConfigurations.default).systemd.user.timers ? flakelab-agy-cleanup);
    assert !((hmOf noAgy).systemd.user.timers ? flakelab-agy-cleanup);
    assert !((hmOf noAgy).systemd.user.services ? flakelab-agy-cleanup);
    assert timer.Timer.OnCalendar == "daily";
    assert timer.Timer.Persistent;
    assert timer.Timer.RandomizedDelaySec == "1h";
    assert timer.Install.WantedBy == [ "timers.target" ];
    assert service.Service.Type == "oneshot";
    assert service.Unit."X-RestartIfChanged" == false;
    assert lib.any (
      a: !a.assertion && lib.hasInfix "agy.cleanupPeriodDays" a.message
    ) (hmOf noTranscripts).assertions;
    assert lib.all (a: a.assertion || !lib.hasInfix "agy.cleanupPeriodDays" a.message)
      (hmOf on).assertions;
    pkgs.runCommandLocal "flakelab-check-agy-cleanup-timer" { } ''
      grep -q '^export AGY_CLEANUP_PERIOD_DAYS=7$' ${wrapper}
      grep -q '^export FLAKELAB_STATE_ROOT=/tmp/flakelab-check-state$' ${wrapper}
      grep -q -- '-jq-[^/:]*/bin' ${wrapper}
      grep -q -- '-gawk-[^/:]*/bin' ${wrapper}
      grep -q -- '-sqlite-[^/:]*-bin/bin' ${wrapper}
      grep -q -- ':"$HOME/.local/bin"$' ${wrapper}
      grep -q -- '-scripts/agy-cleanup "\$@"$' ${wrapper}
      touch $out
    '';

  # The lane cleanup timer exists only with laneCleanupRoot. Its wrapper pins zsh,
  # coreutils, findutils, git and util-linux and hands the script the root and the
  # window. A root at or above a folder the box keeps is refused: every folder
  # directly under it is deleted once old, idle, clean and pushed.
  lane-cleanup-timer =
    let
      inherit (nixpkgs) lib;
      base = self.nixosConfigurations.default;
      ext = attrs: base.extendModules { modules = [ { flakelab = attrs; } ]; };
      hmOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username};
      inherit (base.config.flakelab) repoPath;
      home = (hmOf base).home.homeDirectory;
      root = "${home}/git/worktrees/lanes";
      on = ext {
        laneCleanupRoot = root;
        laneCleanupPeriodDays = 9;
      };
      refused =
        attrs:
        lib.any (a: !a.assertion && lib.hasInfix "laneCleanupRoot" a.message) (hmOf (ext attrs)).assertions;
      timer = (hmOf on).systemd.user.timers.flakelab-lane-cleanup;
      service = (hmOf on).systemd.user.services.flakelab-lane-cleanup;
      wrapper = builtins.head service.Service.ExecStart;
    in
    assert (hmOf on).systemd.user.timers ? flakelab-lane-cleanup;
    assert !((hmOf base).systemd.user.timers ? flakelab-lane-cleanup);
    assert !((hmOf base).systemd.user.services ? flakelab-lane-cleanup);
    assert timer.Timer.OnCalendar == "daily";
    assert timer.Timer.Persistent;
    assert timer.Timer.RandomizedDelaySec == "1h";
    assert service.Service.Type == "oneshot";
    assert service.Service.Nice == 19;
    assert service.Service.IOSchedulingClass == "idle";
    assert service.Service.TimeoutStartSec == "30min";
    assert service.Unit."X-RestartIfChanged" == false;
    assert service.Service."X-RestartIfChanged" == false;
    assert !(refused { laneCleanupRoot = root; });
    assert lib.all refused [
      { laneCleanupRoot = "lanes"; }
      { laneCleanupRoot = "/"; }
      { laneCleanupRoot = "//"; }
      { laneCleanupRoot = home; }
      { laneCleanupRoot = "${home}/"; }
      { laneCleanupRoot = "${home}/git"; }
      { laneCleanupRoot = "${home}/git/worktrees/../.."; }
      { laneCleanupRoot = repoPath; }
      { laneCleanupRoot = dirOf repoPath; }
      {
        laneCleanupRoot = "/srv";
        stateRoot = "/srv/state";
      }
      {
        laneCleanupRoot = "/srv/";
        backupRoot = "/srv/payload";
      }
    ];
    pkgs.runCommandLocal "flakelab-check-lane-cleanup-timer" { } ''
      for pkg in zsh coreutils findutils git util-linux; do
        grep -q -- "-$pkg-[^/:]*/bin" ${wrapper} || { echo "the wrapper's PATH lacks $pkg" >&2; exit 1; }
      done
      grep -q -- '-scripts/lane-cleanup --root ${root} --days 9 "\$@"$' ${wrapper}
      touch $out
    '';

  # `gh auth login` and `glab auth login` cannot write their credential helper
  # into a store link, so git-ssh.nix declares it. Read back through git, because
  # the shape is the point: the empty value has to come first or it resets the
  # forge helper too, and without it a general credential.helper is handed the
  # forge token to keep.
  forge-credential-helper =
    let
      sys = self.nixosConfigurations.default.config;
      hm = sys.home-manager.users.${sys.flakelab.username};
      rendered = hm.xdg.configFile."git/config".source;
    in
    pkgs.runCommandLocal "flakelab-check-forge-credential-helper" { nativeBuildInputs = [ pkgs.git ]; }
      ''
        for pair in github.com=gh gist.github.com=gh gitlab.com=glab; do
          host="https://''${pair%=*}" tool="''${pair#*=}"
          got="$(git config --file ${rendered} --get-all "credential.$host.helper")"
          exe="''${got#$'\n'!}"
          exe="''${exe% auth git-credential}"
          if [ "$got" != $'\n'"!$exe auth git-credential" ] \
            || [ "''${exe##*/}" != "$tool" ] || [ ! -x "$exe" ]; then
            echo "credential.$host.helper is not [empty, !<store $tool> auth git-credential]:" >&2
            printf '%s\n' "$got" >&2
            exit 1
          fi
        done
        touch $out
      '';

  # The sops seam: forced on it must render exactly the contract zsh.nix sources,
  # and at its null default it must contribute nothing.
  sops-optional =
    let
      forced = self.nixosConfigurations.default.extendModules {
        modules = [
          {
            flakelab.sopsSecretsFile = ../files/config/secrets.env.example;
            flakelab.sopsKeyFiles = {
              FIXTURE_KEY = ".config/fixture.key";
              FIXTURE_ENV_ONLY = null;
            };
          }
        ];
      };
      secret = forced.config.sops.secrets.flakelab-env;
      # .zshenv, not .zshrc: a non-interactive `zsh -c` reads only the former,
      # so secrets placed in the interactive file strand every agent on the box.
      zshOf = sys: sys.config.home-manager.users.${sys.config.flakelab.username}.programs.zsh.envExtra;
      zshOn = zshOf forced;
      zshOff = zshOf self.nixosConfigurations.default;
      hasInfix = nixpkgs.lib.hasInfix;
    in
    assert secret.format == "dotenv";
    assert secret.path == "/run/secrets/flakelab-env";
    assert secret.mode == "0400";
    assert secret.owner == forced.config.flakelab.username;
    assert !forced.config.sops.age.generateKey;
    assert forced.config.sops.age.sshKeyPaths == [ ];
    assert forced.config.sops.gnupg.sshKeyPaths == [ ];
    assert forced.config.sops.gnupg.home == null;
    assert forced.config.sops.useSystemdActivation;
    assert self.nixosConfigurations.default.config.sops.secrets == { };
    # Secret rotation refreshes both runtime consumers.
    assert
      secret.restartUnits == [
        "flakelab-nix-access-tokens.service"
        "flakelab-sops-key-files.service"
      ];
    assert forced.config.systemd.services.flakelab-nix-access-tokens.serviceConfig.User == secret.owner;
    assert forced.config.systemd.services.flakelab-nix-access-tokens.serviceConfig.UMask == "0077";
    assert builtins.elem "sops-install-secrets.service"
      forced.config.systemd.services.flakelab-nix-access-tokens.after;
    assert hasInfix "!include /run/flakelab-nix/access-tokens.conf" forced.config.nix.extraOptions;
    assert hasInfix "FIXTURE_KEY" forced.config.systemd.services.flakelab-sops-key-files.script;
    assert !hasInfix "FIXTURE_ENV_ONLY" forced.config.systemd.services.flakelab-sops-key-files.script;
    assert hasInfix "grep -vE '^(FIXTURE_ENV_ONLY|FIXTURE_KEY)='" zshOn;
    # Exactly one secrets source per box, no runtime fallback.
    assert hasInfix "/run/secrets/flakelab-env" zshOn;
    assert !hasInfix ".config/flakelab/secrets.env" zshOn;
    assert hasInfix ".config/flakelab/secrets.env" zshOff;
    assert !hasInfix "/run/secrets/flakelab-env" zshOff;
    pkgs.runCommandLocal "flakelab-check-sops-optional" { } "touch $out";

  # The secrets directory is owner-only after activation, also where
  # home-manager's own files created it 755 first.
  secrets-dir-mode =
    let
      sys = self.nixosConfigurations.default.config;
      activation = pkgs.writeText "flakelab-secrets-dir-activation" (
        nixpkgs.lib.replaceStrings [ "$HOME" ] [ "$fixtureHome" ]
          sys.home-manager.users.${sys.flakelab.username}.home.activation.flakelabSecretsDir.data
      );
    in
    pkgs.runCommandLocal "flakelab-check-secrets-dir-mode" { nativeBuildInputs = [ pkgs.bash ]; } ''
      set -eu
      export fixtureHome="$TMPDIR/home" DRY_RUN_CMD=""
      mkdir -p -m755 "$fixtureHome/.config/flakelab"
      DRY_RUN_CMD=echo bash ${activation}
      test "$(stat -c %a "$fixtureHome/.config/flakelab")" = 755
      bash ${activation}
      test "$(stat -c %a "$fixtureHome/.config/flakelab")" = 700
      rm -r "$fixtureHome"
      bash ${activation}
      test "$(stat -c %a "$fixtureHome/.config/flakelab")" = 700
      touch $out
    '';

  # OpenSpec opt-in: CLI on PATH, OPENSPEC_TELEMETRY=0 across shell and Claude env,
  # and regular-file global skills (never symlinks) with safe convergence and teardown.
  openspec-skills =
    let
      offSys = self.nixosConfigurations.default.config;
      coreSys =
        (self.nixosConfigurations.default.extendModules {
          modules = [ { flakelab.openspec.enable = true; } ];
        }).config;
      allSys =
        (self.nixosConfigurations.default.extendModules {
          modules = [
            {
              flakelab.openspec = {
                enable = true;
                profile = "all";
              };
            }
          ];
        }).config;
      agyOnlySys =
        (self.nixosConfigurations.default.extendModules {
          modules = [
            {
              flakelab = {
                installClaude = false;
                installCodex = false;
                agy.enable = true;
                openspec.enable = true;
              };
            }
          ];
        }).config;
      hmOf = sys: sys.home-manager.users.${sys.flakelab.username};
      hasOpenspec = sys: builtins.any (p: (p.pname or "") == "openspec") (hmOf sys).home.packages;
      scriptOf =
        name: sys:
        pkgs.writeText "flakelab-openspec-${name}" (hmOf sys).home.activation.openspecSkills.data;
      offScript = scriptOf "off" offSys;
      coreScript = scriptOf "core" coreSys;
      allScript = scriptOf "all" allSys;
      agyOnlyScript = scriptOf "agy-only" agyOnlySys;
      warnFile = "$HOME/.local/state/flakelab/activation-failures";
    in
    assert !hasOpenspec offSys;
    assert hasOpenspec coreSys;
    assert hasOpenspec allSys;
    assert hasOpenspec agyOnlySys;
    assert !((hmOf offSys).home.sessionVariables ? OPENSPEC_TELEMETRY);
    assert (hmOf coreSys).home.sessionVariables.OPENSPEC_TELEMETRY == "0";
    assert !(nixpkgs.lib.hasInfix "OPENSPEC_TELEMETRY=0" (hmOf offSys).programs.zsh.envExtra);
    assert nixpkgs.lib.hasInfix "OPENSPEC_TELEMETRY=0" (hmOf coreSys).programs.zsh.envExtra;
    assert
      !(nixpkgs.lib.hasInfix "OPENSPEC_TELEMETRY" (hmOf offSys).home.activation.claudeSettings.data);
    assert nixpkgs.lib.hasInfix "OPENSPEC_TELEMETRY" (hmOf coreSys).home.activation.claudeSettings.data;
    pkgs.runCommandLocal "flakelab-check-openspec-skills"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.jq
        ];
      }
      ''
        set -eu
        export HOME="$TMPDIR/home" DRY_RUN_CMD=""
        mkdir -p "$HOME"

        # Off by default: touches nothing and creates neither skill root.
        bash ${offScript}
        test ! -e "$HOME/.claude/skills"
        test ! -e "$HOME/.agents/skills"
        test ! -s "${warnFile}"

        # Dry run writes nothing.
        DRY_RUN_CMD=echo bash ${coreScript}
        test ! -e "$HOME/.claude/skills"
        test ! -e "$HOME/.agents/skills"
        test ! -e "$HOME/.local/state/flakelab/activation-rendered"

        # Core profile installs 7 skills (including references/) as regular files with no symlinks.
        mkdir -p "$HOME/.agents/skills/user-custom"
        printf 'keep me\n' > "$HOME/.agents/skills/user-custom/SKILL.md"
        bash ${coreScript}
        test ! -s "${warnFile}"
        for root in "$HOME/.claude/skills" "$HOME/.agents/skills"; do
          for skill in openspec openspec-explore openspec-propose openspec-apply-change openspec-update-change openspec-sync-specs openspec-archive-change; do
            test -f "$root/$skill/SKILL.md"
            test ! -L "$root/$skill/SKILL.md"
            test -f "$root/$skill/.flakelab-managed"
            test -w "$root/$skill/SKILL.md"
          done
          test -f "$root/openspec/references/answers.md"
          test ! -e "$root/openspec-verify-change"
          test -z "$(find "$root" -type l -print -quit)"
        done
        test -f "$HOME/.agents/skills/user-custom/SKILL.md"

        # Switching to `all` adds the 6 expanded skills; returning to `core` prunes only them.
        bash ${allScript}
        test ! -s "${warnFile}"
        for skill in openspec-new-change openspec-continue-change openspec-ff-change openspec-verify-change openspec-bulk-archive-change openspec-onboard; do
          test -f "$HOME/.claude/skills/$skill/SKILL.md"
          test -f "$HOME/.agents/skills/$skill/SKILL.md"
        done
        bash ${coreScript}
        test ! -s "${warnFile}"
        test ! -e "$HOME/.claude/skills/openspec-verify-change"
        test ! -e "$HOME/.agents/skills/openspec-verify-change"
        test -f "$HOME/.agents/skills/openspec-explore/SKILL.md"

        # Turning off removes all managed skills and preserves user-authored skills.
        bash ${offScript}
        test ! -s "${warnFile}"
        test ! -e "$HOME/.claude/skills/openspec-explore"
        test ! -e "$HOME/.agents/skills/openspec-explore"
        test -f "$HOME/.agents/skills/user-custom/SKILL.md"

        # Unmanaged directory is refused with a warning, never overwritten, and not recorded as managed.
        mkdir -p "$HOME/.agents/skills/openspec-explore"
        printf 'hand-written\n' > "$HOME/.agents/skills/openspec-explore/SKILL.md"
        bash ${coreScript}
        test -s "${warnFile}"
        grep -q "Refusing unmanaged or symlinked OpenSpec skill path" "${warnFile}"
        test "$(cat "$HOME/.agents/skills/openspec-explore/SKILL.md")" = "hand-written"
        test -f "$HOME/.agents/skills/openspec-propose/SKILL.md"
        _agentsRecord="$HOME/.local/state/flakelab/activation-rendered/openspec-agents-skills.json"
        jq -e '(index("openspec-explore") == null) and (index("openspec-propose") != null) and (length == 6)' "$_agentsRecord" > /dev/null

        # Turning off removes only the 6 managed skills and warns on nothing.
        : > "${warnFile}"
        bash ${offScript}
        test ! -s "${warnFile}"
        test "$(cat "$HOME/.agents/skills/openspec-explore/SKILL.md")" = "hand-written"
        test ! -e "$HOME/.agents/skills/openspec-propose"
        jq -e '. == []' "$_agentsRecord" > /dev/null

        # Symlinked skill path is also refused and not recorded as managed.
        mkdir -p "$TMPDIR/external-skill"
        printf 'outside\n' > "$TMPDIR/external-skill/SKILL.md"
        ln -s "$TMPDIR/external-skill" "$HOME/.agents/skills/openspec-propose"
        : > "${warnFile}"
        bash ${coreScript}
        test -s "${warnFile}"
        grep -q "Refusing unmanaged or symlinked OpenSpec skill path" "${warnFile}"
        test -L "$HOME/.agents/skills/openspec-propose"
        test "$(cat "$TMPDIR/external-skill/SKILL.md")" = "outside"
        jq -e '(index("openspec-explore") == null) and (index("openspec-propose") == null) and (length == 5)' "$_agentsRecord" > /dev/null
        : > "${warnFile}"
        bash ${offScript}
        test ! -s "${warnFile}"
        test -L "$HOME/.agents/skills/openspec-propose"
        test "$(cat "$TMPDIR/external-skill/SKILL.md")" = "outside"
        jq -e '. == []' "$_agentsRecord" > /dev/null

        # agy.enable alone (without installClaude or installCodex) populates ~/.agents/skills only.
        export HOME="$TMPDIR/home-agy"
        mkdir -p "$HOME"
        bash ${agyOnlyScript}
        test ! -e "$HOME/.claude/skills"
        test -f "$HOME/.agents/skills/openspec-explore/SKILL.md"
        test ! -s "$HOME/.local/state/flakelab/activation-failures"

        touch $out
      '';

}
