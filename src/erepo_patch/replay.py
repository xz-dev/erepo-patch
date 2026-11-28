"""Verify per-file history and apply changes through an isolated working copy."""

from contextlib import contextmanager, suppress
from dataclasses import dataclass
import errno
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import subprocess
import tempfile
from uuid import uuid4

from .errors import PatchError
from .portage import git


def git_output(path: Path, *args: str, **kwargs) -> bytes:
    result = git(path, *args, **kwargs)
    if result.returncode:
        raise PatchError(
            "patch_conflict",
            os.fsdecode(result.stderr).strip() or "Git could not apply the patch",
        )
    return result.stdout


def parse_patch_args(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    try:
        words = shlex.split(raw)
    except ValueError as error:
        raise PatchError("patch_args", "Invalid quoting in --patch-args") from error
    index = 0
    while index < len(words):
        word = words[index]
        if word not in {"-l", "--ignore-whitespace"}:
            if word in {"-p", "-F", "--strip", "--fuzz"}:
                index += 1
                value = words[index] if index < len(words) else ""
            else:
                attached = re.fullmatch(r"(?:-[pF]|--(?:strip|fuzz)=)([0-9]+)", word)
                value = attached[1] if attached else ""
            if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) > 2147483647:
                raise PatchError(
                    "patch_args",
                    "Use only GNU patch matching options -pN, -l, and -F N",
                )
        index += 1
    return words


def strip_count(options: list[str]) -> str:
    strip = "1"
    for index, word in enumerate(options):
        if word in {"-p", "--strip"}:
            strip = options[index + 1]
        elif word.startswith("-p"):
            strip = word[2:]
        elif word.startswith("--strip="):
            strip = word[8:]
    return strip


def affected_paths(
    staging: Path, patch: bytes, options: list[str] | None = None
) -> list[str]:
    # --numstat names the destination. Reverse it to also collect rename/copy sources.
    paths = set()
    for reverse in ((), ("-R",)):
        strip = [] if options is None else [f"-p{strip_count(options)}"]
        rows = git_output(
            staging, "apply", "--numstat", "-z", *strip, *reverse, input=patch
        )
        for row in rows.split(b"\0"):
            if row:
                parts = row.split(b"\t", 2)
                if len(parts) != 3:
                    raise PatchError(
                        "patch_conflict", "Cannot determine affected paths"
                    )
                name = os.fsdecode(parts[2])
                relative_path(name)
                paths.add(name)
    if not paths:
        raise PatchError("patch_conflict", "No applicable patch sections found")
    return sorted(paths)


def history_error(path: str) -> PatchError:
    return PatchError(
        "baseline_unavailable",
        f"Cannot verify the commit history for {path!r}; consider --live",
    )


def snapshot_row(repo: Path, revision: str, path: str) -> bytes:
    tree = git(repo, "ls-tree", "-z", revision, "--", path)
    if tree.returncode:
        raise history_error(path)
    return tree.stdout


def snapshot_has_path(repo: Path, revision: str, path: str) -> bool:
    return bool(snapshot_row(repo, revision, path))


def file_commit(
    repo: Path, revision: str, path: str, *, present: bool | None = None
) -> str | None:
    if present is None:
        present = snapshot_has_path(repo, revision, path)
    if not present:
        return None
    # Count changes to the target branch, even when a merge matches another parent.
    last = git(repo, "log", "--first-parent", "-1", "--format=%H", revision, "--", path)
    if last.returncode or not last.stdout:
        raise history_error(path)
    oid = last.stdout.decode("ascii").strip()
    shallow = git(repo, "rev-parse", "--is-shallow-repository")
    if shallow.returncode:
        raise history_error(path)
    if shallow.stdout.strip() == b"true":
        marker = git(
            repo, "rev-parse", "--path-format=absolute", "--git-path", "shallow"
        )
        if marker.returncode:
            raise history_error(path)
        try:
            if (
                oid
                in Path(os.fsdecode(marker.stdout.rstrip(b"\n")))
                .read_text()
                .splitlines()
            ):
                raise history_error(path)
        except OSError as error:
            raise history_error(path) from error
    return oid


@dataclass(frozen=True)
class FileState:
    content: bytes
    mode: int


def relative_path(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or any(part.casefold() in {"..", ".git"} for part in path.parts)
        or not path.parts
    ):
        raise PatchError("unsafe_path", f"Unsafe patch path {name!r}")
    return path


@contextmanager
def file_parent(root: Path, name: str, *, create: bool = False):
    path = relative_path(name)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for component in path.parts[:-1]:
            try:
                child = os.open(component, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                with suppress(FileExistsError):
                    os.mkdir(component, dir_fd=fd)
                child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, path.name
    except OSError as error:
        if error.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise PatchError(
                "unsafe_path", f"Unsafe file or parent directory for {name!r}"
            ) from error
        raise
    finally:
        os.close(fd)


def read_path(root: Path, name: str) -> FileState | None:
    try:
        with file_parent(root, name) as (directory, filename):
            fd = os.open(
                filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
            )
            with os.fdopen(fd, "rb") as stream:
                current = os.fstat(stream.fileno())
                if not stat.S_ISREG(current.st_mode):
                    raise PatchError("unsafe_path", f"Not a regular file: {name!r}")
                return FileState(stream.read(), stat.S_IMODE(current.st_mode))
    except FileNotFoundError:
        return None


def write_path(root: Path, name: str, state: FileState | None) -> None:
    with file_parent(root, name, create=state is not None) as (directory, filename):
        try:
            existing = os.stat(filename, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            if state is None:
                return
        else:
            if not stat.S_ISREG(existing.st_mode):
                raise PatchError("unsafe_path", f"Not a regular file: {name!r}")
        if state is None:
            os.unlink(filename, dir_fd=directory)
        else:
            temporary = f".erepo-patch-{uuid4().hex}"
            fd = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory
            )
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(state.content)
                    stream.flush()
                    os.fchmod(stream.fileno(), state.mode)
                    os.fsync(stream.fileno())
                os.replace(
                    temporary, filename, src_dir_fd=directory, dst_dir_fd=directory
                )
            finally:
                with suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=directory)
        os.fsync(directory)


def snapshot_file(repo: Path, revision: str, name: str) -> FileState | None:
    data = snapshot_row(repo, revision, name)
    if not data:
        return None
    mode, kind, oid = data.split(b"\t", 1)[0].split()
    if kind != b"blob" or mode not in {b"100644", b"100755"}:
        raise PatchError(
            "unsafe_path", f"Git does not track {name!r} as a regular file"
        )
    blob = git(repo, "cat-file", "blob", oid.decode("ascii"))
    if blob.returncode:
        raise history_error(name)
    return FileState(blob.stdout, int(mode, 8) & 0o777)


def matches_git(current: FileState | None, clean: FileState | None) -> bool:
    if current is None or clean is None:
        return current == clean
    return current.content == clean.content and (current.mode & 0o100) == (
        clean.mode & 0o100
    )


def stage_patch(
    staging: Path, patch: bytes, paths: list[str], options: list[str] | None
) -> None:
    if options is None:
        git_output(staging, "apply", "--check", input=patch)
        git_output(staging, "apply", input=patch)
        return
    env = dict(os.environ, LC_ALL="C")
    env.pop("POSIXLY_CORRECT", None)
    result = subprocess.run(
        [
            "patch",
            "--batch",
            "--forward",
            "--get=0",
            "--no-backup-if-mismatch",
            "--reject-file=-",
            "-p1",
            *options,
        ],
        cwd=staging,
        env=env,
        input=patch,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode:
        raise PatchError(
            "patch_conflict",
            os.fsdecode(result.stdout).strip() or "GNU patch could not apply the patch",
        )
    expected = set(paths)
    for path in staging.rglob("*"):
        if (path.is_symlink() or not path.is_dir()) and path.relative_to(
            staging
        ).as_posix() not in expected:
            raise PatchError(
                "unsafe_path",
                "GNU patch wrote a file not covered by baseline validation",
            )


def check_baseline(
    repo: Path,
    revision: str | None,
    baseline: str | None,
    live: bool,
    paths: list[str],
    clean: dict,
) -> bool:
    if not live and (not baseline or not revision):
        raise history_error(paths[0])
    verified = revision is not None
    if revision:
        for name in paths:
            try:
                target_commit = file_commit(
                    repo, revision, name, present=clean[name] is not None
                )
            except PatchError as error:
                if not live or error.code != "baseline_unavailable":
                    raise
                verified = False
                continue
            if not live and file_commit(repo, baseline, name) != target_commit:
                raise PatchError(
                    "baseline_conflict",
                    f"The latest upstream change to {name!r} differs from the registration baseline",
                )
    return verified


def stage_entry(
    patch: bytes, paths: list[str], working: dict, options: list[str] | None
) -> dict:
    with tempfile.TemporaryDirectory(prefix="erepo-stage-") as tmp:
        staging = Path(tmp).resolve()
        for name in paths:
            if working[name] is not None:
                write_path(staging, name, working[name])
        stage_patch(staging, patch, paths, options)
        return {name: read_path(staging, name) for name in paths}
