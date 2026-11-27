"""Discover synchronized repositories without assuming Portage's layout."""

from configparser import ConfigParser
import os
from pathlib import Path
import re
import subprocess

from .errors import PatchError

DEFAULT_REPO = "gentoo-zh"


def canonical_repo(name: str) -> str:
    if name == "gentoozh":
        name = DEFAULT_REPO
    if not re.fullmatch(r"[\w-]+", name):
        raise PatchError("unknown_repo", f"Invalid repository name: {name!r}")
    return name


def repo_path(name: str) -> Path:
    result = subprocess.run(
        ["portageq", "get_repo_path", os.environ.get("EROOT", "/"), name],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
    )
    location = Path(result.stdout.rstrip("\n"))
    if result.returncode or not location.is_absolute() or not location.is_dir():
        raise PatchError("unknown_repo", f"Portage did not locate repository {name!r}")
    return location.resolve()


def sync_uri(name: str) -> str:
    process = subprocess.run(
        ["portageq", "repos_config", os.environ.get("EROOT", "/")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
    )
    config = ConfigParser(interpolation=None)
    if process.returncode == 0:
        config.read_string(process.stdout)
    return config.get(name, "sync-uri", fallback="")


def git(path: Path, *args: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", os.fspath(path), "--literal-pathspecs", *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, **kwargs,
    )


def head(path: Path) -> str | None:
    top = git(path, "rev-parse", "--show-toplevel")
    if top.returncode or Path(os.fsdecode(top.stdout.rstrip(b"\n"))).resolve() != path:
        return None
    result = git(path, "rev-parse", "--verify", "HEAD^{commit}")
    return result.stdout.decode("ascii").strip() if result.returncode == 0 else None
