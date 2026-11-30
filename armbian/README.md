# Armbian

This contains my [userpatches/](./userpatches/) folder to build Armbian for my
RK1 nodes. Build the image on a Mac with Docker running:

```sh
mise run armbian-build
```

armbian/build needs Homebrew's `bash` (5.x, first on `PATH`) and `coreutils`,
and this checkout must be under your home directory so Docker can mount it.
`envsubst` comes from Homebrew's `gettext`:

```sh
brew install bash coreutils gettext
```

[build.sh](./build.sh) checks out [armbian/build](https://github.com/armbian/build)
at the pinned commit in `.build/armbian-build/`, copies `userpatches/` into it
and runs `compile.sh`. The committed
[.not_logged_in_yet](./userpatches/overlay/root/.not_logged_in_yet) only holds
placeholders. The build fills in the root and user passwords from the
`rk1-armbian-k3s` Keychain item in its own copy, so the passwords never reach
this repository. `ROOT_PASSWORD` and `USER_PASSWORD` override the Keychain.
The passwords cannot contain control characters, `"`, `$`, `` ` `` or `\`,
because the first login sources the file as shell, and cannot be only `echo`
options such as `-n`, because it pipes them to `passwd` through `echo`.
Keychain passwords must also be printable ASCII, because `security` prints
anything else as hex. Options after `--` go to `compile.sh`.

The image ends up at `.build/turing-rk1.img`, a link to the file in
`.build/armbian-build/output/images/`.

I also do minimal provisioning in
[provisioning.sh](./userpatches/overlay/root/provisioning.sh). The rest is
done via Ansible.
