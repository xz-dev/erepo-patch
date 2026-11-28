"""Publish a staged replay and recover interrupted writes under the registry lock."""

from base64 import b64decode, b64encode
import json
from pathlib import Path
from uuid import uuid4

from . import replay
from .errors import PatchError
from .portage import head
from .registry import Registry, atomic_file


def encode(state: replay.FileState | None) -> dict | None:
    if state is None:
        return None
    return {"content": b64encode(state.content).decode("ascii"), "mode": state.mode}


def decode(data: dict | None) -> replay.FileState | None:
    if data is None:
        return None
    return replay.FileState(b64decode(data["content"], validate=True), data["mode"])


def journal_path(store: Registry) -> Path:
    return store.path / "transaction.json"


def rollback(location: Path, journal: dict) -> None:
    if head(location) != journal["revision"]:
        raise PatchError(
            "recovery_required",
            "Repository revision changed during an interrupted replay",
        )
    restore = []
    for name, versions in journal["changes"].items():
        old, written = decode(versions["before"]), decode(versions["after"])
        current = replay.read_path(location, name)
        if current == old:
            continue
        if current != written:
            raise PatchError(
                "recovery_required",
                f"{name!r} changed after interrupted replay; refusing to undo it",
            )
        restore.append((name, old, current))
    for name, old, expected in reversed(restore):
        if replay.read_path(location, name) != expected:
            raise PatchError("recovery_required", f"{name!r} changed during recovery")
        replay.write_path(location, name, old)


def recover(store: Registry, locate, scope: str | None = None) -> None:
    path = journal_path(store)
    if not path.exists():
        return
    try:
        journal = json.loads(path.read_text())
        if scope is not None and journal["repo"] != scope:
            raise PatchError(
                "recovery_required",
                f"Finish recovery for {journal['repo']!r} before applying another repository",
            )
        if "entry" in journal:
            committed = any(
                e["id"] == journal["entry"]
                and e.get("last_success", {}).get("transaction") == journal["id"]
                for e in store.replay_records()
            )
        else:
            committed = (
                store.queues.get(journal["repo"], {}).get("transaction")
                == journal["id"]
            )
        if not committed:
            rollback(locate(journal["repo"]), journal)
        path.unlink()
    except (PatchError, ValueError, OSError, KeyError, TypeError) as error:
        raise PatchError(
            "recovery_required", f"Interrupted replay retained in {path}: {error}"
        ) from error


def publish(
    location: Path,
    store: Registry,
    repo: str,
    revision: str | None,
    before: dict,
    after: dict,
    receipts: dict,
    successes: list[tuple[dict, dict]],
) -> None:
    path = journal_path(store)
    if path.exists():
        raise PatchError(
            "recovery_required", f"Previous replay still requires recovery: {path}"
        )
    changes = {
        name: {"before": encode(before[name]), "after": encode(result)}
        for name, result in after.items()
        if before[name] != result
    }
    if head(location) != revision or any(
        replay.read_path(location, name) != before[name] for name in after
    ):
        raise PatchError(
            "patch_conflict", "Repository changed while staging the patch queue"
        )
    original = store.queues.get(repo)
    updates = []
    for entry, success in successes:
        previous = entry.get("last_success")
        if previous is None or any(
            previous.get(key) != value for key, value in success.items()
        ):
            updates.append((entry, previous, success))
    if not changes and not updates and receipts == (original or {}).get("files", {}):
        return
    token = uuid4().hex
    journal = {"id": token, "repo": repo, "revision": revision, "changes": changes}
    with atomic_file(path) as stream:
        stream.write(json.dumps(journal).encode())
    try:
        for name in changes:
            if replay.read_path(location, name) != before[name]:
                raise PatchError(
                    "patch_conflict", f"{name!r} changed before publication"
                )
            replay.write_path(location, name, after[name])
        for entry, _, success in updates:
            entry["last_success"] = {**success, "transaction": token}
        store.queues[repo] = {"files": receipts, "transaction": token}
        store.save()
    except (PatchError, OSError, ValueError):
        for entry, previous, _ in updates:
            if previous is None:
                entry.pop("last_success", None)
            else:
                entry["last_success"] = previous
        if original is None:
            store.queues.pop(repo, None)
        else:
            store.queues[repo] = original
        recover(store, lambda _name: location)
        raise
    path.unlink()
