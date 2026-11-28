"""Run against an installed wheel on Gentoo with bwrap; never use host Portage state.

Usage: /path/to/venv/bin/python tests/portage_smoke.py
"""

from importlib.resources import files
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def git(directory, *args):
    subprocess.run(
        [
            "git",
            "-C",
            str(directory),
            "-c",
            "user.name=Portage Smoke",
            "-c",
            "user.email=smoke@example.invalid",
            "-c",
            "commit.gpgSign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def upstream(root, name):
    path = root / name
    (path / "profiles/default").mkdir(parents=True)
    (path / "metadata").mkdir()
    (path / "metadata/layout.conf").write_text("masters =\nthin-manifests = true\n")
    (path / "profiles/repo_name").write_text(name + "\n")
    (path / "profiles/default/make.defaults").touch()
    (path / "example.ebuild").write_text("left  right\n")
    git(path, "init", "-qb", "main")
    git(path, "add", ".")
    git(path, "commit", "-qm", "fixture")
    return path


def fixture(base, origins, mode, wrapped):
    label = f"{mode}-{'wrapper' if wrapped else 'native'}"
    directory = base / label
    conf = directory / "config/etc/portage"
    hooks = conf / "postsync.d"
    hooks.mkdir(parents=True)
    hook = hooks / "10-erepo-patch"
    shutil.copyfile(files("erepo_patch") / "hooks/10-erepo-patch", hook)
    hook.chmod(0o755)
    (conf / "make.profile").symlink_to(origins["gentoo-zh"] / "profiles/default")
    (conf / "make.conf").write_text('FEATURES="-usersync -sandbox -usersandbox"\n')
    (directory / "git-system").touch()
    (directory / "target").mkdir()
    repos = "[DEFAULT]\nmain-repo = gentoo-zh\n"
    if mode == "mixed":
        names = ["gentoo-zh", "failed-extra"]
    elif mode == "explicit-sources":
        names = ["gentoo-zh", "gentoo"]
    else:
        names = ["gentoo-zh"]
    for name in names:
        checkout = directory / f"checkout-{name}"
        git(directory, "clone", "-q", origins[name].as_uri(), str(checkout))
        remote = (
            base / "missing-upstream"
            if mode == "failed" or name == "failed-extra"
            else origins[name]
        )
        git(checkout, "remote", "set-url", "origin", remote.as_uri())
        volatile = "true" if mode == "volatile-advance" else "false"
        depth = "sync-depth = 0\n" if mode in {"advance", "volatile-advance"} else ""
        sync_uri = (
            "https://github.com/gentoo-mirror/gentoo.git"
            if name == "gentoo"
            else remote.as_uri()
        )
        repos += (
            f"[{name}]\nlocation = {checkout}\nsync-type = git\nsync-uri = {sync_uri}\n"
            f"auto-sync = yes\nvolatile = {volatile}\n{depth}"
        )
    (conf / "repos.conf").write_text(repos)
    source = directory / "Fix"
    source.write_text(
        "--- example.ebuild\n+++ example.ebuild\n@@ -1 +1 @@\n-left right\n+patched\n"
    )
    bindir = directory / "bin"
    bindir.mkdir()
    portageq = bindir / "portageq"
    log = directory / "replay-paths"
    portageq.write_text(f"""#!/bin/sh
if [ "$1" = get_repo_path ] && [ "$3" = gentoo-zh ]; then
    printf '%s\n' "$3" >> '{log}'
fi
exec /usr/bin/portageq "$@"
""")
    portageq.chmod(0o755)
    root = str(directory / "target") + "/"
    environment = {
        "PATH": f"{bindir}:{Path(sys.executable).parent}:/usr/bin:/bin",
        "HOME": str(directory),
        "TMPDIR": str(directory),
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": str(directory / "git-system"),
        "ROOT": root,
        "EROOT": root,
        "PORTAGE_CONFIGROOT": str(directory / "config") + "/",
        "PORTAGE_REPOSITORIES": repos,
        "PORTAGE_TMPDIR": str(directory),
        "PORTAGE_USERNAME": "root",
        "PORTAGE_GRPNAME": "root",
        "EREPO_PATCH_STATE_DIR": str(directory / "state"),
    }
    sandbox = [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--uid",
        "0",
        "--gid",
        "0",
        "--ro-bind",
        "/",
        "/",
        "--bind",
        str(base),
        str(base),
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/run",
        "--tmpfs",
        "/var/db",
        "--tmpfs",
        "/var/cache",
        "--tmpfs",
        "/var/log",
        "--tmpfs",
        "/var/lib",
        "--dir",
        "/var/db/pkg",
        "--chdir",
        str(directory),
        "--clearenv",
    ]
    for key, value in environment.items():
        sandbox.extend(["--setenv", key, value])

    def run(*command):
        return subprocess.run(
            [*sandbox, "--", *command], text=True, capture_output=True, timeout=30
        )

    if mode == "explicit-sources":
        explicit_sources(directory, run)
        return

    options = ["--patch-args=-p0 -l -F 0"]
    advancing = mode in {"advance", "volatile-advance"}
    if not advancing:
        options.append("--live")
    added = run("erepo-patch", "--json", "add", str(source), *options)
    assert added.returncode == 0, (label, added.stdout, added.stderr)
    log.write_text("")
    source.unlink()
    if advancing:
        advancing_sync(
            directory,
            origins["gentoo-zh"],
            run,
            log,
            volatile=mode == "volatile-advance",
        )
        return
    synced = (
        run("erepo-patch", "--json", "sync")
        if wrapped
        else run("/usr/bin/emerge", "--sync", "--color=n")
    )
    expected_exit = 0 if mode == "success" else 1
    assert synced.returncode == expected_exit, (label, synced.stdout, synced.stderr)
    if wrapped:
        report = json.loads(synced.stdout)
        assert report["sync_exit_code"] == expected_exit
        assert len(report["results"]) == (1 if expected_exit == 0 else 0), report
    expected_replays = 1 if not wrapped or expected_exit == 0 else 0
    assert len(log.read_text().splitlines()) == expected_replays, (
        label,
        log.read_text(),
        synced.stdout,
        synced.stderr,
    )
    current = (directory / "checkout-gentoo-zh/example.ebuild").read_text()
    assert current == ("patched\n" if expected_replays else "left  right\n"), (
        label,
        current,
        synced.stderr,
    )
    (entry,) = json.loads((directory / "state/registry.json").read_text())["entries"]
    assert ("last_success" in entry) == bool(expected_replays), (label, entry)
    print(
        f"{label}: sync_exit={expected_exit}, replay_count={expected_replays}",
        flush=True,
    )


def explicit_sources(directory, run):
    from textwrap import dedent

    config = run("/usr/bin/portageq", "repos_config", str(directory / "target") + "/")
    assert config.returncode == 0, config.stderr
    assert "sync-uri = https://github.com/gentoo-mirror/gentoo.git" in config.stdout
    driver = dedent("""\
        from base64 import b64encode
        from unittest.mock import patch
        from erepo_patch import bugzilla, cli, forge

        head = "e4bda9ab397863e84992cd41604e60d7e3d01151"
        parent = "a" * 40
        diff = b"--- example.ebuild\\n+++ example.ebuild\\n@@ -1 +1 @@\\n-left  right\\n+attached\\n"

        def api(host, endpoint):
            if endpoint.endswith("/pulls/123"):
                return {"state": "open", "merged": False, "merge_base": parent,
                        "base": {"sha": parent}, "head": {"sha": head}}, {}
            if endpoint.endswith("/commits/" + head):
                return {"sha": head, "parents": [{"sha": parent}]}, {}
            if endpoint == "/users/Alice":
                return {"id": 7, "login": "Alice"}, {}
            raise AssertionError((host, endpoint))

        def bz(endpoint):
            if endpoint == "/rest/bug/attachment/456":
                return {"attachments": {"456": {"id": 456, "data": b64encode(diff).decode()}}}
            if endpoint == "/rest/bug/123":
                return {"bugs": [{"id": 123, "is_open": True}]}
            if endpoint == "/rest/bug/123/comment":
                return {"bugs": {"123": {"comments": []}}}
            raise AssertionError(endpoint)

        with patch.object(forge, "api_read", side_effect=api), patch.object(bugzilla, "api_read", side_effect=bz):
            raise SystemExit(cli.main())
        """)

    def add(*args):
        result = run(sys.executable, "-c", driver, "--json", *args)
        report = json.loads(result.stdout)
        assert result.returncode == 0 and report["ok"], (report, result.stderr)
        return report["results"][0]

    overlay = "https://github.com/gentoo-zh/overlay"
    gentoo_gh = "https://github.com/gentoo/gentoo/pull/123"
    gentoo_cb = "https://codeberg.org/gentoo/gentoo/pulls/123"
    attachment = "https://bugs.gentoo.org/attachment.cgi?id=456"
    bug = "https://bugs.gentoo.org/show_bug.cgi?id=123"
    for row in (
        add("gentoo-zh", "add", overlay + "/pull/123"),
        add(
            "gentoo-zh",
            "add",
            overlay + "/pull/123/commits/e4bda9ab397863e84992cd41604e60d7e3d01151",
        ),
        add("add", overlay, "--author", "https://github.com/Alice"),
        add("gentoo", "add", gentoo_gh),
        add("gentoo", "add", gentoo_cb),
    ):
        removed = run("erepo-patch", "--json", "remove", row["id"])
        assert removed.returncode == 0, removed.stderr
        assert json.loads(removed.stdout)["results"][0]["id"] == row["id"]

    target = directory / "checkout-gentoo/example.ebuild"
    added = add("gentoo", "add", attachment, "--patch-args=-p0")
    assert target.read_text() == "left  right\n"
    cached = run("erepo-patch", "--json", "apply", "gentoo")
    assert cached.returncode == 0, (cached.stdout, cached.stderr)
    assert json.loads(cached.stdout)["results"][0]["id"] == added["id"]
    assert target.read_text() == "attached\n"
    refreshed = add(
        "gentoo", "add", attachment, "--link", bug, "--force", "--patch-args=-p0"
    )
    assert refreshed["id"] == added["id"]
    rejected = run("erepo-patch", "--json", "add", "PR#123")
    assert (
        rejected.returncode == 2
        and json.loads(rejected.stdout)["errors"][0]["code"] == "usage"
    )
    print(
        "explicit-sources: URL-only registration, separate Gentoo mirror and forge projects, and offline attachment replay",
        flush=True,
    )


def advancing_sync(directory, origin, run, log, *, volatile):
    checkout = directory / "checkout-gentoo-zh"
    target = checkout / "example.ebuild"
    registry = directory / "state/registry.json"

    def replay(expected_sync_exit=0):
        log.write_text("")
        synced = run("erepo-patch", "--json", "sync")
        report = json.loads(synced.stdout)
        assert report["sync_exit_code"] == expected_sync_exit, (report, synced.stderr)
        lookups = [] if expected_sync_exit else ["gentoo-zh"]
        assert log.read_text().splitlines() == lookups, (report, synced.stderr)
        return synced, report

    first, report = replay()
    assert first.returncode == 0 and target.read_text() == "patched\n", (
        report,
        first.stderr,
    )
    first_success = json.loads(registry.read_text())["entries"][0]["last_success"]
    assert first_success["baseline"]["kind"] == "git", first_success

    (origin / "unrelated.ebuild").write_text("unrelated upstream change\n")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "unrelated upstream update")
    unrelated, report = replay()
    assert unrelated.returncode == 0 and target.read_text() == "patched\n", (
        report,
        unrelated.stderr,
    )
    assert (checkout / "unrelated.ebuild").read_text() == "unrelated upstream change\n"
    success = json.loads(registry.read_text())["entries"][0]["last_success"]
    assert success["baseline"]["revision"] != first_success["baseline"]["revision"], (
        success
    )

    (origin / target.name).write_text("upstream edited the touched file\n")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "update touched upstream file")
    conflict, report = replay(expected_sync_exit=int(volatile))
    kind = "sync_failed" if volatile else "baseline_conflict"
    assert conflict.returncode != 0 and report["errors"][0]["code"] == kind, (
        report,
        conflict.stderr,
    )
    assert target.read_text() == (
        "patched\n" if volatile else "upstream edited the touched file\n"
    )
    assert json.loads(registry.read_text())["entries"][0]["last_success"] == success
    if volatile:
        print(
            "volatile-advance-wrapper: Portage refused the touched update; no replay or policy override",
            flush=True,
        )
    else:
        print(
            "advance-wrapper: strict patch replayed once after unrelated update; touched update preserved",
            flush=True,
        )


def main():
    with tempfile.TemporaryDirectory(
        dir="/var/tmp", prefix="erepo-portage-smoke-"
    ) as path:
        base = Path(path)
        names = ("gentoo-zh", "failed-extra")
        origins = {name: upstream(base, name) for name in names}
        for mode in ("success", "failed", "mixed"):
            for wrapped in (False, True):
                fixture(base, origins, mode, wrapped)
        for mode in ("advance", "volatile-advance"):
            isolated_origin = upstream(base / f"{mode}-origins", "gentoo-zh")
            fixture(base, {"gentoo-zh": isolated_origin}, mode, wrapped=True)
        sources = {
            name: upstream(base / "source-origins", name)
            for name in ("gentoo-zh", "gentoo")
        }
        fixture(base, sources, "explicit-sources", wrapped=True)


if __name__ == "__main__":
    main()
