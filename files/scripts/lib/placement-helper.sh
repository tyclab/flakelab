# shellcheck shell=bash
# Sourced with the question helper's folder entry as $1, by the claude start launcher (bash)
# and .zshenv (zsh). A session or tmux server from before an update keeps the store path of an
# earlier helper in TYCSWAP_PLACEMENT_BROKER; the entry follows every update. Another program is
# the caller's own and stays, and so does none.
if [[ ${TYCSWAP_PLACEMENT_BROKER:-} =~ ^/nix/store/[0-9a-z]{32}-flakelab-questions/bin/flakelab-questions$ ]]; then
  export TYCSWAP_PLACEMENT_BROKER="$1"
fi
