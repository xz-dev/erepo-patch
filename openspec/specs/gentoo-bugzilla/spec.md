# gentoo-bugzilla Specification

## Purpose

Allow a Gentoo Bugzilla attachment to supply a fixed patch and a Gentoo bug to supply independent lifecycle and comment information.

## Requirements

### Requirement: Import one attachment by explicit ID
`add <bugs.gentoo.org attachment URL>` SHALL import only the bytes for the specified positive numeric attachment ID. Its identity SHALL be destination repository plus canonical Bugzilla host and attachment ID, not its filename, parent bug ID or URL fragment. The system SHALL store a managed copy and capture the registration-time target baseline using the local-file policy. Replay SHALL use that copy without fetching attachment contents or consulting the parent bug or the attachment's `is_obsolete` state. Unlinked attachments SHALL NOT be automatically retired when the bug closes, an attachment becomes obsolete, or a newer attachment is posted. Explicit attachment selection SHALL NOT depend on filename extension or the Bugzilla `is_patch` flag; actual applicability is checked by the patch engine.

#### Scenario: Apply after attachment or parent changes
- **WHEN** `gentoo add 'https://bugs.gentoo.org/attachment.cgi?id=456'` succeeds and Bugzilla later marks attachment 456 obsolete, posts 457, closes the parent bug or goes offline
- **THEN** without `--link` the same cached bytes are replayed without contacting Bugzilla, subject to normal strict/live and queue safety checks. No replacement attachment is selected and `autoremove` retains the entry

#### Scenario: Separate IDs, even with the same filename
- **WHEN** attachments 456 and 457 both have filename `Fix.patch` and both are explicitly registered
- **THEN** they remain separate entries and copies, and neither replaces a local `Fix.patch`. An equivalent URL for attachment 456 is a duplicate unless `--force` is supplied

#### Scenario: Failed import or forced refresh
- **WHEN** an attachment is missing, private/unavailable, malformed, too large for the bounded importer, or the copy/registry cannot be saved
- **THEN** `add` fails without altering the target, a previous usable copy, queue order, or success record. A successful forced refresh of the same ID replaces the managed bytes and registration baseline, preserves entry ID and prior success evidence, and moves the entry to the queue tail

### Requirement: Track bugs only through an explicit link
`--link <bugs.gentoo.org bug URL>` SHALL use the bug ID to observe open/closed state and (when watched) new comments. A new closure SHALL be an issue-state conflict, never evidence of incorporation or grounds for `autoremove`; `add --force` can acknowledge closure. Initial registration SHALL be quiet. On subsequent observations the earliest unseen comment SHALL supply a direct comment link for the existing `issue_update` output, at most once per successful observation. `--no-watch` SHALL suppress comment notifications but not status checks. Transport or permission failures SHALL NOT advance the cursor or be treated as closure.

#### Scenario: Bug, attachment and comment anchors are different objects
- **WHEN** a user supplies `show_bug.cgi?id=123#c4` to `--link` and `attachment.cgi?id=456` to `add`
- **THEN** the link tracks bug 123 from the current observation (not just comment 4), and only attachment 456 supplies bytes. `add <bug-url>` alone SHALL be rejected without choosing from the bug's attachments; `--link <attachment-url>` SHALL be rejected without guessing a bug

#### Scenario: New comments followed by closure
- **WHEN** a watched bug acquires comments 11 and 12 since the last completed check and closes
- **THEN** the check emits one notice pointing to the earliest new comment's web anchor on that bug (not the largest comment ID), reports the issue-state conflict, and retains the registration. A subsequent unchanged check does not repeat that comment notice
