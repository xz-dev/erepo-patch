"""Observe source state and construct notifications without mutating registrations."""

from dataclasses import dataclass
from datetime import datetime, timezone

from . import bugzilla, forge
from .errors import PatchError
from .source import BUGZILLA_HOST, Source, bug_url, pull_url


@dataclass(frozen=True)
class IssueObservation:
    state: str
    comments: list[forge.Comment]


def linked_issue(entry: dict) -> Source | None:
    if not (link := entry.get("linked_issue")):
        return None
    if link.get("host") == BUGZILLA_HOST:
        return Source("bug", bug_url(link["number"]), **link)
    issue = Source("issue", "", **link)
    _, url = forge.issue_location(issue)
    return Source("issue", url, **link)


def registration_fields(
    old: dict, issue: Source | None, watch: bool, pull: forge.Pull | None
) -> dict:
    link = None
    if issue:
        link = {"host": issue.host, "number": issue.number}
        if issue.kind != "bug":
            link["project"] = issue.project
    fields = {
        "linked_issue": link,
        "issue_state": None,
        "seen_issue_comment": None,
        "seen_pr_head": None,
        "retired": False,
    }
    if pull and watch:
        fields["seen_pr_head"] = (
            old.get("seen_pr_head") if old.get("watch") else pull.head
        )
        fields["seen_pr_head"] = fields["seen_pr_head"] or pull.head
    if issue:
        preserve = (
            watch
            and old.get("watch")
            and old.get("linked_issue") == link
            and "seen_issue_comment" in old
        )
        observation = observe_issue(issue, watch=watch and not preserve)
        fields["issue_state"] = observation.state
        if preserve:
            fields["seen_issue_comment"] = old["seen_issue_comment"]
        elif watch:
            _, cursor = issue_watch({"watch": True}, issue, observation)
            fields.update(cursor)
    return fields


def announce_updates(report: dict, updates: list[dict], notice) -> None:
    for update in updates:
        if update in report["updates"]:
            continue
        if update["type"] == "issue_update":
            notice(f"issue update: {update['first_new_comment_url']}")
        else:
            notice(f"PR update: {update['compare_url']}")
        report["updates"].append(update)


def observe_issue(issue: Source, watch: bool) -> IssueObservation:
    if issue.kind == "bug":
        state = bugzilla.read_bug(issue.number)
        comments = bugzilla.bug_comments(issue.number) if watch else []
    else:
        state = forge.read_issue(issue)
        comments = forge.issue_comments(issue) if watch else []
    return IssueObservation(state, comments)


def comment_position(comment: forge.Comment) -> tuple[datetime, int]:
    try:
        value = datetime.fromisoformat(comment.created_at.replace("Z", "+00:00"))
        if value.utcoffset() is None:
            raise ValueError
        return value.astimezone(timezone.utc), comment.id
    except ValueError as error:
        raise PatchError(
            "forge_response", "Issue comment has an invalid creation timestamp"
        ) from error


def issue_watch(
    entry: dict, issue: Source, observation: IssueObservation
) -> tuple[list[dict], dict]:
    if not entry["watch"]:
        return [], {}
    ordered = sorted(observation.comments, key=comment_position)
    if not ordered:
        return [], {} if "seen_issue_comment" in entry else {"seen_issue_comment": None}
    cursor = entry.get("seen_issue_comment")
    if cursor is None:
        fresh = ordered
    else:
        try:
            boundary = datetime.fromisoformat(cursor[0]), cursor[1]
            fresh = [
                comment for comment in ordered if comment_position(comment) > boundary
            ]
        except (ValueError, TypeError, IndexError) as error:
            raise PatchError(
                "invalid_state", "Invalid issue notification cursor"
            ) from error
    if not fresh:
        return [], {}
    date, number = comment_position(fresh[-1])
    update = {
        "type": "issue_update",
        "issue_url": issue.label,
        "first_new_comment_url": fresh[0].url,
    }
    updates = [update] if "seen_issue_comment" in entry else []
    return updates, {"seen_issue_comment": [date.isoformat(), number]}


def pull_watch(
    entry: dict, source: Source, pull: forge.Pull
) -> tuple[list[dict], dict]:
    if not entry["watch"]:
        return [], {}
    previous = entry.get("seen_pr_head")
    if previous == pull.head:
        return [], {}
    updates = []
    if previous:
        updates.append(
            {
                "type": "pr_update",
                "pr_url": pull_url(source.host, source.project, source.number),
                "from_commit": previous,
                "to_commit": pull.head,
                "compare_url": forge.compare_url(source, previous, pull.head),
            }
        )
    return updates, {"seen_pr_head": pull.head}


def check_closure(
    entry: dict,
    source: Source | None,
    pull: forge.Pull | None,
    issue: Source | None,
    observation: IssueObservation | None,
) -> None:
    member = bool(entry.get("subscription"))
    if pull and not member:
        if pull.state == "merged":
            return
        if pull.state == "closed" and entry.get("pr_state") != "closed":
            raise PatchError(
                "pr_state_conflict",
                f"{source.label} closed without merging; re-add with --force to confirm",
            )
    if (
        issue
        and observation
        and observation.state == "closed"
        and entry.get("issue_state") != "closed"
    ):
        raise PatchError(
            "issue_state_conflict",
            f"Issue state changed: {issue.label} closed; re-add with --force to confirm",
        )
