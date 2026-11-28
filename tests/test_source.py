import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from erepo_patch.errors import PatchError
from erepo_patch.source import parse_issue, parse_profile, parse_project, parse_source


SHA = "e4bda9ab397863e84992cd41604e60d7e3d01151"


class PatchSourceTests(unittest.TestCase):
    def test_forges_keep_pr_and_commit_sources_distinct(self):
        cases = [
            (
                "https://github.com/Gentoo-ZH/Overlay",
                "/pull/17401",
                "/commit/",
                f"/changes/{SHA}",
                "github.com",
                "Gentoo-ZH/Overlay",
            ),
            (
                "https://gitlab.com/Group/Subgroup/Overlay",
                "/-/merge_requests/17401",
                "/-/commit/",
                f"/diffs?commit_id={SHA}",
                "gitlab.com",
                "Group/Subgroup/Overlay",
            ),
            (
                "https://codeberg.org/Owner/Overlay",
                "/pulls/17401",
                "/commit/",
                f"/commits/{SHA}",
                "codeberg.org",
                "Owner/Overlay",
            ),
        ]
        for project, pr, commit, selection, host, name in cases:
            with self.subTest(host=host):
                change = parse_source(project + pr)
                self.assertEqual(
                    (
                        change.kind,
                        change.host,
                        change.project,
                        change.number,
                        change.commit,
                    ),
                    ("pull", host, name, 17401, None),
                )
                picked = parse_source(project + pr + selection + "#L100-L200")
                self.assertEqual(picked, parse_source(picked.label))
                self.assertEqual(
                    (picked.kind, picked.number, picked.commit), ("commit", 17401, SHA)
                )
                pinned = parse_source(project + commit + SHA)
                self.assertEqual(
                    (pinned.kind, pinned.number, pinned.commit), ("commit", None, SHA)
                )
                self.assertNotEqual(picked.identity, change.identity)
                self.assertNotEqual(picked.identity, pinned.identity)

    def test_equivalent_browser_urls_preserve_project_case_and_use_https(self):
        canonical = "https://github.com/Gentoo-ZH/Overlay/pull/17401"
        for prefix in (
            "https://",
            "http://",
            "",
            "https://www.",
            "WWW.",
            "HTTP://www.",
        ):
            with self.subTest(prefix=prefix):
                pasted = (
                    prefix
                    + "github.com/Gentoo-ZH/Overlay/pull/17401/files?view=split#diff-abc"
                )
                self.assertEqual(parse_source(pasted), parse_source(canonical))
        self.assertEqual(
            parse_source("http://github.com:80/Gentoo-ZH/Overlay/pull/17401").label,
            canonical,
        )

    def test_project_profile_and_tracker_have_separate_roles(self):
        for host, project, listing in (
            ("github.com", "Gentoo-ZH/Overlay", "/pulls"),
            ("codeberg.org", "Owner/Overlay", "/pulls"),
            ("gitlab.com", "Group/Subgroup/Overlay", "/-/merge_requests"),
        ):
            with self.subTest(host=host):
                scope = parse_project(f"{host}/{project}{listing}#list")
                self.assertEqual((scope.host, scope.project), (host, project))
                self.assertEqual(scope, parse_project(f"https://{host}/{project}"))
                self.assertEqual(
                    parse_profile(f"http://www.{host}/Alice").login, "Alice"
                )
                with self.assertRaisesRegex(PatchError, "--author"):
                    parse_source(f"{host}/{project}{listing}")
        bug = parse_issue("www.bugs.gentoo.org/show_bug.cgi?id=123#c4")
        attachment = parse_source(
            "http://bugs.gentoo.org/attachment.cgi?id=456&action=edit#patch"
        )
        self.assertEqual(
            (bug.kind, bug.project, bug.label),
            ("bug", None, "https://bugs.gentoo.org/show_bug.cgi?id=123"),
        )
        self.assertEqual(
            (attachment.kind, attachment.number, attachment.label),
            ("attachment", 456, "https://bugs.gentoo.org/attachment.cgi?id=456"),
        )
        self.assertEqual(
            parse_issue("codeberg.org/Owner/Overlay/issues/5#comment").project,
            "Owner/Overlay",
        )
        for parser, url in (
            (parse_source, bug.label),
            (parse_issue, attachment.label),
            (parse_profile, "github.com/Owner/Overlay"),
            (parse_profile, "gitlab.com/explore"),
        ):
            with self.subTest(url=url), self.assertRaises(PatchError):
                parser(url)

    def test_legacy_selectors_get_usage_errors_but_explicit_paths_remain_literal(self):
        for text in ("pR#17401", f"Pr#17401/{SHA}", "Pr/uSeR/Alice"):
            with self.subTest(text=text), self.assertRaises(PatchError) as caught:
                parse_source(text)
            self.assertEqual(caught.exception.code, "usage")
        for path in (
            "./PR#123",
            "./github.com/Folder/Fix",
            "../Folder/Fix",
            "/Folder/Fix",
            "Folder/Fix",
            "Fix.patch",
        ):
            self.assertEqual(parse_source(path).path, Path(path))

    def test_no_unsafe_remote_fallback(self):
        for text in (
            "ftp://github.com/a/b/pull/1",
            "https://github.com.example.org/a/b/pull/1",
            "unknown.example/github.com/a/b/pull/1",
            "https://github.com@unknown.example/a/b/pull/1",
            "https://alice@github.com/a/b/pull/1",
            "https://www.www.github.com/a/b/pull/1",
            "https://github.com:8443/a/b/pull/1",
            "https://github.com:/a/b/pull/1",
            "https://github.com/a/%2e%2e/pull/1",
            "https://github.com/a%2fb/c/pull/1",
            "https://github.com/a%5cb/c/pull/1",
            "https://github.com//a/b/pull/1",
            "https://github.com/a/b/pull/1/unrecognized",
            "https://gitlab.com/u/p/-/issues/1",
            "https://gitlab.com/u/p/-/merge_requests/1?commit_id=" + SHA,
            "https://gitlab.com/u/p/-/merge_requests/1/diffs?commit_id=",
            f"https://gitlab.com/u/p/-/merge_requests/1/diffs?commit_id={SHA}&commit_id={SHA}",
            "bugs.gentoo.org/attachment.cgi",
            "bugs.gentoo.org/attachment.cgi?id=0",
            "bugs.gentoo.org/attachment.cgi?id=1&id=2",
        ):
            with self.subTest(text=text), self.assertRaises(PatchError) as caught:
                parse_source(text)
            self.assertEqual(caught.exception.code, "invalid_source")
