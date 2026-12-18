# The state of a git hook that pre-commit wrote, for activate-hooks and nix-doctor.
#
# precommit_hook_state <hook> prints one of:
#   foreign  not a hook pre-commit wrote
#   dead     its interpreter or its launcher is gone: git refuses every commit
#   pinned   it runs, but names a /nix/store path that a garbage collection takes
#            once an update has replaced the build that wrote it
#   live     it runs and names no store path it needs
precommit_hook_state() {
  local hook="$1" interpreter install_python executor
  if ! grep -q 'pre-commit.com' "$hook" 2>/dev/null; then
    print -r -- foreign
    return 0
  fi
  [[ -x "$hook" ]] || { print -r -- dead; return 0 }
  interpreter=$(sed -n '1s/^#!\([^[:space:]]*\).*/\1/p' "$hook")
  [[ "$interpreter" != /* || -x "$interpreter" ]] || { print -r -- dead; return 0 }
  # nixpkgs' hook execs the build of pre-commit that wrote it.
  executor=$(sed -n 's|^exec \(/nix/store/[^[:space:]]*\).*|\1|p' "$hook" | head -1)
  [[ -z "$executor" || -x "$executor" ]] || { print -r -- dead; return 0 }
  # A hook that only execs the pre-commit on PATH never reads INSTALL_PYTHON.
  if ! grep -qE '^[[:space:]]*exec pre-commit ' "$hook" || grep -q 'mpre_commit' "$hook"; then
    install_python=$(sed -n 's/^INSTALL_PYTHON=//p' "$hook" | head -1)
    [[ -z "$install_python" || -x "${(Q)install_python}" ]] || { print -r -- dead; return 0 }
  fi
  if [[ "$interpreter" == /nix/store/* || -n "$executor" ]]; then
    print -r -- pinned
  else
    print -r -- live
  fi
}

# The hook types `pre-commit install -t` takes; each names the file it writes.
precommit_hook_types=(pre-commit pre-push commit-msg prepare-commit-msg pre-rebase
                      pre-merge-commit post-checkout post-merge post-commit post-rewrite)
