#!/bin/sh
set -eu

mkdir -p "$HOME/workspace"

# Remove home mise installs that match an image-baked version so they cannot
# shadow /opt/t3-code/mise/installs (and miss Falco's baked-tool exceptions).
home_installs="$HOME/.local/share/mise/installs"
if [ -d "$home_installs" ]; then
  for baked_ver in /opt/t3-code/mise/installs/*/*; do
    [ -L "$baked_ver" ] && continue
    [ -d "$baked_ver" ] || continue

    ver=${baked_ver##*/}
    tool_dir=${baked_ver%/*}
    tool=${tool_dir##*/}
    home_tool="$home_installs/$tool"

    [ -d "$home_tool/$ver" ] || continue
    rm -rf "${home_tool:?}/$ver"

    for link in "$home_tool"/*; do
      [ -L "$link" ] && [ ! -e "$link" ] && rm -f "$link"
    done

    has_version=false
    for entry in "$home_tool"/*; do
      if [ ! -L "$entry" ] && [ -d "$entry" ]; then
        has_version=true
        break
      fi
    done
    [ "$has_version" = false ] && rm -rf "$home_tool"
  done
fi

# T3 Code's npm version lookups store a full copy of the package metadata after
# every release and never remove old ones. The next lookup recreates the cache.
rm -rf "$HOME/.t3/caches/npm" || echo "Could not clear $HOME/.t3/caches/npm" >&2

# Suppress stdout because t3 serve prints the admin pairing token there.
exec /opt/t3-code/bin/t3 serve "$HOME/workspace" > /dev/null
