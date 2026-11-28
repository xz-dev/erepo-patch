"""Read forge observations and obtain diffs from exact Git revisions."""

import base64
from dataclasses import dataclass
from http import HTTPStatus
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .errors import PatchError
from .portage import git
from .source import Source


API_ORIGINS = {
    "github.com": "https://api.github.com",
    "gitlab.com": "https://gitlab.com/api/v4",
    "codeberg.org": "https://codeberg.org/api/v1",
}
TOKEN_NAMES = {
    "github.com": "GITHUB_API_KEY",
    "gitlab.com": "GITLAB_API_KEY",
    "codeberg.org": "codeberg_api_key",
}


@dataclass(frozen=True)
class Pull:
    state: str
    base_tip: str | None
    head: str
    merged_commit: str | None
    merge_base: str | None = None


@dataclass(frozen=True)
class Comment:
    id: int
    created_at: str
    url: str


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def oid(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", value
    ):
        raise PatchError("forge_response", "Forge returned an invalid Git object ID")
    return value


def api_token(host: str) -> str | None:
    return os.environ.get(TOKEN_NAMES[host]) or None


def api_read(host: str, endpoint: str):
    headers = {
        "Accept": "application/vnd.github+json"
        if host == "github.com"
        else "application/json",
        "User-Agent": "erepo-patch",
    }
    if token := api_token(host):
        if host == "gitlab.com":
            headers["PRIVATE-TOKEN"] = token
        else:
            scheme = "token" if host == "codeberg.org" else "Bearer"
            headers["Authorization"] = f"{scheme} {token}"
    request = Request(API_ORIGINS[host] + endpoint, headers=headers)
    try:
        with build_opener(RejectRedirect()).open(request, timeout=20) as response:
            limit = 8 * 1024 * 1024
            data = response.read(limit + 1)
            response_headers = response.headers
        if len(data) > limit:
            raise PatchError(
                "forge_response", f"{host} response exceeded the size limit"
            )
        return json.loads(data), response_headers
    except HTTPError as error:
        # Use protocol status only; server bodies and reason text can echo credentials.
        headers = error.headers or {}
        if (
            error.code == 429
            or error.code == 403
            and (
                headers.get("X-RateLimit-Remaining") == "0"
                or headers.get("Retry-After")
            )
        ):
            reason = "rate limit exceeded"
        elif 300 <= error.code < 400:
            reason = "redirect not followed"
        else:
            try:
                reason = HTTPStatus(error.code).phrase
            except ValueError:
                reason = "request rejected"
        error.close()
        raise PatchError(
            "forge_http", f"{host} API: HTTP {error.code} ({reason})"
        ) from None
    except (URLError, TimeoutError, OSError) as error:
        raise PatchError("forge_network", f"{host} API request failed") from error
    except ValueError as error:
        raise PatchError("forge_response", f"Invalid {host} API response") from error


def api_object(host: str, endpoint: str) -> dict:
    decoded, _ = api_read(host, endpoint)
    if not isinstance(decoded, dict):
        raise PatchError("forge_response", f"{host} response must be an object")
    return decoded


def github_json(endpoint: str) -> dict:
    return api_object("github.com", endpoint)


def read_pull(source: Source) -> Pull:
    if source.kind != "pull" or source.host not in API_ORIGINS:
        raise PatchError("invalid_source", "Expected a supported pull request selector")
    if source.host == "gitlab.com":
        return gitlab_pull(source)
    if source.host == "codeberg.org":
        row = api_object(source.host, f"/repos/{source.project}/pulls/{source.number}")
        return generic_pull(source.host, row, base=oid(row.get("merge_base")))
    row = github_json(f"/repos/{source.project}/pulls/{source.number}")
    return generic_pull(source.host, row)


def generic_pull(host: str, row: dict, *, base: str | None = None) -> Pull:
    try:
        state, merged = row["state"], row["merged"]
        if state not in {"open", "closed"} or not isinstance(merged, bool):
            raise ValueError
        merged_commit = row.get("merge_commit_sha") if merged else None
        return Pull(
            "merged" if merged else state,
            oid(row["base"]["sha"]),
            oid(row["head"]["sha"]),
            oid(merged_commit) if merged_commit is not None else None,
            base,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise PatchError(
            "forge_response", f"{host} PR response is missing valid state or revisions"
        ) from error


def gitlab_pull(source: Source) -> Pull:
    project = quote(source.project, safe="")
    row = api_object(
        "gitlab.com", f"/projects/{project}/merge_requests/{source.number}"
    )
    states = {"opened": "open", "closed": "closed", "merged": "merged"}
    try:
        state = states[row["state"]]
        if not row.get("diff_refs"):
            raise PatchError(
                "forge_snapshot_unavailable",
                "GitLab has not prepared this MR diff; retry later",
            )
        base = oid(row["diff_refs"]["base_sha"])
        head = oid(row["diff_refs"]["head_sha"])
        if row.get("sha") and oid(row["sha"]) != head:
            raise PatchError(
                "forge_snapshot_unavailable",
                "GitLab MR head and diff metadata disagree; retry later",
            )
        merged_commit = (
            (row.get("merge_commit_sha") or row.get("squash_commit_sha"))
            if state == "merged"
            else None
        )
        return Pull(
            state,
            None,
            head,
            oid(merged_commit) if merged_commit is not None else None,
            base,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise PatchError(
            "forge_response", "GitLab MR response is missing valid state or revisions"
        ) from error


def issue_location(issue: Source) -> tuple[str, str]:
    if issue.host == "gitlab.com":
        return (
            f"/projects/{quote(issue.project, safe='')}/issues/{issue.number}",
            f"https://{issue.host}/{issue.project}/-/issues/{issue.number}",
        )
    return (
        f"/repos/{issue.project}/issues/{issue.number}",
        f"https://{issue.host}/{issue.project}/issues/{issue.number}",
    )


def read_issue(issue: Source) -> str:
    endpoint, _ = issue_location(issue)
    row = api_object(issue.host, endpoint)
    states = {"opened": "open", "open": "open", "closed": "closed"}
    if row.get("state") not in states:
        raise PatchError(
            "forge_response", f"{issue.host} returned an invalid issue state"
        )
    return states[row["state"]]


def paged_rows(host: str, endpoint: str):
    separator = "&" if "?" in endpoint else "?"
    size_key = "limit" if host == "codeberg.org" else "per_page"
    seen = set()
    for page in range(1, 1001):
        payload, headers = api_read(
            host, f"{endpoint}{separator}{size_key}=50&page={page}"
        )
        if not isinstance(payload, list):
            raise PatchError("forge_response", f"{host} page did not contain a list")
        for row in payload:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("id"), int)
                or row["id"] in seen
            ):
                raise PatchError(
                    "forge_response", f"{host} returned a missing or repeated item ID"
                )
            seen.add(row["id"])
            yield row
        more_hint = headers.get("X-Next-Page") or 'rel="next"' in headers.get(
            "Link", ""
        )
        if not payload and (
            more_hint
            or headers.get("X-Total-Count", "0").isdigit()
            and int(headers.get("X-Total-Count", "0")) > len(seen)
        ):
            raise PatchError(
                "forge_response", f"{host} returned an incomplete page sequence"
            )
        if not payload or len(payload) < 50 and not more_hint:
            if not headers.get("X-Total-Count", "").isdigit() or int(
                headers["X-Total-Count"]
            ) <= len(seen):
                return
    raise PatchError(
        "forge_response", f"{host} pagination exceeded the supported page count"
    )


def issue_comments(issue: Source) -> list[Comment]:
    path, url = issue_location(issue)
    gitlab = issue.host == "gitlab.com"
    items = []
    for row in paged_rows(issue.host, path + ("/notes" if gitlab else "/comments")):
        if gitlab and row.get("system"):
            continue
        timestamp = row.get("created_at")
        if not isinstance(timestamp, str):
            raise PatchError(
                "forge_response", f"{issue.host} comment has no creation time"
            )
        marker = "note_" if gitlab else "issuecomment-"
        items.append(Comment(row["id"], timestamp, f"{url}#{marker}{row['id']}"))
    return sorted(items, key=lambda c: (c.created_at, c.id))


def compare_url(source: Source, previous: str, current: str) -> str:
    separator = "/-/compare/" if source.host == "gitlab.com" else "/compare/"
    return f"https://{source.host}/{source.project}{separator}{oid(previous)}...{oid(current)}"


def read_commit(source: Source) -> tuple[str, str | None]:
    if source.host == "gitlab.com":
        project = quote(source.project, safe="")
        result = api_object(
            source.host, f"/projects/{project}/repository/commits/{source.commit}"
        )
        commit = oid(result.get("id"))
        parents = result.get("parent_ids")
    else:
        git_prefix = "git/" if source.host == "codeberg.org" else ""
        endpoint = f"/repos/{source.project}/{git_prefix}commits/{source.commit}"
        result = (
            github_json(endpoint)
            if source.host == "github.com"
            else api_object(source.host, endpoint)
        )
        commit = oid(result.get("sha"))
        parents = result.get("parents")
    if not commit.startswith(source.commit.lower()) or not isinstance(parents, list):
        raise PatchError(
            "forge_response", "Forge returned an inconsistent commit or parent list"
        )
    if len(parents) > 1:
        raise PatchError(
            "ambiguous_commit", "A merge commit does not identify a unique patch parent"
        )
    if not parents:
        return commit, None
    parent = parents[0].get("sha") if isinstance(parents[0], dict) else parents[0]
    return commit, oid(parent)


def fetch_exact(
    repo: Path, url: str, revisions: tuple[str, ...], token: str | None
) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0"
    )
    if token:
        if url.startswith("https://codeberg.org/"):
            authorization = f"token {token}"
        else:
            user = (
                "oauth2" if url.startswith("https://gitlab.com/") else "x-access-token"
            )
            credential = base64.b64encode(f"{user}:{token}".encode()).decode()
            authorization = f"Basic {credential}"
        env.update(
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="http.extraHeader",
            GIT_CONFIG_VALUE_0=f"Authorization: {authorization}",
        )
    try:
        result = git(
            repo,
            "-c",
            "http.followRedirects=false",
            "-c",
            "credential.helper=",
            "fetch",
            "--quiet",
            "--depth=1",
            "--no-tags",
            "--",
            url,
            *revisions,
            env=env,
            timeout=90,
        )
    except subprocess.TimeoutExpired as error:
        raise PatchError(
            "forge_network", "Fetching the exact Git revisions timed out"
        ) from error
    if result.returncode:
        raise PatchError(
            "forge_git", "Could not fetch the exact Git revisions from the forge"
        )


def pull_patch(source: Source, pull: Pull) -> tuple[str, bytes]:
    base = pull.merge_base
    if base is None:
        comparison = github_json(
            f"/repos/{source.project}/compare/{pull.base_tip}...{pull.head}?per_page=1"
        )
        try:
            base = oid(comparison["merge_base_commit"]["sha"])
        except (KeyError, TypeError) as error:
            raise PatchError(
                "forge_response", "GitHub comparison did not include a merge base"
            ) from error
    return exact_diff(source, base, pull.head)


def exact_diff(source: Source, base: str | None, head: str) -> tuple[str, bytes]:
    with tempfile.TemporaryDirectory(prefix="erepo-git-") as path:
        repo = Path(path)
        object_format = "sha256" if len(head) == 64 else "sha1"
        if git(
            repo, "init", "--bare", "--quiet", f"--object-format={object_format}"
        ).returncode:
            raise PatchError("git_init", "Could not create a temporary Git repository")
        revisions = (head,) if base is None or base == head else (base, head)
        fetch_exact(
            repo,
            f"https://{source.host}/{source.project}.git",
            revisions,
            api_token(source.host),
        )
        if base is None:
            empty = git(repo, "hash-object", "-t", "tree", "--stdin", input=b"")
            if empty.returncode:
                raise PatchError(
                    "forge_git", "Could not resolve the empty tree for this root commit"
                )
            base = oid(empty.stdout.decode("ascii").strip())
        diff = git(
            repo,
            "diff",
            "--binary",
            "--no-ext-diff",
            "--no-textconv",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            base,
            head,
            "--",
        )
        if diff.returncode:
            raise PatchError(
                "forge_git", f"Could not compare the observed {source.host} revisions"
            )
        return base, diff.stdout
