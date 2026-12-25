# Bootstrap

`mise run flux:bootstrap` installs Flux from `helmfile.yaml` and creates the
`flux-system/sops-age` Secret. The Secret gets only the identity in
`SOPS_AGE_KEY_FILE` that matches the recipient in `.sops.yaml`, so the file
can also hold old identities and keys for other projects.

## Rotate the SOPS age key

1. Generate a new identity with `age-keygen`, append it to
   `SOPS_AGE_KEY_FILE` and back it up offline.
2. Add it to the live `sops-age` Secret as another `.agekey` entry, keeping
   the current one.
3. Point `.sops.yaml` at the new recipient and switch every `*.sops.yaml`
   file to it with `sops rotate -i --add-age <new> --rm-age <old> <file>`.
4. Give every credential in those files a new value. Git history keeps the
   old values encrypted to the old identity, so re-encrypting them is not
   enough.
   - OpenBao seal key: add a new key with a new ID as `current_key` and keep the
     old one as `previous_key`, with its ID as `previous_key_id`. Remove the old
     key in a later change, after OpenBao unseals with the new one alone.
   - k3s token: after merging, run `mise run ansible:rotate-token` instead of
     editing the value.
5. Merge, and confirm Flux and Ansible decrypt with the new identity.
6. Remove the old entry from the live `sops-age` Secret. Keep the old
   identity in `SOPS_AGE_KEY_FILE` and the offline backup: snapshots taken
   before the credentials changed still need values only it decrypts.
