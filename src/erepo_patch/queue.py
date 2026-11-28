"""Stage an ordered repository queue before publishing any of its effects."""

from hashlib import sha256
from pathlib import Path
import tempfile

from . import replay, transaction
from .errors import PatchError
from .portage import head
from .registry import Registry


def origin(location, revision, name, actual, receipt):
    upstream = replay.snapshot_file(location, revision, name) if revision else None
    if revision and replay.matches_git(actual, upstream):
        return actual, upstream, False
    if receipt is not None:
        before = transaction.decode(receipt["base"])
        if not revision and actual == before:
            return before, None, False
        if actual == transaction.decode(receipt["terminal"]) and (
            not revision or replay.matches_git(before, upstream)
        ):
            return before, upstream, True
    elif not revision:
        return actual, None, False
    raise PatchError(
        "patch_conflict",
        f"{name!r} is not a verified result of the registered patch queue",
    )


def replay_queue(location: Path, store: Registry, repo: str, entries: list) -> dict:
    revision = head(location)
    receipts = store.queues.get(repo, {}).get("files", {})
    before, base, upstream, working = {}, {}, {}, {}
    dirty, effects, applied, outcomes = set(), {}, {}, {}
    old_paths = {}
    for name, receipt in receipts.items():
        for group in receipt["participants"]:
            for entry_id in group:
                old_paths.setdefault(entry_id, set()).add(name)

    with tempfile.TemporaryDirectory(prefix="erepo-paths-") as tmp:
        for entry, patch, baseline in entries:
            entry_id = entry["id"]
            options = entry.get("patch_args")
            try:
                paths = replay.affected_paths(Path(tmp), patch, options)
                affected = set(paths) | old_paths.get(entry_id, set())
                for name in sorted(affected):
                    if name in working:
                        continue
                    actual = replay.read_path(location, name)
                    initial, clean, owned = origin(
                        location, revision, name, actual, receipts.get(name)
                    )
                    before[name], base[name], upstream[name], working[name] = (
                        actual,
                        initial,
                        clean,
                        initial,
                    )
                    if owned:
                        dirty.add(name)
                verified = replay.check_baseline(
                    location, revision, baseline, entry["live"], paths, upstream
                )
                digest = sha256(patch).hexdigest()
                source = entry["remote"] if entry["kind"] == "pull" else None
                key = (
                    (
                        tuple(sorted(source.items())),
                        tuple(options) if options is not None else None,
                        digest,
                    )
                    if source
                    else None
                )
                duplicate = key is not None and key in effects
                if duplicate:
                    owned, previous, participants = effects[key]
                else:
                    previous = {name: working[name] for name in paths}
                    after = replay.stage_entry(patch, paths, working, options)
                    owned = {
                        name: {
                            "before": transaction.encode(previous[name]),
                            "after": transaction.encode(new),
                        }
                        for name, new in after.items()
                        if previous[name] != new
                    }
                    working.update(after)
                    participants = []
                    effects[key if key is not None else entry_id] = (
                        owned,
                        previous,
                        participants,
                    )
                participants.append(entry_id)
                if verified:
                    evidence = {"kind": "git", "revision": revision}
                else:
                    evidence = {
                        "kind": "content",
                        "preimages": {
                            name: None
                            if prior is None
                            else sha256(prior.content).hexdigest()
                            for name, prior in previous.items()
                        },
                    }
                applied[entry_id] = (
                    entry,
                    affected,
                    owned,
                    duplicate,
                    {"baseline": evidence, "patch_sha256": digest, "owned": owned},
                )
            except (PatchError, OSError) as error:
                outcomes[entry_id] = error

    # A failed/removed/unselected participant is not permission to remove its existing bytes.
    missing = {
        name
        for name in dirty
        if any(not (applied.keys() & group) for group in receipts[name]["participants"])
    }
    blocked = {name for name in missing if before[name] != working[name]}
    while blocked:
        affected_entries = [
            record for record in applied.values() if record[1] & blocked
        ]
        expanded = blocked.union(*(record[1] for record in affected_entries))
        if expanded == blocked:
            break
        blocked = expanded

    for entry_id, (_, paths, _, _, _) in list(applied.items()):
        if paths & blocked:
            name = min(paths & blocked)
            outcomes[entry_id] = PatchError(
                "patch_conflict",
                f"Cannot change {name!r} without removing an inactive or failed patch effect",
            )
            del applied[entry_id]

    touched = set().union(*(record[1] for record in applied.values()))
    updated = dict(receipts)
    participants_by_path = {}
    for owned, _, participants in effects.values():
        accepted = [entry_id for entry_id in participants if entry_id in applied]
        if accepted:
            for name in owned:
                participants_by_path.setdefault(name, []).append(accepted)
    for name in sorted(touched - missing):
        if groups := participants_by_path.get(name):
            updated[name] = {
                "base": transaction.encode(base[name]),
                "terminal": transaction.encode(working[name]),
                "participants": groups,
            }
        else:
            updated.pop(name, None)
    if applied:
        after = {name: working[name] for name in sorted(touched)}
        try:
            transaction.publish(
                location,
                store,
                repo,
                revision,
                before,
                after,
                updated,
                [(entry, success) for entry, _, _, _, success in applied.values()],
            )
        except (PatchError, OSError, ValueError) as error:
            outcomes.update(dict.fromkeys(applied, error))
        else:
            for entry_id, (_, paths, owned, duplicate, _) in applied.items():
                changed = any(
                    before[name] != after[name]
                    for name in paths
                    if name in owned or name in old_paths.get(entry_id, ())
                )
                outcomes[entry_id] = (
                    "applied" if changed and not duplicate else "unchanged"
                )
    return outcomes
