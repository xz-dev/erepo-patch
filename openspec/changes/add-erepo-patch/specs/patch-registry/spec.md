## Purpose

Let Gentoo users keep track of temporary repository patches without confusing a moving PR, an immutable commit, and an unmanaged local file.

## ADDED Requirements

### Requirement: Register a source for a Portage repository
The CLI SHALL accept `erepo-patch [repo] add <source> [--live] [--watch|--no-watch] [--link <issue-url>] [--patch-args='<options>'] [--force]`. The omitted repository SHALL be `gentoo-zh`; `gentoozh` SHALL be an explicit alias for that name, not a general normalization rule. Successful registration SHALL return a stable entry ID. Re-adding the same entry without `--force` SHALL fail with a duplicate error and leave its data unchanged. With `--force` it SHALL refresh the existing entry and preserve its ID and last-success evidence, and move it to the end of the target repository's apply order. A failed refresh SHALL leave its position unchanged. It SHALL NOT write to the target repository or weaken replay safeguards.

#### Scenario: Shorthand for the default repository
- **WHEN** a user adds `PR#123` and later runs `gentoozh add https://github.com/gentoo-zh/overlay/pull/123`
- **THEN** both refer to one entry targeting `gentoo-zh`; the second command fails without changing the record, and succeeds as a refresh with `--force`

#### Scenario: Source hosted elsewhere
- **WHEN** a user explicitly selects a configured local repository and supplies a full source URL from GitHub, GitLab, or Codeberg
- **THEN** the URL identifies the upstream source, not a replacement for the selected local destination

### Requirement: Case-insensitive shorthand, literal payloads
The CLI SHALL recognize shorthand keywords in `add` source arguments without regard to ASCII case and display them in canonical form (e.g. `PR#123`, `PR/user/<login>`). This applies to recognized keywords such as `PR`, `user`, and `issue` wherever the grammar accepts them; it does not introduce an issue as a patch source. URLs, local paths and opaque identifiers SHALL NOT be lowercased. For author selectors the CLI SHALL send the login unchanged and require an exact case-sensitive match against the forge's returned login. It SHALL reject a case mismatch even if the forge resolves it, without registering the author.

#### Scenario: Equivalent shorthand without damaging case-sensitive inputs
- **WHEN** a user enters `pR#123`, `Pr/uSeR/Alice`, `./Fix.patch` or an HTTPS URL with a mixed-case path
- **THEN** the first two use the canonical selectors `PR#123` and `PR/user/<canonical-login>`; the file is opened as `./Fix.patch` but registered as `Fix.patch`, and the URL retains its path spelling

#### Scenario: Forge accepts an inexact login
- **WHEN** the user enters `pR/UsEr/alice` and the forge returns the account login `Alice`
- **THEN** the CLI sends `alice` unchanged, reports the mismatch, and creates no registration. With `pR/UsEr/Alice` it registers and displays `PR/user/Alice`

### Requirement: Subscribe to all PRs by one author in one repository
`add PR/user/<login>` SHALL register a persistent selector for PRs (including GitLab MRs) **authored by** that account in the selected repository's mapped forge project. It SHALL use the platform login, not a numeric account ID, and use the same repository mapping/default as `PR#<number>`. An empty membership is valid. The selector SHALL survive members closing, merging or disappearing; `autoremove` SHALL NOT remove it on those grounds. `remove` of the selector SHALL NOT unregister independent direct entries.

#### Scenario: Author scope on each supported forge
- **WHEN** the selected project contains open, closed-unmerged and merged requests by Alice, a request Alice only reviewed, and Alice has other requests elsewhere
- **THEN** the selector returns all three authored states in this project only, excluding reviewed-only and other-project requests; registering the same canonical selector again requires `--force` and refreshes a single subscription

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
A PR or MR reference SHALL follow the current PR diff. `PR#<number>/<commit_id>`, a supported commit-in-PR URL, and a standalone commit URL SHALL select the individual commit's change, not the cumulative PR diff. A local patch SHALL be copied under `/etc/erepo-patch` and SHALL not depend on its original file after registration. `--live` SHALL NOT change any of these source selection rules.

#### Scenario: A PR gains a commit
- **WHEN** a registered PR advances from head H1 to H2
- **THEN** the next replay evaluates the current PR diff at H2, with or without `--live`; an entry pinned to H1 still selects only H1

#### Scenario: A user copies a commit URL from a GitHub PR changes page
- **WHEN** the input is `https://github.com/gentoo-zh/overlay/pull/17401/changes/e4bda9ab397863e84992cd41604e60d7e3d01151`
- **THEN** the patch is the change introduced by `e4bda9ab397863e84992cd41604e60d7e3d01151`, as with the standalone `/commit/<sha>` form

#### Scenario: The original file disappears
- **WHEN** the user deletes or edits the original patch after registering it
- **THEN** replay continues to use the registered copy; to replace it directly, the user must add the replacement with `--force`

### Requirement: Distinguish acknowledged closure, merge and transient failures
For a directly registered entry with PR context the system SHALL compare the source state to the one accepted at `add`. A transition to closed without merge SHALL suspend replay and require confirmation, including in live mode. `--link` SHALL associate a GitHub, GitLab, or Codeberg issue independently of the patch source; a newly closed linked issue SHALL likewise suspend replay but identify **issue state change** as the reason. A successful `add --force` for an existing entry SHALL acknowledge the observed closed state. A verified merge SHALL take precedence over closure and lead to retirement once the target has received the upstream change. An unavailable API SHALL NOT count as a closure, merge or acknowledgment.

#### Scenario: Closure acknowledged without overriding the file baseline
- **WHEN** an open PR closes without merging, and the user re-adds the same now-closed PR with `--force`
- **THEN** replay initially reports the PR state conflict, then resumes eligibility without repeatedly reporting that closure; forced re-add still enforces the PR's own file baseline

#### Scenario: Issue linked to a local file closes
- **WHEN** a local file registration links an open Codeberg issue which then closes
- **THEN** replay stops with the linked issue URL and issue-state reason, and `autoremove` retains the entry

#### Scenario: Merge with a lagging mirror
- **WHEN** a merge is confirmed but the just-synced target does not yet contain the upstream change
- **THEN** the entry is not yet removable; once incorporation is verified in the unpatched target, it retires and is not replayed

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
