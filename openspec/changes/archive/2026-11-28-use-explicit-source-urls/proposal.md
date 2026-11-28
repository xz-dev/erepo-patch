## Why

Portage's `sync-uri` identifies a mirror used to update a local tree, not the project where patches are reviewed. One `gentoo` tree can consume PR #123 from both GitHub and Codeberg; guessing a forge from the sync URI can select the wrong change. Gentoo Bugzilla also separates a bug's discussion from the bytes in any one attachment.

## What Changes

- **BREAKING (new `add` inputs only):** require an explicit source URL for remote registrations. Reject `PR#123`, `PR#123/<sha>` and `PR/user/Alice`, including mixed-case variants, with guidance on the new syntax. Keep local file inputs, the default `gentoo-zh` destination and its `gentoozh` alias. Do not add a binding table or infer a forge project from `repos.conf`.
- Accept supported links copied from a browser, including a missing scheme, `http://`, a recognized `www.` alias and line/comment fragments. Canonicalize to HTTPS; preserve identifiers and meaningful query parameters. A commit link inside a PR selects only that commit and keeps the PR context; a standalone commit does not acquire PR context.
- Replace the author shorthand with `add <forge-project-url> --author <same-forge-profile-url>`; keep exact, case-sensitive login verification and project-scoped enumeration across all states.
- Accept a specific Gentoo Bugzilla attachment as a fixed, locally stored patch source. Accept a Gentoo bug URL separately via `--link`. Neither an obsolete attachment nor a closed bug is proof of a merge. Without an explicit link, replay needs only the registered attachment copy.
- Keep existing registrations working without re-adding them, resetting watch cursors, changing queue order, or storing a copy of Portage's repository configuration. Canonically equivalent URLs address the existing entry under the usual duplicate/`--force` rules.

## Capabilities

### New Capabilities

- `gentoo-bugzilla`: import one attachment by ID and optionally track a bug's status and new comments.

### Modified Capabilities

- `patch-registry`: change the public `add` grammar and URL identity rules; preserve existing persisted entries and replay semantics.
- `update-reporting`: replace the now-invalid shorthand example in the JSON CLI contract. The output format and global `--json` position do not change.

## Impact

`src/erepo_patch/source.py`, CLI registration, managed patch storage, issue observation, tests and public README examples are affected. The Portage hook, target path lookup, ordered replay engine and Git history checks do not need new policies. The released baseline is in the completed, not-yet-archived `add-erepo-patch` change: integrate its specs before archiving this delta. No modifications to that change or the separate CI proposal are part of this work.
