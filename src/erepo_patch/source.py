"""Parse a patch selector without confusing its upstream with its destination."""

from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote, urlsplit

from .errors import PatchError


HOSTS = {"github.com", "gitlab.com", "codeberg.org"}
ROUTES = {
    "github.com": (("pull",), ("commit",)),
    "gitlab.com": (("-", "merge_requests"), ("-", "commit")),
    "codeberg.org": (("pulls",), ("commit",)),
}
SHA = r"[0-9a-fA-F]{7,64}"
SHORT_PULL = re.compile(rf"PR#([1-9][0-9]*)(?:/({SHA}))?", re.IGNORECASE | re.ASCII)
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
SHORT_AUTHOR = re.compile(rf"PR/user/({LOGIN.pattern})", re.IGNORECASE | re.ASCII)
SEGMENT = re.compile(r"[A-Za-z0-9_.-]+")
DEFAULT_UPSTREAM = ("github.com", "gentoo-zh/overlay")


@dataclass(frozen=True)
class Source:
    kind: str
    label: str
    path: Path | None = None
    host: str | None = None
    project: str | None = None
    number: int | None = None
    commit: str | None = None
    login: str | None = None

    @property
    def identity(self) -> tuple:
        if self.kind == "local":
            assert self.path is not None
            return self.kind, self.path.name
        assert self.project is not None
        return self.kind, self.host, self.project.lower(), self.number, self.commit, self.login


def project_name(host: str, parts: list[str]) -> str | None:
    valid_count = len(parts) >= 2 if host == "gitlab.com" else len(parts) == 2
    if not valid_count or any(not SEGMENT.fullmatch(p) or p in {".", ".."} for p in parts):
        return None
    return "/".join(parts)


def parse_sync_uri(uri: str) -> tuple[str, str] | None:
    scp = re.fullmatch(r"git@([^:/]+):([^?#]+)", uri)
    if scp:
        host, path = scp[1].lower(), scp[2]
    else:
        try:
            parsed = urlsplit(uri)
            if (parsed.scheme not in {"https", "ssh", "git"} or parsed.port is not None
                    or parsed.username not in {None, "git"} or parsed.password is not None
                    or parsed.query or parsed.fragment):
                return None
            host, path = parsed.hostname, parsed.path
        except ValueError:
            return None
    if host not in HOSTS:
        return None
    name = project_name(host, unquote(path.strip("/")).removesuffix(".git").split("/"))
    return (host, name) if name else None


def pull_url(host: str, project: str, number: int) -> str:
    return f"https://{host}/{project}/{'/'.join(ROUTES[host][0])}/{number}"


def parse_issue(text: str) -> Source:
    error = PatchError("invalid_issue", "Expected an HTTPS issue URL from GitHub, GitLab or Codeberg")
    try:
        url = urlsplit(text)
        host = url.hostname
        if (url.scheme != "https" or host not in HOSTS or url.username is not None
                or url.password is not None or url.port not in {None, 443}):
            raise error
    except ValueError as exc:
        raise error from exc
    parts = [unquote(part) for part in url.path.strip("/").split("/")]
    route = ["-", "issues"] if host == "gitlab.com" else ["issues"]
    suffix = len(route) + 1
    project = project_name(host, parts[:-suffix])
    if not project or parts[-suffix:-1] != route or not re.fullmatch(r"[1-9][0-9]*", parts[-1]):
        raise error
    number = int(parts[-1])
    canonical = f"https://{host}/{project}/{'/'.join(route)}/{number}"
    return Source("issue", canonical, host=host, project=project, number=number)


def parse_source(text: str, *, upstream: tuple[str, str] | None = None) -> Source:
    author = SHORT_AUTHOR.fullmatch(text)
    if author:
        if upstream is None:
            raise PatchError("unmapped_repo", "No supported forge mapping for this author selector")
        login = author[1]
        return Source("author", f"PR/user/{login}", host=upstream[0], project=upstream[1], login=login)
    short = SHORT_PULL.fullmatch(text)
    if short:
        if upstream is None:
            raise PatchError("unmapped_repo", "No supported forge mapping for this repository; supply a full PR URL")
        number, commit = int(short[1]), short[2]
        label = f"PR#{number}" + (f"/{commit}" if commit else "")
        return Source("commit" if commit else "pull", label, host=upstream[0], project=upstream[1],
                      number=number, commit=commit.lower() if commit else None)
    if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", text):
        return Source("local", Path(text).name, path=Path(text))
    error = PatchError("invalid_source", "Expected an HTTPS pull request or commit URL from GitHub, GitLab or Codeberg")
    try:
        url = urlsplit(text)
        host = url.hostname
        if (url.scheme != "https" or host not in HOSTS or url.username is not None
                or url.password is not None or url.port not in {None, 443}):
            raise error
    except ValueError as exc:
        raise error from exc
    parts = [unquote(part) for part in url.path.strip("/").split("/")]
    route_pull, route_commit = ROUTES[host]
    for split in (range(2, len(parts)) if host == "gitlab.com" else (2,)):
        project = project_name(host, parts[:split])
        if not project:
            continue
        rest = tuple(parts[split:])
        if rest[:len(route_commit)] == route_commit:
            tail = rest[len(route_commit):]
            if len(tail) == 1 and re.fullmatch(SHA, tail[0]):
                return Source("commit", text, host=host, project=project, commit=tail[0].lower())
        if rest[:len(route_pull)] != route_pull:
            continue
        tail = rest[len(route_pull):]
        if not tail or not re.fullmatch(r"[1-9][0-9]*", tail[0]):
            continue
        number = int(tail[0])
        selection = tail[1:]
        commit = None
        if host == "gitlab.com" and selection == ("diffs",):
            candidates = parse_qs(url.query, keep_blank_values=True).get("commit_id", [])
            if candidates:
                if len(candidates) != 1 or not re.fullmatch(SHA, candidates[0]):
                    raise error
                commit = candidates[0]
        elif len(selection) == 2 and selection[0] in {"changes", "commits"} and re.fullmatch(SHA, selection[1]):
            commit = selection[1]
        elif selection not in {(), ("changes",), ("commits",), ("files",), ("diffs",)}:
            raise error
        return Source("commit" if commit else "pull", text, host=host, project=project,
                      number=number, commit=commit.lower() if commit else None)
    raise error
