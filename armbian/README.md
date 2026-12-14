# Armbian

This contains my [userpatches/](./userpatches/) folder to build Armbian for my
RK1 nodes. The
[Armbian Image Publish](../.github/workflows/armbian-image-publish.yaml)
workflow builds it when `armbian/` changes on `main`, runs
[smoke-test.sh](./smoke-test.sh) on it and pushes it to
`ghcr.io/mcsrobert/armbian-turing-rk1:<armbian version>.<run>` with a build
provenance attestation.

The image has no passwords and no SSH host keys. The `armbian` user logs in
only with the key in [authorized_keys][keys], so nobody can log in on the
serial console. Each node creates its host keys before `sshd` first starts.
Armbian's first login is skipped, because it needs passwords.

To build the image on a Mac with Docker running:

```sh
mise run armbian-build
```

armbian/build needs Homebrew's `bash` (5.x, first on `PATH`) and `coreutils`,
and this checkout must be under your home directory so Docker can mount it:

```sh
brew install bash coreutils
```

[build.sh](./build.sh) checks out [armbian/build](https://github.com/armbian/build)
at the pinned commit in `.build/armbian-build/`, copies `userpatches/` into it
and runs `compile.sh`. Options after `--` go to `compile.sh`. The image ends up
at `.build/turing-rk1.img`, a link to the file in
`.build/armbian-build/output/images/`.

The RK1 flash tasks also take a `ghcr.io` reference. [pull.sh](./pull.sh)
verifies its attestation with `gh`, which must be signed in, then downloads
and unpacks it into `.build/images/`, replacing the image pulled before. The
GHCR package starts private, so make it public once or run
`oras login ghcr.io` first.

[keys]: ./userpatches/overlay/home/armbian/.ssh/authorized_keys
