# OpenSpec global workflow skills: regular files (never symlinks, which Codex
# ignores and agy refuses across its protection boundary) in ~/.claude/skills
# and ~/.agents/skills (read by both Codex and agy). Every managed directory
# carries a .flakelab-managed marker; unmanaged or symlinked paths are refused
# with an activation warning and never overwritten or removed.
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
    renderedRecord
    installClaude
    installCodex
    ;

  coreSkills = [
    "openspec"
    "openspec-explore"
    "openspec-propose"
    "openspec-apply-change"
    "openspec-update-change"
    "openspec-sync-specs"
    "openspec-archive-change"
  ];
  expandedSkills = [
    "openspec-new-change"
    "openspec-continue-change"
    "openspec-ff-change"
    "openspec-verify-change"
    "openspec-bulk-archive-change"
    "openspec-onboard"
  ];
  selectedSkills =
    if !cfg.openspec.enable then
      [ ]
    else if cfg.openspec.profile == "all" then
      coreSkills ++ expandedSkills
    else
      coreSkills;

  claudeSkills = lib.optionals installClaude selectedSkills;
  agentsSkills = lib.optionals (installCodex || cfg.agy.enable) selectedSkills;

  claudeRecord = renderedRecord "openspec-claude-skills" "~/.claude/skills" claudeSkills;
  agentsRecord = renderedRecord "openspec-agents-skills" "~/.agents/skills" agentsSkills;

  ownerFile = pkgs.writeText "openspec-skills-owner" "flakelab: openspec-skills ${pkgs.openspec-skills}\n";

  syncRoot = suffix: skills: record: ''
    _root="$HOME/${suffix}"
    _ours=${lib.escapeShellArg (builtins.toJSON skills)}
    ${record.load}
    if [ "$_ours" != '[]' ] || [ "$_prev" != '[]' ]; then
      _parent="$(dirname "$_root")"
      if [ -L "$_parent" ] || { [ -e "$_parent" ] && [ ! -d "$_parent" ]; }; then
        ${flakelabWarn} "Refusing conflicting OpenSpec skill parent: $_parent"
      elif [ -L "$_root" ] || { [ -e "$_root" ] && [ ! -d "$_root" ]; }; then
        ${flakelabWarn} "Refusing conflicting OpenSpec skill root: $_root"
      else
        _removeOk=1
        _stale="$(jq -nr --argjson ours "$_ours" --argjson prev "$_prev" '($prev - $ours)[]')"
        for _old in $_stale; do
          _dest="$_root/$_old"
          if [ ! -e "$_dest" ] && [ ! -L "$_dest" ]; then
            continue
          fi
          if _isManagedDir "$_dest"; then
            if ! $DRY_RUN_CMD rm -rf "$_dest"; then
              ${flakelabWarn} "Could not remove retired OpenSpec skill directory: $_dest"
              _removeOk=0
            fi
          else
            ${flakelabWarn} "Refusing to remove unmanaged or symlinked OpenSpec skill path: $_dest"
            _removeOk=0
          fi
        done

        if [ "$_ours" != '[]' ]; then
          if ! $DRY_RUN_CMD mkdir -p "$_root"; then
            ${flakelabWarn} "Could not create OpenSpec skill root: $_root"
            _removeOk=0
          else
            _wanted="$(jq -r '.[]' <<< "$_ours")"
            for _skill in $_wanted; do
              _dest="$_root/$_skill"
              if [ -e "$_dest" ] || [ -L "$_dest" ]; then
                if ! _isManagedDir "$_dest"; then
                  ${flakelabWarn} "Refusing unmanaged or symlinked OpenSpec skill path: $_dest"
                  continue
                fi
              fi
              if $DRY_RUN_CMD mkdir -p "$_dest" \
                && $DRY_RUN_CMD rsync -rcp --delete --exclude=.flakelab-managed --chmod=Du+w,Fu+w "${pkgs.openspec-skills}/$_skill/" "$_dest/" \
                && $DRY_RUN_CMD install -m644 ${ownerFile} "$_dest/.flakelab-managed"; then
                :
              else
                ${flakelabWarn} "Could not install OpenSpec skill $_skill into $_dest"
              fi
            done
          fi
        fi

        if [ "$_removeOk" = 1 ]; then
          ${record.save}
        fi
      fi
    fi
  '';
in
{
  home.activation.openspecSkills =
    lib.hm.dag.entryBetween [ "flakelabHealthCheck" ] [ "writeBoundary" "flakelabWarnReset" ]
      ''
        export PATH="${
          lib.makeBinPath [
            pkgs.coreutils
            pkgs.findutils
            pkgs.gnugrep
            pkgs.jq
            pkgs.rsync
          ]
        }:$PATH"

        _isManagedDir() {
          local _d="$1"
          [ -d "$_d" ] && [ ! -L "$_d" ] \
            && [ -f "$_d/.flakelab-managed" ] && [ ! -L "$_d/.flakelab-managed" ] \
            && grep -q '^flakelab: openspec-skills ' "$_d/.flakelab-managed" \
            && [ -z "$(find "$_d" -type l -print -quit)" ]
        }

        ${syncRoot ".claude/skills" claudeSkills claudeRecord}
        ${syncRoot ".agents/skills" agentsSkills agentsRecord}
      '';
}
