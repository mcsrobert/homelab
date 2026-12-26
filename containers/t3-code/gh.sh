#!/bin/sh
# Read the token on every call, so gh keeps working after it rotates.
if [ -z "${GH_TOKEN:-}${GITHUB_TOKEN:-}" ] && token=$(/opt/t3-code/bin/github-token); then
  export GH_TOKEN="$token"
fi
# Without this, gh auth setup-git points Git at the unwrapped binary.
export GH_PATH=/opt/t3-code/bin/gh
exec /opt/t3-code/libexec/gh "$@"
