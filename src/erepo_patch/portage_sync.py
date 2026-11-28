"""Coordinate the native postsync hook with an explicit sync invocation."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


MARKER_ENV = "EREPO_PATCH_SYNC_MARKER"


def process_identity(pid: int) -> tuple[int, int]:
    # Everything after the parenthesized command name is whitespace separated.
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[1]), int(fields[19])  # ppid and kernel start time


def hook_deferred() -> bool:
    name = os.environ.get(MARKER_ENV)
    if not name:
        return False
    try:
        path = Path(name)
        directory = path.parent.lstat()
        if (
            not path.is_absolute()
            or path.name != "invocation.json"
            or not stat.S_ISDIR(directory.st_mode)
            or directory.st_uid != os.geteuid()
            or directory.st_mode & 0o077
        ):
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            marker = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(marker.st_mode)
                or marker.st_uid != os.geteuid()
                or marker.st_mode & 0o077
            ):
                return False
            data = json.loads(stream.read(4096))
        child = int(data["pid"])
        start = int(data["start"])
        visited = set()
        parent = os.getppid()
        while parent > 0 and parent not in visited:
            visited.add(parent)
            next_parent, actual = process_identity(parent)
            if parent == child:
                return actual == start
            parent = next_parent
    except (OSError, ValueError, IndexError, KeyError, TypeError, OverflowError):
        return False
    return False


def emerge_sync(json_mode: bool) -> int:
    with tempfile.TemporaryDirectory(prefix="erepo-sync-") as temporary:
        marker = str(Path(temporary) / "invocation.json")
        output = sys.stderr if json_mode else None
        return subprocess.run(
            [sys.executable, "-m", "erepo_patch.portage_sync", marker],
            stdout=output,
            check=False,
        ).returncode


def exec_emerge(marker: str) -> None:
    pid = os.getpid()
    _, start = process_identity(pid)
    # The marker is ready before exec, which preserves pid and start time.
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump({"pid": pid, "start": start}, stream)
    try:
        os.environ[MARKER_ENV] = marker
        os.execvp("emerge", ("emerge", "--sync"))
    except OSError as error:
        print(f"erepo-patch: cannot run emerge: {error.strerror}", file=sys.stderr)
        raise SystemExit(127) from error


if __name__ == "__main__":
    exec_emerge(sys.argv[1])
