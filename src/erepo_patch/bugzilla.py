"""Read public Gentoo Bugzilla objects through bounded anonymous HTTPS requests."""

import base64
import json
from http import HTTPStatus
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from .errors import PatchError
from .forge import Comment, RejectRedirect
from .source import BUGZILLA_HOST, bug_url

ORIGIN = f"https://{BUGZILLA_HOST}"
MAX_RESPONSE = 16 * 1024 * 1024
MAX_ENCODED_ATTACHMENT = 12 * 1024 * 1024
MAX_ATTACHMENT = 8 * 1024 * 1024


def api_read(endpoint: str) -> dict:
    request = Request(
        ORIGIN + endpoint,
        headers={"Accept": "application/json", "User-Agent": "erepo-patch"},
    )
    try:
        with build_opener(RejectRedirect()).open(request, timeout=20) as response:
            data = response.read(MAX_RESPONSE + 1)
        if len(data) > MAX_RESPONSE:
            raise PatchError(
                "bugzilla_response", "Bugzilla response exceeded the size limit"
            )
        decoded = json.loads(data)
    except HTTPError as error:
        if 300 <= error.code < 400:
            reason = "redirect not followed"
        else:
            try:
                reason = HTTPStatus(error.code).phrase
            except ValueError:
                reason = "request rejected"
        error.close()
        raise PatchError(
            "bugzilla_http", f"Bugzilla API: HTTP {error.code} ({reason})"
        ) from None
    except (URLError, TimeoutError, OSError) as error:
        raise PatchError("bugzilla_network", "Bugzilla API request failed") from error
    except ValueError as error:
        raise PatchError(
            "bugzilla_response", "Invalid Bugzilla API response"
        ) from error
    if not isinstance(decoded, dict):
        raise PatchError("bugzilla_response", "Bugzilla response must be an object")
    return decoded


def valid_id(value: int, kind: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise PatchError("invalid_source", f"Invalid Bugzilla {kind} ID")
    return value


def attachment(attachment_id: int) -> bytes:
    attachment_id = valid_id(attachment_id, "attachment")
    row = api_read(f"/rest/bug/attachment/{attachment_id}")
    objects = row.get("attachments")
    if not isinstance(objects, dict) or set(objects) != {str(attachment_id)}:
        raise PatchError(
            "bugzilla_response",
            "Bugzilla did not return exactly the requested attachment",
        )
    item = objects[str(attachment_id)]
    if (
        not isinstance(item, dict)
        or type(item.get("id")) is not int
        or item["id"] != attachment_id
        or not isinstance(item.get("data"), str)
    ):
        raise PatchError(
            "bugzilla_response",
            "Bugzilla attachment response is missing the requested bytes",
        )
    if len(item["data"]) > MAX_ENCODED_ATTACHMENT:
        raise PatchError(
            "bugzilla_response", "Bugzilla attachment exceeded the encoded size limit"
        )
    encoded = "".join(item["data"].split())
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise PatchError(
            "bugzilla_response", "Bugzilla attachment data is not valid Base64"
        ) from error
    if len(data) > MAX_ATTACHMENT:
        raise PatchError(
            "bugzilla_response", "Bugzilla attachment exceeded the decoded size limit"
        )
    return data


def read_bug(bug_id: int) -> str:
    bug_id = valid_id(bug_id, "bug")
    row = api_read(f"/rest/bug/{bug_id}")
    bugs = row.get("bugs")
    if not isinstance(bugs, list) or len(bugs) != 1 or not isinstance(bugs[0], dict):
        raise PatchError(
            "bugzilla_response", "Bugzilla did not return exactly the requested bug"
        )
    bug = bugs[0]
    if (
        type(bug.get("id")) is not int
        or bug["id"] != bug_id
        or not isinstance(bug.get("is_open"), bool)
    ):
        raise PatchError(
            "bugzilla_response", "Bugzilla bug response is missing a valid open state"
        )
    return "open" if bug["is_open"] else "closed"


def bug_comments(bug_id: int) -> list[Comment]:
    bug_id = valid_id(bug_id, "bug")
    row = api_read(f"/rest/bug/{bug_id}/comment")
    bugs = row.get("bugs")
    if not isinstance(bugs, dict) or set(bugs) != {str(bug_id)}:
        raise PatchError(
            "bugzilla_response",
            "Bugzilla did not return comments for exactly the requested bug",
        )
    comments = (
        bugs[str(bug_id)].get("comments")
        if isinstance(bugs[str(bug_id)], dict)
        else None
    )
    if not isinstance(comments, list):
        raise PatchError("bugzilla_response", "Bugzilla comment response is not a list")
    result, ids, counts = [], set(), set()
    for item in comments:
        if (
            not isinstance(item, dict)
            or item.get("bug_id") != bug_id
            or not isinstance(item.get("is_private"), bool)
        ):
            raise PatchError(
                "bugzilla_response", "Bugzilla returned an invalid comment object"
            )
        if item["is_private"]:
            continue
        if (
            type(item.get("id")) is not int
            or item["id"] <= 0
            or item["id"] in ids
            or type(item.get("count")) is not int
            or item["count"] < 0
            or item["count"] in counts
            or not isinstance(item.get("creation_time"), str)
        ):
            raise PatchError(
                "bugzilla_response",
                "Bugzilla comment has an invalid ID, count, or creation time",
            )
        ids.add(item["id"])
        counts.add(item["count"])
        result.append(
            Comment(
                item["id"], item["creation_time"], f"{bug_url(bug_id)}#c{item['count']}"
            )
        )
    return result
