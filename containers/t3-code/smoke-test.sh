#!/usr/bin/env bash
set -euo pipefail

image=$1
dir=$(dirname "$0")
# shellcheck disable=SC2054 # the commas separate tmpfs mount options
run=(docker run --read-only --user 1000:1000 --cap-drop ALL
  --security-opt no-new-privileges
  --tmpfs /tmp:rw,exec,size=1g
  --tmpfs /home/node:rw,exec,uid=1000,gid=1000,mode=0700,size=2g)

baseline=$(python3 -I "$dir/baseline-tools.py")
epoch=$(sed -n 's/^ARG SOURCE_DATE_EPOCH=//p' "$dir/Dockerfile")
[[ $epoch =~ ^[0-9]+$ ]] || { echo "Dockerfile has no numeric SOURCE_DATE_EPOCH default" >&2; exit 1; }

# shellcheck disable=SC2016 # the script expands inside the container
"${run[@]}" --rm --network none --env BASELINE="$baseline" --env EPOCH="$epoch" --env MISE_OFFLINE=1 \
  --entrypoint /bin/bash "$image" -euo pipefail -c '
  fail() { echo "$*" >&2; exit 1; }
  # BuildKit warns instead of failing when it cannot rewrite layer timestamps.
  newer=$(find /opt/t3-code /etc/mise /etc/gitconfig /etc/profile -newermt "@$EPOCH" | head -n 5)
  [[ -z $newer ]] || fail "files newer than SOURCE_DATE_EPOCH $EPOCH, so layer digests change with every build: $newer"
  for tool in t3 mise gh claude codex; do
    path=$(command -v "$tool")
    [[ $path == "/opt/t3-code/bin/$tool" ]] || fail "$tool resolves to $path"
    output=$("$tool" --version)
    echo "$tool: $(head -n 1 <<< "$output")"
  done
  for pin in $BASELINE; do
    tool=${pin%=*} version=${pin#*=}
    case $tool in
      kubectl) bin=kubectl args=(version --client) ;;
      flux2) bin=flux args=(--version) ;;
      helm) bin=helm args=(version --short) ;;
      kustomize) bin=kustomize args=(version) ;;
      jq | yq) bin=$tool args=(--version) ;;
      kubeconform) bin=kubeconform args=(-v) ;;
      github:home-operations/flate) bin=flate args=(--version) ;;
      *) fail "smoke-test.sh has no version check for $tool" ;;
    esac
    path=$(command -v "$bin")
    [[ $path == "/opt/t3-code/mise/shims/$bin" ]] || fail "$bin resolves to $path"
    where=$(mise where "$tool")
    [[ $where == /opt/t3-code/mise/installs/*/"$version" ]] || fail "$tool resolves to $where, not $version"
    output=$("$bin" "${args[@]}")
    output=$(head -n 1 <<< "$output")
    [[ $output == *"$version"* ]] || fail "$bin reports $output, not $version"
    echo "$bin: $output"
  done
  login_path=$(bash -lc "printf %s \"\$PATH\"")
  [[ $login_path == "$PATH" ]] || fail "login shell PATH is $login_path, not $PATH"
  login_path=$(PATH="/tmp/agent-tools:$PATH" bash -lc "printf %s \"\$PATH\"")
  [[ $login_path == "/tmp/agent-tools:$PATH" ]] || fail "login shell drops prepended PATH entries: $login_path"
  login_path=$(env -i /bin/bash -lc "printf %s \"\$PATH\"")
  [[ $login_path == "$PATH" ]] || fail "login shell PATH without an inherited one is $login_path, not $PATH"
  login_path=$(PATH=/usr/local/bin /bin/bash -lc "printf %s \"\$PATH\"")
  [[ $login_path == "$PATH" ]] || fail "login shell PATH with a partial one is $login_path, not $PATH"
  [[ -r ${KUBECONFIG##*:} ]] || fail "default kubeconfig ${KUBECONFIG##*:} is missing"

  ldcache=$(/sbin/ldconfig -p)
  for lib in libnspr4.so libnss3.so libnssutil3.so libatk-1.0.so.0 libdbus-1.so.3 \
    libXcomposite.so.1 libXdamage.so.1 libXfixes.so.3 libXrandr.so.2 \
    libgbm.so.1 libxkbcommon.so.0 libasound.so.2 libatspi.so.0; do
    grep -qF "$lib " <<< "$ldcache" || fail "missing browser shared library: $lib"
  done

  for project in "$HOME/homelab" "$HOME/.t3/worktrees/homelab/smoke"; do
    mkdir -p "$project"
    printf "[env]\nT3_CODE_SMOKE_TRUST = \"trusted\"\n" > "$project/mise.toml"
    value=$(cd "$project" && mise env --dotenv)
    [[ $value == *T3_CODE_SMOKE_TRUST=trusted* ]] || fail "mise did not load $project/mise.toml"
    value=$(cd "$project" && jq -nr env.T3_CODE_SMOKE_TRUST)
    [[ $value == trusted ]] || fail "the jq shim did not apply $project/mise.toml"
  done
  for untrusted in /tmp/untrusted "$HOME/.t3/worktrees/other/smoke"; do
    mkdir -p "$untrusted"
    cp "$HOME/homelab/mise.toml" "$untrusted/"
    if (cd "$untrusted" && mise env --dotenv) < /dev/null > /dev/null 2>&1; then
      fail "mise trusted a config outside the default directories: $untrusted"
    fi
    value=$(cd "$untrusted" && jq -nr env.T3_CODE_SMOKE_TRUST < /dev/null) || fail "the jq shim fails next to an untrusted config: $untrusted"
    [[ $value == null ]] || fail "the jq shim applied an untrusted config: $untrusted"
  done

  credentials=$(printf "protocol=https\nhost=github.com\n\n" | GH_TOKEN=smoke-test-token git credential fill)
  [[ $credentials == *"username=x-access-token"* && $credentials == *"password=smoke-test-token"* ]] || fail "GitHub helper did not use the runtime token"
  if printf "protocol=https\nhost=example.invalid\n\n" | GH_TOKEN=smoke-test-token GIT_TERMINAL_PROMPT=0 git credential fill > /dev/null 2>&1; then
    fail "GitHub helper supplied credentials for another host"
  fi

  export GITHUB_TOKEN_FILE=/tmp/github-token
  for token in first-file-token rotated-file-token; do
    printf %s "$token" > "$GITHUB_TOKEN_FILE"
    credentials=$(printf "protocol=https\nhost=github.com\n\n" | git credential fill)
    [[ $credentials == *"password=$token"* ]] || fail "GitHub helper did not read $token"
    [[ $(gh auth token) == "$token" ]] || fail "gh did not read $token"
    [[ $(mise token github --raw) == "$token" ]] || fail "mise did not read $token"
  done
  [[ $(GH_TOKEN=smoke-test-token gh auth token) == smoke-test-token ]] || fail "gh ignored an explicit GH_TOKEN"
  (export HOME=/tmp/gh-setup && mkdir "$HOME" && gh auth setup-git --hostname github.com --force &&
    [[ $(git config --global --get-all credential.https://github.com.helper) == *"/opt/t3-code/bin/gh auth git-credential"* ]]) ||
    fail "gh auth setup-git bypasses the wrapper"
  for state in blank missing; do
    if [[ $state == blank ]]; then echo > "$GITHUB_TOKEN_FILE"; else rm "$GITHUB_TOKEN_FILE"; fi
    if printf "protocol=https\nhost=github.com\n\n" | GIT_TERMINAL_PROMPT=0 git credential fill > /dev/null 2>&1; then
      fail "GitHub helper supplied credentials from a $state token file"
    fi
  done
  gh --version > /dev/null || fail "gh does not start without a token"

  git init --quiet /tmp/git-smoke
  git -C /tmp/git-smoke remote add smoke https://github.com/owner/repo.git
  for url in git@github.com:owner/repo.git ssh://git@github.com/owner/repo.git https://github.com/owner/repo.git; do
    git -C /tmp/git-smoke remote set-url smoke "$url"
    rewritten=$(git -C /tmp/git-smoke remote get-url smoke)
    [[ $rewritten == https://github.com/owner/repo.git ]] || fail "Git did not rewrite $url to HTTPS"
  done
  echo "mise trust and GitHub defaults work without Helm configuration"
'

jq_baseline=$(tr ' ' '\n' <<< "$baseline" | sed -n 's/^jq=//p')
yq_baseline=$(tr ' ' '\n' <<< "$baseline" | sed -n 's/^yq=//p')
uv_version=$(sed -n 's/^uv = "\(.*\)"$/\1/p' "$dir/../../mise.toml")
# shellcheck disable=SC2016 # the script expands inside the container
"${run[@]}" --rm --env JQ_BASELINE="$jq_baseline" --env YQ_BASELINE="$yq_baseline" --env UV_VERSION="$uv_version" --env MISE_GITHUB_TOKEN --entrypoint /bin/bash "$image" -euo pipefail -c '
  fail() { echo "$*" >&2; exit 1; }
  alternate=1.7.1
  [[ $alternate != "$JQ_BASELINE" ]] || fail "pick an alternate jq other than the baseline $JQ_BASELINE"
  mkdir ~/project && cd ~/project
  printf "[tools]\njq = \"%s\"\nuv = \"%s\"\n" "$alternate" "$UV_VERSION" > mise.toml
  MISE_TRUSTED_CONFIG_PATHS=$PWD mise install --quiet
  where=$(MISE_TRUSTED_CONFIG_PATHS=$PWD mise where jq)
  [[ $where == "$HOME/.local/share/mise/installs/jq/$alternate" ]] || fail "project jq is $where"
  [[ $(MISE_TRUSTED_CONFIG_PATHS=$PWD jq --version) == "jq-$alternate" ]] || fail "project jq is not $alternate"
  cd ~
  [[ $(jq --version) == "jq-$JQ_BASELINE" ]] || fail "default jq is not $JQ_BASELINE after a project install"
  echo "jq: $alternate in the project, $JQ_BASELINE elsewhere"
  output=$(uv --version) || fail "uv does not run outside the project that installed it"
  [[ $output == "uv $UV_VERSION "* ]] || fail "uv outside the project reports $output, not $UV_VERSION"
  echo "uv: $UV_VERSION outside the project that installed it"

  # Seed home copies matching baked versions and confirm entrypoint.sh prunes
  # them, drops empty tool directories, and keeps alternate versions intact.
  mkdir -p "$HOME/.local/share/mise/installs/jq/$JQ_BASELINE" \
           "$HOME/.local/share/mise/installs/yq/$YQ_BASELINE"
  ln -snf "./$JQ_BASELINE" "$HOME/.local/share/mise/installs/jq/latest"
  ln -snf "./$YQ_BASELINE" "$HOME/.local/share/mise/installs/yq/latest"
  # T3 Code may recreate the npm cache, so check for the seeded file only.
  npm_cache=$HOME/.t3/caches/npm/%40openai%2Fcodex/_cacache/content-v2
  mkdir -p "$npm_cache"
  touch "$npm_cache/stale" "$HOME/.t3/caches/keep"
  /opt/t3-code/entrypoint.sh &
  pid=$!
  trap "kill $pid 2> /dev/null || true" EXIT
  ready=false
  for _ in $(seq 60); do
    if curl -fsS -o /dev/null --max-time 5 http://127.0.0.1:3773/.well-known/t3/environment 2> /dev/null; then
      ready=true
      break
    fi
    sleep 1
  done
  [[ $ready == true ]] || fail "entrypoint did not start t3 serve"
  [[ ! -e "$HOME/.local/share/mise/installs/jq/$JQ_BASELINE" ]] || fail "entrypoint did not prune shadowed jq $JQ_BASELINE"
  [[ ! -L "$HOME/.local/share/mise/installs/jq/latest" ]] || fail "entrypoint left dangling symlink for jq"
  [[ -d "$HOME/.local/share/mise/installs/jq/$alternate" ]] || fail "entrypoint removed non-baked jq $alternate"
  [[ ! -e "$HOME/.local/share/mise/installs/yq" ]] || fail "entrypoint did not remove empty yq tool directory"
  [[ $(mise where jq) == "/opt/t3-code/mise/installs/jq/$JQ_BASELINE" ]] || fail "jq does not resolve to baked install after pruning"
  [[ ! -e "$npm_cache/stale" ]] || fail "entrypoint did not clear the npm metadata cache"
  [[ -e "$HOME/.t3/caches/keep" ]] || fail "entrypoint removed other T3 Code caches"
  echo "entrypoint pruned shadowed jq $JQ_BASELINE and yq $YQ_BASELINE, kept jq $alternate"
'

name=t3-code-smoke-$$
"${run[@]}" --detach --name "$name" "$image" > /dev/null
trap 'docker rm --force "$name" > /dev/null' EXIT
fail() {
  echo "t3 serve $1" >&2
  docker inspect --format 'state={{.State.Status}} exit={{.State.ExitCode}} error={{.State.Error}}' "$name" >&2
  docker logs "$name" >&2
  exit 1
}
for _ in $(seq 60); do
  if docker exec "$name" curl -fsS -o /dev/null --max-time 5 http://127.0.0.1:3773/.well-known/t3/environment 2> /dev/null; then
    echo "t3 serve is healthy"
    exit 0
  fi
  [[ $(docker inspect --format '{{.State.Running}}' "$name") == true ]] || fail "exited"
  sleep 2
done
fail "did not become healthy"
