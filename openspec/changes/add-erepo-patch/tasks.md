## 1. Deliver the first offline CLI slice

- [x] 1.1 Package the Python 3 CLI with `pyproject.toml`, an `erepo-patch` entry point and an MIT `LICENSE`; build a wheel, install in a fresh temporary environment and run its help from outside the checkout.
- [x] 1.2 Implement repository selection via Portage and the dedicated alias, protected per-repo patch copies keyed by case-sensitive basename, and stable IDs; verify registration from a nonstandard path, delete the source and assert no original directory is stored. Test an extensionless file, alias-normalized duplicate rejection without overwrite, and the same name in two different repositories.
- [x] 1.3 Implement strict local registration and first `apply` on an isolated Git repo; verify unrelated commits pass, a touched-file commit that restores the original bytes conflicts, and removing then registering a replacement captures a fresh target snapshot. Test invalid input bytes can be registered and fail on `apply`, and a target change between registration and first replay is detected.

## 2. Resolve remote patch sources

- [x] 2.1 Parse PR/MR, full and shorthand PR-context commit, and standalone commit inputs; table-test moving versus pinned sources on GitHub, GitLab (including subgroups), and Codeberg, normalized identity, unsupported hosts, and shorthand with no upstream mapping.
- [x] 2.2 Implement read-only provider calls for patch/version, comparison base, lifecycle, comments and compare links; fixture-test each forge with multiple pages, a changing head during fetch, closed-unmerged, regular/squash merge and explicit single-commit selection.
- [x] 2.3 Add optional host-scoped `GITHUB_API_KEY`, `GITLAB_API_KEY`, `codeberg_api_key` and bounded network errors; verify anonymous public access and that keys never appear in reports, the registry or a request to the wrong host, including redirects.

- [x] 2.4 Add case-insensitive shorthand grammar and `PR/user/<login>` identity/membership resolution; table-test canonical `pR#123` and `Pr/uSeR/Alice`, exact case-sensitive login matching even on a forge that resolves `alice` to `Alice`, unchanged URL/path spelling, stable selector IDs, anonymous multi-page GitHub/GitLab/Codeberg lists in all states, and exclusion of reviewed-only or wrong-project PRs.

- [x] 2.5 Require `--force` for repeated local, remote, and author registrations; test that unforced duplicates fail without mutation, forced refresh preserves IDs and last-success data while moving each refreshed entry to its repository queue tail, and a failed local replacement leaves the old registration, position and patch usable.

## 3. Replay against verified repository state

- [x] 3.1 Resolve PR comparison bases and commit parents, checking each affected path including additions, deletes and both sides of renames; use Git fixtures to verify forced re-add of an unchanged PR does not adopt a different target baseline.
- [x] 3.2 Implement explicit `--live` and unverifiable-history handling; verify an rsync-like directory and a shallow boundary fail strict checks without silently using bytes, while live replay can succeed and records the kind of evidence actually available.
- [x] 3.3 Stage and validate entry effects and maintain distinct last-success records; test two-file hunk failure, path/metadata escape, symlink traversal and interrupted writes leave no claimed success, and a failed refresh retains the preceding success evidence.
- [x] 3.4 Recognize previously applied owned effects and replace them when a PR advances; test a double invocation, a fresh tree after sync, two overlapping entries, unrelated edits and an edited owned file without hard resets or duplicate hunks.

- [x] 3.5 Expand complete author selections and share already-applied effects; verify a closed member is attempted, a merged member absent in a lagging mirror is checked, an incorporated member is not double-applied, strict and live checks still work, and direct registrations retain independent policies/removal.

- [x] 3.6 Persist per-entry `--patch-args` and invoke GNU patch in staging for supported matching options; test `-p0`, `-l`, and `-F 0` with real fixtures, strict checks against stripped paths, manual/hook parity and author-member inheritance. Verify a bad option cannot create/change a registration, redirect I/O or run a shell, and a failed hunk leaves no rejects or partial changes in the target.

- [x] 3.7 Compose entries in repository order when separate changes affect one file; test two nonconflicting hunks, an unchanged second replay, a force refresh after prior effects, queues whose net effect cancels or repeats an intermediate file state, adjacent GNU patch hunks reordered with retained options, genuine hunk conflicts, and operator edits without loosening upstream baseline checks.

## 4. Manage retirement and report upstream changes

- [x] 4.1 Implement closure acknowledgment, linked-issue state changes, local incorporation checks and merge retirement; verify closing and force-re-adding/merging a PR, closing a cross-forge linked issue on a local patch, unavailable API and a lagging mirror produce their specified distinct outcomes.
- [x] 4.2 Implement `remove <entry-id>` and `autoremove`; verify only confirmed retired registrations are bulk-deleted and neither command deletes a user's original local patch or reverses unrelated tree changes.
- [x] 4.3 Implement default-on watches and `--no-watch`; verify first registration is quiet, three new comments yield only the earliest new comment's link, a head change yields an old-to-new comparison, a failed lookup does not lose updates, and a replay conflict does not repeat an emitted notice after restart.
- [x] 4.4 Render every operation as text or one JSON result when `--json` is first; exercise success, empty updates, mixed results and failures through subprocesses, parse stdout as exactly one document and reject misplaced flags without mutation.

- [x] 4.5 Implement persisted subscription preflight and its JSON representation; test initial enumeration, simultaneous additions/removals/state changes reported before any member write, no-change restart, empty membership, independent watch settings, and page-two anonymous access/rate-limit errors that leave the prior snapshot unchanged.

## 5. Integrate with Portage

- [x] 5.1 Ship an executable global `/etc/portage/postsync.d/10-erepo-patch` hook and share its replay path with `apply [all|repo]`; verify omitted scope equals `all`, the alias scopes to only `gentoo-zh`, repository path lookup is dynamic, and no test touches the host's live repositories or `/etc`.
- [x] 5.2 Implement `sync` with child exit handling, hook coordination and JSON-safe log routing; use an instrumented fake `emerge --sync` to verify one replay with or without the hook, no wrapper replay on failed sync, no duplicate watch report, and no stale/concurrent suppression of native hooks.
- [x] 5.3 Run the installed CLI end to end in an isolated Gentoo environment with disposable repository and config roots, including successful native and wrapper syncs, and failed/mixed syncs. Verify the named native hook runs normal replay when called even on sync failure, the wrapper skips replay after nonzero exits, and both report the expected file contents, state and output before recommending installation.

## 6. Document and publish the verified project

- [x] 6.1 Write `README.md` with install/uninstall, `10-erepo-patch` hook setup and permissions, native best-effort versus wrapper exit-status gating, first local (basename ownership, collision and `--patch-args='-p0 -l'`), PR and author-subscription runs, mixed-case shorthand, optional forge tokens and anonymous rate limits, the trust implications of following an author, baseline versus `--live`, explicit `--force` for existing registrations, watch and membership-preflight examples, conflict recovery, removal and scriptable JSON; follow the quick start from a clean installation and validate its JSON example.
- [x] 6.2 Run the complete test suite and installation smoke test; inspect the wheel and tracked release files for the license, README, working hook and absence of machine-specific data, tokens, caches or local registrations.
- [x] 6.3 After verification, publish `erepo-patch` to the intended authenticated GitHub owner as a **public** repository. Set a description (e.g. “Replay pull requests and local patches after Gentoo Portage sync”) and topics (`gentoo`, `portage`, `ebuild`, `python`, `patch-management`). Do not replace an unrelated remote; verify the public URL, default branch contents, MIT license, rendered README, description and topics through GitHub and report the URL.
