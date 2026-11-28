from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from erepo_patch import author, cli, forge, portage, replay
from erepo_patch.errors import PatchError
from erepo_patch.registry import Registry
from erepo_patch.source import Source


PROJECT_URL = "https://github.com/gentoo-zh/overlay"
PR_URL = f"{PROJECT_URL}/pull/17401"


class ForgeReplayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "target"
        self.target.mkdir()
        self.ebuild = self.target / "package.ebuild"
        self.git("init", "-qb", "target")
        self.ebuild.write_text("before\n")
        self.base = self.commit()
        self.git("switch", "-qc", "pr")
        self.ebuild.write_text("reviewed revision\n")
        self.pr_head = self.commit()
        self.ebuild.write_text("newer revision\n")
        self.newer = self.commit()
        self.git("switch", "-q", "target")
        (self.target / "other").write_text("unrelated update\n")
        self.target_tip = self.commit()
        self.state = "open"

    def git(self, *args):
        return subprocess.run(
            [
                "git",
                "-C",
                str(self.target),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgSign=false",
                *args,
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def invoke(self, *args):
        out = io.StringIO()
        with (
            redirect_stdout(out),
            patch.object(cli, "repo_path", return_value=self.target),
            patch.dict(
                os.environ,
                EREPO_PATCH_STATE_DIR=str(self.root / "store"),
                GITHUB_API_KEY="",
                GITLAB_API_KEY="",
                codeberg_api_key="",
            ),
        ):
            code = cli.main(["--json", *args])
        return code, json.loads(out.getvalue())

    def api(self, endpoint):
        if endpoint.lower() == "/repos/gentoo-zh/overlay/pulls/17401":
            return {
                "state": self.state,
                "merged": False,
                "head": {"sha": self.pr_head},
                "base": {"sha": self.target_tip},
            }
        self.assertEqual(
            endpoint,
            f"/repos/gentoo-zh/overlay/compare/{self.target_tip}...{self.pr_head}?per_page=1",
        )
        return {"merge_base_commit": {"sha": self.base}}

    def test_pr_diff_is_for_observed_sha_not_newer_head_or_target_tip(self):
        with (
            patch.object(forge, "github_json", side_effect=self.api),
            patch.object(forge, "fetch_exact", side_effect=self.local_fetch_wrapper),
        ):
            code, added = self.invoke("add", PR_URL)
            self.assertEqual(code, 0, added)
            duplicate, rejected = self.invoke(
                "gentoozh",
                "add",
                "https://github.com/Gentoo-ZH/overlay/pull/17401",
                "--live",
            )
            self.assertNotEqual(duplicate, 0)
            self.assertEqual(rejected["errors"][0]["code"], "duplicate_registration")
            self.assertIn("--force", rejected["errors"][0]["message"])
            again, refreshed = self.invoke(
                "gentoozh",
                "add",
                "https://github.com/Gentoo-ZH/overlay/pull/17401",
                "--force",
            )
            self.assertEqual(again, 0, refreshed)
            self.assertEqual(added["results"][0]["id"], refreshed["results"][0]["id"])
            code, applied = self.invoke("apply", "gentoozh")
        self.assertEqual(code, 0, applied)
        self.assertEqual(self.ebuild.read_text(), "reviewed revision\n")
        self.assertEqual((self.target / "other").read_text(), "unrelated update\n")

    def test_explicit_sources_do_not_consult_destination_mirror(self):
        config = self.root / "repos.conf"
        config.write_text(
            f"[gentoo]\nlocation = {self.target}\nsync-uri = https://github.com/gentoo-mirror/gentoo.git\n"
        )
        saved_config = config.read_bytes()

        def portageq(args, **kwargs):
            self.assertEqual(args, ["portageq", "get_repo_path", "/", "gentoo"])
            return subprocess.CompletedProcess(args, 0, stdout=str(self.target) + "\n")

        out = io.StringIO()
        pull = forge.Pull("open", self.target_tip, self.pr_head, None, self.base)
        with (
            patch.object(cli, "repo_path", portage.repo_path),
            patch.object(portage.subprocess, "run", side_effect=portageq),
            patch.object(forge, "read_pull", return_value=pull) as read_pull,
            redirect_stdout(out),
            patch.dict(
                os.environ, EROOT="/", EREPO_PATCH_STATE_DIR=str(self.root / "store")
            ),
        ):
            for url in (
                "https://github.com/gentoo/gentoo/pull/123",
                "codeberg.org/gentoo/gentoo/pulls/123",
                "https://github.com/Another/project/pull/123",
            ):
                self.assertEqual(
                    cli.main(["--json", "gentoo", "add", url]), 0, out.getvalue()
                )
        rows = [json.loads(line)["results"][0] for line in out.getvalue().splitlines()]
        self.assertEqual({row["repo"] for row in rows}, {"gentoo"})
        self.assertEqual(len({row["id"] for row in rows}), 3)
        self.assertEqual(
            [call.args[0].number for call in read_pull.call_args_list], [123, 123, 123]
        )
        self.assertEqual(config.read_bytes(), saved_config)
        self.assertEqual(self.ebuild.read_text(), "before\n")

    def test_invalid_url_and_legacy_shorthand_never_fetch_or_mutate(self):
        registry = self.root / "store" / "registry.json"
        out, err = io.StringIO(), io.StringIO()
        args = ("pR#123", f"Pr#123/{self.pr_head}", "Pr/uSeR/Alice")
        with (
            patch.object(forge, "api_read") as api,
            redirect_stdout(out),
            redirect_stderr(err),
            patch.object(cli, "repo_path", return_value=self.target),
            patch.dict(os.environ, EREPO_PATCH_STATE_DIR=str(registry.parent)),
        ):
            for shorthand in args:
                self.assertEqual(cli.main(["add", shorthand, "--force"]), 2)
                code, report = self.invoke("add", shorthand, "--force")
                self.assertEqual(code, 2)
                self.assertEqual(report["errors"][0]["code"], "usage")
            for url in (
                "https://github.com.example.org/a/b/pull/1",
                "https://invalid.example/github.com/a/b/pull/1",
                "https://someone@github.com/a/b/pull/1",
                "https://github.com/a/%2e%2e/pull/1",
                f"https://gitlab.com/a/b/-/merge_requests/1/diffs?commit_id={self.pr_head}&commit_id=",
            ):
                self.assertNotEqual(self.invoke("add", url)[0], 0)
        self.assertIn("full pull request URL", err.getvalue())
        self.assertIn("--author <profile-url>", err.getvalue())
        self.assertEqual(out.getvalue(), "")
        self.assertFalse(registry.parent.exists())
        api.assert_not_called()

    def test_interrupted_multi_file_publish_recovers_before_retry(self):
        from erepo_patch import replay

        second = self.target / "second.ebuild"
        second.write_text("second original\n")
        self.commit()
        self.ebuild.write_text("first patched\n")
        second.write_text("second patched\n")
        patch_path = self.root / "Local"
        patch_path.write_text(self.git("diff") + "\n")
        self.git("restore", "--worktree", ".")
        self.assertEqual(self.invoke("add", str(patch_path))[0], 0)
        real_write = replay.write_path

        def interrupt_on_second(root, name, version):
            if root == self.target and name == "second.ebuild":
                raise KeyboardInterrupt
            real_write(root, name, version)

        with patch.object(replay, "write_path", side_effect=interrupt_on_second):
            with self.assertRaises(KeyboardInterrupt):
                self.invoke("apply")
        self.assertEqual(self.ebuild.read_text(), "first patched\n")
        self.assertEqual(second.read_text(), "second original\n")
        state = self.root / "store"
        entries = json.loads((state / "registry.json").read_text())["entries"]
        self.assertNotIn("last_success", entries[0])
        self.assertTrue((state / "transaction.json").is_file())
        code, report = self.invoke("apply")
        self.assertEqual(code, 0, report)
        self.assertEqual(self.ebuild.read_text(), "first patched\n")
        self.assertEqual(second.read_text(), "second patched\n")
        self.assertFalse((state / "transaction.json").exists())

    def test_force_copy_keeps_old_patch_when_registry_save_fails(self):
        old = self.root / "Fix"
        old.write_bytes(b"original patch bytes")
        candidate = self.root / "candidate" / "Fix"
        candidate.parent.mkdir()
        candidate.write_bytes(b"replacement bytes")
        self.assertEqual(self.invoke("add", str(old))[0], 0)
        store = self.root / "store"
        original_index = (store / "registry.json").read_bytes()
        with patch.object(
            Registry, "save", side_effect=OSError("simulated save failure")
        ):
            code, report = self.invoke("add", str(candidate), "--force", "--live")
        self.assertNotEqual(code, 0, report)
        self.assertEqual((store / "registry.json").read_bytes(), original_index)
        self.assertEqual(
            [f.read_bytes() for f in store.rglob("Fix")], [old.read_bytes()]
        )
        self.assertEqual(candidate.read_bytes(), b"replacement bytes")
        self.assertEqual(self.ebuild.read_text(), "before\n")

    def test_moving_pr_replay_is_idempotent_and_never_reverts_manual_edits(self):
        with (
            patch.object(forge, "github_json", side_effect=self.api),
            patch.object(
                forge,
                "fetch_exact",
                side_effect=self.local_fetch_wrapper,
            ),
        ):
            self.assertEqual(self.invoke("add", PR_URL, "--live")[0], 0)
            self.assertEqual(self.invoke("apply")[0], 0)
            index = self.root / "store" / "registry.json"
            first_success = index.read_bytes()
            code, unchanged = self.invoke("apply")
            self.assertEqual(code, 0, unchanged)
            self.assertEqual(unchanged["results"][0]["status"], "unchanged")
            self.assertEqual(index.read_bytes(), first_success)
            (self.target / "other").write_text("unrelated user edit\n")
            self.pr_head = self.newer
            code, upgrade = self.invoke("apply")
            self.assertEqual(code, 0, upgrade)
            self.assertEqual(self.ebuild.read_text(), "newer revision\n")
            self.assertEqual(
                (self.target / "other").read_text(), "unrelated user edit\n"
            )
            self.git("restore", "--worktree", "package.ebuild")
            self.assertEqual(self.invoke("apply")[0], 0)
            self.assertEqual(self.ebuild.read_text(), "newer revision\n")
            saved = index.read_bytes()
            self.ebuild.write_text("operator-owned change\n")
            code, rejected = self.invoke("apply")
        self.assertNotEqual(code, 0)
        self.assertEqual(rejected["errors"][0]["code"], "patch_conflict")
        self.assertEqual(self.ebuild.read_text(), "operator-owned change\n")
        self.assertEqual(index.read_bytes(), saved)

    def test_changed_target_file_does_not_get_new_baseline(self):
        with (
            patch.object(forge, "github_json", side_effect=self.api),
            patch.object(forge, "fetch_exact", side_effect=self.local_fetch_wrapper),
        ):
            self.assertEqual(self.invoke("add", PR_URL)[0], 0)
            self.ebuild.write_text("independent local upstream change\n")
            self.target_tip = self.commit()
            self.assertEqual(self.invoke("add", PR_URL, "--force")[0], 0)
            code, result = self.invoke("apply")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["errors"][0]["code"], "baseline_conflict")
        self.assertEqual(self.ebuild.read_text(), "independent local upstream change\n")

    def gitlab_row(self, **overrides):
        return {
            "state": "opened",
            "sha": self.pr_head,
            "diff_refs": {
                "base_sha": self.base,
                "head_sha": self.pr_head,
                "start_sha": self.target_tip,
            },
            **overrides,
        }

    def test_gitlab_subgroup_mr_uses_prepared_immutable_diff(self):
        url = "https://gitlab.com/Group/Subgroup/Overlay/-/merge_requests/18"
        with (
            patch.object(
                forge, "api_read", return_value=(self.gitlab_row(), {})
            ) as api,
            patch.object(
                forge,
                "fetch_exact",
                side_effect=self.local_fetch_wrapper,
            ),
        ):
            self.assertEqual(self.invoke("add", url)[0], 0)
            code, result = self.invoke("apply")
        self.assertEqual(code, 0, result)
        api.assert_called_with(
            "gitlab.com", "/projects/Group%2FSubgroup%2FOverlay/merge_requests/18"
        )
        self.assertEqual(self.ebuild.read_text(), "reviewed revision\n")

    def test_gitlab_does_not_replay_stale_diff_refs_for_new_head(self):
        url = "https://gitlab.com/Group/Subgroup/Overlay/-/merge_requests/18"
        with (
            patch.object(
                forge,
                "api_read",
                side_effect=[
                    (self.gitlab_row(), {}),
                    (self.gitlab_row(sha=self.newer), {}),
                ],
            ),
            patch.object(
                forge,
                "fetch_exact",
            ) as fetch,
        ):
            self.assertEqual(self.invoke("add", url)[0], 0)
            code, result = self.invoke("apply")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["errors"][0]["code"], "forge_snapshot_unavailable")
        self.assertEqual(self.ebuild.read_text(), "before\n")
        fetch.assert_not_called()

    def test_gitlab_squash_result_detected_without_remote_diff_fetch(self):
        url = "https://gitlab.com/Group/Subgroup/Overlay/-/merge_requests/18"
        self.ebuild.write_text("reviewed revision\n")
        squashed = self.commit()
        with (
            patch.object(
                forge,
                "api_read",
                return_value=(
                    self.gitlab_row(state="merged", squash_commit_sha=squashed),
                    {},
                ),
            ),
            patch.object(
                forge,
                "fetch_exact",
            ) as fetch,
        ):
            self.assertEqual(self.invoke("add", url)[0], 0)
            code, result = self.invoke("apply")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["results"][0]["status"], "retired")
        fetch.assert_not_called()

    def test_closed_pr_needs_force_and_only_locally_incorporated_pr_is_removed(self):
        merged = None

        def read(source):
            return forge.Pull(
                self.state, self.target_tip, self.pr_head, merged, self.base
            )

        with (
            patch.object(forge, "read_pull", side_effect=read),
            patch.object(
                forge,
                "fetch_exact",
                side_effect=self.local_fetch_wrapper,
            ),
        ):
            code, added = self.invoke("add", PR_URL)
            self.assertEqual(code, 0, added)
            self.state = "closed"
            code, refused = self.invoke("apply")
            self.assertNotEqual(code, 0)
            self.assertEqual(refused["errors"][0]["code"], "pr_state_conflict")
            self.assertEqual(self.invoke("autoremove")[1]["results"], [])
            self.assertNotEqual(self.invoke("add", PR_URL)[0], 0)
            self.assertEqual(self.invoke("add", PR_URL, "--force")[0], 0)
            self.assertEqual(self.invoke("apply")[0], 0)
            self.state, merged = "merged", self.newer
            code, lagging = self.invoke("apply")
            self.assertEqual(code, 0, lagging)
            self.assertEqual(self.invoke("autoremove")[1]["results"], [])
            merged = self.commit()
            code, local = self.invoke("apply")
            self.assertEqual(code, 0, local)
            self.assertEqual(local["results"][0]["status"], "retired")
            removed = self.invoke("autoremove")[1]["results"]
        self.assertEqual([row["id"] for row in removed], [added["results"][0]["id"]])
        self.assertEqual(self.ebuild.read_text(), "reviewed revision\n")

    def test_link_reports_earliest_new_comment_once_and_issue_closure_is_not_retirement(
        self,
    ):
        self.ebuild.write_text("local patched\n")
        source = self.root / "Fix"
        source.write_text(self.git("diff") + "\n")
        self.git("restore", "--worktree", "package.ebuild")
        issue = "https://codeberg.org/Owner/Project/issues/6"
        comments = [
            forge.Comment(10, "2026-11-26T00:00:00Z", issue + "#issuecomment-10")
        ]
        with (
            patch.object(forge, "read_issue", return_value="open") as status,
            patch.object(
                forge,
                "issue_comments",
                side_effect=lambda _issue: list(comments),
            ) as lookup,
            redirect_stderr(io.StringIO()) as notices,
        ):
            code, added = self.invoke("add", str(source), "--link", issue)
            self.assertEqual(code, 0, added)
            self.assertEqual(added["updates"], [])
            self.assertEqual(self.invoke("apply")[0], 0)
            comments.extend(
                forge.Comment(n, f"2026-11-26T00:{n}:00Z", issue + f"#issuecomment-{n}")
                for n in (11, 12, 13)
            )
            status.return_value = "closed"
            lookup.side_effect = PatchError("forge_http", "result page inaccessible")
            code, failed = self.invoke("apply")
            self.assertNotEqual(code, 0)
            self.assertEqual(failed["updates"], [])
            lookup.side_effect = lambda _issue: list(comments)
            code, blocked = self.invoke("apply")
            self.assertNotEqual(code, 0)
            self.assertEqual(blocked["errors"][0]["code"], "issue_state_conflict")
            self.assertEqual(
                [row["first_new_comment_url"] for row in blocked["updates"]],
                [issue + "#issuecomment-11"],
            )
            self.assertEqual(self.invoke("apply")[1]["updates"], [])
            self.assertEqual(self.invoke("autoremove")[1]["results"], [])
            self.assertEqual(
                self.invoke("add", str(source), "--force", "--link", issue)[0], 0
            )
            self.assertEqual(self.invoke("apply")[0], 0)
        self.assertEqual(notices.getvalue().count("issue update:"), 1)
        self.assertEqual(self.ebuild.read_text(), "local patched\n")
        self.assertIsNotNone(status.call_args.args[0])
        self.assertEqual(status.call_args.args[0].host, "codeberg.org")

    def test_pr_watch_cursor_advances_even_when_new_head_conflicts(self):
        extra = self.pr_head
        with (
            patch.object(forge, "github_json", side_effect=self.api),
            patch.object(
                forge,
                "fetch_exact",
                side_effect=self.local_fetch_wrapper,
            ),
            redirect_stderr(io.StringIO()) as notices,
        ):
            self.assertEqual(self.invoke("add", PR_URL)[0], 0)
            self.pr_head = self.newer
            self.ebuild.write_text("upstream conflicting baseline\n")
            self.target_tip = self.commit()
            code, failed = self.invoke("apply")
            self.assertNotEqual(code, 0)
            self.assertEqual(failed["errors"][0]["code"], "baseline_conflict")
            (notice,) = failed["updates"]
            self.assertEqual(
                (notice["type"], notice["from_commit"], notice["to_commit"]),
                ("pr_update", extra, self.newer),
            )
            self.assertEqual(self.invoke("apply")[1]["updates"], [])
        self.assertEqual(notices.getvalue().count("PR update:"), 1)
        self.assertEqual(self.ebuild.read_text(), "upstream conflicting baseline\n")

    def test_codeberg_uses_merge_base_not_current_target_tip(self):
        url = "https://codeberg.org/Owner/Overlay/pulls/18"
        row = {
            "state": "open",
            "merged": False,
            "merge_base": self.base,
            "head": {"sha": self.pr_head},
            "base": {"sha": self.target_tip},
        }
        with (
            patch.object(forge, "api_read", return_value=(row, {})) as api,
            patch.object(
                forge,
                "fetch_exact",
                side_effect=self.local_fetch_wrapper,
            ),
        ):
            self.assertEqual(self.invoke("add", url)[0], 0)
            code, report = self.invoke("apply")
        self.assertEqual(code, 0, report)
        api.assert_called_with("codeberg.org", "/repos/Owner/Overlay/pulls/18")
        self.assertEqual(self.ebuild.read_text(), "reviewed revision\n")

    def test_pinned_commit_does_not_use_cumulative_pull_diff(self):
        routes = {
            "github.com": (
                "https://github.com/gentoo-zh/overlay/pull/17401/changes/",
                f"/repos/gentoo-zh/overlay/commits/{self.newer}",
                {"sha": self.newer, "parents": [{"sha": self.pr_head}]},
            ),
            "gitlab.com": (
                "https://gitlab.com/Group/Subgroup/Overlay/-/merge_requests/18/diffs?commit_id=",
                f"/projects/Group%2FSubgroup%2FOverlay/repository/commits/{self.newer}",
                {"id": self.newer, "parent_ids": [self.pr_head]},
            ),
            "codeberg.org": (
                "https://codeberg.org/Owner/Overlay/pulls/18/commits/",
                f"/repos/Owner/Overlay/git/commits/{self.newer}",
                {"sha": self.newer, "parents": [{"sha": self.pr_head}]},
            ),
        }
        for host, (url, commit_endpoint, result) in routes.items():
            with self.subTest(host=host):
                self.git("reset", "--hard", self.pr_head)

                def api(actual_host, endpoint):
                    self.assertEqual(actual_host, host)
                    if endpoint in (
                        commit_endpoint,
                        commit_endpoint.removesuffix(self.newer) + self.newer[:8],
                    ):
                        return result, {}
                    if host == "gitlab.com":
                        return self.gitlab_row(), {}
                    return {
                        "state": "open",
                        "merged": False,
                        "merge_base": self.base,
                        "head": {"sha": self.pr_head},
                        "base": {"sha": self.target_tip},
                    }, {}

                def fetch(repo, remote, revisions, token):
                    self.assertEqual(revisions, (self.pr_head, self.newer))
                    real_fetch(repo, self.target.as_uri(), revisions, token)

                with (
                    patch.object(forge, "api_read", side_effect=api),
                    patch.object(forge, "fetch_exact", side_effect=fetch),
                ):
                    fragment = (
                        "&view=parallel#L100-L200"
                        if host == "gitlab.com"
                        else "#L100-L200"
                    )
                    add, added = self.invoke("add", url + self.newer[:8] + fragment)
                    self.assertEqual(add, 0, added)
                    label = added["results"][0]["source"]
                    self.assertIn(self.newer, label)
                    self.assertNotIn("#", label)
                    duplicate, report = self.invoke("add", label)
                    self.assertNotEqual(duplicate, 0)
                    self.assertEqual(
                        report["errors"][0]["code"], "duplicate_registration"
                    )
                    project = url.split(
                        "/-/merge_requests/" if host == "gitlab.com" else "/pull", 1
                    )[0]
                    standalone_route = (
                        "/-/commit/" if host == "gitlab.com" else "/commit/"
                    )
                    pinned, report = self.invoke(
                        "add", project + standalone_route + self.newer + "#L1"
                    )
                    self.assertEqual(pinned, 0, report)
                    standalone_id = report["results"][0]["id"]
                    self.assertNotEqual(standalone_id, added["results"][0]["id"])
                    self.assertEqual(self.invoke("remove", standalone_id)[0], 0)
                    refreshed, report = self.invoke(
                        "add", "http://www." + label.removeprefix("https://"), "--force"
                    )
                    self.assertEqual(refreshed, 0, report)
                    self.assertEqual(
                        report["results"][0]["id"], added["results"][0]["id"]
                    )
                    code, applied = self.invoke("apply")
                    self.assertEqual(code, 0, applied)
                    self.assertEqual(self.ebuild.read_text(), "newer revision\n")
                    self.assertEqual(
                        self.invoke("remove", added["results"][0]["id"])[0], 0
                    )

    def test_forges_distinguish_closed_unmerged_from_merged(self):
        cases = (
            (
                "github.com",
                "gentoo-zh/overlay",
                {
                    "state": "closed",
                    "merged": False,
                    "head": {"sha": self.pr_head},
                    "base": {"sha": self.target_tip},
                },
                {"state": "closed", "merged": True},
            ),
            (
                "gitlab.com",
                "Group/Overlay",
                self.gitlab_row(state="closed"),
                {"state": "merged"},
            ),
            (
                "codeberg.org",
                "Owner/Overlay",
                {
                    "state": "closed",
                    "merged": False,
                    "merge_base": self.base,
                    "head": {"sha": self.pr_head},
                    "base": {"sha": self.target_tip},
                },
                {"state": "closed", "merged": True},
            ),
        )
        for host, project, row, merge in cases:
            with self.subTest(host=host):
                source = Source("pull", "PR#5", host=host, project=project, number=5)
                rows = [
                    (dict(row, merge_commit_sha=self.target_tip), {}),
                    ({**row, **merge, "merge_commit_sha": self.newer}, {}),
                ]
                with patch.object(forge, "api_read", side_effect=rows):
                    closed, merged = forge.read_pull(source), forge.read_pull(source)
                self.assertEqual((closed.state, closed.merged_commit), ("closed", None))
                self.assertEqual(
                    (merged.state, merged.merged_commit), ("merged", self.newer)
                )
                route = "/-/compare/" if host == "gitlab.com" else "/compare/"
                self.assertEqual(
                    forge.compare_url(source, self.pr_head, self.newer),
                    f"https://{host}/{project}{route}{self.pr_head}...{self.newer}",
                )

    def test_author_replays_closed_and_unincorporated_but_not_merged_local_member(self):
        self.git("switch", "-qc", "extra-pr", self.base)
        (self.target / "extra.ebuild").write_text("additional patch\n")
        extra_head = self.commit()
        self.git("switch", "-q", "target")
        rows = {
            8: forge.Pull("closed", self.target_tip, self.pr_head, None, self.base),
            9: forge.Pull("merged", self.target_tip, extra_head, self.newer, self.base),
            10: forge.Pull(
                "merged", self.target_tip, self.newer, self.target_tip, self.base
            ),
        }
        members = [author.Member(n, row.state) for n, row in rows.items()]

        def fetch(repo, url, revisions, token):
            real_fetch(repo, self.target.as_uri(), revisions, token)

        notices = io.StringIO()
        with (
            patch.object(author, "resolve", return_value=author.Author(7, "Alice")),
            patch.object(
                author,
                "members",
                return_value=members,
            ),
            patch.object(
                forge, "read_pull", side_effect=lambda source: rows[source.number]
            ),
            patch.object(
                forge,
                "fetch_exact",
                side_effect=fetch,
            ) as fetched,
            redirect_stderr(notices),
        ):
            self.assertEqual(
                self.invoke(
                    "add",
                    PROJECT_URL,
                    "--author",
                    "https://github.com/Alice",
                    "--no-watch",
                    "--patch-args=-p1 -l -F 0",
                )[0],
                0,
            )
            code, report = self.invoke("apply")
        self.assertEqual(code, 0, report)
        self.assertEqual(
            [row["status"] for row in report["results"]],
            ["applied", "applied", "already_incorporated"],
        )
        self.assertTrue(report["preflight"][0]["initial"])
        self.assertIn("3 PR(s)", notices.getvalue())
        self.assertEqual(fetched.call_count, 2)
        self.assertEqual(self.ebuild.read_text(), "reviewed revision\n")
        self.assertEqual(
            (self.target / "extra.ebuild").read_text(), "additional patch\n"
        )
        (subscription,) = json.loads(
            (self.root / "store" / "registry.json").read_text()
        )["entries"]
        self.assertEqual(
            subscription["members"]["8"]["patch_args"], ["-p1", "-l", "-F", "0"]
        )

    def test_author_and_direct_pr_share_ownership_not_lifecycle(self):
        notices = io.StringIO()
        with (
            patch.object(author, "resolve", return_value=author.Author(7, "Alice")),
            patch.object(
                author,
                "members",
                return_value=[author.Member(17401, "open")],
            ) as membership,
            patch.object(forge, "github_json", side_effect=self.api),
            patch.object(
                forge,
                "fetch_exact",
                side_effect=self.local_fetch_wrapper,
            ),
            patch.object(replay, "write_path", wraps=replay.write_path) as writes,
            redirect_stderr(notices),
        ):
            _, direct = self.invoke("add", PR_URL)
            _, subscription = self.invoke(
                "add", PROJECT_URL, "--author", "https://github.com/Alice"
            )
            code, report = self.invoke("apply")
            self.assertEqual(code, 0, report)
            self.assertEqual(
                [row["status"] for row in report["results"]], ["applied", "unchanged"]
            )
            real_writes = [
                call for call in writes.call_args_list if call.args[0] == self.target
            ]
            self.assertEqual(len(real_writes), 1)
            self.state = "closed"
            membership.return_value = [author.Member(17401, "closed")]
            code, closed = self.invoke("apply")
            self.assertNotEqual(code, 0)
            self.assertEqual(closed["errors"][0]["code"], "pr_state_conflict")
            self.assertEqual(
                [row["status"] for row in closed["results"]], ["failed", "unchanged"]
            )
            self.assertEqual(
                self.invoke("remove", subscription["results"][0]["id"])[0], 0
            )
        remaining = json.loads((self.root / "store" / "registry.json").read_text())[
            "entries"
        ]
        self.assertEqual([row["id"] for row in remaining], [direct["results"][0]["id"]])
        self.assertEqual(remaining[0]["pr_state"], "open")

    def test_membership_preflight_precedes_replay_and_survives_conflicts_and_listing_errors(
        self,
    ):
        initial = [author.Member(8, "open"), author.Member(9, "closed")]
        changed = [author.Member(8, "closed"), author.Member(10, "open")]
        notices = io.StringIO()

        def no_write(_source):
            self.assertTrue(notices.getvalue())
            raise PatchError("patch_conflict", "fixture hunk conflict")

        with (
            patch.object(author, "resolve", return_value=author.Author(7, "Alice")),
            patch.object(
                author,
                "members",
                side_effect=[
                    initial,
                    PatchError("forge_http", "rate limit"),
                    changed,
                    changed,
                ],
            ),
            patch.object(forge, "read_pull", side_effect=no_write) as details,
            redirect_stderr(notices),
        ):
            self.assertEqual(
                self.invoke(
                    "add",
                    PROJECT_URL,
                    "--author",
                    "https://github.com/Alice",
                    "--no-watch",
                )[0],
                0,
            )
            _, first = self.invoke("apply")
            self.assertTrue(first["preflight"][0]["initial"])
            self.assertEqual(details.call_count, 2)
            _, failed = self.invoke("apply")
            self.assertEqual(failed["preflight"], [])
            self.assertEqual(failed["errors"][0]["code"], "forge_http")
            self.assertEqual(details.call_count, 2)
            _, mixed = self.invoke("apply")
            self.assertEqual(
                [item["type"] for item in mixed["preflight"][0]["changes"]],
                ["state_changed", "removed", "added"],
            )
            self.assertEqual(details.call_count, 4)
            _, same = self.invoke("apply")
            self.assertEqual(same["preflight"], [])
        self.assertEqual(self.ebuild.read_text(), "before\n")

    def test_author_inherits_live_when_direct_strict_baseline_conflicts(self):
        self.ebuild.write_text("touched upstream\n")
        self.commit()
        self.ebuild.write_text("before\n")
        self.target_tip = self.commit()
        with (
            patch.object(author, "resolve", return_value=author.Author(7, "Alice")),
            patch.object(
                author,
                "members",
                return_value=[author.Member(17401, "open")],
            ),
            patch.object(forge, "github_json", side_effect=self.api),
            patch.object(
                forge,
                "fetch_exact",
                side_effect=self.local_fetch_wrapper,
            ),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(self.invoke("add", PR_URL)[0], 0)
            self.assertEqual(
                self.invoke(
                    "add", PROJECT_URL, "--author", "https://github.com/Alice", "--live"
                )[0],
                0,
            )
            code, report = self.invoke("apply")
        self.assertNotEqual(code, 0)
        self.assertEqual(
            [row["status"] for row in report["results"]], ["failed", "applied"]
        )
        self.assertEqual(report["errors"][0]["code"], "baseline_conflict")
        self.assertEqual(self.ebuild.read_text(), "reviewed revision\n")

    def test_interrupted_membership_pagination_preserves_empty_previous_snapshot(self):
        notices = io.StringIO()
        body = {"id": 198, "number": 8, "state": "open", "user": {"id": 7}}
        with (
            patch.object(
                forge,
                "api_read",
                side_effect=[
                    ({"id": 7, "login": "Alice"}, {}),
                    ([], {}),
                    ([body], {"Link": '<ignored>; rel="next"'}),
                    PatchError("forge_http", "GitHub API: HTTP 429"),
                ],
            ),
            patch.object(
                forge,
                "read_pull",
            ) as patch_fetch,
            redirect_stderr(notices),
        ):
            self.assertEqual(
                self.invoke("add", PROJECT_URL, "--author", "https://github.com/Alice")[
                    0
                ],
                0,
            )
            code, empty = self.invoke("apply")
            self.assertEqual(code, 0, empty)
            self.assertTrue(empty["preflight"][0]["initial"])
            self.assertEqual(empty["preflight"][0]["changes"], [])
            index = self.root / "store" / "registry.json"
            unmodified = index.read_bytes()
            code, failed = self.invoke("apply")
        self.assertNotEqual(code, 0)
        self.assertEqual(failed["preflight"], [])
        self.assertEqual(index.read_bytes(), unmodified)
        patch_fetch.assert_not_called()

    def test_author_registration_preserves_canonical_name_and_stable_id(self):
        first = {"id": 7, "login": "Alice"}
        renamed = {"id": 7, "login": "AliceMoved"}
        with patch.object(
            forge, "api_read", side_effect=[(first, {}), (first, {}), (renamed, {})]
        ) as api:
            code, registered = self.invoke(
                "add", PROJECT_URL, "--author", "https://github.com/Alice"
            )
            self.assertEqual(code, 0, registered)
            code, duplicate = self.invoke(
                "add", PROJECT_URL, "--author", "https://github.com/Alice"
            )
            self.assertNotEqual(code, 0)
            self.assertEqual(duplicate["errors"][0]["code"], "duplicate_registration")
            code, refreshed = self.invoke(
                "gentoozh",
                "add",
                PROJECT_URL,
                "--author",
                "https://github.com/AliceMoved",
                "--force",
            )
            self.assertEqual(code, 0, refreshed)
        self.assertEqual(
            registered["results"][0]["source"],
            f"{PROJECT_URL} --author https://github.com/Alice",
        )
        self.assertEqual(
            refreshed["results"][0]["source"],
            f"{PROJECT_URL} --author https://github.com/AliceMoved",
        )
        self.assertEqual(registered["results"][0]["id"], refreshed["results"][0]["id"])
        api.assert_called_with("github.com", "/users/AliceMoved")

    def test_author_login_is_case_sensitive_even_when_forge_accepts_other_case(self):
        with patch.object(
            forge, "api_read", return_value=({"id": 7, "login": "Alice"}, {})
        ) as api:
            code, rejected = self.invoke(
                "add", PROJECT_URL, "--author", "https://github.com/alice"
            )
        self.assertNotEqual(code, 0)
        self.assertEqual(rejected["errors"][0]["code"], "author_lookup")
        self.assertIn("Alice", rejected["errors"][0]["message"])
        self.assertFalse((self.root / "store" / "registry.json").exists())
        api.assert_called_with("github.com", "/users/alice")

    def test_author_members_only_include_authored_changes_in_selected_project(self):
        routes = (
            (
                "github.com",
                "Owner/Overlay",
                "pull",
                "/repos/Owner/Overlay/pulls?state=all",
            ),
            (
                "gitlab.com",
                "Group/Sub/Overlay",
                "-/merge_requests",
                "/projects/Group%2FSub%2FOverlay/merge_requests?state=all&scope=all&author_id=7",
            ),
            (
                "codeberg.org",
                "Owner/Overlay",
                "pulls",
                "/repos/Owner/Overlay/pulls?state=all",
            ),
        )
        for host, project, route, endpoint in routes:
            with self.subTest(host=host):
                gitlab = host == "gitlab.com"
                owner = "author" if gitlab else "user"
                number = "iid" if gitlab else "number"
                link = "web_url" if gitlab else "html_url"
                header = "username" if gitlab else "login"
                lookup = "/users?username=Alice" if gitlab else "/users/Alice"
                account = {"id": 7, header: "Alice"}

                def row(n, state, *, uid=7, where=project, merged=False):
                    return {
                        "id": n + 100,
                        number: n,
                        owner: {"id": uid},
                        "state": state,
                        link: f"https://{host}/{where}/{route}/{n}",
                        "merged": merged,
                    }

                first = [
                    row(10, "opened" if gitlab else "open"),
                    row(11, "closed", uid=99),
                    row(12, "closed", where="Someone/Else"),
                ]
                first[1]["reviewers"] = [{"id": 7}]
                second = [
                    row(19, "closed"),
                    row(25, "merged" if gitlab else "closed", merged=True),
                ]
                pages = [
                    (account if not gitlab else [account], {}),
                    (first, {"Link": '<ignored>; rel="next"'}),
                    (second, {}),
                ]
                with patch.object(forge, "api_read", side_effect=pages) as api:
                    target = Source(
                        "author",
                        "PR/user/Alice",
                        host=host,
                        project=project,
                        login="Alice",
                    )
                    resolved = author.resolve(target)
                    members = author.members(host, project, resolved.id)
                self.assertEqual(resolved.login, "Alice")
                self.assertEqual(
                    [(m.number, m.state) for m in members],
                    [(10, "open"), (19, "closed"), (25, "merged")],
                )
                api.assert_any_call(host, lookup)
                limit = "limit" if host == "codeberg.org" else "per_page"
                api.assert_called_with(host, f"{endpoint}&{limit}=50&page=2")

    def test_author_root_and_list_urls_scope_empty_subscriptions_to_explicit_projects(
        self,
    ):
        routes = (
            (
                "github.com",
                "Owner/Overlay",
                "/pulls",
                "/repos/owner/overlay/pulls?state=all",
            ),
            (
                "codeberg.org",
                "Owner/Overlay",
                "/pulls",
                "/repos/Owner/Overlay/pulls?state=all",
            ),
            (
                "gitlab.com",
                "Group/Sub/Overlay",
                "/-/merge_requests",
                "/projects/Group%2FSub%2FOverlay/merge_requests?state=all&scope=all&author_id=7",
            ),
        )
        for host, project, listing, endpoint in routes:
            with self.subTest(host=host):
                profile, root = f"www.{host}/Alice#activity", f"http://{host}/{project}"
                gitlab = host == "gitlab.com"
                account = (
                    [{"id": 7, "username": "Alice"}]
                    if gitlab
                    else {"id": 7, "login": "Alice"}
                )
                with patch.object(
                    forge,
                    "api_read",
                    side_effect=[(account, {}), (account, {}), ([], {})],
                ) as api:
                    code, added = self.invoke("add", root, "--author", profile)
                    self.assertEqual(code, 0, added)
                    code, duplicate = self.invoke(
                        "add", root + listing, "--author", profile
                    )
                    self.assertNotEqual(code, 0, duplicate)
                    self.assertEqual(
                        duplicate["errors"][0]["code"], "duplicate_registration"
                    )
                    code, report = self.invoke("apply")
                    self.assertEqual(code, 0, report)
                    self.assertEqual(report["preflight"][0]["changes"], [])
                    self.assertTrue(report["preflight"][0]["initial"])
                lookup = "/users?username=Alice" if gitlab else "/users/Alice"
                api.assert_any_call(host, lookup)
                page = "limit" if host == "codeberg.org" else "per_page"
                api.assert_called_with(host, f"{endpoint}&{page}=50&page=1")
                self.assertEqual(self.invoke("remove", added["results"][0]["id"])[0], 0)

    def test_invalid_author_scope_never_contacts_a_forge(self):
        profile = "github.com/Alice"
        with patch.object(forge, "api_read") as api:
            for args in (
                (profile,),
                (PROJECT_URL,),
                (PR_URL, "--author", profile),
                (PROJECT_URL, "--author", "codeberg.org/Alice"),
                (PROJECT_URL, "--author", "github.com/Alice/other"),
            ):
                with self.subTest(args=args):
                    code, report = self.invoke("add", *args)
                    self.assertNotEqual(code, 0, report)
        api.assert_not_called()
        self.assertFalse((self.root / "store").exists())

    def test_released_registry_replays_shorthand_labels_and_refreshes_by_url(self):
        store = Registry(self.root / "store")
        stored = {"host": "github.com", "project": "gentoo-zh/overlay"}
        pr = dict(stored, number=17401)
        settings = dict(
            repo="gentoo-zh", live=False, watch=True, patch_args=None, retired=False
        )
        member = dict(
            settings,
            id="author:17401",
            subscription="author",
            kind="pull",
            name=PR_URL,
            remote=pr,
            seen_pr_head=self.pr_head,
        )
        rows = [
            dict(
                settings,
                id="pull",
                kind="pull",
                name="PR#17401",
                remote=pr,
                pr_state="open",
                seen_pr_head=self.pr_head,
            ),
            dict(
                settings,
                id="author",
                kind="author",
                name="PR/user/Alice",
                remote=dict(stored, author_id=7, login="Alice"),
                member_snapshot={"17401": "open"},
                members={"17401": member},
            ),
            dict(
                settings,
                id="pin",
                kind="commit",
                name=f"PR#17401/{self.newer[:8]}",
                remote=dict(pr, commit=self.newer),
                pr_state="open",
                parent=self.pr_head,
                seen_pr_head=self.pr_head,
                live=True,
            ),
        ]
        with store.lock():
            store.entries = rows
            store.save()
        fixture = store.index.read_bytes()
        with store.lock():
            self.assertEqual(store.entries, rows)
        self.assertEqual(store.index.read_bytes(), fixture)

        observed = forge.Pull("open", self.target_tip, self.pr_head, None, self.base)
        commit_url = f"{PR_URL}/commits/{self.newer}"
        author_args = [PROJECT_URL, "--author", "github.com/Alice"]
        with (
            patch.object(forge, "read_pull", return_value=observed) as read_pull,
            patch.object(forge, "read_commit", return_value=(self.newer, self.pr_head)),
            patch.object(author, "resolve", return_value=author.Author(7, "Alice")),
            patch.object(
                author, "members", return_value=[author.Member(17401, "open")]
            ) as members,
            patch.object(
                forge,
                "fetch_exact",
                side_effect=lambda repo, _, revisions, __: real_fetch(
                    repo, self.target.as_uri(), revisions, None
                ),
            ),
            patch.object(cli, "hook_deferred", return_value=False),
        ):
            code, manual = self.invoke("apply")
            self.assertEqual(code, 0, manual)
            self.assertEqual(self.ebuild.read_text(), "newer revision\n")
            applied = store.index.read_bytes()
            self.assertIn(
                "package.ebuild", json.loads(applied)["queues"]["gentoo-zh"]["files"]
            )
            code, hook = self.invoke("_post-sync")
            self.assertEqual(code, 0, hook)
            self.assertEqual(
                [row["status"] for row in hook["results"]], ["unchanged"] * 3
            )
            self.assertEqual(hook["updates"], [])
            self.assertEqual(hook["preflight"], [])
            self.assertEqual(store.index.read_bytes(), applied)
            members.assert_called_with("github.com", "gentoo-zh/overlay", 7)
            for call in read_pull.call_args_list:
                self.assertEqual(
                    (call.args[0].host, call.args[0].project, call.args[0].number),
                    ("github.com", "gentoo-zh/overlay", 17401),
                )
            for args in ([PR_URL], [commit_url], author_args):
                code, report = self.invoke("add", *args)
                self.assertNotEqual(code, 0, report)
                self.assertEqual(report["errors"][0]["code"], "duplicate_registration")
                self.assertEqual(store.index.read_bytes(), applied)
            for args, entry_id in (
                ([PR_URL], "pull"),
                ([commit_url, "--live"], "pin"),
                (author_args, "author"),
            ):
                code, report = self.invoke("add", *args, "--force")
                self.assertEqual(code, 0, report)
                self.assertEqual(report["results"][0]["id"], entry_id)
                saved = json.loads(store.index.read_bytes())
                self.assertEqual(saved["entries"][-1]["id"], entry_id)
                before = next(
                    entry
                    for entry in json.loads(applied)["entries"]
                    if entry["id"] == entry_id
                )
                for evidence in (
                    "last_success",
                    "seen_pr_head",
                    "member_snapshot",
                    "members",
                ):
                    self.assertEqual(
                        saved["entries"][-1].get(evidence), before.get(evidence)
                    )
                self.assertEqual(saved["queues"], json.loads(applied)["queues"])
            self.assertEqual(self.ebuild.read_text(), "newer revision\n")
            self.assertEqual(self.invoke("remove", "author")[0], 0)
            self.assertEqual(self.invoke("autoremove")[1]["results"], [])
            self.git("reset", "--hard", self.newer)
            read_pull.return_value = forge.Pull(
                "merged", self.target_tip, self.pr_head, self.pr_head, self.base
            )
            code, report = self.invoke("apply")
            self.assertEqual(code, 0, report)
            self.assertEqual(
                [row["status"] for row in report["results"]], ["retired", "retired"]
            )
            self.assertEqual(
                [row["id"] for row in self.invoke("autoremove")[1]["results"]],
                ["pull", "pin"],
            )

    def test_linked_comment_pages_and_forge_specific_urls(self):
        routes = (
            (
                "github.com",
                "gentoo-zh/overlay",
                "/repos/gentoo-zh/overlay/issues/5/comments",
                "#issuecomment-11",
            ),
            (
                "gitlab.com",
                "Group/Overlay",
                "/projects/Group%2FOverlay/issues/5/notes",
                "#note_11",
            ),
            (
                "codeberg.org",
                "Owner/Overlay",
                "/repos/Owner/Overlay/issues/5/comments",
                "#issuecomment-11",
            ),
        )
        for host, project, endpoint, anchor in routes:
            with self.subTest(host=host):
                next_link = {"Link": '<ignored-url>; rel="next"'}
                first = {"id": 13, "created_at": "2026-11-26T01:23:46Z"}
                second = {"id": 11, "created_at": "2026-11-26T01:23:45Z"}
                with patch.object(
                    forge,
                    "api_read",
                    side_effect=[([first], next_link), ([second], {})],
                ) as api:
                    comments = forge.issue_comments(
                        Source("issue", "issue", host=host, project=project, number=5)
                    )
                self.assertEqual([comment.id for comment in comments], [11, 13])
                self.assertTrue(comments[0].url.endswith(anchor))
                key = "limit" if host == "codeberg.org" else "per_page"
                api.assert_called_with(host, f"{endpoint}?{key}=50&page=2")

    def local_fetch_wrapper(self, repo, url, revisions, token):
        self.assertIn(
            url,
            (
                "https://github.com/gentoo-zh/overlay.git",
                "https://gitlab.com/Group/Subgroup/Overlay.git",
                "https://codeberg.org/Owner/Overlay.git",
            ),
        )
        self.assertEqual(revisions, (self.base, self.pr_head))
        self.assertIsNone(token)
        real_fetch(repo, self.target.as_uri(), revisions, token)


real_fetch = forge.fetch_exact
