# flakelab-prune: what grows without bound and nothing else trims — the Codex
# releases its installer keeps, uv's and pre-commit's caches, the toolchain, model
# and build caches a build fills and nothing reads between builds, and npx's package
# folders. Docker's half is virtualisation.docker.autoPrune on the same pruneSchedule.
{
  lib,
  pkgs,
  osConfig,
  flakelab,
  ...
}:
let
  cfg = osConfig.flakelab;
  inherit (flakelab) installCodex neverRestartedByActivation;
  prune = pkgs.writeShellScript "flakelab-prune" ''
    set -uo pipefail
    export PATH="${
      lib.makeBinPath [
        pkgs.coreutils
        pkgs.findutils
        pkgs.gnugrep
        pkgs.uv
        pkgs.pre-commit
      ]
    }"
    # A cache step that fails no longer passes for done: the run goes on with the rest
    # and the unit ends failed, so `flakelab doctor` and `systemctl --user --failed`
    # show it.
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
    # PlatformIO toolchains and Hugging Face models: gigabytes a firmware build or an
    # embedding run downloads and nothing reads in between. Gone once nothing in them
    # was written for 30 days; the next build downloads what it needs again.
    for cache in "$HOME/.platformio" "$HOME/.cache/huggingface"; do
      [ -d "$cache" ] || continue
      [ -n "$(find "$cache" -type f -mtime -30 -print -quit)" ] && continue
      printf '%s\n' "$running" | grep -q -F -- "$cache/" && continue
      rm -rf -- "$cache"
    done
    # PlatformIO's build cache, where WLED's platformio.ini puts it, is an SCons cache:
    # a hit refreshes an entry's mtime and an entry lands by rename, so an entry unused
    # for a week goes and a build at worst misses it. The top level is its config.
    if [ -d "$HOME/.buildcache" ] && ! find "$HOME/.buildcache" -mindepth 2 -type f -mtime +7 -delete; then
      failed=1
      echo "flakelab-prune: some unused entries in ~/.buildcache could not be deleted" >&2
    fi
    # npx installs each package set into ~/.npm/_npx/<hash> and touches that folder at
    # every launch; npm unpacks files with their tarball's mtimes, so ctime shows the
    # install. FLAKELAB_NOW is a test seam: a test cannot set a ctime back.
    weekAgo="@$((''${FLAKELAB_NOW:-$(date +%s)} - 7 * 86400))"
    for dir in "$HOME"/.npm/_npx/*/; do
      [ -d "$dir" ] || continue
      dir="''${dir%/}"
      # A find error keeps the folder: what it could not read may be recent.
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
    Unit.Description = "flakelab: prune old Codex releases, the uv and pre-commit caches, stale toolchain, model and build caches and unused npx folders";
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
