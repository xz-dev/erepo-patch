"""Verify per-file history and apply changes through an isolated working copy."""

from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile

from .errors import PatchError
from .portage import git, head


def git_output(path: Path, *args: str, **kwargs) -> bytes:
    result = git(path, *args, **kwargs)
    if result.returncode:
        raise PatchError("patch_conflict", os.fsdecode(result.stderr).strip() or "Git could not apply the patch")
    return result.stdout


def affected_paths(staging: Path, patch: bytes) -> list[str]:
    # --numstat names the destination. Reverse it to also collect rename/copy sources.
    paths = set()
    for reverse in ((), ("-R",)):
        rows = git_output(staging, "apply", "--numstat", "-z", *reverse, input=patch)
        for row in rows.split(b"\0"):
            if row:
                parts = row.split(b"\t", 2)
                if len(parts) != 3:
                    raise PatchError("patch_conflict", "Cannot determine affected paths")
                paths.add(os.fsdecode(parts[2]))
    if not paths:
        raise PatchError("patch_conflict", "No applicable patch sections found")
    return sorted(paths)


def history_error(path: str) -> PatchError:
    return PatchError("baseline_unavailable", f"Cannot verify the commit history for {path!r}; consider --live")


def file_commit(repo: Path, revision: str, path: str) -> str | None:
    tree = git(repo, "ls-tree", "-z", revision, "--", path)
    if tree.returncode:
        raise history_error(path)
    if not tree.stdout:
        return None
    last = git(repo, "log", "-1", "--format=%H", revision, "--", path)
    if last.returncode or not last.stdout:
        raise history_error(path)
    oid = last.stdout.decode("ascii").strip()
    shallow = git(repo, "rev-parse", "--is-shallow-repository")
    if shallow.returncode:
        raise history_error(path)
    if shallow.stdout.strip() == b"true":
        marker = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "shallow")
        if marker.returncode:
            raise history_error(path)
        try:
            if oid in Path(os.fsdecode(marker.stdout.rstrip(b"\n"))).read_text().splitlines():
                raise history_error(path)
        except OSError as error:
            raise history_error(path) from error
    return oid


@dataclass(frozen=True)
class FileState:
    content: bytes
    mode: int


def checked_path(root: Path, name: str) -> Path:
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in {"..", ".git"} for part in path.parts) or not path.parts:
        raise PatchError("unsafe_path", f"Unsafe patch path {name!r}")
    here = root
    for index, component in enumerate(path.parts):
        here /= component
        try:
            mode = here.lstat().st_mode
        except FileNotFoundError:
            continue
        if not (stat.S_ISREG(mode) if index == len(path.parts) - 1 else stat.S_ISDIR(mode)):
            raise PatchError("unsafe_path", f"Not a regular file path: {name!r}")
    return here


def read_path(root: Path, name: str) -> FileState | None:
    file = checked_path(root, name)
    try:
        with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            current = os.fstat(stream.fileno())
            if not stat.S_ISREG(current.st_mode):
                raise PatchError("unsafe_path", f"Not a regular file: {name!r}")
            return FileState(stream.read(), stat.S_IMODE(current.st_mode))
    except FileNotFoundError:
        return None


def write_path(root: Path, name: str, state: FileState | None) -> None:
    file = checked_path(root, name)
    if state is None:
        file.unlink(missing_ok=True)
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=file.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(state.content)
            os.fchmod(stream.fileno(), state.mode)
        os.replace(tmp, file)
    finally:
        Path(tmp).unlink(missing_ok=True)


def apply_patch(repo: Path, patch: bytes, baseline: str | None, live: bool) -> str:
    revision = head(repo)
    with tempfile.TemporaryDirectory(prefix="erepo-stage-") as tmp:
        staging = Path(tmp).resolve()
        paths = affected_paths(staging, patch)
        if not live:
            if not baseline or not revision:
                raise history_error(paths[0])
            for name in paths:
                if file_commit(repo, baseline, name) != file_commit(repo, revision, name):
                    raise PatchError("baseline_conflict", f"The latest upstream change to {name!r} differs from the registration baseline")
        before = {name: read_path(repo, name) for name in paths}
        if revision:
            local_diff = git(repo, "diff", "--quiet", revision, "--", *paths)
            if local_diff.returncode:
                raise PatchError("patch_conflict", "A touched file already has local modifications")
        for name, state in before.items():
            write_path(staging, name, state)
        git_output(staging, "apply", "--check", input=patch)
        git_output(staging, "apply", input=patch)
        after = {name: read_path(staging, name) for name in paths}
        if head(repo) != revision or any(read_path(repo, name) != state for name, state in before.items()):
            raise PatchError("patch_conflict", "The repository changed while staging the patch")
        written = []
        try:
            for name in paths:
                if after[name] != before[name]:
                    write_path(repo, name, after[name])
                    written.append(name)
        except (OSError, PatchError):
            for name in reversed(written):
                if read_path(repo, name) != after[name]:
                    raise PatchError("recovery_required", f"Cannot roll back concurrent edits to {name!r}")
                write_path(repo, name, before[name])
            raise
    return "applied"
