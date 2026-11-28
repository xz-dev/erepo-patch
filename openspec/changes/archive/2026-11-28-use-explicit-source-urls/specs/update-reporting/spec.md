## MODIFIED Requirements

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
