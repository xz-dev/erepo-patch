"""Resolve forge logins and enumerate repository-scoped authored requests."""

from dataclasses import dataclass
from urllib.parse import quote

from . import forge
from .errors import PatchError
from .source import LOGIN, Source, parse_source, pull_url


@dataclass(frozen=True)
class Author:
    id: int
    login: str


@dataclass(frozen=True)
class Member:
    number: int
    state: str


def resolve(source: Source) -> Author:
    host = source.host
    query = quote(source.login, safe="")
    if host == "gitlab.com":
        rows, _ = forge.api_read(host, f"/users?username={query}")
        if not isinstance(rows, list) or len(rows) != 1:
            raise PatchError(
                "author_lookup",
                f"{host} did not resolve a unique login: {source.login}",
            )
        row = rows[0]
        key = "username"
    else:
        row = forge.api_object(host, f"/users/{query}")
        key = "login"
    if (
        not isinstance(row, dict)
        or not isinstance(row.get("id"), int)
        or row["id"] <= 0
        or not isinstance(row.get(key), str)
        or not LOGIN.fullmatch(row[key])
    ):
        raise PatchError("author_lookup", f"{host} returned an invalid author identity")
    if row[key] != source.login:
        raise PatchError(
            "author_lookup",
            f"{host} returned login {row[key]!r}; use that exact spelling and case",
        )
    return Author(row["id"], row[key])


def in_project(host: str, project: str, row: dict) -> bool:
    link = row.get("web_url" if host == "gitlab.com" else "html_url")
    if not link:
        # The listing endpoint is already scoped to one target project.
        return True
    try:
        listed = parse_source(link)
    except PatchError as error:
        raise PatchError(
            "forge_response", f"{host} returned an invalid PR link"
        ) from error
    return listed.host == host and listed.project.casefold() == project.casefold()


def member_report(
    host: str, project: str, previous: dict | None, current: dict
) -> list[dict]:
    old = previous or {}
    changes = []
    for key in sorted(old.keys() | current.keys(), key=int):
        before, after = old.get(key), current.get(key)
        if before == after:
            continue
        action = (
            "initial"
            if previous is None
            else "added"
            if before is None
            else "removed"
            if after is None
            else "state_changed"
        )
        changes.append(
            {
                "type": action,
                "url": pull_url(host, project, int(key)),
                "old_state": before,
                "new_state": after,
            }
        )
    return changes


def members(host: str, project: str, author_id: int) -> list[Member]:
    gitlab = host == "gitlab.com"
    if gitlab:
        endpoint = f"/projects/{quote(project, safe='')}/merge_requests?state=all&scope=all&author_id={author_id}"
    else:
        endpoint = f"/repos/{project}/pulls?state=all"
    result = {}
    for row in forge.paged_rows(host, endpoint):
        owner = row.get("author" if gitlab else "user")
        if (
            not isinstance(owner, dict)
            or owner.get("id") != author_id
            or not in_project(host, project, row)
        ):
            continue
        number = row.get("iid" if gitlab else "number")
        if not isinstance(number, int) or number <= 0 or number in result:
            raise PatchError(
                "forge_response", f"{host} returned an invalid or repeated PR number"
            )
        state = row.get("state")
        if state == "closed" and (row.get("merged") is True or row.get("merged_at")):
            state = "merged"
        if state == "opened":
            state = "open"
        if state not in {"open", "closed", "merged"}:
            raise PatchError(
                "forge_snapshot_unavailable",
                f"{host} PR #{number} has no stable state; retry later",
            )
        result[number] = Member(number, state)
    return sorted(result.values(), key=lambda member: member.number)
