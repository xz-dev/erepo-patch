"""Protected, serialized registration state and managed patch copies."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from uuid import uuid4

from .errors import PatchError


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

    @contextmanager
    def lock(self):
        private_dir(self.path)
        lock_path = self.path / "lock"
        with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "rb+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if self.index.exists():
                document = json.loads(self.index.read_text())
                if document.get("version") != 1 or not isinstance(document.get("entries"), list):
                    raise PatchError("invalid_state", "Unsupported registry format")
                self.entries = document["entries"]
            else:
                self.entries = []
            yield self

    def save(self) -> None:
        with atomic_file(self.index) as stream:
            stream.write(json.dumps({"version": 1, "entries": self.entries}, indent=2).encode() + b"\n")

    def patch_path(self, entry: dict) -> Path:
        return self.path / "patches" / entry["repo"] / entry["name"]

    def remove(self, entry_id: str) -> dict:
        entry = next((entry for entry in self.entries if entry["id"] == entry_id), None)
        if entry is None:
            raise PatchError("unknown_entry", f"No entry with ID {entry_id!r}")
        self.entries.remove(entry)
        self.save()
        if entry["kind"] == "local":
            self.patch_path(entry).unlink(missing_ok=True)
        return entry

    def add_local(self, repository: str, source: Path, *, baseline: str | None, **options) -> dict:
        name = source.name
        if name in {"", ".", ".."}:
            raise PatchError("invalid_source", "A local source must have a filename")
        if any(e["kind"] == "local" and (e["repo"], e["name"]) == (repository, name) for e in self.entries):
            raise PatchError("duplicate_patch", f"{repository} already has a local patch named {name!r}")
        entry = dict(id=uuid4().hex, repo=repository, kind="local", name=name, baseline=baseline, **options)
        destination = self.patch_path(entry)
        private_dir(destination.parent.parent)
        private_dir(destination.parent)
        try:
            fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as original:
                if not stat.S_ISREG(os.fstat(original.fileno()).st_mode):
                    raise PatchError("invalid_source", f"{name!r} is not a readable regular file")
                with atomic_file(destination) as stream:
                    shutil.copyfileobj(original, stream)
        except OSError as error:
            raise PatchError("source_io", f"Cannot copy {name!r}: {error.strerror}") from error
        try:
            self.entries.append(entry)
            self.save()
        except OSError:
            self.entries.pop()
            destination.unlink(missing_ok=True)
            raise
        return entry
