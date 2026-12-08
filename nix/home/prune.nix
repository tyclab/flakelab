# flakelab-prune: what grows without bound and nothing else trims — the Codex
# releases its installer keeps, uv's and pre-commit's caches, the toolchain, model
# and build caches a build fills and nothing reads between builds, npx's package
# folders, and the skill and plugin copies Claude Code replaced. Docker's half is
# virtualisation.docker.autoPrune on the same pruneSchedule.
{
  lib,
  pkgs,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  inherit (flakelab) installClaude installCodex neverRestartedByActivation;
  prune = pkgs.writeShellScript "flakelab-prune" ''
    set -uo pipefail
    export PATH="${
      lib.makeBinPath [
        pkgs.coreutils
        pkgs.findutils
        pkgs.gnugrep
        pkgs.procps
        pkgs.uv
        pkgs.pre-commit
      ]
    }"
    # A failed step no longer passes for done: the rest still runs and the unit ends
    # failed, so `flakelab doctor` and `systemctl --user --failed` show it.
    failed=0
    # What a live process executes from, holds open, runs in or names as an argument
    # stays, whatever its age: an npx server runs the store's node with its package
    # only as an argument. Each path ends in a slash, so "$dir/" also matches $dir.
    running="$(for pid in /proc/[0-9]*; do
      readlink "$pid/exe" "$pid/cwd" "$pid"/fd/* 2> /dev/null
      tr '\0' '\n' < "$pid/cmdline" 2> /dev/null
    done)"
    running=''${running//$'\n'/$'/\n'}/
    ${lib.optionalString installCodex ''
      # ~430 MB a release, one a day at times. Sessions outlive an update, so the
      # releases a running process executes from stay with the current one.
      for pkg in "$HOME"/.codex/packages/*/; do
        [ -L "''${pkg}current" ] || continue
        cur="$(readlink -f "''${pkg}current")" && [ -d "$cur" ] || continue
        for rel in "''${pkg}"releases/*/; do
          [ -d "$rel" ] || continue
          real="$(readlink -f "$rel")"
          [ "$real" = "$cur" ] && continue
          printf '%s\n' "$running" | grep -q -F -- "$real/" && continue
          rm -rf -- "$rel"
        done
      done
    ''}
    ${lib.optionalString installClaude ''
      # Claude Code keeps what it replaces where a search of ~/.claude finds it, so an
      # agent can read an outdated or removed skill: a claude.ai skill a sync replaced
      # goes to skills/.trash, and a plugin version an update replaced stays in the cache
      # under an .orphaned_at marker for the sessions that loaded it. A trash entry goes
      # after a day.
      trash="$HOME/.claude/skills/.trash"
      if [ -d "$trash" ]; then
        while IFS= read -r -d "" entry; do
          printf '%s\n' "$running" | grep -q -F -- "$entry/" && continue
          if ! rm -rf -- "$entry"; then
            failed=1
            echo "flakelab-prune: cannot delete $entry" >&2
          fi
        done < <(find "$trash" -mindepth 1 -maxdepth 1 -mtime +0 -print0)
      fi
      # Only a session started before the update can have loaded a replaced version, so
      # it goes once no claude process is older than its marker. A version the install
      # list names stays whatever its marker says.
      plugins="$HOME/.claude/plugins"
      oldest=0
      while read -r pid secs comm; do
        case "$comm:$(readlink "/proc/$pid/exe" 2> /dev/null)" in
          claude:* | *:"$HOME"/.local/share/claude/*) [ "$secs" -gt "$oldest" ] && oldest="$secs" ;;
        esac
      done < <(ps -eo pid=,etimes=,comm=)
      now="$(date +%s)"
      for marker in "$plugins"/cache/*/*/*/.orphaned_at; do
        [ -f "$marker" ] || continue
        ver="''${marker%/.orphaned_at}"
        [ -L "$ver" ] && continue
        [ "$oldest" -ge "$((now - $(stat -c %Y "$marker")))" ] && continue
        grep -q -F -- "\"$ver\"" "$plugins/installed_plugins.json" 2> /dev/null && continue
        printf '%s\n' "$running" | grep -q -F -- "$ver/" && continue
        if ! rm -rf -- "$ver"; then
          failed=1
          echo "flakelab-prune: cannot delete $ver" >&2
          continue
        fi
        # The plugin's and the marketplace's folders, once empty.
        rmdir -- "''${ver%/*}" 2> /dev/null && rmdir -- "''${ver%/*/*}" 2> /dev/null
      done
      # The clone a failed marketplace update left behind.
      if [ -d "$plugins/cache" ]; then
        find "$plugins/cache" -mindepth 1 -maxdepth 1 -name 'temp_git_*' -mtime +0 -exec rm -rf -- {} +
      fi
    ''}
    # PlatformIO toolchains and Hugging Face models: gigabytes a firmware build or an
    # embedding run downloads and nothing reads in between. Gone once nothing in them
    # was written for 30 days; the next build downloads what it needs again.
    for cache in "$HOME/.platformio" "$HOME/.cache/huggingface"; do
      [ -d "$cache" ] || continue
      [ -n "$(find "$cache" -type f -mtime -30 -print -quit)" ] && continue
      printf '%s\n' "$running" | grep -q -F -- "$cache/" && continue
      rm -rf -- "$cache"
    done
    # PlatformIO's build cache (WLED's platformio.ini puts it here) is an SCons cache: a
    # hit refreshes an entry's mtime, so an unused one goes. The top level is its config.
    if [ -d "$HOME/.buildcache" ] && ! find "$HOME/.buildcache" -mindepth 2 -type f -mtime +7 -delete; then
      failed=1
      echo "flakelab-prune: some unused entries in ~/.buildcache could not be deleted" >&2
    fi
    # npx installs each package set into ~/.npm/_npx/<hash> and touches that folder at
    # every launch; npm unpacks with the tarball's mtimes, so ctime shows the install. A
    # find error keeps a folder. FLAKELAB_NOW is a test seam: no test can set a ctime back.
    weekAgo="@$((''${FLAKELAB_NOW:-$(date +%s)} - 7 * 86400))"
    for dir in "$HOME"/.npm/_npx/*/; do
      [ -d "$dir" ] || continue
      dir="''${dir%/}"
      recent="$(find "$dir" \( -newermt "$weekAgo" -o -newerct "$weekAgo" \) -print -quit)" || continue
      [ -n "$recent" ] && continue
      printf '%s\n' "$running" | grep -q -F -- "$dir/" && continue
      if ! rm -rf -- "$dir"; then
        failed=1
        echo "flakelab-prune: cannot delete $dir" >&2
      fi
    done
    # uv cache prune needs the cache to itself. Two things kept it from running on
    # GamerTyc while the unit still reported success: a `uv run` holds the cache's lock
    # for as long as it lives, so the prune timed out every night from 2026-11-15 to
    # 2026-11-19; and folders a process running as root wrote into the cache cannot be
    # deleted, so it failed from 2026-11-20. A failure names whichever of the two it finds.
    uvCache="$(uv cache dir)"
    if ! uv cache prune; then
      failed=1
      lock="$uvCache/.lock"
      for pid in /proc/[0-9]*; do
        for fd in "$pid"/fd/*; do
          [ "$(readlink "$fd" 2> /dev/null)" = "$lock" ] || continue
          echo "flakelab-prune: the uv cache is held by pid ''${pid#/proc/}: $(tr '\0' ' ' < "$pid/cmdline" 2> /dev/null)" >&2
          break
        done
      done
      stuck="$(find "$uvCache" -xdev -type d ! -writable -print 2> /dev/null)"
      if [ -n "$stuck" ]; then
        first="$(printf '%s\n' "$stuck" | head -n 1)"
        echo "flakelab-prune: $(printf '%s\n' "$stuck" | wc -l) folder(s) in the uv cache are not writable for $(id -un), the first $first (owner $(stat -c %U "$first")); sudo chown -R $(id -un) $uvCache gives them back" >&2
      fi
    fi
    if ! pre-commit gc; then
      failed=1
      echo "flakelab-prune: pre-commit gc failed" >&2
    fi
    exit "$failed"
  '';
in
lib.mkIf (cfg.pruneSchedule != null) {
  systemd.user.services.flakelab-prune = lib.recursiveUpdate neverRestartedByActivation {
    Unit.Description = "flakelab: prune old Codex releases, the uv and pre-commit caches, stale toolchain, model and build caches, unused npx folders and the skill and plugin copies Claude Code replaced";
    Service = {
      Type = "oneshot";
      Nice = 19;
      ExecStart = "${prune}";
    };
  };
  systemd.user.timers.flakelab-prune = {
    Unit.Description = "flakelab: prune Codex releases and tool caches (${cfg.pruneSchedule})";
    Timer = {
      OnCalendar = cfg.pruneSchedule;
      # A box that was off at the slot catches up at its next start.
      Persistent = true;
      RandomizedDelaySec = "1h";
    };
    Install.WantedBy = [ "timers.target" ];
  };
}
