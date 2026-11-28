"""Parse explicit source URLs without confusing upstreams with destinations."""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .errors import PatchError

FORGE_HOSTS = {"github.com", "gitlab.com", "codeberg.org"}
BUGZILLA_HOST = "bugs.gentoo.org"
SUPPORTED_HOSTS = FORGE_HOSTS | {BUGZILLA_HOST}
PULL_ROUTES = {
    "github.com": "pull",
    "gitlab.com": "merge_requests",
    "codeberg.org": "pulls",
}
SHA = r"[0-9a-fA-F]{7,64}"
LEGACY_PULL = re.compile(rf"PR#([1-9][0-9]*)(?:/({SHA}))?", re.IGNORECASE | re.ASCII)
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
LEGACY_AUTHOR = re.compile(rf"PR/user/({LOGIN.pattern})", re.IGNORECASE | re.ASCII)
SEGMENT = re.compile(r"[A-Za-z0-9_.-]+")
SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
PRESENTATION = {(), ("files",), ("changes",), ("commits",), ("diffs",)}
RESERVED_PROFILES = {
    "explore",
    "settings",
    "help",
    "search",
    "users",
    "login",
    "signup",
    "register",
    "dashboard",
}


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
        if self.kind in {"attachment", "bug"}:
            return self.kind, self.host, self.number
        assert self.project is not None
        return (
            self.kind,
            self.host,
            self.project.lower(),
            self.number,
            self.commit,
            self.login,
        )


@dataclass(frozen=True)
class WebAddress:
    host: str
    parts: list[str]
    query: dict[str, list[str]]


def invalid_source() -> PatchError:
    return PatchError(
        "invalid_source",
        "Expected an explicit pull request, commit, project, or Bugzilla attachment URL from a supported host",
    )


def invalid_issue() -> PatchError:
    return PatchError(
        "invalid_issue",
        "Expected an explicit issue URL from GitHub, GitLab or Codeberg, or a Gentoo Bugzilla bug URL",
    )


def has_control(text: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 or char.isspace() for char in text)


def explicit_filesystem_path(text: str) -> bool:
    return text.startswith(("/", "./", "../")) or Path(text).is_absolute()


def remote_like(text: str) -> bool:
    if SCHEME.match(text) or text.startswith("//"):
        return True
    first, separator, _ = text.partition("/")
    return bool(separator and "." in first)


def web_address(text: str, error: PatchError) -> WebAddress:
    if not text or has_control(text) or text.startswith("//"):
        raise error
    scheme = SCHEME.match(text)
    if scheme and scheme[1].lower() not in {"http", "https"}:
        raise error
    candidate = text if scheme else "https://" + text
    try:
        url = urlsplit(candidate)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.password is not None
        ):
            raise error
        port = url.port
    except ValueError as exc:
        raise error from exc
    default_port = 80 if url.scheme == "http" else 443
    if port is not None and port != default_port:
        raise error
    if url.netloc.lower() not in {url.hostname, f"{url.hostname}:{default_port}"}:
        raise error
    host = url.hostname.removeprefix("www.")
    if host not in SUPPORTED_HOSTS:
        raise error
    raw_parts = (
        url.path.removeprefix("/").removesuffix("/").split("/")
        if url.path not in {"", "/"}
        else []
    )
    parts = []
    for raw in raw_parts:
        if not raw or re.search(r"%(?:2f|5c)", raw, re.IGNORECASE):
            raise error
        part = unquote(raw)
        if part in {"", ".", ".."} or "/" in part or "\\" in part or has_control(part):
            raise error
        parts.append(part)
    return WebAddress(host, parts, parse_qs(url.query, keep_blank_values=True))


def single_query(address: WebAddress, key: str, error: PatchError) -> str:
    values = address.query.get(key, [])
    if len(values) != 1 or not values[0]:
        raise error
    return values[0]


def positive_number(text: str, error: PatchError) -> int:
    if not re.fullmatch(r"[1-9][0-9]*", text):
        raise error
    try:
        return int(text)
    except ValueError as exc:
        raise error from exc


def project_name(host: str, parts: list[str]) -> str | None:
    valid_count = len(parts) >= 2 if host == "gitlab.com" else len(parts) == 2
    if not valid_count or any(
        not SEGMENT.fullmatch(p) or p in {".", ".."} for p in parts
    ):
        return None
    return "/".join(parts)


def split_project(host: str, parts: list[str]) -> tuple[str | None, list[str]]:
    if host == "gitlab.com":
        try:
            dash = parts.index("-", 2)
        except ValueError:
            return None, []
        project = project_name(host, parts[:dash])
        return project, parts[dash + 1 :]
    project = project_name(host, parts[:2])
    return project, parts[2:]


def pull_url(host: str, project: str, number: int) -> str:
    prefix = "/-/" if host == "gitlab.com" else "/"
    return f"https://{host}/{project}{prefix}{PULL_ROUTES[host]}/{number}"


def project_url(host: str, project: str) -> str:
    return f"https://{host}/{project}"


def profile_url(host: str, login: str) -> str:
    return f"https://{host}/{login}"


def commit_url(host: str, project: str, commit: str, number: int | None = None) -> str:
    if number is not None:
        if host == "gitlab.com":
            return f"https://{host}/{project}/-/merge_requests/{number}/diffs?commit_id={commit}"
        return f"https://{host}/{project}/{PULL_ROUTES[host]}/{number}/commits/{commit}"
    prefix = "/-/commit/" if host == "gitlab.com" else "/commit/"
    return f"https://{host}/{project}{prefix}{commit}"


def bug_url(number: int) -> str:
    return f"https://{BUGZILLA_HOST}/show_bug.cgi?id={number}"


def attachment_url(number: int) -> str:
    return f"https://{BUGZILLA_HOST}/attachment.cgi?id={number}"


def legacy_error(text: str) -> PatchError:
    if LEGACY_AUTHOR.fullmatch(text):
        return PatchError(
            "usage",
            "Legacy author shorthand is no longer accepted; use: erepo-patch add <project-url> --author <profile-url>",
        )
    if LEGACY_PULL.fullmatch(text):
        if "/" in text:
            return PatchError(
                "usage",
                "Legacy PR commit shorthand is no longer accepted; use the full pull-request commit URL or standalone commit URL",
            )
        return PatchError(
            "usage",
            "Legacy PR shorthand is no longer accepted; use the full pull request URL, for example https://github.com/<owner>/<project>/pull/<number>",
        )
    raise AssertionError("not a legacy selector")


def parse_patch_route(address: WebAddress, error: PatchError) -> Source | None:
    host = address.host
    if host not in FORGE_HOSTS:
        return None
    project, rest = split_project(host, address.parts)
    if not project or not rest:
        return None
    pull_route = PULL_ROUTES[host]
    if rest[0] == pull_route:
        if len(rest) == 1:
            return None
        number = positive_number(rest[1], error)
        selection = tuple(rest[2:])
        commit = None
        if host == "gitlab.com" and "commit_id" in address.query:
            if selection != ("diffs",):
                raise error
            candidate = single_query(address, "commit_id", error)
            if not re.fullmatch(SHA, candidate):
                raise error
            commit = candidate.lower()
        elif (
            len(selection) == 2
            and selection[0] in {"changes", "commits"}
            and re.fullmatch(SHA, selection[1])
        ):
            commit = selection[1].lower()
        elif selection not in PRESENTATION:
            raise error
        kind = "commit" if commit else "pull"
        label = (
            commit_url(host, project, commit, number)
            if commit
            else pull_url(host, project, number)
        )
        return Source(
            kind, label, host=host, project=project, number=number, commit=commit
        )
    if len(rest) == 2 and rest[0] == "commit" and re.fullmatch(SHA, rest[1]):
        commit = rest[1].lower()
        return Source(
            "commit",
            commit_url(host, project, commit),
            host=host,
            project=project,
            commit=commit,
        )
    return None


def project_scope(address: WebAddress) -> Source | None:
    host = address.host
    if host not in FORGE_HOSTS or (
        host == "gitlab.com" and "commit_id" in address.query
    ):
        return None
    if host == "gitlab.com":
        if "-" in address.parts[2:]:
            project, rest = split_project(host, address.parts)
            if project and rest == ["merge_requests"]:
                return Source(
                    "project", project_url(host, project), host=host, project=project
                )
            return None
        project = project_name(host, address.parts)
    else:
        project, rest = split_project(host, address.parts)
        if not project or rest not in ([], ["pulls"]):
            return None
    return (
        Source("project", project_url(host, project), host=host, project=project)
        if project
        else None
    )


def profile_scope(address: WebAddress) -> Source | None:
    if address.host not in FORGE_HOSTS or len(address.parts) != 1:
        return None
    login = address.parts[0]
    if login.lower() in RESERVED_PROFILES or not LOGIN.fullmatch(login):
        return None
    return Source(
        "profile", profile_url(address.host, login), host=address.host, login=login
    )


def parse_project(text: str) -> Source:
    error = PatchError(
        "invalid_source",
        "Expected a forge project URL or project pull-request list URL",
    )
    address = web_address(text, error)
    project = project_scope(address)
    if project is None:
        raise error
    return project


def parse_profile(text: str) -> Source:
    error = PatchError(
        "invalid_author", "Expected a same-forge public profile URL for --author"
    )
    address = web_address(text, error)
    profile = profile_scope(address)
    if profile is None:
        raise error
    return profile


def parse_author(project_url_text: str, profile_url_text: str) -> Source:
    project = parse_project(project_url_text)
    profile = parse_profile(profile_url_text)
    if project.host != profile.host:
        raise PatchError(
            "invalid_author",
            "The project and author profile must be on the same supported forge",
        )
    return Source(
        "author",
        f"{project.label} --author {profile.label}",
        host=project.host,
        project=project.project,
        login=profile.login,
    )


def parse_issue(text: str) -> Source:
    error = invalid_issue()
    address = web_address(text, error)
    if address.host == BUGZILLA_HOST:
        if address.parts == ["show_bug.cgi"]:
            number = positive_number(single_query(address, "id", error), error)
            return Source("bug", bug_url(number), host=address.host, number=number)
        raise error
    project, rest = split_project(address.host, address.parts)
    if not project or len(rest) != 2 or rest[0] != "issues":
        raise error
    number = positive_number(rest[1], error)
    prefix = "/-/" if address.host == "gitlab.com" else "/"
    canonical = f"https://{address.host}/{project}{prefix}issues/{number}"
    return Source("issue", canonical, host=address.host, project=project, number=number)


def parse_source(text: str) -> Source:
    if LEGACY_PULL.fullmatch(text) or LEGACY_AUTHOR.fullmatch(text):
        raise legacy_error(text)
    if explicit_filesystem_path(text) or not remote_like(text):
        return Source("local", Path(text).name, path=Path(text))
    error = invalid_source()
    address = web_address(text, error)
    if address.host == BUGZILLA_HOST:
        if address.parts == ["attachment.cgi"]:
            number = positive_number(single_query(address, "id", error), error)
            return Source(
                "attachment", attachment_url(number), host=address.host, number=number
            )
        if address.parts == ["show_bug.cgi"]:
            raise PatchError(
                "invalid_source",
                "A Bugzilla bug URL identifies discussion, not patch bytes; use --link for the bug and an attachment URL for the patch",
            )
        raise error
    patch = parse_patch_route(address, error)
    if patch is not None:
        return patch
    if project_scope(address) is not None:
        raise PatchError(
            "invalid_source",
            "A project URL does not identify one patch; choose an individual PR/MR URL or supply --author <profile-url>",
        )
    if profile_scope(address) is not None:
        raise PatchError(
            "invalid_source",
            "A profile URL does not identify a repository; use: erepo-patch add <project-url> --author <profile-url>",
        )
    raise error
