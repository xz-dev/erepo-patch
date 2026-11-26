"""Command-line entry point for erepo-patch."""

import argparse
import json
import os
from pathlib import Path
import sys

from .errors import PatchError
from .portage import DEFAULT_REPO, canonical_repo, head, repo_path
from .registry import Registry
from .replay import apply_patch


class Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise PatchError("usage", message)

    def exit(self, status=0, message=None):
        raise PatchError("usage" if status else "help", message or "")


def arguments(argv: list[str], parser: Parser):
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", allow_abbrev=False, help="Register a local patch")
    add.add_argument("source")
    add.add_argument("--live", action="store_true")
    add.add_argument("--watch", action=argparse.BooleanOptionalAction, default=True)
    apply = commands.add_parser("apply", allow_abbrev=False, help="Replay registered patches")
    apply.add_argument("scope", nargs="?", default="all")
    remove = commands.add_parser("remove", allow_abbrev=False, help="Unregister a patch by entry ID")
    remove.add_argument("entry_id")
    repo = DEFAULT_REPO
    if len(argv) >= 2 and argv[1] == "add" and not argv[0].startswith("-") and argv[0] not in commands.choices:
        repo = canonical_repo(argv.pop(0))
    return parser.parse_args(argv), repo


def result(entry: dict, status: str) -> dict:
    return dict(id=entry["id"], repo=entry["repo"], source=entry["name"], status=status)


def apply_registered(state: Registry, scope: str, report: dict) -> None:
    selected = canonical_repo(scope) if scope != "all" else None
    locations = {}
    for entry in state.entries:
        repo = entry["repo"]
        if selected is not None and repo != selected:
            continue
        try:
            if repo not in locations:
                locations[repo] = repo_path(repo)
            patch = state.patch_path(entry).read_bytes()
            status = apply_patch(locations[repo], patch, entry["baseline"], entry["live"])
            report["results"].append(result(entry, status))
        except (PatchError, OSError) as error:
            report["results"].append(result(entry, "failed"))
            report["errors"].append(dict(code=getattr(error, "code", "io_error"), message=str(error), id=entry["id"]))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = argv[:1] == ["--json"]
    if json_mode:
        argv.pop(0)
    parser = Parser(
        prog="erepo-patch",
        description="Replay temporary patches in Gentoo Portage repositories.",
        allow_abbrev=False,
    )
    report = dict(command=None, ok=True, results=[], updates=[], preflight=[], errors=[])
    try:
        if json_mode and any(arg in {"--help", "-h"} for arg in argv):
            report["help"] = parser.format_help()
        else:
            opts, repo = arguments(argv, parser)
            report["command"] = opts.command
            state = Registry(Path(os.environ.get("EREPO_PATCH_STATE_DIR", "/etc/erepo-patch")))
            if opts.command == "add":
                location = repo_path(repo)
                baseline = head(location)
                with state.lock():
                    entry = state.add_local(repo, Path(opts.source), baseline=baseline, live=opts.live, watch=opts.watch)
                report["results"].append(result(entry, "added"))
            elif opts.command == "apply":
                with state.lock():
                    apply_registered(state, opts.scope, report)
            elif opts.command == "remove":
                with state.lock():
                    entry = state.remove(opts.entry_id)
                report["results"].append(result(entry, "removed"))
    except PatchError as error:
        if error.code != "help":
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
