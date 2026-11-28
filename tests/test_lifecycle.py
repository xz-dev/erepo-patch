from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from erepo_patch import forge, lifecycle
from erepo_patch.errors import PatchError
from erepo_patch.source import parse_issue, parse_source


class LifecycleTests(unittest.TestCase):
    def test_link_accepts_only_supported_issue_routes_and_preserves_project_case(self):
        for url, project in (
            (
                "https://github.com/Owner/Project/issues/3#issuecomment-1",
                "Owner/Project",
            ),
            (
                "https://gitlab.com/Group/Sub/Overlay/-/issues/9?x=1",
                "Group/Sub/Overlay",
            ),
            ("https://codeberg.org/Owner/Project/issues/2", "Owner/Project"),
        ):
            with self.subTest(url=url):
                issue = parse_issue(url)
                self.assertEqual(issue.project, project)
                self.assertNotIn("#", issue.label)
                self.assertNotIn("?", issue.label)
        for url in (
            "https://github.com/Owner/Project/pull/2",
            "https://github.com@elsewhere/Owner/Project/issues/2",
            "https://gitlab.com/Group/%2e%2e/Overlay/-/issues/9",
            "file:///local/Fix",
        ):
            with self.subTest(url=url), self.assertRaises(PatchError) as error:
                parse_issue(url)
            self.assertEqual(error.exception.code, "invalid_issue")

    def test_issue_watch_reports_only_earliest_new_comment_and_saves_latest_position(
        self,
    ):
        issue = parse_issue("https://codeberg.org/Owner/Project/issues/8")

        def comment(i, time):
            return forge.Comment(i, time, issue.label + f"#issuecomment-{i}")

        previous = comment(10, "2026-11-26T00:30:00Z")
        one = comment(11, "2026-11-26T03:00:00+02:00")
        two = comment(12, "2026-11-26T01:01:00Z")
        three = comment(13, "2026-11-26T01:02:00Z")
        entry = {"watch": True}
        no_history, cursor = lifecycle.issue_watch(
            entry, issue, lifecycle.IssueObservation("open", [previous])
        )
        self.assertEqual(no_history, [])
        entry.update(cursor)
        updates, cursor = lifecycle.issue_watch(
            entry,
            issue,
            lifecycle.IssueObservation("open", [three, two, one, previous]),
        )
        self.assertEqual([r["first_new_comment_url"] for r in updates], [one.url])
        self.assertEqual(cursor["seen_issue_comment"][1], 13)
        entry.update(cursor)
        self.assertEqual(
            lifecycle.issue_watch(
                entry, issue, lifecycle.IssueObservation("open", [one, two, three])
            ),
            ([], {}),
        )

    def test_pull_head_update_and_no_watch_issue_still_check_closure(self):
        source = parse_source("https://github.com/Owner/Project/pull/2")
        issue = parse_issue("https://gitlab.com/Group/Sub/Overlay/-/issues/9")
        old, new = "a" * 40, "b" * 40
        entry = {
            "watch": True,
            "seen_pr_head": old,
            "pr_state": "open",
            "issue_state": "open",
        }
        observations, cursor = lifecycle.pull_watch(
            entry, source, forge.Pull("closed", None, new, None)
        )
        self.assertEqual(
            (observations[0]["from_commit"], observations[0]["to_commit"]), (old, new)
        )
        self.assertTrue(observations[0]["compare_url"].endswith(f"{old}...{new}"))
        entry.update(cursor)
        self.assertEqual(
            lifecycle.pull_watch(entry, source, forge.Pull("closed", None, new, None)),
            ([], {}),
        )
        with (
            patch.object(forge, "read_issue", return_value="closed"),
            patch.object(forge, "issue_comments") as comments,
        ):
            closed = lifecycle.observe_issue(issue, watch=False)
            comments.assert_not_called()
        with self.assertRaises(PatchError) as state:
            lifecycle.check_closure(entry, None, None, issue, closed)
        self.assertEqual(state.exception.code, "issue_state_conflict")
        lifecycle.check_closure(
            entry, source, forge.Pull("merged", None, new, new), issue, closed
        )
