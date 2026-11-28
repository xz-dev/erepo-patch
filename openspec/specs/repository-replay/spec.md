# repository-replay Specification

## Purpose

Apply temporary patches to the right synchronized repository without guessing paths, silently weakening baseline checks, or losing the last proven successful state.

## Requirements

### Requirement: Apply scoped entries after Portage synchronization or on demand
`erepo-patch apply [all|repo]` SHALL default to all repositories with registrations. A named scope SHALL affect only that canonical repository. Within each repository, replay SHALL attempt entries in registration order, from earliest to latest. A successful `add --force` on an existing entry SHALL move it to the end of its repository's order, without reordering other entries. The distribution SHALL supply an executable global hook, `/etc/portage/postsync.d/10-erepo-patch`. For a native Portage invocation the hook SHALL attempt normal `apply all` whenever Portage calls it, even after a failed or mixed sync: invocation is not evidence of success and normal checks still apply. `erepo-patch sync` SHALL invoke `emerge --sync` and arrange exactly one replay only when that process exits successfully, even when the supplied hook is installed. Manual and automatic replay SHALL resolve target locations from Portage rather than assuming `/var/db/repos/`.

#### Scenario: Nonstandard repository path
- **WHEN** Portage reports `/srv/repos/zh` for `gentoo-zh` and a user runs `erepo-patch apply gentoozh`
- **THEN** only entries for `gentoo-zh` are processed, at `/srv/repos/zh`; `apply` with no argument and `apply all` instead process all registered repositories

#### Scenario: Force-refresh moves a patch to its repository queue tail
- **WHEN** patches A, B, and C were registered in that order for one repository and the user successfully runs `add B --force`
- **THEN** manual replay and the post-sync hook attempt A, C, and B in that order; repeating `add` without `--force` or a failed refresh does not change the order

#### Scenario: Native sync and wrapper
- **WHEN** the user runs native `emerge --sync` with the supplied hook, or uses `erepo-patch sync` with the hook installed
- **THEN** a successful sync triggers one logical replay, not one via the hook plus another via the wrapper

#### Scenario: Failed sync through the native command or wrapper
- **WHEN** Portage calls the native global hook during a failed or partially failed `emerge --sync`
- **THEN** the hook attempts normal replay against the current repositories; the corresponding wrapper invocation instead reports the nonzero exit status and does not replay

### Requirement: Replay author subscriptions across all member states
Each scoped `apply`, including the hook path, SHALL enumerate all pages for each selected author subscription before replaying its members. Open, closed-unmerged and merged members SHALL all be considered: closing alone SHALL NOT suspend an author-selected PR. A merged change proven present in the clean target SHALL NOT be applied again; otherwise it SHALL be attempted under the usual baseline, lifecycle checks on explicitly linked issues, and patch safety rules. Members absent from the new complete set SHALL no longer be replayed through this selector. A failed enumeration SHALL NOT trigger partial replay for the subscription. Equivalent member patches selected multiple times SHALL NOT be applied twice, and membership SHALL NOT acknowledge a state change on an independent direct registration.

#### Scenario: Closed and merged members in the same run
- **WHEN** one member is closed but its patch is applicable, a second is merged upstream but absent locally, and a third is merged and proven present locally
- **THEN** replay evaluates the first two under the selector's strict or live policy, skips the third as already incorporated, and keeps the author subscription active

#### Scenario: Duplicate selection
- **WHEN** both the author subscription and a direct registration select the same PR revision
- **THEN** the repository receives at most one copy of its change and the direct entry keeps its own lifecycle and baseline result

### Requirement: Verify file history in strict mode
Strict replay SHALL compare each affected path's most recent modifying commit (or proven absence) in the synchronized target branch to that path in the selected source's baseline: the PR diff base, the parent of a selected commit, or the target snapshot at successful registration of a local file. A changed touched-file commit SHALL be a baseline conflict even if contents match or the diff still applies. Unrelated branch updates SHALL NOT cause a conflict. When the history cannot be proved the tool SHALL refuse strict replay with a distinct explanation and suggest `--live`; it SHALL NOT fall back to content hashes.

#### Scenario: A changed file, not just a changed branch tip
- **WHEN** only an unrelated file changed after the PR's base
- **THEN** strict replay remains eligible; if instead a touched file has a newer modifying commit, even one restoring the original bytes, no patch is applied and the reason is baseline conflict

#### Scenario: Different meanings of re-add
- **WHEN** an unchanged PR is re-added with `--force` after target file A moved to B
- **THEN** re-add does not substitute B for A. For a local patch, forced replacement or remove followed by a new `add` captures the current target snapshot instead; `apply` checks the effective target paths against that registration-time snapshot, not the snapshot at first replay

#### Scenario: Missing evidence
- **WHEN** a strict operation needs file history that is unavailable in an rsync tree or truncated by a shallow clone
- **THEN** it reports that the baseline cannot be verified and does not change the tree, even if the preimage has identical bytes

#### Scenario: Path creation, removal or rename
- **WHEN** a patch creates, removes, or renames a path
- **THEN** strict replay checks every old and new path whose identity is affected, including expected absence for a new destination; an unexpected existing file is not overwritten

### Requirement: Compose compatible entries in repository order
Entries that affect the same file SHALL be eligible to compose in queue order when each patch applies to the verified effects of the preceding entries. A file is not reserved exclusively by its first entry. The system SHALL retain strict upstream baseline checks independently of queue effects. If it cannot establish ownership of the existing file state or a hunk cannot apply in queue order, it SHALL report the conflict and not overwrite manual edits. Replaying an unchanged successful queue SHALL NOT reapply the effects.

#### Scenario: Two independent hunks on one tracked file
- **WHEN** A and B were registered in this order against the same upstream file and they change distinct hunks that apply in sequence
- **THEN** both changes are present after replay and a second `apply` is a no-op; if an operator alters the file independently the next replay refuses to overwrite that edit

### Requirement: Replay with registered GNU patch arguments
`add <source> --patch-args='<options>'` SHALL store an ordered argument list for that entry, including all members replayed through an author subscription. The supported matching options SHALL include strip count (`-pN`), loose whitespace (`-l`), and maximum fuzz (`-F N`) with GNU `patch` semantics. Omission SHALL preserve the normal application defaults. Baseline checks, staging and replay SHALL refer to the same effective paths after stripping. These arguments SHALL NOT bypass strict baseline checks, change the input, redirect output, change the working directory or execute shell commands. Unsupported or malformed arguments SHALL fail `add` without creating or changing an entry.

#### Scenario: Extensionless patch requires zero strip levels
- **WHEN** a user registers `./Fix` with `--patch-args='-p0 -l'`, removes the original, then runs manual or post-sync replay
- **THEN** each replay reads the owned copy with those arguments and verifies the actual target path against the same registration-time baseline; the options do not affect any other entry

#### Scenario: Numeric argument and invalid option
- **WHEN** `--patch-args='-p1 -F 0'` is supplied
- **THEN** the zero is passed as the fuzz value; an unknown option, missing numeric operand, or attempt to change the input/output/directory is rejected rather than ignored or persisted

### Requirement: Live mode bypasses only file baseline validation
`--live` SHALL allow replay against a different or unprovable file baseline. It SHALL NOT ignore upstream state checks, unsafe paths, interfering local edits or actual patch application errors. Both modes SHALL apply a complete entry or report a failure without partially applying it, and SHALL persist the last successful target baseline independently from the source baseline and notification cursor. When commit history is unavailable in live mode the successful snapshot SHALL be identified as content evidence, not as a verified commit.

#### Scenario: A live patch no longer fits
- **WHEN** a live patch changes two files and one hunk no longer applies
- **THEN** neither file is partially updated by the attempt, the entry reports a patch application conflict rather than a baseline conflict, and its last successful baseline remains unchanged

#### Scenario: Repeat and replace
- **WHEN** an unchanged patch is replayed twice on the same target, or the PR subsequently advances while its old version is still present
- **THEN** an already present owned result is not applied twice; a changed PR is evaluated against the target without stacking its previous version, and unrelated user changes are preserved or a conflict is reported

#### Scenario: Unsafe patch paths
- **WHEN** a patch would write outside the selected repository or into its Git metadata
- **THEN** replay rejects the entire entry without modifying those paths in either mode
