## Why

A Gentoo user who needs an unmerged ebuild change must reapply it after Portage synchronizes the repository, notice when upstream invalidates the patch, and remember when it is safe to remove. Portage supplies hooks and repository lookup, but neither a hook alone nor importing a PR once manages that lifecycle.

## What Changes

- Introduce `erepo-patch`, a Python 3 CLI for registering a GitHub PR, GitLab MR, Codeberg PR, individual commit, or copied local patch against a Portage repository.
- Store copied local patches by case-preserved filename, unique within the target repository; do not retain the source directory or require a patch extension. Require `add --force` to refresh any existing registration without changing its ID, and replay each repository in registration order with refreshed entries moved to the end. Persist optional GNU `patch` matching arguments on any registration for subsequent replays.
- Subscribe to one forge login's PRs in the selected repository with `add PR/user/<login>`. Discover every state without requiring credentials, announce membership and state changes before replay, and keep strict baseline checks. Match shorthand keywords case-insensitively while preserving URLs and paths.
- Apply registrations manually or after `emerge --sync`, using per-file commit baselines by default. Let users explicitly relax baseline checks with `--live` without changing which patch is fetched.
- Distinguish file conflicts, upstream state changes, actual patch failures, and merged entries eligible for cleanup. Report new PR commits and linked issue comments once per observed update.
- Support a first-position `--json` for every operation. Ship installation and recovery instructions, an MIT license, and a tested public GitHub repository with a description and topics.

## Capabilities

### New Capabilities

- `patch-registry`: source selection, repository aliases, re-registration, upstream state transitions, removal and cleanup.
- `repository-replay`: strict and live application, durable success records, Portage discovery, manual and post-sync operation.
- `update-reporting`: default-on watches, persistent notification cursors, human-readable and machine-readable output.

### Modified Capabilities

None.

## Impact

New project; there are no existing application files or specs to migrate. A deployed installation will read Portage configuration, write registered patches and state under `/etc/erepo-patch`, change files in explicitly targeted repository trees, and query the three supported forges. No upstream branches or PRs are modified. Publishing the verified project to GitHub is a release step, not a runtime dependency.
