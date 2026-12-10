<!-- markdownlint-disable MD041 -->

## Summary

<!-- What changes and why. For a fix, include the evidence: the error, alert,
log line or metric that shows the problem. -->

## Manual steps

<!-- Anything Flux will not do by itself, as a checklist with one box per
action, in order: OpenBao secrets to create (path and keys), data migrations,
Ansible playbooks to run. Replace "None" if there are manual steps. Include
**Before merging** and **After merging** headings only when they have steps.
Put commands in a code block under their step. Keep rollback instructions as
text below the checklist. -->

None

## Revertability

<!-- Keep the change safe to undo with `git revert` whenever possible. If
reverting would not restore the previous state, say why and how to roll back:
data or schema migrations, deleted volumes or databases, rotated or removed
secrets and keys, irreversible upgrades. Write "Revertable" otherwise. -->

Revertable

## Upstream docs

<!-- Link the upstream documentation for any application behavior this PR
configures or changes, such as an OIDC integration, a chart value or a feature
flag. Write "n/a" if none. -->
