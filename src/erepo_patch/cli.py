"""Command-line entry point for erepo-patch."""

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys

from . import author, bugzilla, forge, lifecycle
from .errors import PatchError
from .portage import DEFAULT_REPO, canonical_repo, git, head, repo_path
from .portage_sync import emerge_sync, hook_deferred
from .queue import replay_queue
from .registry import Registry
from .replay import parse_patch_args
from .source import (
    Source,
    commit_url,
    parse_author,
    parse_issue,
    parse_source,
    pull_url,
)
from .transaction import journal_path, recover


class Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise PatchError("usage", message)

    def print_help(self, file=None):
        raise PatchError("help", self.format_help())


def arguments(argv: list[str], parser: Parser):
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", allow_abbrev=False, help="Register a patch source")
    add.add_argument(
        "source",
        metavar="PATH_OR_URL",
        help="Local file, explicit PR/commit URL, or Gentoo Bugzilla attachment URL",
    )
    add.add_argument("--live", action="store_true")
    add.add_argument(
        "--patch-args", help="GNU patch matching options, e.g. --patch-args='-p0 -l'"
    )
    add.add_argument(
        "--force",
        action="store_true",
        help="Refresh an existing registration without applying it",
    )
    add.add_argument(
        "--link",
        metavar="ISSUE_OR_BUG_URL",
        help="Monitor an issue or Gentoo bug independently of the patch source",
    )
    add.add_argument(
        "--author",
        metavar="PROFILE_URL",
        help="Use a project URL as the source and subscribe to this same-forge profile's authored requests",
    )
    add.add_argument("--watch", action=argparse.BooleanOptionalAction, default=True)
    apply = commands.add_parser(
        "apply", allow_abbrev=False, help="Replay registered patches"
    )
    apply.add_argument("scope", nargs="?", default="all")
    commands.add_parser(
        "sync", allow_abbrev=False, help="Run emerge --sync then replay on success"
    )
    remove = commands.add_parser(
        "remove", allow_abbrev=False, help="Unregister a patch by entry ID"
    )
    remove.add_argument("entry_id")
    commands.add_parser(
        "autoremove",
        allow_abbrev=False,
        help="Remove registrations confirmed locally incorporated",
    )
    repo = DEFAULT_REPO
    if (
        len(argv) >= 2
        and argv[1] == "add"
        and not argv[0].startswith("-")
        and argv[0] not in commands.choices
    ):
        repo = canonical_repo(argv.pop(0))
    return parser.parse_args(argv), repo


def result(entry: dict, status: str) -> dict:
    record = dict(
        id=entry["id"], repo=entry["repo"], source=entry["name"], status=status
    )
    if entry.get("subscription"):
        record["subscription"] = entry["subscription"]
    return record


def register(
    state: Registry,
    repo: str,
    location: Path,
    source: Source,
    issue: Source | None,
    opts,
) -> dict:
    settings = dict(
        force=opts.force,
        live=opts.live,
        watch=opts.watch,
        patch_args=parse_patch_args(opts.patch_args),
    )
    if source.kind == "local":
        previous = state.local_entry(repo, source.path.name)
        state.require_force(previous, opts.force, "duplicate_patch")
        fields = lifecycle.registration_fields(previous or {}, issue, opts.watch, None)
        return state.add_local(
            repo, source.path, baseline=head(location), **settings, **fields
        )
    if source.kind == "attachment":
        remote = {"host": source.host, "attachment": source.number}
        previous = state.remote_entry(repo, remote)
        state.require_force(previous, opts.force)
        data = bugzilla.attachment(source.number)
        fields = lifecycle.registration_fields(previous or {}, issue, opts.watch, None)
        return state.add_attachment(
            repo, source.number, data, baseline=head(location), **settings, **fields
        )
    project = source.project.lower() if source.host == "github.com" else source.project
    if source.kind == "author":
        account = author.resolve(source)
        remote = dict(
            host=source.host, project=project, author_id=account.id, login=account.login
        )
        previous = state.remote_entry(repo, remote)
        state.require_force(previous, opts.force)
        fields = lifecycle.registration_fields(previous or {}, issue, opts.watch, None)
        return state.add_remote(
            repo, name=source.label, remote=remote, **settings, **fields
        )
    remote = dict(host=source.host, project=project, number=source.number)
    if source.kind == "pull":
        state.require_force(state.remote_entry(repo, remote), opts.force)
    pull = forge.read_pull(replace(source, kind="pull")) if source.number else None
    name = (
        pull_url(source.host, source.project, source.number)
        if source.kind == "pull"
        else source.label
    )
    options = {}
    if source.kind == "commit":
        commit, parent = forge.read_commit(source)
        remote["commit"] = commit
        options["parent"] = parent
        name = commit_url(source.host, source.project, commit, source.number)
    previous = state.remote_entry(repo, remote)
    state.require_force(previous, opts.force)
    fields = lifecycle.registration_fields(previous or {}, issue, opts.watch, pull)
    return state.add_remote(
        repo,
        name=name,
        remote=remote,
        pr_state=pull.state if pull else None,
        **settings,
        **options,
        **fields,
    )


def record_fields(state: Registry, entry: dict, fields: dict) -> None:
    if not fields:
        return
    previous = entry.copy()
    entry.update(fields)
    try:
        state.save()
    except (OSError, ValueError):
        entry.clear()
        entry.update(previous)
        raise


def observe_entry(
    state: Registry,
    entry: dict,
    report: dict,
    notice,
    source: Source | None = None,
    pull: forge.Pull | None = None,
) -> None:
    issue = lifecycle.linked_issue(entry)
    updates, cursor = [], {}
    if pull:
        events, changes = lifecycle.pull_watch(entry, source, pull)
        updates.extend(events)
        cursor.update(changes)
        if pull.state == "open" and entry.get("pr_state") == "closed":
            cursor["pr_state"] = "open"
    observation = None
    if issue:
        observation = lifecycle.observe_issue(issue, entry["watch"])
        events, changes = lifecycle.issue_watch(entry, issue, observation)
        updates.extend(events)
        cursor.update(changes)
        if observation.state == "open" and entry.get("issue_state") == "closed":
            cursor["issue_state"] = "open"
    record_fields(state, entry, cursor)
    lifecycle.announce_updates(report, updates, notice)
    lifecycle.check_closure(entry, source, pull, issue, observation)


def replay_entry(
    location: Path, state: Registry, entry: dict, report: dict, notice
) -> str | tuple[bytes, str | None]:
    if entry.get("retired"):
        return "retired"
    if entry["kind"] in {"local", "attachment"}:
        observe_entry(state, entry, report, notice)
        return state.patch_path(entry).read_bytes(), entry["baseline"]
    source = Source(entry["kind"], entry["name"], **entry["remote"])
    pull = forge.read_pull(replace(source, kind="pull")) if source.number else None
    observe_entry(state, entry, report, notice, source, pull)
    revision = head(location)
    merged = source.commit if source.commit else pull.merged_commit
    if (
        merged
        and revision
        and git(location, "merge-base", "--is-ancestor", merged, revision).returncode
        == 0
    ):
        if pull and pull.state == "merged" and not entry.get("subscription"):
            record_fields(state, entry, {"retired": True})
            return "retired"
        return "already_incorporated"
    if source.kind == "commit":
        baseline, patch = forge.exact_diff(source, entry["parent"], source.commit)
    else:
        baseline, patch = forge.pull_patch(source, pull)
    return patch, baseline


def failed_entry(entry: dict, report: dict, error) -> None:
    report["results"].append(result(entry, "failed"))
    report["errors"].append(
        dict(
            code=getattr(error, "code", "io_error"), message=str(error), id=entry["id"]
        )
    )


def replay_author(state: Registry, entry: dict, report: dict, notice) -> list[dict]:
    observe_entry(state, entry, report, notice)
    remote = entry["remote"]
    host, project = remote["host"], remote["project"]
    members = author.members(host, project, remote["author_id"])
    current = {str(member.number): member.state for member in members}
    previous = entry.get("member_snapshot")
    changes = author.member_report(host, project, previous, current)
    if changes or previous is None:
        if previous is None:
            notice(f"author initial: {entry['name']}: {len(current)} PR(s)")
        for row in changes:
            transition = f"{row['old_state'] or '-'} → {row['new_state'] or '-'}"
            notice(
                f"author {row['type']}: {entry['name']}: {row['url']} ({transition})"
            )
        report["preflight"].append(
            {
                "id": entry["id"],
                "source": entry["name"],
                "initial": previous is None,
                "changes": changes,
            }
        )
        entry["member_snapshot"] = current
        try:
            state.save()
        except (OSError, ValueError):
            if previous is None:
                entry.pop("member_snapshot")
            else:
                entry["member_snapshot"] = previous
            raise
    records = entry.setdefault("members", {})
    selected = []
    for member in members:
        child = records.setdefault(str(member.number), {})
        child.update(
            id=f"{entry['id']}:{member.number}",
            kind="pull",
            subscription=entry["id"],
            repo=entry["repo"],
            remote=dict(host=host, project=project, number=member.number),
            name=pull_url(host, project, member.number),
            live=entry["live"],
            watch=entry["watch"],
            patch_args=entry.get("patch_args"),
        )
        selected.append(child)
    return selected


def apply_registered(state: Registry, scope: str, report: dict, notice) -> None:
    selected = canonical_repo(scope) if scope != "all" else None
    recover(state, repo_path, selected)
    repositories = {}
    for entry in state.entries:
        repo = entry["repo"]
        if selected is None or repo == selected:
            repositories.setdefault(repo, []).append(entry)
    for repo, entries in repositories.items():
        try:
            location = repo_path(repo)
        except (PatchError, OSError) as error:
            for entry in entries:
                failed_entry(entry, report, error)
            continue
        pending, collected = [], []
        for entry in entries:
            try:
                members = (
                    replay_author(state, entry, report, notice)
                    if entry["kind"] == "author"
                    else [entry]
                )
            except (PatchError, OSError) as error:
                collected.append((entry, error))
                continue
            for member in members:
                try:
                    outcome = replay_entry(location, state, member, report, notice)
                    if isinstance(outcome, tuple):
                        pending.append((member, *outcome))
                        outcome = None
                except (PatchError, OSError) as error:
                    outcome = error
                collected.append((member, outcome))
        staged = replay_queue(location, state, repo, pending) if pending else {}
        for entry, outcome in collected:
            if outcome is None:
                outcome = staged[entry["id"]]
            if isinstance(outcome, Exception):
                failed_entry(entry, report, outcome)
            else:
                report["results"].append(result(entry, outcome))
        if journal_path(state).exists():
            break


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = argv[:1] == ["--json"]
    if json_mode:
        argv.pop(0)
    if argv == ["_post-sync"]:
        if hook_deferred():
            if json_mode:
                print(
                    json.dumps(
                        {
                            "command": "apply",
                            "ok": True,
                            "results": [],
                            "updates": [],
                            "preflight": [],
                            "errors": [],
                        }
                    )
                )
            return 0
        argv = ["apply", "all"]
    parser = Parser(
        prog="erepo-patch",
        description="Replay temporary patches in Gentoo Portage repositories.",
        allow_abbrev=False,
    )
    report = dict(
        command=None, ok=True, results=[], updates=[], preflight=[], errors=[]
    )
    try:
        before_end = argv[: argv.index("--")] if "--" in argv else argv
        if "--json" in before_end:
            raise PatchError("usage", "--json must be the first argument")
        opts, repo = arguments(argv, parser)
        report["command"] = opts.command
        state = Registry(
            Path(os.environ.get("EREPO_PATCH_STATE_DIR", "/etc/erepo-patch"))
        )
        if opts.command == "add":
            source = (
                parse_author(opts.source, opts.author)
                if opts.author is not None
                else parse_source(opts.source)
            )
            issue = parse_issue(opts.link) if opts.link is not None else None
            location = repo_path(repo)
            with state.lock():
                entry = register(state, repo, location, source, issue, opts)
            report["results"].append(result(entry, "added"))
        elif opts.command in {"apply", "sync"}:
            scope = "all" if opts.command == "sync" else opts.scope
            if opts.command == "sync":
                exit_code = emerge_sync(json_mode)
                report["sync_exit_code"] = exit_code
                if exit_code:
                    raise PatchError(
                        "sync_failed",
                        f"emerge --sync exited with status {exit_code}; patches not replayed",
                    )
            with state.lock():
                apply_registered(
                    state,
                    scope,
                    report,
                    lambda message: print(
                        message,
                        file=sys.stderr if json_mode else sys.stdout,
                        flush=True,
                    ),
                )
        elif opts.command == "remove":
            with state.lock():
                entry = state.remove(opts.entry_id)
            report["results"].append(result(entry, "removed"))
        elif opts.command == "autoremove":
            with state.lock():
                retired_ids = [
                    entry["id"]
                    for entry in state.entries
                    if entry.get("retired") and entry["kind"] != "author"
                ]
                for entry_id in retired_ids:
                    report["results"].append(result(state.remove(entry_id), "removed"))
    except PatchError as error:
        if error.code == "help":
            if json_mode:
                report["help"] = str(error)
            else:
                print(str(error), end="")
        else:
            report["errors"].append(dict(code=error.code, message=str(error)))
    except (ValueError, OSError) as error:
        report["errors"].append(dict(code="io_error", message=str(error)))
    report["ok"] = not report["errors"]
    if json_mode:
        print(json.dumps(report))
    else:
        for row in report["results"]:
            print(f"{row['status']}: {row['repo']}: {row['source']} ({row['id']})")
        for error in report["errors"]:
            print(f"erepo-patch: {error['message']}", file=sys.stderr)
    return 0 if report["ok"] else (2 if report["errors"][0]["code"] == "usage" else 1)
