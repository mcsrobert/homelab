# T3 Code image

ARM64 image for the [T3 Code deployment](../../kubernetes/apps/development/t3-code/app/helm-release.yaml).
It bakes the server, agent CLIs and baseline cluster tools outside the
persistent home volume, so startup needs no tool downloads.

## Server tools

All server tools live in `/opt/t3-code/bin`, first in the image's `PATH`. Login
shells keep the `PATH` they inherit, so directories an agent CLI prepends, such
as the one with Codex's `rg`, stay in front. The entrypoint starts the server by
its absolute path.

| Tool | Source | Verification |
| --- | --- | --- |
| `t3` | [T3 Code release][t3code] | SHA-256 |
| `mise` | [mise release][mise] | SHA-256 |
| `gh` | [GitHub CLI release][gh] | SHA-256 |
| `claude` | [`@anthropic-ai/claude-code`][claude] | npm lockfile |
| `codex` | [`@openai/codex`][codex] | npm lockfile |

The digest-pinned Node base supplies Node.js, git, curl and build tools.
The final stage also installs Chromium runtime shared libraries and fonts for
T3 Code's preview browser. `npm ci` verifies lockfile integrity without
lifecycle scripts, and `npm audit signatures` checks registry signatures.
Claude's self-updates are disabled; server tool updates arrive through a new
image.

## Baseline tools

[`Dockerfile`](./Dockerfile)'s `MISE_TOOLS` selects kubectl, Flux, Helm,
Kustomize, jq, yq, kubeconform and flate. Their versions come only
from the repository's [`mise.toml`](../../mise.toml); the build writes them
to `/etc/mise/config.toml` and installs them with shims under
`/opt/t3-code/mise`. mise verifies downloads against its registry's checksums
and, where supported, attestations or signatures. This repository has no
`mise.lock`. ripgrep is not a baseline tool: Claude Code embeds it, and Codex
and the server's Cursor SDK ship their own `rg`.

`PATH` searches in this order:

1. `/opt/t3-code/bin`: server tools.
2. `/opt/t3-code/mise/shims`: baseline tool shims.
3. `~/.local/bin`: user-installed npm packages.
4. `~/.local/share/mise/shims`: tools installed by projects.
5. System paths.

The shims select each project's pinned version, or the system baseline
outside a project. `/etc/mise/config.toml` also sets two shim defaults:

- `fallback_to_installed`: a tool that no config selects and that is not
  elsewhere in `PATH`, such as `uv` outside a checkout, runs the latest version
  a project has installed in the home. A new home has none until the first
  `mise install`. `python3` stays the system one, and `ansible-playbook` still
  fails outside a project.
- `untrusted_config = "skip"`: where mise refuses a config for lack of trust,
  such as in a repository copy under `/tmp`, shims warn and ignore that config
  instead of failing. `mise install`, `mise exec` and `mise run` trust the
  config and apply it, so check it before running them.

`MISE_SHARED_INSTALL_DIRS` lets mise reuse the baked installs after checking
`~/.local/share/mise/installs`. A different pin in a worktree installs into the
home and applies only there. On startup, [`entrypoint.sh`](./entrypoint.sh)
prunes any home copy whose version matches an image-baked install so it cannot
shadow the baked tool. It also clears `~/.t3/caches/npm`, where T3 Code's version
lookups pile up old npm metadata.

Python, Ansible, SOPS and other tools outside the baseline are installed by
`mise install` in the checkout.

## Runtime defaults

- [`gitconfig`](./gitconfig) lives at `/etc/gitconfig`. Its GitHub credential
  helper gets its token from `github-token`, and both GitHub SSH URL forms are
  rewritten to HTTPS. Git user, repository and command configuration can
  customize these defaults.
- [`github-token`](./github-token.sh) prints `GH_TOKEN` if set, otherwise the
  content of `GITHUB_TOKEN_FILE` (default `/etc/github-token/token`). Git, mise
  and the [`gh` wrapper](./gh.sh) call it each time, so a rotated token needs no
  restart. `GH_TOKEN`, `GITHUB_TOKEN` (`gh` and mise) and `MISE_GITHUB_TOKEN`
  override the file. T3 Code prefers an account saved by `gh auth login` or a
  token saved in its settings. Mount the Secret as a directory: `subPath` mounts
  do not update.
- `MISE_TRUSTED_CONFIG_PATHS` trusts `/home/node/homelab` and
  `/home/node/.t3/worktrees/homelab`, including future homelab worktrees. Other
  locations retain mise's normal trust rules.
- `KUBECONFIG` lists `~/.kube/config` before the baked
  [`kubeconfig.yaml`](./kubeconfig.yaml), which supplies the pod service
  account's `homelab` context. The user config takes precedence.
- `LANG=C.UTF-8` enables Unicode in terminals and tools using Debian's built-in
  locale. The deployment supplies tokens, Git author identity and time zone.

`/home/node` holds writable state: T3 Code sessions and worktrees (`~/.t3`),
agent settings (`~/.claude`, `~/.codex`), caches, npm packages (`~/.local`) and
project tools (`~/.local/share/mise`). The npm prefix is `~/.local`. Deleting
mise's home data is safe; `mise install` restores tools outside the baseline.

## Build and updates

Renovate maintains tool versions and checksums, npm lockfiles and the base
image digest. Do not update them by hand. Baseline version changes in
`mise.toml` rebuild the image; other changes to that file do not.

Both workflows build `linux/arm64` from the repository root on native ARM
runners. [`Dockerfile.dockerignore`](./Dockerfile.dockerignore) limits the
context, and a read-only GitHub token is supplied as a build secret.

- [`t3-code-image.yaml`](../../.github/workflows/t3-code-image.yaml) builds
  and smoke tests image changes in PR CI, as
  [`image-changed.sh`](./image-changed.sh) determines.
- [`t3-code-image-publish.yaml`](../../.github/workflows/t3-code-image-publish.yaml)
  publishes from `main`: push by digest with an SBOM, smoke test, attest, then
  tag. Failed runs leave an untagged digest. Start a new run to rebuild a
  version that was already tagged.

[`smoke-test.sh`](./smoke-test.sh) runs as uid 1000 with an empty home, a
read-only root filesystem and no capabilities. It checks tool resolution and
versions, login-shell PATH, browser shared libraries, layer timestamps, project
version overrides, the shim fallback, mise trust boundaries, GitHub credentials
and URL rewrites, and server health.

Tools have separate image layers to keep updates small. `SOURCE_DATE_EPOCH=0`
and the exporters' `rewrite-timestamp=true` preserve unchanged layer digests;
the image's `created` timestamp is therefore 1970-01-01. Published layers use
OCI media types and zstd level 9 compression, including recompressed base
layers. PR builds load a gzip Docker archive; publishing tests the actual
zstd image by digest.

## Versions and deployment

Tags are immutable: `<T3 Code version>.<publish run number>`, such as
`0.1.9.4`. The run number continues across T3 Code releases. Do not rename the
publish workflow: that resets its counter and makes new tags sort below old
ones. The `revision` label identifies the source commit; `version` and
`description` identify the baked tools.

Renovate updates the HelmRelease's version and digest after publication, on a
`renovate/own-image/` branch that skips the soak because the source updates
already soaked. The GHCR package must be public so nodes can pull without
credentials.

Verify a published image's provenance with:

```sh
gh attestation verify oci://ghcr.io/mcsrobert/t3-code:<tag> --repo mcsrobert/homelab
```

[t3code]: https://github.com/pingdotgg/t3code/releases
[mise]: https://mise.jdx.dev/installing-mise.html
[gh]: https://github.com/cli/cli/releases
[claude]: https://code.claude.com/docs/en/setup
[codex]: https://github.com/openai/codex
