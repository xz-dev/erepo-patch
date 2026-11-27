import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from erepo_patch.errors import PatchError
from erepo_patch.source import parse_source, parse_sync_uri


SHA = "e4bda9ab397863e84992cd41604e60d7e3d01151"


class PatchSourceTests(unittest.TestCase):
    def test_forges_keep_pr_and_commit_sources_distinct(self):
        cases = [
            ("https://github.com/Gentoo-ZH/Overlay", "/pull/17401", "/commit/", f"/changes/{SHA}", "github.com", "Gentoo-ZH/Overlay"),
            ("https://gitlab.com/Group/Subgroup/Overlay", "/-/merge_requests/17401", "/-/commit/", f"/diffs?commit_id={SHA}", "gitlab.com", "Group/Subgroup/Overlay"),
            ("https://codeberg.org/Owner/Overlay", "/pulls/17401", "/commit/", f"/commits/{SHA}", "codeberg.org", "Owner/Overlay"),
        ]
        for project, pr, commit, selection, host, name in cases:
            with self.subTest(host=host):
                change = parse_source(project + pr)
                self.assertEqual((change.kind, change.host, change.project, change.number, change.commit), ("pull", host, name, 17401, None))
                picked = parse_source(project + pr + selection)
                self.assertEqual((picked.kind, picked.number, picked.commit), ("commit", 17401, SHA))
                pinned = parse_source(project + commit + SHA)
                self.assertEqual((pinned.kind, pinned.number, pinned.commit), ("commit", None, SHA))
                self.assertNotEqual(picked.identity, change.identity)
                self.assertNotEqual(picked.identity, pinned.identity)

    def test_shorthand_maps_to_repo_without_changing_opaque_input(self):
        upstream = parse_sync_uri("git@github.com:Gentoo-ZH/Overlay.git")
        short = parse_source("pR#17401", upstream=upstream)
        full = parse_source("https://github.com/gentoo-zh/overlay/pull/17401")
        self.assertEqual(short.identity, full.identity)
        self.assertEqual(short.label, "PR#17401")
        self.assertEqual(parse_source(f"PR#17401/{SHA}", upstream=upstream).commit, SHA)
        selector = parse_source("Pr/uSeR/Alice", upstream=upstream)
        self.assertEqual((selector.kind, selector.login, selector.label), ("author", "Alice", "PR/user/Alice"))
        self.assertEqual(parse_source("./Folder/Fix").path, Path("Folder/Fix"))

    def test_no_unsafe_or_unmapped_remote_fallback(self):
        self.assertIsNone(parse_sync_uri("rsync://example.org/overlay"))
        for text, code in (("PR#1", "unmapped_repo"), ("http://github.com/a/b/pull/1", "invalid_source"),
                           ("https://github.com@unknown.example/a/b/pull/1", "invalid_source"),
                           ("https://github.com/a/%2e%2e/pull/1", "invalid_source"),
                           ("https://gitlab.com/u/p/-/issues/1", "invalid_source")):
            with self.subTest(text=text), self.assertRaises(PatchError) as caught:
                parse_source(text)
            self.assertEqual(caught.exception.code, code)
