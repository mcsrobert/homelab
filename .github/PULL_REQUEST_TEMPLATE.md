<!-- markdownlint-disable MD041 -->

<!-- This repo is public. Redact secrets, private addresses and personal
details throughout.

Write for a reviewer who has the diff and the CI results open. Aim for one or
two sentences or short bullets per section and at most 150 words in total. The
headings, the evidence under "Problem or goal", the manual steps and the
rollback steps don't count. Exceed the limit only by the lines needed to
explain a migration, data loss or changed access. Leave out searches that
found nothing. -->

## Problem or goal

<!-- What is wrong or missing? For a fix, show the one log line, alert or
metric that demonstrates it. Link any related issue or PR this depends on. -->

## What changes

<!-- What will be different after deployment? Do not retell the diff. Call out
rollout effects such as restarts, downtime or changed access. -->

## Why this approach

<!-- Only decisions you made that a reviewer could disagree with: the reason,
the trade-off and any assumption to confirm. Link the upstream docs a decision
relies on. Write "As requested" if there are none. -->

## Verification

<!-- What did you confirm that CI does not? Say what remains untested and how
to tell after rollout whether it worked. -->

## Manual steps

<!-- Write only "None" or list what Flux won't do as an ordered checklist, one
box per action. Use **Before merging** and **After merging** only where needed.
Include migrations and Ansible playbooks. For OpenBao, list paths and key
names only. Put commands in code blocks under their steps. -->

## Rollback

<!-- Write only **Revert sufficient** if a revert PR restores everything.
Otherwise start with **Revert insufficient**, explain what it would leave
behind or fail to recover, and list the steps to address it. This matters most
for migrations, deleted volumes or databases, key rotations and irreversible
upgrades. -->
