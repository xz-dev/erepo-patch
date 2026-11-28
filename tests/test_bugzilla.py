import base64
from contextlib import redirect_stderr, redirect_stdout
from http import HTTPStatus
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from erepo_patch import author, bugzilla, cli, forge, registry


ATTACHMENT = "https://bugs.gentoo.org/attachment.cgi?id=456"
BUG = "https://bugs.gentoo.org/show_bug.cgi?id=123"
ATTACHMENT_API = "/rest/bug/attachment/456"
BUG_API = "/rest/bug/123"
COMMENT_API = f"{BUG_API}/comment"


def attachment(attachment_id, content):
    return {
        "attachments": {
            str(attachment_id): {
                "id": attachment_id,
                "file_name": "Fix.patch",
                "bug_id": 123,
                "is_patch": False,
                "is_obsolete": True,
                "data": base64.encodebytes(content).decode("ascii"),
            }
        },
        "bugs": {},
    }


def comment(comment_id, count, minute, *, private=False):
    return {
        "bug_id": 123,
        "id": comment_id,
        "count": count,
        "is_private": private,
        "creation_time": f"2026-11-26T00:{minute:02d}:00Z",
    }


def bug_status(is_open):
    return {
        "bugs": [
            {
                "id": 123,
                "is_open": is_open,
                "status": "CONFIRMED" if is_open else "RESOLVED",
            }
        ]
    }


def bug_comments(*rows):
    return {"bugs": {"123": {"comments": list(rows)}}}


class BugzillaCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.store = registry.Registry(self.root / "state")
        self.target = self.repo / "package.ebuild"
        self.git("init", "-qb", "target")
        self.target.write_text("before\n")
        self.commit()
        self.diff = (
            b"--- package.ebuild\n+++ package.ebuild\n@@ -1 +1 @@\n-before\n+after\n"
        )
        self.responses = {ATTACHMENT_API: attachment(456, self.diff)}
        self.requests = []
        self.start_patch(patch.object(cli, "repo_path", return_value=self.repo))
        self.start_patch(
            patch.dict(
                os.environ,
                EREPO_PATCH_STATE_DIR=str(self.store.path),
                GITHUB_API_KEY="fixture-github",
                GITLAB_API_KEY="fixture-gitlab",
                codeberg_api_key="fixture-codeberg",
            )
        )
        self.start_patch(
            patch.object(bugzilla, "build_opener", side_effect=self.opener)
        )

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def opener(self, handler):
        self.assertIsInstance(handler, forge.RejectRedirect)
        self.assertIsNone(
            handler.redirect_request(
                None, None, 302, None, {}, "https://other.invalid/"
            )
        )
        return self

    def open(self, request, *, timeout):
        address = urlsplit(request.full_url)
        self.assertEqual(
            (address.scheme, address.netloc, address.query),
            ("https", "bugs.gentoo.org", ""),
        )
        self.assertEqual(request.get_method(), "GET")
        self.assertGreater(timeout, 0)
        self.assertEqual(
            dict(request.header_items()),
            {"Accept": "application/json", "User-agent": "erepo-patch"},
        )
        self.requests.append(address.path)
        response = self.responses[address.path]
        if isinstance(response, HTTPStatus):
            raise HTTPError(
                request.full_url,
                response,
                "fixture private body",
                {"Location": "https://other.invalid/"},
                io.BytesIO(b"fixture secret body"),
            )
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(
            response if isinstance(response, bytes) else json.dumps(response).encode()
        )

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--json", *args])
        return code, json.loads(out.getvalue()), err.getvalue()

    def success(self, *args):
        code, report, _ = self.invoke(*args)
        self.assertEqual(code, 0, report)
        return report

    def fail(self, error, *args):
        code, report, _ = self.invoke(*args)
        self.assertNotEqual(code, 0, report)
        self.assertEqual(report["errors"][0]["code"], error, report)
        return report

    def git(self, *args):
        return subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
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

    def copies(self):
        with self.store.lock():
            return {
                entry["id"]: self.store.patch_path(entry)
                for entry in self.store.entries
            }

    def test_attachment_failures_do_not_follow_redirects_or_register_bytes(self):
        failures = (
            (HTTPStatus.NOT_FOUND, "bugzilla_http"),
            (HTTPStatus.FORBIDDEN, "bugzilla_http"),
            (HTTPStatus.FOUND, "bugzilla_http"),
            (URLError("fixture secret transport error"), "bugzilla_network"),
            (b"not JSON, fixture secret body", "bugzilla_response"),
            (attachment(457, b"wrong attachment"), "bugzilla_response"),
            (
                {"attachments": {"456": {"id": 457, "data": "QQ=="}}},
                "bugzilla_response",
            ),
            (
                {"attachments": {"456": {"id": 456, "data": "fixture private body!"}}},
                "bugzilla_response",
            ),
        )
        for response, code in failures:
            with self.subTest(response=type(response)):
                self.responses[ATTACHMENT_API] = response
                report = self.fail(code, "add", ATTACHMENT)
                self.assertNotIn("fixture", json.dumps(report))
                self.assertFalse(self.store.index.exists())
        self.assertEqual(self.requests, [ATTACHMENT_API] * len(failures))
        self.assertEqual(self.target.read_text(), "before\n")

    def test_attachment_wire_encoded_and_decoded_limits(self):
        for constant in ("MAX_RESPONSE", "MAX_ENCODED_ATTACHMENT", "MAX_ATTACHMENT"):
            with self.subTest(limit=constant), patch.object(bugzilla, constant, 4):
                report = self.fail("bugzilla_response", "add", ATTACHMENT, "--force")
                self.assertIn("size limit", report["errors"][0]["message"])
                self.assertFalse(self.store.index.exists())

    def test_attachment_copy_identity_force_rollback_and_remove(self):
        first = self.success("add", ATTACHMENT, "--patch-args=-p0")["results"][0]["id"]
        self.success("apply")
        second_api = "/rest/bug/attachment/457"
        self.responses[second_api] = attachment(457, b"another attachment")
        second = self.success("add", ATTACHMENT.replace("456", "457"))["results"][0][
            "id"
        ]
        local = self.root / "Fix.patch"
        local.write_bytes(b"local patch")
        third = self.success("add", str(local))["results"][0]["id"]
        copies = self.copies()
        self.assertEqual(
            [copies[key].read_bytes() for key in (first, second, third)],
            [self.diff, b"another attachment", local.read_bytes()],
        )
        self.assertEqual(len(set(copies.values())), 3)
        saved = self.store.index.read_bytes()
        self.fail(
            "duplicate_registration",
            "add",
            "http://www.bugs.gentoo.org/attachment.cgi?id=456&action=edit#attachment",
        )
        self.assertEqual(self.requests, [ATTACHMENT_API, second_api])
        self.assertEqual(self.store.index.read_bytes(), saved)

        updated = self.diff.replace(b"+after", b"+replacement")
        self.responses[ATTACHMENT_API] = HTTPStatus.FORBIDDEN
        self.fail("bugzilla_http", "add", ATTACHMENT, "--force", "--patch-args=-p0")
        self.assertEqual(self.store.index.read_bytes(), saved)
        self.assertEqual(copies[first].read_bytes(), self.diff)
        self.responses[ATTACHMENT_API] = attachment(456, updated)
        with patch.object(
            registry.Registry,
            "save",
            side_effect=OSError("injected registry write failure"),
        ):
            self.fail("io_error", "add", ATTACHMENT, "--force", "--patch-args=-p0")
        self.assertEqual(self.store.index.read_bytes(), saved)
        self.assertEqual(copies[first].read_bytes(), self.diff)
        self.assertCountEqual(
            (self.store.path / "patches/.attachments").rglob("patch"),
            [copies[first], copies[second]],
        )
        self.assertEqual(self.target.read_text(), "after\n")

        (self.repo / "unrelated").write_text("new upstream file\n")
        self.git("add", "unrelated")
        self.git("commit", "-qm", "unrelated change")
        refreshed = self.success("add", ATTACHMENT, "--force", "--patch-args=-p0")[
            "results"
        ][0]
        self.assertEqual(refreshed["id"], first)
        document = json.loads(self.store.index.read_bytes())
        self.assertEqual(
            [row["id"] for row in document["entries"]], [second, third, first]
        )
        self.assertEqual(
            document["entries"][-1]["last_success"],
            json.loads(saved)["entries"][0]["last_success"],
        )
        self.assertEqual(
            document["entries"][-1]["baseline"], self.git("rev-parse", "HEAD")
        )
        refreshed_copy = self.copies()[first]
        self.assertFalse(copies[first].exists())
        self.assertEqual(refreshed_copy.read_bytes(), updated)
        self.assertEqual(self.target.read_text(), "after\n")
        self.success("remove", first)
        self.assertFalse(refreshed_copy.parent.exists())
        self.assertTrue(copies[second].exists())
        self.assertTrue(copies[third].exists())
        self.assertEqual(self.target.read_text(), "after\n")

    def test_attachment_replay_uses_only_cached_bytes_and_strict_baseline(self):
        self.success("add", "bugs.gentoo.org/attachment.cgi?id=456", "--patch-args=-p0")
        original_response = self.responses[ATTACHMENT_API]
        self.responses = {
            ATTACHMENT_API: URLError("attachment changed or offline"),
            BUG_API: {"bugs": [{"id": 123, "is_open": False}]},
        }
        self.success("apply")
        self.assertEqual(self.target.read_text(), "after\n")
        self.assertEqual(self.success("autoremove")["results"], [])
        self.assertEqual(self.requests, [ATTACHMENT_API])
        self.target.write_text("upstream changed\n")
        self.commit()
        self.target.write_text("before\n")
        self.commit()
        self.fail("baseline_conflict", "apply")
        self.assertEqual(self.target.read_text(), "before\n")
        self.assertEqual(self.requests, [ATTACHMENT_API])

        self.responses[ATTACHMENT_API] = original_response
        self.success("add", ATTACHMENT, "--force", "--live", "--patch-args=-p0")
        self.target.write_text("changed again\n")
        self.commit()
        self.target.write_text("before\n")
        self.commit()
        self.responses[ATTACHMENT_API] = attachment(
            456, b"not the originally saved patch"
        )
        self.success("apply")
        self.assertEqual(self.target.read_text(), "after\n")
        self.assertEqual(self.requests, [ATTACHMENT_API] * 2)

    def test_bug_and_attachment_urls_are_not_interchangeable(self):
        self.fail("invalid_source", "add", BUG)
        self.fail("invalid_issue", "add", ATTACHMENT, "--link", ATTACHMENT)
        self.fail("invalid_issue", "add", ATTACHMENT, "--link", BUG + "&id=456")
        self.assertEqual(self.requests, [])
        self.assertFalse(self.store.path.exists())

    def test_no_watch_keeps_bug_state_checks_for_all_source_kinds(self):
        local = self.root / "Local.patch"
        local.write_bytes(self.diff)
        revision = self.git("rev-parse", "HEAD")
        pull = forge.Pull("open", revision, revision, None, revision)
        with (
            patch.object(forge, "read_pull", return_value=pull),
            patch.object(author, "resolve", return_value=author.Author(7, "Alice")),
            patch.object(author, "members") as members,
        ):
            for args in (
                (str(local),),
                (ATTACHMENT,),
                ("github.com/Owner/Project/pull/17",),
                ("github.com/Owner/Project", "--author", "github.com/Alice"),
            ):
                with self.subTest(args=args):
                    self.responses[BUG_API] = bug_status(True)
                    started = self.success(
                        "add",
                        *args,
                        "--no-watch",
                        "--link",
                        "http://www.bugs.gentoo.org/show_bug.cgi?id=123#c4",
                        "--patch-args=-p0",
                    )
                    self.assertEqual(started["updates"], [])
                    item = json.loads(self.store.index.read_bytes())["entries"][0]
                    self.assertEqual(
                        item["linked_issue"], {"host": "bugs.gentoo.org", "number": 123}
                    )
                    self.responses[BUG_API] = bug_status(False)
                    report = self.fail("issue_state_conflict", "apply")
                    self.assertIn(BUG, report["errors"][0]["message"])
                    self.assertEqual(report["updates"], [])
                    self.assertEqual(self.success("autoremove")["results"], [])
                    if args == (ATTACHMENT,):
                        saved = self.store.index.read_bytes()
                        self.responses[BUG_API] = HTTPStatus.FORBIDDEN
                        self.fail("bugzilla_http", "apply")
                        self.assertEqual(self.success("autoremove")["results"], [])
                        self.assertEqual(self.store.index.read_bytes(), saved)
                        self.responses[BUG_API] = bug_status(False)
                        refreshed = self.success(
                            "add",
                            *args,
                            "--force",
                            "--no-watch",
                            "--link",
                            BUG,
                            "--patch-args=-p0",
                        )
                        self.assertEqual(refreshed["results"][0]["id"], item["id"])
                        self.success("apply")
                        self.assertEqual(self.target.read_text(), "after\n")
                        self.git("restore", "--worktree", self.target.name)
                    self.success("remove", item["id"])
            members.assert_not_called()
        self.assertNotIn(COMMENT_API, self.requests)

    def test_watched_bug_emits_earliest_visible_web_comment_once_even_on_closure(self):
        first = comment(100, 0, 5)
        self.responses.update(
            {BUG_API: bug_status(True), COMMENT_API: bug_comments(first)}
        )
        code, added, notices = self.invoke(
            "add", ATTACHMENT, "--link", BUG + "#c4", "--patch-args=-p0"
        )
        self.assertEqual(code, 0, added)
        self.assertEqual((added["updates"], notices), ([], ""))
        saved = self.store.index.read_bytes()
        self.responses[BUG_API] = bug_status(False)
        self.responses[COMMENT_API] = URLError("temporary failure")
        self.assertEqual(self.fail("bugzilla_network", "apply")["updates"], [])
        self.assertEqual(self.store.index.read_bytes(), saved)

        second, third = comment(5012, 11, 11), comment(5011, 12, 12)
        private = comment(2000, 10, 10, private=True)
        self.responses[COMMENT_API] = bug_comments(third, private, first, second)
        code, report, notices = self.invoke("apply")
        self.assertNotEqual(code, 0, report)
        self.assertEqual(report["errors"][0]["code"], "issue_state_conflict")
        self.assertEqual(
            report["updates"],
            [
                {
                    "type": "issue_update",
                    "issue_url": BUG,
                    "first_new_comment_url": BUG + "#c11",
                }
            ],
        )
        self.assertEqual(notices, f"issue update: {BUG}#c11\n")
        self.assertEqual(self.fail("issue_state_conflict", "apply")["updates"], [])

        self.responses[COMMENT_API] = bug_comments(
            first, second, third, comment(1100, 13, 15)
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertNotEqual(cli.main(["apply"]), 0)
        self.assertIn(f"issue update: {BUG}#c13", out.getvalue())
        self.assertIn(f"{BUG} closed", err.getvalue())
        self.assertEqual(self.fail("issue_state_conflict", "apply")["updates"], [])
        self.assertEqual(self.success("autoremove")["results"], [])
        self.assertEqual(self.target.read_text(), "before\n")
        self.assertEqual(self.requests.count(ATTACHMENT_API), 1)

    def test_verified_pr_merge_takes_precedence_over_linked_bug_closure(self):
        old_revision = self.git("rev-parse", "HEAD")
        pr = "github.com/Owner/Project/pull/17"
        self.responses[BUG_API] = bug_status(True)
        with patch.object(
            forge,
            "read_pull",
            return_value=forge.Pull("open", old_revision, old_revision, None),
        ) as lookup:
            added = self.success("add", pr, "--link", BUG, "--no-watch")["results"][0]
            self.target.write_text("locally incorporated\n")
            self.commit()
            merged = self.git("rev-parse", "HEAD")
            lookup.return_value = forge.Pull("merged", old_revision, merged, merged)
            self.responses[BUG_API] = bug_status(False)
            applied = self.success("apply")["results"][0]
            self.assertEqual(applied["status"], "retired")
            self.assertEqual(
                self.success("autoremove")["results"][0]["id"], added["id"]
            )

    def test_nonpatch_attachment_is_rejected_on_apply_not_import(self):
        self.responses[ATTACHMENT_API] = attachment(456, b"not a patch")
        self.success("add", ATTACHMENT)
        self.fail("patch_conflict", "apply")
        self.assertEqual(self.target.read_text(), "before\n")
        self.assertEqual(self.requests, [ATTACHMENT_API])
