<!-- markdownlint-disable MD041 -->

<!-- This repo is public. Redact secrets, private addresses and personal
details throughout. A sentence per section can be enough. -->

## Problem or goal

<!-- What is wrong or missing? For a fix, show the log line, alert or metric
that demonstrates it. Link any related issue or PR this depends on. -->

## What changes

<!-- What will happen after deployment, and how does the change achieve it?
Call out rollout effects such as restarts, downtime or changed access. -->

## Why this approach

<!-- Separate the request from your decisions. What constraint or evidence
drove the choice? Explain any trade-off and flag assumptions to confirm.
Link upstream docs for behavior you configure or say none apply. -->

## Verification

<!-- What did you check and observe? For example, which part of the rendered
diff confirms the intended behavior? Say what remains untested and how to
tell after rollout whether it worked. -->

## Manual steps

<!-- Write "None" or list what Flux won't do as an ordered checklist, one box
per action. Use **Before merging** and **After merging** only where needed.
Include migrations and Ansible playbooks. For OpenBao, list paths and key
names only. Put commands in code blocks under their steps. -->

## Rollback

<!-- Start with **Revert sufficient** or **Revert insufficient**. Explain
what a revert PR would leave behind or fail to recover and how to address
it, especially for migrations, deleted volumes or databases, key rotations
and irreversible upgrades. -->
