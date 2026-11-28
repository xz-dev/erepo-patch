## 1. Separate pasted URLs from local destinations

- [x] 1.1 Introduce role-aware URL parsing in `source.py` for patch, project, profile and tracker inputs. Table-test HTTPS, HTTP, schemeless and `www.` spellings, pasted anchors and preserved case; verify invalid schemes, userinfo, misleading hosts, unsafe segments and conflicting identity parameters fail before any network call.
- [x] 1.2 Remove the shorthand-to-forge lookup from new `add` invocations while keeping Portage target resolution and local file handling unchanged. Use one disposable target with a different sync mirror to register GitHub and Codeberg PR #123 as distinct entries; verify mixed-case legacy shorthand fails in text and first-position JSON modes with replacement syntax and no mutation, and `./PR#123` still denotes a file.
- [x] 1.3 Canonicalize forge inputs without losing the selected object. For each forge, test a moving PR, a pinned commit inside a PR, and a standalone commit with the same SHA; include GitLab subgroup paths and `diffs?commit_id=…`, browser line fragments, full-SHA resolution, and duplicate/force behavior across equivalent URL spellings.

## 2. Scope author subscriptions and preserve existing registrations

- [x] 2.1 Add `add <project-url> --author <profile-url>` and pass the explicit project and exactly spelled login to the existing author resolver. Fixture-test the project root and supported PR-list URL on each forge, empty and all-state membership, and rejection of a bare profile, ambiguous project without an author, PR instead of project, cross-host profile, and login case mismatch.
- [x] 2.2 Load a registry fixture in the format of the released CLI, with shorthand display labels, a PR-context commit, an author membership snapshot, queue receipts and watch cursors. Verify loading does not rewrite it, manual and hook replay use persisted identities, equivalent URL adds without `--force` leave the registry unchanged, and forced refresh retains the same ID and success evidence while moving the entry to the queue tail. Verify removal and retirement still use their existing rules.

## 3. Import fixed Gentoo Bugzilla attachments

- [x] 3.1 Resolve `bugs.gentoo.org/attachment.cgi?id=A` to that one attachment via bounded, anonymous HTTPS reads. Fixture-test the requested and returned IDs, Base64 decoding, and missing/private, malformed, oversize or redirected responses; verify failure does not expose payloads or credentials, fall back to a bug's attachment list, or create an entry.
- [x] 3.2 Store the selected bytes in a managed slot keyed by target and attachment identity, not the filename. Test two attachment IDs and one local file with the same display filename; duplicate and forced refresh, including injected storage failure; preserve prior bytes, registration and order on failure. Verify explicit removal cleans only the owned slot and not the repository tree.
- [x] 3.3 Replay the saved bytes using the local registration-time target baseline, persisted patch arguments and normal strict/live checks. Disable outbound requests after registration and verify replay still works without a link; separately verify a changed touched-file baseline conflicts, a bad patch fails on apply, and upstream obsolescence, a new attachment or parent bug closure does not replace or retire the copy.

## 4. Link bugs independently of patch sources

- [x] 4.1 Accept `--link https://bugs.gentoo.org/show_bug.cgi?id=N` for a local file, forge source, attachment or author entry. Test bug versus attachment URL roles, preservation of the required query ID, and rejection of the wrong URL type. With `--no-watch`, verify status checks still run, a new closure suspends replay until force-acknowledged, and neither closure nor lookup failure makes an attachment eligible for `autoremove`.
- [x] 4.2 Map visible Bugzilla comments onto the existing notification contract. With distinct global comment IDs and bug-local comment numbers, verify quiet registration, a link to the earliest unseen `#cK` exactly once after multiple comments, no cursor advance after failed lookup, and valid text/JSON reports even when the linked bug also closes. Retest verified PR merge precedence with a Bugzilla link.

## 5. Verify the upgrade and document the breaking input change

- [x] 5.1 Update CLI help, README examples and existing shorthand-based tests. Include old-to-new invocations for a PR, a PR-context commit and an author, plus an attachment with and without `--link`; distinguish new registrations from legacy state and explain backup/downgrade limits. Run the documented commands with fixture responses and a disposable Portage configuration, parsing JSON stdout as one document.
- [x] 5.2 Run `python3 -m unittest discover -s tests` and the installed-wheel smoke checks in isolation. Verify local replay, queue order and force semantics, constrained API credentials, hook/wrapper behavior and JSON output have not regressed; run `openspec validate use-explicit-source-urls --strict`. Before eventual archive, verify the completed `add-erepo-patch` predecessor's baseline is present in main specs; do not archive the new change against an empty baseline.
