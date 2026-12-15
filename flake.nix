{
  description = "flakelab — declarative NixOS-WSL developer environment";

  inputs = {
    # nixpkgs, nixos-wsl and home-manager must stay on the same release line: a
    # stable nixpkgs fed module code built against unstable is an eval mismatch.
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    # Whole-package source for the tools the stable channel lags on.
    nixpkgs-unstable.url = "github:NixOS/nixpkgs/nixos-unstable";
    nixos-wsl = {
      # Not `main`: upstream's `main` follows nixos-unstable.
      url = "github:nix-community/NixOS-WSL/release-26.05";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    home-manager = {
      url = "github:nix-community/home-manager/release-26.05";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # Decrypts the optional overlay-held secrets file; the project tags no releases.
    sops-nix = {
      url = "github:Mic92/sops-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # OpenSpec CLI and its generated global workflow skills, pinned to a release tag.
    # Keeps upstream's own nixpkgs lock so its pnpmDeps FOD hash cannot drift on our
    # nightly nixpkgs-unstable lock bumps.
    openspec = {
      url = "github:Fission-AI/OpenSpec/v2.4.1";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      nixpkgs-unstable,
      nixos-wsl,
      home-manager,
      sops-nix,
      openspec,
      ...
    }:
    let
      system = "x86_64-linux";

      # Un-overlaid on purpose: no check needs pre-commit, and the overlaid set
      # would make every CI pipeline build it from source.
      pkgs = nixpkgs.legacyPackages.${system};

      # Re-check on each channel bump: drop an entry stable has caught up with.
      # Imported with explicit config, not read off `legacyPackages`, which is a
      # separate evaluation that never sees nix/configuration.nix's allowUnfree.
      pkgsUnstable = import nixpkgs-unstable {
        inherit system;
        config.allowUnfree = true;
      };
      unstableOverlay = _final: _prev: {
        # opentofu: stable is below the `required_version` floor the infra repos set.
        # glab: stable predates the `ci status --wait` and `--jq` the agent skills use.
        # pre-commit: stable's installs node hooks with a flag current npm rejects
        # (EUNKNOWNCONFIG), so every node hook is unbuildable with it.
        # uv: the Python builds it downloads are listed in its binary, and stable's
        # 0.11 predates CPython 3.15.0, so a 3.15 project got 3.15.0b2, on which the
        # cp315 wheels of lxml and hypothesis crash or do not load.
        inherit (pkgsUnstable)
          bitwarden-cli
          glab
          opentofu
          playwright-driver
          pre-commit
          uv
          ;
      };

      # The patch stays until upstream's installers drop the commit's GIT_* as its
      # own clones do: a cold hook cache in a linked worktree, or under `commit -a`,
      # otherwise gets the commit's index overwritten by npm's clone of the hook.
      # pre-commit/pre-commit#3773; #3774 covers npm only, pip's git+ deps leak too.
      #
      # virtualenv 21.14.12 declares `packaging>=26.3` as a runtime dependency and
      # imports it at startup (seed/wheels/acquire.py); nixpkgs' derivation lists
      # distlib, filelock, platformdirs and python-discovery only, so the
      # virtualenv pre-commit runs for every python hook exited with
      # ModuleNotFoundError before pip ran. The dependency is added in the python
      # set pre-commit is built from, not in an overlay on the whole unstable
      # import: that changed every derivation with virtualenv in its build closure,
      # and playwright's browsers reach it (playwright-firefox -> pipewire -> ffado
      # -> scons -> distutils, whose suite pulls jaraco-envs), so each box built
      # pipewire, gst-plugins-bad, subversion and both browsers from source.
      # Retires itself once unstable's virtualenv lists packaging;
      # checks.pre-commit-virtualenv creates an environment with the shipped binary.
      preCommitOverlay = _final: prev: {
        pre-commit =
          (prev.pre-commit.override (args: {
            python3Packages = args.python3Packages.overrideScope (
              pyfinal: pyprev:
              let
                hasPackaging = builtins.any (p: (p.pname or "") == "packaging") (
                  pyprev.virtualenv.dependencies or [ ]
                );
              in
              {
                # The attribute is always present: an overlay whose names depend on
                # the previous scope recurses. Its value is nixpkgs' virtualenv once
                # that lists packaging.
                virtualenv =
                  if hasPackaging then
                    pyprev.virtualenv
                  else
                    pyprev.virtualenv.overridePythonAttrs (old: {
                      dependencies = (old.dependencies or [ ]) ++ [ pyfinal.packaging ];
                      # As for pre-commit: no binary cache holds the override, and the
                      # added dependency changes nothing nixpkgs' suite covers.
                      doCheck = false;
                      dontUsePytestCheck = true;
                    });
              }
            );
          })).overridePythonAttrs
            (old: {
              patches = (old.patches or [ ]) ++ [ ./nix/pre-commit-installer-env.patch ];
              # No binary cache holds the patched build, so nixpkgs' suite would rerun
              # on every CI job; checks.pre-commit-installer-env covers the patch. Both
              # flags are needed: the pytest setup-hook gates only on dontUsePytestCheck,
              # while doCheck drops nativeCheckInputs from the closure.
              doCheck = false;
              dontUsePytestCheck = true;
            });
      };

      # 0.12.0 opens mount parents for reading, breaking traversable but unreadable
      # directories (for example, versioned secrets and private temporary roots).
      # Backport containers/bubblewrap#807 without changing the sandbox policy.
      # Both pinned channels predate 0.13.1, which includes this fix.
      bubblewrapOverlay = _final: prev: {
        bubblewrap = prev.bubblewrap.overrideAttrs (old: {
          patches =
            (old.patches or [ ])
            ++ nixpkgs.lib.optional (nixpkgs.lib.versionOlder old.version "0.13.1") ./nix/bubblewrap-parent-path.patch;
        });
      };

      # 3.5.2 exits 23 when a transfer with -E creates a symlink: Linux refuses the
      # chmod on the link and rsync reports it as a failure, so nix-backup's
      # mirror_tree fails on any tree that holds one. Backport RsyncProject/rsync#1148,
      # which no release carries yet. Not a pin back to 3.5.0: 3.5.2 is a security
      # release. Only 3.5.2 is patched; remove this overlay once nixpkgs ships a later
      # rsync, whose own fix checks.nix-backup then tests.
      # An attribute of its own, for nix-backup alone, and not an override of `rsync`:
      # the kernel build takes rsync, so the override made every plain NixOS host
      # compile its kernel (checks.kernel-from-nixpkgs).
      rsyncOverlay = _final: prev: {
        flakelab-rsync = prev.rsync.overrideAttrs (
          old:
          nixpkgs.lib.optionalAttrs (old.version == "3.5.2") {
            patches = (old.patches or [ ]) ++ [ ./nix/rsync-symlink-chmod.patch ];
            # No binary cache holds the patched build, so rsync's own suite would
            # rerun on every CI job; checks.nix-backup covers the patch.
            doCheck = false;
          }
        );
      };

      # Used only by devShells, which must hand out the same pre-commit the distro runs.
      pkgsDev = pkgs.extend (
        nixpkgs.lib.composeManyExtensions [
          unstableOverlay
          preCommitOverlay
          bubblewrapOverlay
        ]
      );

      # tycswap: the account switcher for Claude Code and Codex logins, one static
      # Go binary named `tycswap`. Pinned to a release tag: `version` is the one
      # place it is written (the tag, the ldflag and the Windows asset derive from
      # it). .github/workflows/tycswap-pin.yml, polling every quarter hour, moves it
      # with both `hash`es and `vendorHash` in a pull request that merges itself;
      # checks.tycswap / checks.tycswap-windows fail in CI on a stale hash rather
      # than on a box's update.
      tycswap =
        let
          version = "0.31.11";
        in
        pkgs.buildGo127Module {
          pname = "tycswap";
          inherit version;
          src = pkgs.fetchFromGitHub {
            owner = "tyclab";
            repo = "tycswap";
            tag = "v${version}";
            hash = "sha256-VI/EUXC2nhcd1wBnaF6ekEGBoWGNFcmLjg8ASA0HYm8=";
          };
          vendorHash = "sha256-fh5FBmUVO/9ezbz79A50utaK4pi2zuo4L6SQOjlMgsM=";
          subPackages = [ "cmd/tycswap" ];
          env.CGO_ENABLED = 0;
          ldflags = [
            "-s"
            "-w"
            "-X github.com/tyclab/tycswap/internal/version.Version=v${version}"
          ];
          # The upstream suite wants a writable HOME and minutes of wall clock; the
          # release is tested there, CI here builds the binary only.
          doCheck = false;
          meta.mainProgram = "tycswap";
        };
      # The same release's Windows binary: the tray `flakelab tray` installs on the
      # host of a WSL box (nix/scripts.nix, files/scripts/tycswap-tray.ps1). A
      # fixed-output fetch, so the exe a box runs is the one the hash names.
      tycswapWindows = pkgs.fetchurl {
        url = "https://github.com/tyclab/tycswap/releases/download/v${tycswap.version}/tycswap_v${tycswap.version}_windows_amd64.exe";
        hash = "sha256-XtP2p/h9zW1r9VB5r5o3aER928exIPp5IP8zWpMZytQ=";
      };
      tycswapOverlay = _final: _prev: { inherit tycswap tycswapWindows; };

      # herdr-core (`hc`): the terminal runtime the Herdr app attaches to. Upstream
      # ships one static binary per release and no source tag to build from, so
      # this is a fixed-output fetch: `hash` is the sha256 that
      # https://releases.herdr.dev/core/<version>/manifest.json names for
      # linux-x86_64 (`nix hash convert --hash-algo sha256 --to sri <hex>`). hc
      # leaves a copy it cannot write to whoever installed it, so a bump here is
      # the only update a box gets; checks.herdr-core fails on a stale hash.
      herdrCore =
        let
          version = "0.1.22";
        in
        pkgs.stdenvNoCC.mkDerivation {
          pname = "herdr-core";
          inherit version;
          src = pkgs.fetchurl {
            url = "https://releases.herdr.dev/core/${version}/herdr-core-linux-x86_64.tar.gz";
            hash = "sha256-MFTsOZLOgMVxXXIcqp3O+mBWch0V3BE/R1CvznY7pd8=";
          };
          # The tarball has no top-level directory.
          sourceRoot = ".";
          dontConfigure = true;
          dontBuild = true;
          # static-pie: nothing to patch, and a strip would only change the pinned bytes.
          dontFixup = true;
          installPhase = ''
            runHook preInstall
            install -Dm755 herdr-core $out/bin/herdr-core
            ln -s herdr-core $out/bin/hc
            install -Dm644 -t $out/share/licenses/herdr-core LICENSE THIRD-PARTY-NOTICES
            runHook postInstall
          '';
          doInstallCheck = true;
          installCheckPhase = ''
            [ "$($out/bin/hc --version)" = "hc ${version}" ]
          '';
          meta = {
            description = "Terminal runtime for coding agents: terminals that outlive their client";
            homepage = "https://herdr.dev/core/";
            license = nixpkgs.lib.licenses.asl20;
            sourceProvenance = [ nixpkgs.lib.sourceTypes.binaryNativeCode ];
            platforms = [ "x86_64-linux" ];
            mainProgram = "hc";
          };
        };
      # The Herdr desktop app (https://herdr.dev), the client that attaches to
      # herdr-core. Upstream ships one prebuilt binary per release, so this is a
      # fixed-output fetch like the core's: `hash` is the sha256 that
      # https://releases.herdr.dev/app/latest.json names for linux-x86_64. The
      # binary links libxcb and libxkbcommon and opens Wayland, EGL and Vulkan at
      # run time, which autoPatchelf only finds as runtimeDependencies.
      herdrApp =
        let
          version = "0.1.18";
        in
        pkgs.stdenv.mkDerivation {
          pname = "herdr-app";
          inherit version;
          src = pkgs.fetchurl {
            url = "https://releases.herdr.dev/app/${version}/herdr-app-linux-x86_64.tar.gz";
            hash = "sha256-ihHt153UCzSfcobPUZELYuIRNtr48DAFqf0sTcWDD4M=";
          };
          dontConfigure = true;
          dontBuild = true;
          dontStrip = true;
          nativeBuildInputs = [
            pkgs.autoPatchelfHook
            pkgs.copyDesktopItems
          ];
          buildInputs = [
            pkgs.libxcb
            pkgs.libxkbcommon
            pkgs.stdenv.cc.cc.lib
          ];
          runtimeDependencies = [
            pkgs.wayland
            pkgs.libglvnd
            pkgs.vulkan-loader
          ];
          desktopItems = [
            (pkgs.makeDesktopItem {
              name = "herdr-app";
              desktopName = "Herdr";
              comment = "Terminals for coding agents that outlive their client";
              exec = "herdr-app";
              icon = "herdr-app";
              categories = [ "Development" ];
            })
          ];
          installPhase = ''
            runHook preInstall
            install -Dm755 herdr-app $out/bin/herdr-app
            install -Dm644 herdr-app.svg $out/share/icons/hicolor/scalable/apps/herdr-app.svg
            install -Dm644 -t $out/share/licenses/herdr-app LICENSE THIRD-PARTY-NOTICES
            runHook postInstall
          '';
          doInstallCheck = true;
          installCheckPhase = ''
            [ "$($out/bin/herdr-app --version)" = "herdr-app ${version}" ]
          '';
          meta = {
            description = "Desktop app for herdr-core: terminals for coding agents that outlive their client";
            homepage = "https://herdr.dev/";
            license = nixpkgs.lib.licenses.asl20;
            sourceProvenance = [ nixpkgs.lib.sourceTypes.binaryNativeCode ];
            platforms = [ "x86_64-linux" ];
            mainProgram = "herdr-app";
          };
        };
      herdrWindows =
        let
          version = "0.1.20";
        in
        pkgs.stdenvNoCC.mkDerivation {
          pname = "herdr-app-windows";
          inherit version;
          src = pkgs.fetchurl {
            url = "https://releases.herdr.dev/app/${version}/herdr-app-windows-x86_64.tar.gz";
            hash = "sha256-9sRBNESaum+qPFDgar0QlTXq9ir0i8W56WVlqIqpMyc=";
          };
          dontConfigure = true;
          dontBuild = true;
          dontFixup = true;
          # The adjacent SVG enables upstream self-update; the exe has its own icon.
          # A bump changes version and hash; checks.herdr-windows verifies the fetch.
          installPhase = ''
            mkdir -p "$out"
            install -m644 herdr-app.exe LICENSE THIRD-PARTY-NOTICES "$out/"
          '';
        };
      herdrCoreOverlay = _final: _prev: {
        herdr-core = herdrCore;
        herdr-app = herdrApp;
        inherit herdrWindows;
      };

      openspecPkg = openspec.packages.${system}.openspec;
      # Copy only the generated skills tree from the same pinned release and verify every
      # expected workflow skill exists at build time so an upstream rename fails in CI.
      openspecSkills = pkgs.runCommandLocal "openspec-skills-${openspecPkg.version}" { } ''
        mkdir -p "$out"
        for skill in \
          openspec \
          openspec-explore \
          openspec-propose \
          openspec-apply-change \
          openspec-update-change \
          openspec-sync-specs \
          openspec-archive-change \
          openspec-new-change \
          openspec-continue-change \
          openspec-ff-change \
          openspec-verify-change \
          openspec-bulk-archive-change \
          openspec-onboard; do
          test -s "${openspec}/skills/$skill/SKILL.md"
          cp -r "${openspec}/skills/$skill" "$out/$skill"
        done
      '';
      openspecOverlay = _final: _prev: {
        openspec = openspecPkg;
        openspec-skills = openspecSkills;
      };

      # Resolves profiles before the modules see the value, so the merged effective
      # values are what reaches them.
      resolveUserData = import ./profiles/merge.nix { inherit (nixpkgs) lib; };

      # Read out of the facade itself, so it cannot drift from what the modules declare.
      flakelabOptionNames =
        builtins.attrNames
          (import ./nix/options.nix { inherit (nixpkgs) lib; }).options.flakelab;

      # Consumed by profiles/merge.nix before the module system exists, so they are
      # legitimate userData keys and deliberately not options.
      preModuleKeys = [
        "profiles"
        "teams"
        "teamCliTools"
      ];

      # mkDefault'ed per key rather than whole. Listed, not type-detected: per-key
      # wrapping a `types.attrs` option would put the marker inside the serialised value.
      perKeyDefaultOptions = [
        "sessionVariables"
        "customAliases"
        "claudeMcpServers"
      ];

      # An `imports` list cannot be conditional, so the target is decided here in the
      # flake's `let` and nowhere below.
      targetModules = {
        wsl = [
          nixos-wsl.nixosModules.default
          ./nix/targets/wsl.nix
        ];
        proxmox-vm = [ ./nix/targets/proxmox-vm.nix ];
      };

      callFormKeys = [
        "userData"
        "modules"
        "homeModules"
        "target"
      ];

      # Build a system from a userData attrset, whose fields are the options declared
      # in nix/options.nix. Two call forms, discriminated by a `userData` key: the bare
      # attrset, or { target, userData, modules, homeModules }. Do not add a userData
      # field called `userData`: that is what keeps the bare form working.
      # `target` rides outside both forms, because targetModules is read before the
      # option facade exists.
      mkSystem =
        args:
        let
          newForm = args ? userData;
          target = args.target or "wsl";
          rawUserData = if newForm then args.userData else removeAttrs args [ "target" ];
          platformModules =
            nixpkgs.lib.throwIf (!(targetModules ? ${target}))
              "mkSystem: unknown target `${target}`. Known targets: ${nixpkgs.lib.concatStringsSep ", " (builtins.attrNames targetModules)} (see nix/targets/)."
              targetModules.${target};
          extraModules = if newForm then args.modules or [ ] else [ ];
          extraHomeModules = if newForm then args.homeModules or [ ] else [ ];
          userData = resolveUserData rawUserData;

          # The guard the module system already gives `modules`: an undeclared key
          # must abort rather than silently do nothing.
          unknownKeys = builtins.filter (
            k: !(builtins.elem k flakelabOptionNames) && !(builtins.elem k preModuleKeys)
          ) (builtins.attrNames userData);

          # Those two in a bare attrset are the second call form written without its
          # wrapper, not a typo, so they get their own message.
          looksLikeNewForm = builtins.any (k: k == "modules" || k == "homeModules") unknownKeys;
          unknownKeysMessage =
            "mkSystem: unknown userData key(s): ${nixpkgs.lib.concatStringsSep ", " unknownKeys}. "
            + (
              if looksLikeNewForm then
                "`modules` and `homeModules` are not userData fields — they belong to the second call form: mkSystem { userData = { <fields> }; modules = [ ... ]; homeModules = [ ... ]; }."
              else
                "Every field is a declared option — see nix/options.nix for the names, types and what each one does."
            );

          # Without this, a misspelt `homeModule` is dropped in silence by the
          # `args.modules or [ ]` reads.
          unknownArgKeys =
            if newForm then
              builtins.filter (k: !(builtins.elem k callFormKeys)) (builtins.attrNames args)
            else
              [ ];
        in
        nixpkgs.lib.throwIf (unknownArgKeys != [ ])
          "mkSystem: unknown argument(s) to the { target, userData, modules, homeModules } call form: ${nixpkgs.lib.concatStringsSep ", " unknownArgKeys}. Those four are the only keys it takes; every per-user field goes INSIDE userData (schema: nix/options.nix)."
          (
            nixpkgs.lib.throwIf (unknownKeys != [ ]) unknownKeysMessage (
              nixpkgs.lib.nixosSystem {
                inherit system;
                modules =
                  platformModules
                  ++ [
                    home-manager.nixosModules.home-manager
                    # Inert until the overlay sets sopsSecretsFile.
                    sops-nix.nixosModules.sops
                    ./nix/secrets.nix
                    ./nix/state-syncthing.nix
                    ./nix/options.nix
                    {
                      # So a type error names this attrset, not the flake's store path.
                      _file = "flakelab mkSystem userData attrset (schema: nix/options.nix)";

                      # userData reaches the modules as option definitions, so it is
                      # type-checked. mkDefault, so a module from the escape hatch wins.
                      # For the attrsOf options the mkDefault goes on each key, so a module
                      # adding one key does not wipe the rest; replacing such a set
                      # wholesale from a module therefore needs mkForce.
                      flakelab = nixpkgs.lib.mapAttrs (
                        n: v:
                        if builtins.elem n perKeyDefaultOptions then
                          nixpkgs.lib.mapAttrs (_: nixpkgs.lib.mkDefault) v
                        else
                          nixpkgs.lib.mkDefault v
                      ) (nixpkgs.lib.filterAttrs (n: _: builtins.elem n flakelabOptionNames) userData);
                    }
                    {
                      # The only definition this read-only option ever gets: the modules
                      # were already chosen from it.
                      flakelab.target = target;
                    }
                    {
                      nixpkgs.overlays = [
                        unstableOverlay
                        preCommitOverlay
                        bubblewrapOverlay
                        rsyncOverlay
                        tycswapOverlay
                        herdrCoreOverlay
                        openspecOverlay
                      ];
                    }
                    {
                      home-manager = {
                        useGlobalPkgs = true;
                        useUserPackages = true;
                        # Without this, a home that already has a plain ~/.npmrc fails its
                        # next rebuild on a bare collision error, before anything is logged.
                        backupFileExtension = "hm-bak";
                        # An attribute name, and `config` is not in scope in this literal
                        # attrset, so the resolved userData is read directly here.
                        # Consequence: `flakelab.username` is the one option the modules
                        # escape hatch cannot usefully override - change userData.username.
                        # The `or throw` is for message quality only.
                        users.${
                          userData.username or (throw "mkSystem: userData.username is required — see nix/options.nix")
                        } =
                          {
                            imports = [ ./nix/home ] ++ extraHomeModules;
                          };
                      };
                    }
                    ./nix/configuration.nix
                  ]
                  ++ extraModules;
              }
            )
          );
    in
    {
      lib.mkSystem = mkSystem;

      nixosConfigurations.default = mkSystem (import ./nix/users);

      # The same placeholders on the other target, minus the two Windows-side fields
      # a PVE guest has no equivalent for.
      nixosConfigurations.proxmox-vm = mkSystem {
        target = "proxmox-vm";
        userData = removeAttrs (import ./nix/users) [ "windowsUsername" ] // {
          repoPath = "/home/youruser/git/flakelab-config";
        };
      };

      # nixfmt-tree, not nixfmt-rfc-style: nixfmt deprecated being handed a directory.
      formatter.${system} = pkgs.nixfmt-tree;

      # The offline suites, the nix linters, and the eval-time assertions. `targets`
      # instantiates both systems and builds neither.
      checks.${system} = import ./nix/checks.nix {
        inherit
          self
          pkgs
          pkgsDev
          pkgsUnstable
          nixpkgs
          system
          tycswap
          tycswapWindows
          herdrCore
          herdrApp
          herdrWindows
          openspecPkg
          openspecSkills
          resolveUserData
          mkSystem
          ;
      };

      # The tooling this repo's gates need, at the versions flake.lock pins.
      devShells.${system}.default = pkgsDev.mkShell {
        packages = with pkgsDev; [
          pre-commit
          statix
          deadnix
          shellcheck
          zsh
          jq
          sqlite
          gnumake
        ];
        # To stderr, or the banner prefixes what `nix develop -c <cmd>` prints.
        shellHook = ''
          echo "flakelab dev shell — 'make test' (offline suites), 'nix flake check' (suites + nix lint), 'pre-commit run --all-files'" >&2
        '';
      };

      packages.${system} = {
        # The importable distro tarball; `sudo nix run .#wslImage` writes nixos.wsl.
        wslImage = self.nixosConfigurations.default.config.system.build.tarballBuilder;

        # The Proxmox seed qcow2 release.yml publishes per tag: a variant of the same
        # system, so it carries no home-manager closure.
        proxmoxImage = self.nixosConfigurations.proxmox-vm.config.system.build.images.proxmox-vm-seed;

        # The history scan CI runs, from the pinned revision so a new upstream rule
        # arrives with a reviewed lock bump.
        inherit (pkgs) gitleaks;

        # `nix run .#tycswap -- --version` builds the switcher the distro installs.
        inherit tycswap;

        # `nix run .#herdr-core -- --version`: the hc `installHerdrCore` puts on PATH.
        herdr-core = herdrCore;

        # `nix run .#herdr-app`: the desktop app `installHerdrApp` puts on PATH.
        herdr-app = herdrApp;

        # `nix run .#openspec -- --version`: the CLI `openspec.enable` puts on PATH.
        openspec = openspecPkg;
      };

      # The fork-and-edit path; the overlay template below is the recommended one.
      templates.default = {
        path = ./.;
        description = "Declarative NixOS-WSL dev environment — edit nix/users/default.nix";
      };

      # The recommended path: a private overlay calling `flakelab.lib.mkSystem`, so
      # personal values never reach this shared repo.
      templates.overlay = {
        path = ./templates/overlay;
        description = "Private flakelab overlay — real values, git-ignored secrets, profiles preselected";
      };
    };
}
