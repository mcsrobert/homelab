#!/bin/sh
# Print the current GitHub token. The mounted file follows Secret rotation.
set -eu

[ "${MISE_CREDENTIAL_HOST:-github.com}" = github.com ] || exit 1

token=${GH_TOKEN:-}
[ -n "$token" ] || token=$(cat "${GITHUB_TOKEN_FILE:-/etc/github-token/token}" 2> /dev/null) || exit 1
[ -n "$token" ] || exit 1
printf '%s\n' "$token"
