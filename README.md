# erepo-patch

Replay unmerged pull requests and local patches after Gentoo Portage sync. `erepo-patch` changes the **ebuild repository**, not the package source tree used by `/etc/portage/patches`.

## Install on Gentoo

Requires Python 3.10+, Portage, and Git. Install GNU `patch` if you use `--patch-args`. From a trusted checkout of this project:

```sh
sudo python3 -m venv /opt/erepo-patch
sudo /opt/erepo-patch/bin/python -m pip install .
sudo ln -s /opt/erepo-patch/bin/erepo-patch /usr/local/bin/erepo-patch
erepo-patch --help
```

To enable native `emerge --sync` integration, install the bundled executable hook. Keep `erepo-patch` on the `PATH` Portage uses, or set an absolute executable path in your installed copy of the hook.

```sh
hook=$(/opt/erepo-patch/bin/python -c 'from importlib.resources import files; print(files("erepo_patch") / "hooks/10-erepo-patch")')
sudo install -D -o root -g root -m 0755 "$hook" /etc/portage/postsync.d/10-erepo-patch
```

Use a dedicated root-owned installation rather than running code from a user-writable checkout via the hook. Execute commands as the account that owns the state directory and can write the configured repositories (normally root).

## Quick start

```sh
sudo erepo-patch add ./Fix                          # local patch, defaults to gentoo-zh
sudo erepo-patch apply gentoozh                     # same as apply gentoo-zh
sudo erepo-patch --json apply all | jq '.results'   # omit all for the same selection
sudo erepo-patch sync                               # emerge --sync, then replay once on success
```

The first `add` copies `Fix` under `/etc/erepo-patch`; the original can then be deleted. File names are case-sensitive and unique within a target repository. `add` does not check the extension or parse the local file; invalid patch bytes fail during `apply`. For an extensionless patch whose paths do not have `a/` and `b/` prefixes, you may need:

```sh
sudo erepo-patch gentoozh add ./Fix --patch-args='-p0 -l -F 0'
```

Without `--patch-args`, replay uses `git apply`. With it, GNU `patch` accepts strip count (`-pN`), loose whitespace (`-l`) and maximum fuzz (`-F N`), without arbitrary command, input or output options. Options are saved and used by manual and automatic replay.

### Pull requests, pinned commits, and authors

```sh
sudo erepo-patch add 'PR#123'                            # replace 123 with a gentoo-zh PR number
sudo erepo-patch gentoo-zh add https://github.com/gentoo-zh/overlay/pull/123
sudo erepo-patch add 'PR#123/<commit_sha>'               # replace <commit_sha> with a real hash
sudo erepo-patch add 'pR/UsEr/Alice'                     # replace Alice with the exact forge login
sudo erepo-patch add ./Fix --link https://codeberg.org/Owner/Project/issues/8
```

The first two examples are alternative spellings of one registration; do not run both without `--force`. Full GitHub, GitLab and Codeberg PR/MR and commit URLs are supported. Add an explicit target repository before `add` when it is not `gentoo-zh`. The URL selects the source; Portage selects the target path. Non-default shorthand requires a recognizable forge project in the repository's sync URI. `gentoozh` is an alias only for `gentoo-zh`.

A PR moves with its head; a commit source pins just that commit. `--live` does **not** change either choice. Author subscriptions select all PRs **authored by** the account in one target forge project, across all states. A closed member can still be attempted, while a merged result proven present locally is skipped. The `PR` and `user` keywords ignore ASCII case; the login is checked against the platform's spelling **exactly**, including case. Paths and URL payloads are not lowercased.

**Only register changes you trust.** Ebuilds can execute code when Portage uses them. Registering a moving PR trusts its future contents; subscribing by author also trusts new PRs by that account. Pin a commit to review a single immutable change.

## Ordering, baselines, and conflicts

Patches run in registration order within each repository. Compatible changes to the same file stack in that order; unchanged replay does not rewrite it. Repeating `add` for the same entry is an error. `add … --force` keeps its ID and prior success evidence, refreshes its registration, and moves it to the end of that repository's queue. A local forced refresh replaces the managed copy; a remote refresh does not replace the PR's own file baseline. Neither operation immediately applies the patch.

Strict mode verifies the last modifying commit of every touched path against the source baseline (the PR comparison base, the selected commit's parent, or the target snapshot at local registration). Changing an unrelated file does not block replay. Shallow Git history or an rsync tree can make a strict baseline unverifiable; the tool reports that rather than treating equal bytes as proof. For strict Git use, ensure the required history is present; `sync-depth = 0` avoids future shallow fetches, but an already shallow checkout may still need its history restored. Choose `--live` explicitly to skip file-history checks; it does not force incompatible hunks, bypass lifecycle checks or overwrite unrelated edits.

A directly registered PR that closes without merging, or a linked issue that closes, stops that registration until acknowledged with `add … --force`. A PR merged upstream is only retired once the synchronized target is proven to contain the change. `autoremove` removes retired registrations, not conflicts or author subscriptions. Use `remove <entry-id>` for an explicit removal. Removing a registration does not delete the original patch or reverse repository files; use an appropriate clean sync or resolve the existing changes manually.

## Sync and reporting

- The native `10-erepo-patch` hook runs whenever Portage calls it. The global hook receives no sync exit status, so even a failed native sync can cause an attempt on the current trees.
- `erepo-patch sync` runs `emerge --sync` and only replays after exit status `0`, exactly once with or without the hook installed. Portage can refuse an update in a dirty `volatile=true` Git tree before replay; the tool does not bypass that policy.
- `--watch` is on by default. A PR update shows an old-to-new commit comparison; a linked issue update points to the **earliest new comment**. Reports are emitted once per observed update. `--no-watch` suppresses these notices, not state checks or author-subscription preflight. Author preflight lists additions, removals and state changes before replay and never turns a failed listing into apparent removals.
- Tokens are optional: `GITHUB_API_KEY`, `GITLAB_API_KEY` and `codeberg_api_key`. Requests without keys are anonymous and may hit platform limits, especially when following an author in a large repository. Keys are read from the process environment and not kept in the registry. Supply them only through a trusted environment appropriate to the way you invoke the CLI or hook.

`--json` must come immediately after `erepo-patch`. Stdout is one JSON object; notices and Portage logs go to stderr. A failed operation exits nonzero, even if other entries applied successfully.

```sh
sudo erepo-patch --json apply gentoo-zh | jq -r '.updates[] | .compare_url // .first_new_comment_url'
sudo erepo-patch --json autoremove
```

## State, recovery, and removal

Back up the private `/etc/erepo-patch` directory when needed. `registry.json` contains ordered registrations, last successful replay evidence, and notification cursors. Managed patch copies contain the registered bytes, not a link to the source path. `EREPO_PATCH_STATE_DIR` can select a different state directory for a controlled fixture or separate installation. Repository paths come from Portage. Do not make the state directory writable by other users.

If publication is interrupted, the next `apply` checks the transaction record before replay. If it cannot safely restore the prior state it reports `recovery_required` and retains `transaction.json`; inspect the affected files and reconcile the worktree before retrying. Do not blindly remove the recovery record or discard local changes.

To uninstall, remove `/etc/portage/postsync.d/10-erepo-patch` first, then the symlink and the `/opt/erepo-patch` environment you installed above. Preserve `/etc/erepo-patch` unless you intend to discard its registrations and patch copies.

## Tests

```sh
python3 -m unittest discover -s tests
```

On Gentoo with `bwrap`, run `tests/portage_smoke.py` with the Python from a venv containing the built wheel. Its repositories, state and Portage configuration are disposable, and it makes no changes to host Portage state.

## License

[MIT](LICENSE)
