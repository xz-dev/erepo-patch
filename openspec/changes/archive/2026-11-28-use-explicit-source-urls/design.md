## Context

Portage already has the right target abstraction: `portage.repo_path()` asks `portageq get_repo_path`, irrespective of who wrote `repos.conf`. Only shorthand registration in `cli.register()` needs `DEFAULT_UPSTREAM`/`parse_sync_uri()` today. For example, `gentoo` can sync from `gentoo-mirror/gentoo` but accept contributions from `github.com/gentoo/gentoo` and `codeberg.org/gentoo/gentoo`. A triple of mirror, target directory and PR number cannot identify which forge owns that PR. See [eselect repository](https://wiki.gentoo.org/wiki/Eselect/Repository).

The shipped registration/replay split is useful: `Source` describes parsed input, while `replay_entry()` reconstructs a source from structured registry fields. `Registry.remote_entry()` compares remote identities independently of display labels and author login spelling. `lifecycle.linked_issue()` currently assumes a project-scoped forge issue, and `Registry.patch_path()` / `remove()` implement managed files specifically for `kind=local`. These are the integration points; changing Portage configuration or the queue algorithm does not solve input ambiguity.

## Goals / Non-Goals

- Make an input sufficient to choose exactly one source or author scope. A source URL must never silently select or add a local Portage target. Continue accepting explicit source URLs from a project different from the sync mirror.
- Preserve local files, previously registered sources, normal duplicate/force semantics, strict/live replay, queue safety and output contracts. This is a breaking **input** change, not a forced migration of existing queues.
- No upstream binding table, self-hosted forge autodetection, cross-project author search, Git branch inference from commit membership, arbitrary patch-download URLs, private Bugzilla authentication, or automatic attachment replacement. No CI, release or sync-policy changes.

## Decisions

### Parse the authority once, then parse by argument role

Use the standard URL parser and a small explicit host/route table, not substring matching. Normalize optional `http://`, `https://`, missing scheme, host case and a single `www.` alias only for the supported hosts. Validate authority (no userinfo; no non-default port), reject control characters and unsafe path segments including encoded separators/traversal, and dispatch only after resolving the canonical host. Reject conflicting identity selectors (including repeated `id`/`commit_id` values); do not send user query parameters/credentials onward. HTTP input is a spelling, **not** permission to make a plaintext request. Build API/download URLs from validated identity and constrain redirects/origins; never send a forge key to Bugzilla or a different forge.

Explicit filesystem paths (`./`, `../`, absolute paths) bypass remote recognition and preserve case. Ordinary local basenames remain local. Treat reserved legacy selectors as errors before falling back to a file. A schemeless supported host followed by `/` denotes a URL; someone with a directory literally named `github.com` can still use `./github.com/...`. Explicit unsupported URL schemes/hosts must fail rather than cause file access. Do not change project-path case rules for already supported forge identities.

| Input role | Recognized project-relative routes (examples) | Identity / behavior |
|---|---|---|
| Patch | GitHub `/pull/N`, Codeberg `/pulls/N`, GitLab `/-/merge_requests/N` | Moving PR/MR; supported presentation tabs and fragments do not create a new identity. |
| Patch | GitHub `/pull/N/changes/SHA` or `/pull/N/commits/SHA`, Codeberg `/pulls/N/commits/SHA`, GitLab `/-/merge_requests/N/diffs?commit_id=SHA` | One immutable commit; retain PR/MR number in identity, display URL and subsequent state checks. Resolve abbreviated hashes as today. |
| Patch | GitHub/Codeberg `/commit/SHA`, GitLab `/-/commit/SHA` | Immutable commit without a PR; do not search for a matching PR. `#L100-L200` identifies a UI location, not a patch range. |
| Author | Project root or project PR-list view (`/pulls` or `/-/merge_requests`) **and** same-forge `--author` profile URL | Project path (including GitLab subgroups) plus validated account ID. Accept public profile `/<login>`; a project URL, dashboard or search as the profile is not a login. Login path remains case-sensitive. |
| Link | Existing forge issue routes, or `bugs.gentoo.org/show_bug.cgi?id=N` | Observe that issue/bug, independently of source. Fragments such as `#c4` do not change which bug is watched. |
| Patch | `bugs.gentoo.org/attachment.cgi?id=A` | Download attachment A, even if a view-only parameter is present. Do not follow other attachments or scrape browser HTML. |

Canonicalize the **recognized object**, not all text after `pull/N`: dropping `/commits/SHA` or GitLab's `commit_id` would silently turn a fixed registration into a moving one. Discard fragments after parsing; reject unknown or ambiguous resource routes instead of guessing. Keep `--json` first and keep optional local target and other `add` options unchanged.

### Keep identity separate from the string that was pasted

For existing forge types produce the same persisted fields as before: destination, kind, canonical host/project, and PR number, resolved commit and/or author account ID as applicable. Generate a display URL that shows both identifiers when a commit has PR context. Normalize alternate spellings before duplicate and force checks, including equivalence with an old record whose label was shorthand. Identical numbers from two platforms or projects are **not** duplicates. Do not reparse legacy labels, require old sync URIs to be available, or rewrite state on startup. If a remote PR or project later becomes inaccessible, use the existing error path rather than silently remapping it.

### Import Bugzilla bytes once; link Bugzilla state only on request

Use a small read-only adapter for public `bugs.gentoo.org`, with the [Bugzilla attachments API](https://bugzilla.readthedocs.io/en/latest/api/core/v1/attachment.html), [bug API](https://bugzilla.readthedocs.io/en/latest/api/core/v1/bug.html) and [comment API](https://bugzilla.readthedocs.io/en/latest/api/core/v1/comment.html). Resolve attachment A via `/rest/bug/attachment/A` (validate returned ID and decode the Base64 `data` with encoded/decoded bounds); never list all attachments of a bug to select one. A bounded anonymous failure reports the host and safe reason, not response contents or secrets. Use origin + attachment ID for duplicate checks and a separate managed namespace so attachment filenames cannot collide with local files or escape the state directory. Reuse atomic copy-slot publication/cleanup, capture `head(target)` at successful registration, and feed those saved bytes and baseline into the existing staging path. No automatic `--live` for attachments. A forced refresh of the same ID is an explicit replacement; a *different* ID is a new entry, never an implicit update. Remove the owned copy on `remove`, not the upstream object or existing tree effects.

A Bugzilla bug has no forge project: represent explicit bug links as a distinct tracker identity rather than synthesizing a Git project or PR number. Observe open/closed from `is_open` (or Bugzilla's status metadata with its open flag), not a guessed list of strings. Find the earliest unseen visible comment using creation time and stable ID for deduplication; use the bug-local comment number (`count`) to build `show_bug.cgi?id=N#cK`, not the globally unique REST comment ID. Reuse the current issue observation/cursor, watch and closure acknowledgment policies. If the bug is linked to a PR, existing verified PR merge precedence still applies. If an attachment alone or linked to its bug is the source, it has no PR merge signal: neither obsolete metadata, `RESOLVED/FIXED`, nor missing API data makes it eligible for `autoremove`.

## Risks / Trade-offs

- Existing scripts that call `add PR#123` will fail on the next registration → show replacement syntax for each obsolete form, including with `--json`, and update README/examples. Existing cron hooks that only invoke `apply` are unaffected.
- GitLab group pages can resemble user pages → accept a profile only in the `--author` role and only when that forge returns the exact login; require a separately parsed project. A same-host URL alone does not prove project membership.
- Attachment blobs may be large, restricted, obsolete or not valid patch data → bound transport/decode size and fail cleanly; require explicit IDs, store fixed bytes, and let replay enforce applicability and normal write boundaries. No online dependency for unlinked cached bytes.
- A newer registry may contain attachments or links that an older CLI cannot interpret → keep upgraded reads compatible with existing version-1 entries; do not claim old binaries can read new kinds. Document backing up the state directory before downgrade and restoring compatible state rather than blindly replaying unknown shapes.

## Migration Plan

1. The predecessor `add-erepo-patch` is complete but not archived, and `openspec list --specs` currently lists no main capabilities. Its shipped deltas define the exact requirement headings modified here. Archive/sync that baseline first **before integration into main specs**, then apply these deltas; do not edit or archive the predecessor as part of creating this proposal.
2. Ship the parser, scoped author registration, Bugzilla adapter, state compatibility fixtures, and updated user docs together. There is no `bind` command or registry conversion command. To force-refresh an old entry, use its corresponding explicit URL(s); do not instruct users to remove/re-add and lose their queue evidence.
3. Validate legacy entries through replay, including a forced refresh and protected state on failure, plus a network-isolated attachment replay. Smoke-test the documented CLI with a disposable state directory; do not run a live repository sync during migration.
