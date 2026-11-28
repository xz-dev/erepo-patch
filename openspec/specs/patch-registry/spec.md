# patch-registry Specification

## Purpose

Let Gentoo users keep track of temporary repository patches without confusing a moving PR, an immutable commit, and an unmanaged local file.

## Requirements

### Requirement: Register a source for a Portage repository
The CLI SHALL accept `erepo-patch [repo] add <source> [--author <profile-url>] [--live] [--watch|--no-watch] [--link <issue-or-bug-url>] [--patch-args='<options>'] [--force]`. The target SHALL be the configured Portage repository, whether configured manually or via eselect; the default SHALL remain `gentoo-zh`, with `gentoozh` as its dedicated alias. Remote inputs SHALL explicitly identify their source; neither `sync-uri` nor a local-repository-to-forge binding SHALL be needed or consulted to select a source. Local files SHALL remain valid inputs. Registration SHALL return a stable entry ID. Equivalent sources in one target SHALL be duplicates: without `--force`, fail without mutation; with `--force`, refresh the existing ID, preserve last-success evidence and move it to that target's queue tail. Failed refresh SHALL leave its position unchanged. `add` SHALL NOT apply a patch or weaken replay safeguards.

#### Scenario: Shorthand for the default repository
- **WHEN** a user first tries `add PR#123`, then runs `add https://github.com/gentoo-zh/overlay/pull/123`, and finally repeats the explicit URL as `gentoozh add`
- **THEN** the shorthand is rejected, the explicit URL registers against `gentoo-zh`, and the alias refers to the same registration, which requires `--force` to refresh

#### Scenario: Source hosted elsewhere
- **WHEN** a user explicitly selects a configured local repository and supplies a full source URL from GitHub, GitLab, or Codeberg
- **THEN** the URL identifies the upstream source, not a replacement for the selected local destination

#### Scenario: Two PRs with the same number and one destination
- **WHEN** a user adds `https://github.com/gentoo/gentoo/pull/123` and `https://codeberg.org/gentoo/gentoo/pulls/123` to `gentoo`, which syncs from a third project or via rsync
- **THEN** the CLI registers two distinct sources in the same target queue and obtains the target location from Portage; it neither infers a source from the mirror nor changes its configuration

#### Scenario: Old input is rejected, not reinterpreted as a file
- **WHEN** a user supplies `pR#123`, `PR#123/<sha>` or `Pr/uSeR/Alice` to `add`, even with `--force`
- **THEN** the CLI returns a usage error pointing to the explicit URL equivalent and does not register a file, change any entry, or look up a default forge; `./PR#123` still explicitly denotes a local file

### Requirement: Subscribe to all PRs by one author in one repository
`add <forge-project-url> --author <profile-url>` SHALL select PRs/MRs authored by the exact profile login in the specified project on the same supported forge. The CLI SHALL send the login unchanged, require an exact case-sensitive match in the response, and track the account by its stable platform ID within that project and destination. Empty membership SHALL be valid. Existing all-state enumeration, preflight, and independent direct registrations SHALL be preserved: closure, merge, or disappearance of members SHALL NOT retire the selector, and removing it SHALL NOT unregister independently registered PRs.

#### Scenario: Author scope on each supported forge
- **WHEN** a user adds `https://github.com/gentoo/gentoo --author https://github.com/Alice`, or the equivalent project/profile pair on Codeberg or GitLab (including a GitLab subgroup project)
- **THEN** only Alice's authored requests in that project across all states are selected; reviewed-only requests and other projects are excluded. Re-registration of the same account and project requires `--force`

#### Scenario: Pasted project PR list is not itself a patch
- **WHEN** `https://codeberg.org/gentoo/gentoo/pulls` is supplied with `--author https://codeberg.org/Alice`
- **THEN** the project list view identifies the same author scope as the project root, not a single PR. Without `--author`, a bare project or PR list URL is rejected with guidance to choose an individual PR or supply an author

#### Scenario: Invalid scope or login
- **WHEN** only a profile is supplied, `--author` is used on a PR instead of a project, the profile belongs to another host, or the forge returns `Alice` for the supplied login `alice`
- **THEN** registration fails without altering the queue; the CLI does not choose a project, guess a login, or search all projects on the host

### Requirement: Copy local inputs under repository-unique patch names
For a local source, `add` SHALL copy the input bytes under `/etc/erepo-patch` and identify the patch by the exact, case-sensitive basename in its canonical target repository. It SHALL NOT retain the source path, require any filename extension, sniff MIME or magic bytes, or interpret the patch at registration. `add` SHALL reject an occupied local patch name without replacing the copy or its settings, even when the input is identical, unless `--force` is supplied. A successful forced replacement SHALL replace the managed bytes and capture the target baseline at that registration, without creating a second entry. Failure replacing the bytes or saving the registration SHALL leave the old entry and its usable copy intact. Different repositories SHALL be able to register the same name independently.

#### Scenario: Extensionless input with no source directory retained
- **WHEN** a user adds `/home/alice/downloads/Fix` and deletes the original
- **THEN** the registry and its local-source display identify `Fix` without its source directory; replay reads the owned copy. If its bytes are not an applicable patch, `apply` reports the failure, not an `add` file-type check

#### Scenario: Two directories, one patch name
- **WHEN** `gentoozh add /one/Fix` succeeds and `gentoo-zh add /two/Fix` is attempted
- **THEN** the second command reports a duplicate name and leaves the first entry untouched; a different target repository can independently accept `/two/Fix`

#### Scenario: Forced replacement leaves the target unchanged
- **WHEN** `add /two/Fix --force` replaces a local entry named `Fix`
- **THEN** its existing ID refers to the new managed bytes and registration baseline; the original source paths and target tree are not modified

### Requirement: Follow PRs, pin commits, and copy files
A PR/MR URL SHALL follow its current diff. A supported PR/MR commit URL SHALL pin the selected individual commit while retaining its PR context for lifecycle and notifications; a standalone commit URL SHALL pin only the commit without guessing any associated PR. Local files SHALL continue to be copied under `/etc/erepo-patch` without retaining the original path. `--live` SHALL NOT change any source selection rule.

#### Scenario: A PR gains a commit
- **WHEN** a registered PR advances from head H1 to H2
- **THEN** the next replay evaluates the current PR diff at H2, with or without `--live`; an entry pinned to H1 still selects only H1

#### Scenario: A user copies a commit URL from a GitHub PR changes page
- **WHEN** the input is `https://github.com/gentoo-zh/overlay/pull/17401/changes/e4bda9ab397863e84992cd41604e60d7e3d01151`
- **THEN** the patch contains only the selected commit's change, as with the standalone `/commit/<sha>` form, while the registration retains PR #17401 for lifecycle and notifications

#### Scenario: Copied line links and meaningful commit queries
- **WHEN** a user adds a GitHub `/pull/17401/changes/<sha>#L100-L200`, a Codeberg `/pulls/17/commits/<sha>#L100`, or a GitLab `/-/merge_requests/17/diffs?commit_id=<sha>#line-note` URL
- **THEN** the same individual commit and PR/MR context are selected with or without the fragment. By contrast, a plain PR URL follows its advancing head and a standalone commit URL stays pinned even if several PRs mention it

#### Scenario: The original file disappears
- **WHEN** a user adds `./Fix.patch` and later edits, moves or deletes the original
- **THEN** replay still uses the managed `Fix.patch`; only an explicit forced replacement can replace that copy in place

### Requirement: Distinguish acknowledged closure, merge and transient failures
For direct PR context the system SHALL compare the observed state to the one accepted at `add`. A newly closed, unmerged PR SHALL suspend replay, even with `--live`. `--link` SHALL independently accept a GitHub, GitLab or Codeberg issue URL or a `bugs.gentoo.org` bug URL. A newly closed linked issue/bug SHALL suspend replay with an issue-state reason, not a file conflict. Successful forced re-registration SHALL acknowledge the observed closed state without weakening file checks. Verified PR merge SHALL take precedence over closure and retire only after the clean target contains the change. An unavailable API SHALL NOT count as a closure, merge or acknowledgment.

#### Scenario: Closure acknowledged without overriding the file baseline
- **WHEN** a direct PR closes without merging and the user force-adds its explicit URL
- **THEN** replay initially reports the PR state conflict and then resumes eligibility while enforcing the PR's original file baseline

#### Scenario: Issue linked to a local file closes
- **WHEN** a registered file links an open Codeberg issue or Gentoo bug which later closes
- **THEN** replay stops with the linked URL and issue-state reason and `autoremove` retains the entry

#### Scenario: Merge with a lagging mirror
- **WHEN** a merge is confirmed upstream but the unpatched target has not received the change
- **THEN** the pin is retained until incorporation is verified; prior locally patched bytes are not proof

### Requirement: Read forge metadata without exposing access keys
The CLI SHALL support GitHub PRs and issues, GitLab MRs and issues, and Codeberg PRs and issues. It SHALL accept optional `GITHUB_API_KEY`, `GITLAB_API_KEY`, and `codeberg_api_key`, use each key only for its intended API, and never store or display the keys in registry data, diagnostics or JSON. When no key is configured, the CLI SHALL make normal anonymous API requests, including for author lookup and pagination; it SHALL NOT require a key as a precondition. If the forge restricts access or rate-limits the request, the CLI SHALL report the forge and the returned status/reason in the selected output mode, without leaking secrets.

#### Scenario: Authentication or rate limit failure
- **WHEN** a forge rejects the configured key or rate-limits a query
- **THEN** the affected entry reports a lookup failure without leaking the key or treating the failure as a lifecycle transition

### Requirement: Manual removal and automatic cleanup are distinct
`erepo-patch remove <entry-id>` SHALL unregister a selected entry in any state. `erepo-patch autoremove` SHALL remove only retired entries. Both SHALL remove owned registration data without deleting user source files, undoing arbitrary edits in the target tree, or making upstream changes.

#### Scenario: Mixed states
- **WHEN** `autoremove` runs with one retired, one conflicting, and one active registration
- **THEN** only the retired registration is removed; an explicit `remove` can unregister the conflicting one, and removed entries are not replayed on the next sync

### Requirement: Normalize only supported URL authorities and browser decorations
The CLI SHALL recognize supported URLs with HTTPS, HTTP, or no scheme and a known host, with an optional single `www.` alias; it SHALL use the canonical HTTPS origin even when input uses HTTP. It SHALL parse the entire authority and typed route, never find a supported host by substring. It SHALL ignore display-only fragments (including line ranges), discard irrelevant presentation parameters, and preserve object-selecting query values, path spelling and login case. Ambiguous, missing or invalid identity parameters, userinfo, unsupported ports/hosts, path traversal, and unrecognized routes SHALL fail rather than become local paths or fetch a different object. Explicit filesystem paths SHALL remain literal.

#### Scenario: Equivalent spellings
- **WHEN** `www.github.com/Owner/Project/pull/12/files#diff-abc`, `http://github.com/Owner/Project/pull/12` and the canonical HTTPS PR URL are supplied to the same target
- **THEN** all identify the same PR and follow normal duplicate rules; no bytes or credentials are sent over HTTP. A standalone `/commit/<sha>` remains distinct from that same SHA selected within the PR

#### Scenario: Lookalike or misplaced host
- **WHEN** a URL uses `github.com.example.org`, embeds `github.com` inside another host's path, or includes URL userinfo
- **THEN** the CLI rejects the input before network access or state changes. It does not normalize arbitrary prefixes by scanning for a forge name

### Requirement: Replay previously registered sources without re-registration
The system SHALL interpret existing registrations by their persisted source fields, not by parsing their display labels or the target's current sync URI. Upgrading alone SHALL NOT change entry IDs, order, settings, owned bytes, success receipts, watch cursors or author membership snapshots. Manual/hook replay, removal and cleanup SHALL continue to work under their existing conditions.

#### Scenario: Existing shorthand record meets its new URL
- **WHEN** a registry contains a PR labeled `PR#123`, a PR-context commit, and an author labeled `PR/user/Alice` created before the change
- **THEN** they replay with their stored host, project, number/commit or account ID. Adding an equivalent explicit source again is a duplicate; `--force` updates the same ID under normal refresh rules rather than creating a second registration
