# update-reporting Specification

## Purpose

Show what changed upstream since the previous check exactly once in normal operation, and give scripts an unambiguous way to consume every command's results.

## Requirements

### Requirement: Default-on watch with separate notification progress
Registrations SHALL enable `--watch` by default and accept `--no-watch`. Initial registration SHALL record the current observation without reporting historical activity. During manual or automatic replay the CLI SHALL emit at most one update per watched source per check: a PR head change with old and new revisions and a comparison link, or an issue update linking directly to the earliest comment not reported by the preceding successful check. It SHALL persist notification progress separately from replay success. No read/acknowledge command SHALL be required.

#### Scenario: Multiple new issue comments
- **WHEN** the registration knows comment 10, comments 11, 12 and 13 arrive (possibly across pages), and replay runs twice
- **THEN** the first run prints one `issue update` linking to comment 11, not 13; the second prints none for these comments, including after restarting the CLI

#### Scenario: PR head changed but cannot be applied
- **WHEN** a watched PR advances from H1 to H2 but its target file now conflicts
- **THEN** the run reports both `PR update` for H1...H2 and the replay conflict; the next check at H2 does not repeat that update

#### Scenario: Check fails or notifications are disabled
- **WHEN** an issue check fails before all new comments can be established
- **THEN** the cursor for that source is not advanced, permitting the missing update to be reported after recovery; `--no-watch` suppresses notifications without disabling lifecycle checks

### Requirement: Announce author membership changes before replay
For each author subscription the CLI SHALL compare the current complete set of PR identities and states with the snapshot from its previous `apply` that successfully enumerated and reported that set. Before replaying its members, it SHALL announce additions, removals, and transitions between open, closed-unmerged, and merged, without prompting. On first apply it SHALL identify the initial set rather than claim a historical change. This preflight is separate from optional `--watch` notifications about commits/comments and from individual patch success. A fetch failure, rate limit, or incomplete page sequence SHALL NOT announce removals or advance the snapshot. In JSON mode the single result SHALL include structured `preflight` records that identify selector, member PR URLs, and old/new states as applicable.

#### Scenario: A mixed change since the last apply
- **WHEN** the last complete apply saw #8 open and #9 closed, and the next enumeration returns #8 closed and #10 open
- **THEN** before patching it announces #8 open → closed, #9 removed, and #10 added; no confirmation is requested and a subsequent unchanged apply does not repeat the announcement even if #10 had a patch conflict

#### Scenario: Anonymous pagination is rate-limited
- **WHEN** an anonymous request gets page one but the forge refuses page two with a rate-limit response
- **THEN** the command reports the provider error, does not treat unseen PRs as removed, and retries against the previous complete snapshot on the next apply

### Requirement: First-position JSON output across operations
Every operation (`add`, `apply`, `sync`, `remove`, `autoremove`) SHALL accept `--json` only as the first argument after the executable. In JSON mode stdout SHALL contain one JSON object, including for no changes or a reported failure; human diagnostics and child command output SHALL NOT contaminate it. The result SHALL identify command, success, entry outcomes, updates, and errors, with a nonzero exit status for failed operations. The same targeting, notifications and mutations SHALL result as in text mode.

#### Scenario: Valid positions and errors
- **WHEN** invoked as `erepo-patch --json apply gentoozh` or `erepo-patch --json gentoo-zh add https://github.com/gentoo-zh/overlay/pull/123`
- **THEN** stdout parses as one JSON result; `erepo-patch apply --json` and `erepo-patch gentoo-zh --json add <url>` instead fail with a usage error before making changes

#### Scenario: New add contract applies to JSON callers
- **WHEN** `erepo-patch --json add PR#123` is invoked after upgrading
- **THEN** it returns a single machine-readable error and nonzero status explaining the required URL form; it does not reinterpret the argument as a local file or modify an existing registration

#### Scenario: Script consumes a sync report
- **WHEN** `erepo-patch --json sync` invokes a noisy Portage child and receives an issue update and a PR update
- **THEN** the single stdout object has an `updates` array with typed `issue_update` (`first_new_comment_url`) and `pr_update` (`from_commit`, `to_commit`, `compare_url`) records; a later clean run has `updates: []`, and Portage logs are not part of stdout
