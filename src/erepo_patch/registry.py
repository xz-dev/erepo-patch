"""Protected, serialized registration state and managed patch copies."""

from contextlib import contextmanager, suppress
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from uuid import uuid4

from .errors import PatchError
from .source import BUGZILLA_HOST, attachment_url


def private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o022:
        raise PatchError("unsafe_state", f"Unsafe state directory: {path}")


@contextmanager
def atomic_file(path: Path):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class Registry:
    def __init__(self, path: Path):
        self.path = path
        self.index = path / "registry.json"
        self.entries: list[dict] = []
        self.queues: dict = {}

    @contextmanager
    def lock(self):
        private_dir(self.path)
        lock_path = self.path / "lock"
        with os.fdopen(
            os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb+"
        ) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if self.index.exists():
                document = json.loads(self.index.read_text())
                if document.get("version") != 1 or not isinstance(
                    document.get("entries"), list
                ):
                    raise PatchError("invalid_state", "Unsupported registry format")
                self.entries = document["entries"]
                self.queues = document.get("queues", {})
            else:
                self.entries = []
                self.queues = {}
            yield self

    def replay_records(self):
        for entry in self.entries:
            if entry["kind"] == "author":
                members = entry.get("members", {})
                yield from (members[key] for key in sorted(members, key=int))
            else:
                yield entry

    def save(self) -> None:
        document = {"version": 1, "entries": self.entries}
        if self.queues:
            document["queues"] = self.queues
        with atomic_file(self.index) as stream:
            stream.write(json.dumps(document, indent=2).encode() + b"\n")

    def patch_path(self, entry: dict) -> Path:
        patches = self.path / "patches"
        if entry["kind"] == "attachment":
            remote = entry["remote"]
            return (
                patches
                / ".attachments"
                / entry["repo"]
                / remote["host"]
                / str(remote["attachment"])
                / entry["copy"]
                / "patch"
            )
        if entry.get("copy"):
            return patches / ".versions" / entry["repo"] / entry["copy"] / entry["name"]
        return patches / entry["repo"] / entry["name"]

    def discard_copy(self, entry: dict) -> None:
        path = self.patch_path(entry)
        path.unlink(missing_ok=True)
        if entry.get("copy"):
            with suppress(OSError):
                path.parent.rmdir()

    def put(self, existing: dict | None, entry: dict) -> dict:
        index = self.entries.index(existing) if existing is not None else None
        if index is not None:
            self.entries.pop(index)
        self.entries.append(entry)
        try:
            self.save()
        except (OSError, ValueError):
            self.entries.pop()
            if index is not None:
                self.entries.insert(index, existing)
            raise
        return entry

    def remove(self, entry_id: str) -> dict:
        entry = next((entry for entry in self.entries if entry["id"] == entry_id), None)
        if entry is None:
            raise PatchError("unknown_entry", f"No entry with ID {entry_id!r}")
        self.entries.remove(entry)
        self.save()
        if entry["kind"] in {"local", "attachment"}:
            self.discard_copy(entry)
        return entry

    def remote_entry(self, repository: str, remote: dict) -> dict | None:
        identity = {key: value for key, value in remote.items() if key != "login"}
        return next(
            (
                e
                for e in self.entries
                if e["repo"] == repository
                and {k: v for k, v in e.get("remote", {}).items() if k != "login"}
                == identity
            ),
            None,
        )

    @staticmethod
    def require_force(
        existing: dict | None, force: bool, code="duplicate_registration"
    ) -> None:
        if existing is not None and not force:
            raise PatchError(
                code,
                f"{existing['repo']} already registers {existing['name']!r}; use add --force to refresh it",
            )

    def add_remote(
        self,
        repository: str,
        *,
        name: str,
        remote: dict,
        force: bool = False,
        **options,
    ) -> dict:
        existing = self.remote_entry(repository, remote)
        self.require_force(existing, force)
        kind = (
            "author"
            if "author_id" in remote
            else "commit"
            if remote.get("commit")
            else "pull"
        )
        entry = dict(
            existing or {},
            id=existing["id"] if existing else uuid4().hex,
            repo=repository,
            kind=kind,
            name=name,
            remote=remote,
            **options,
        )
        return self.put(existing, entry)

    def local_entry(self, repository: str, name: str) -> dict | None:
        return next(
            (
                entry
                for entry in self.entries
                if entry["kind"] == "local"
                and (entry["repo"], entry["name"]) == (repository, name)
            ),
            None,
        )

    @contextmanager
    def publish_copy(self, existing: dict | None, entry: dict):
        destination = self.patch_path(entry)
        parent = self.path
        for part in destination.parent.relative_to(parent).parts:
            parent /= part
            private_dir(parent)
        try:
            with atomic_file(destination) as stream:
                yield stream
        except (OSError, PatchError) as error:
            if entry.get("copy"):
                with suppress(OSError):
                    self.discard_copy(entry)
            if isinstance(error, PatchError):
                raise
            raise PatchError(
                "source_io",
                f"Cannot store {entry['name']!r}: {error.strerror or 'write failed'}",
            ) from error
        try:
            self.put(existing, entry)
        except (OSError, ValueError):
            with suppress(OSError):
                self.discard_copy(entry)
            raise
        if existing:
            with suppress(OSError):
                self.discard_copy(existing)

    def add_attachment(
        self,
        repository: str,
        attachment_id: int,
        data: bytes,
        *,
        baseline: str | None,
        force: bool = False,
        **options,
    ) -> dict:
        remote = {"host": BUGZILLA_HOST, "attachment": attachment_id}
        existing = self.remote_entry(repository, remote)
        self.require_force(existing, force)
        entry = dict(
            existing or {},
            id=existing["id"] if existing else uuid4().hex,
            repo=repository,
            kind="attachment",
            name=attachment_url(attachment_id),
            remote=remote,
            baseline=baseline,
            copy=uuid4().hex,
            **options,
        )
        with self.publish_copy(existing, entry) as stream:
            stream.write(data)
        return entry

    def add_local(
        self,
        repository: str,
        source: Path,
        *,
        baseline: str | None,
        force: bool = False,
        **options,
    ) -> dict:
        name = source.name
        if name in {"", ".", ".."}:
            raise PatchError("invalid_source", "A local source must have a filename")
        existing = self.local_entry(repository, name)
        self.require_force(existing, force, "duplicate_patch")
        entry = dict(
            existing or {},
            id=existing["id"] if existing else uuid4().hex,
            repo=repository,
            kind="local",
            name=name,
            baseline=baseline,
            **options,
        )
        if existing:
            entry["copy"] = uuid4().hex
        with self.publish_copy(existing, entry) as stream:
            fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as original:
                if not stat.S_ISREG(os.fstat(original.fileno()).st_mode):
                    raise PatchError(
                        "invalid_source", f"{name!r} is not a readable regular file"
                    )
                shutil.copyfileobj(original, stream)
        return entry
