import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]


class LocalCLI(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.state = self.work / "state"
        self.repo = self.work / "custom repo"
        other = self.work / "other repo"
        self.repo.mkdir()
        other.mkdir()
        fake = self.work / "portageq"
        fake.write_text(
            f"#!{sys.executable}\nimport sys\n"
            f"repos = {dict(zip(('gentoo-zh', 'other'), map(str, (self.repo, other))))!r}\n"
            "assert sys.argv[1:3] == ['get_repo_path', '/']\n"
            "if sys.argv[3] not in repos: sys.exit(1)\n"
            "print(repos[sys.argv[3]])\n"
        )
        fake.chmod(0o755)
        self.env = dict(
            os.environ,
            PATH=f"{self.work}{os.pathsep}{os.environ['PATH']}",
            EREPO_PATCH_STATE_DIR=str(self.state),
            PYTHONPATH=str(PROJECT / "src"),
        )

    def cli(self, *args):
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "from erepo_patch.cli import main; raise SystemExit(main())",
                *args,
            ],
            cwd=self.work,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_local_names_are_owned_per_repo_and_never_overwritten(self):
        for folder, body in (
            ("sensitive-original-folder", b"first"),
            ("second", b"second"),
        ):
            path = self.work / folder / "Fix"
            path.parent.mkdir()
            path.write_bytes(body)
        first = self.cli("--json", "add", "sensitive-original-folder/Fix")
        self.assertEqual(first.returncode, 0, first.stderr or first.stdout)
        self.assertEqual(json.loads(first.stdout)["results"][0]["source"], "Fix")
        (self.work / "sensitive-original-folder/Fix").unlink()
        duplicate = self.cli("--json", "gentoozh", "add", "second/Fix")
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertEqual(
            json.loads(duplicate.stdout)["errors"][0]["code"], "duplicate_patch"
        )
        second = self.cli("--json", "other", "add", "second/Fix")
        self.assertEqual(second.returncode, 0, second.stderr or second.stdout)
        self.assertNotEqual(
            json.loads(first.stdout)["results"][0]["id"],
            json.loads(second.stdout)["results"][0]["id"],
        )
        self.assertCountEqual(
            [p.read_bytes() for p in self.state.rglob("Fix")], [b"first", b"second"]
        )
        for file in self.state.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"sensitive-original-folder", file.read_bytes())

    def test_forced_local_replace_preserves_id_and_captures_new_baseline(self):
        target, old_patch = self.fixture_patch()
        first = self.cli("--json", "add", old_patch.name)
        self.assertEqual(first.returncode, 0, first.stdout)
        entry_id = json.loads(first.stdout)["results"][0]["id"]
        registry = self.state / "registry.json"
        record = json.loads(registry.read_text())
        last = {
            "baseline": {"kind": "git", "revision": record["entries"][0]["baseline"]}
        }
        record["entries"][0]["last_success"] = last
        registry.write_text(json.dumps(record))
        target.write_text("different baseline\n")
        self.commit()
        target.write_text("new result\n")
        new_patch = self.work / "new source" / old_patch.name
        new_patch.parent.mkdir()
        new_patch.write_bytes(self.git("diff"))
        target.write_text("different baseline\n")
        before = registry.read_bytes()
        missing = self.cli("--json", "add", f"unused/{new_patch.name}", "--force")
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(registry.read_bytes(), before)
        self.assertEqual(
            [p.read_bytes() for p in self.state.rglob(old_patch.name)],
            [old_patch.read_bytes()],
        )
        replace = self.cli("--json", "add", str(new_patch), "--force")
        self.assertEqual(replace.returncode, 0, replace.stdout)
        self.assertEqual(json.loads(replace.stdout)["results"][0]["id"], entry_id)
        entries = json.loads(registry.read_text())["entries"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(
            entries[0]["baseline"], self.git("rev-parse", "HEAD").decode().strip()
        )
        self.assertEqual(entries[0]["last_success"], last)
        self.assertNotIn(str(new_patch.parent), registry.read_text())
        new_patch.unlink()
        self.assertEqual(target.read_text(), "different baseline\n")
        applied = self.cli("--json", "apply")
        self.assertEqual(applied.returncode, 0, applied.stdout)
        self.assertEqual(target.read_text(), "new result\n")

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
        ).stdout

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")

    def fixture_patch(self):
        self.git("init", "-q")
        target = self.repo / "package.ebuild"
        target.write_text("before\n")
        self.commit()
        target.write_text("after\n")
        patch = self.work / "Fix"
        patch.write_bytes(self.git("diff"))
        target.write_text("before\n")
        return target, patch

    def test_strict_replay_ignores_unrelated_commits_and_uses_managed_copy(self):
        target, patch = self.fixture_patch()
        add = self.cli("--json", "add", patch.name)
        self.assertEqual(add.returncode, 0, add.stdout)
        patch.unlink()
        (self.repo / "unrelated").write_text("unrelated\n")
        self.commit()
        apply = self.cli("--json", "apply", "gentoozh")
        self.assertEqual(apply.returncode, 0, apply.stdout)
        self.assertEqual(target.read_text(), "after\n")
        (record,) = json.loads((self.state / "registry.json").read_text())["entries"]
        evidence = record["last_success"]["baseline"]
        self.assertEqual(
            evidence,
            {"kind": "git", "revision": self.git("rev-parse", "HEAD").decode().strip()},
        )

    def test_restored_contents_still_conflict_until_registration_replaced(self):
        target, patch = self.fixture_patch()
        added = self.cli("--json", "add", patch.name)
        self.assertEqual(added.returncode, 0, added.stdout)
        entry = json.loads(added.stdout)["results"][0]["id"]
        target.write_text("other\n")
        self.commit()
        target.write_text("before\n")
        self.commit()
        failed = self.cli("--json", "apply")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(
            "baseline_conflict",
            [e["code"] for e in json.loads(failed.stdout)["errors"]],
        )
        self.assertEqual(target.read_text(), "before\n")
        self.assertEqual(self.cli("remove", entry).returncode, 0)
        self.assertEqual(self.cli("add", patch.name).returncode, 0)
        self.assertEqual(self.cli("apply").returncode, 0)
        self.assertEqual(target.read_text(), "after\n")

    def test_strict_replay_counts_a_merge_that_restores_original_contents(self):
        target, patch = self.fixture_patch()
        self.assertEqual(self.cli("add", patch.name).returncode, 0)
        target_branch = self.git("branch", "--show-current").decode().strip()
        self.git("switch", "-c", "merge-fixture-side")
        (self.repo / "unrelated").write_text("side change\n")
        self.commit()
        self.git("switch", target_branch)
        target.write_text("other\n")
        self.commit()
        self.git("merge", "--no-ff", "--no-commit", "merge-fixture-side")
        target.write_text("before\n")
        self.commit()

        failed = self.cli("--json", "apply")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertIn(
            "baseline_conflict",
            [e["code"] for e in json.loads(failed.stdout)["errors"]],
        )
        self.assertEqual(target.read_text(), "before\n")

    def test_strict_replay_preserves_an_untracked_patch_target(self):
        target, patch = self.fixture_patch()
        target.unlink()
        self.commit()
        self.assertEqual(self.cli("add", patch.name).returncode, 0)
        target.write_text("before\n")

        failed = self.cli("--json", "apply")
        self.assertEqual(target.read_text(), "before\n")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(
            "patch_conflict", [e["code"] for e in json.loads(failed.stdout)["errors"]]
        )

    def test_live_uses_content_evidence_for_non_git_and_shallow_history(self):
        target, patch = self.fixture_patch()
        upstream = self.work / "history"
        self.repo.rename(upstream)
        subprocess.run(
            ["git", "clone", "--quiet", "--depth=1", upstream.as_uri(), str(self.repo)],
            check=True,
            capture_output=True,
        )
        for snapshot in ("shallow", "rsync-like"):
            with self.subTest(snapshot=snapshot):
                if snapshot == "rsync-like":
                    shutil.rmtree(self.repo / ".git")
                    target.write_text("before\n")
                self.assertEqual(self.cli("add", patch.name).returncode, 0)
                rejected = self.cli("--json", "apply")
                self.assertNotEqual(rejected.returncode, 0)
                failure = json.loads(rejected.stdout)["errors"][0]
                self.assertEqual(failure["code"], "baseline_unavailable")
                self.assertIn("--live", failure["message"])
                self.assertEqual(target.read_text(), "before\n")
                forced = self.cli("--json", "add", patch.name, "--force", "--live")
                self.assertEqual(forced.returncode, 0, forced.stdout)
                applied = self.cli("--json", "apply")
                self.assertEqual(applied.returncode, 0, applied.stdout)
                self.assertEqual(target.read_text(), "after\n")
                (entry,) = json.loads((self.state / "registry.json").read_text())[
                    "entries"
                ]
                evidence = entry["last_success"]["baseline"]
                self.assertEqual(evidence["kind"], "content")
                self.assertNotIn("revision", evidence)
                self.assertIn("package.ebuild", evidence["preimages"])
                self.assertEqual(self.cli("remove", entry["id"]).returncode, 0)

    def test_live_does_not_overwrite_an_untracked_patch_target(self):
        target, patch = self.fixture_patch()
        target.unlink()
        self.commit()
        self.assertEqual(self.cli("add", patch.name, "--live").returncode, 0)
        target.write_text("before\n")
        rejected = self.cli("--json", "apply")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(
            json.loads(rejected.stdout)["errors"][0]["code"], "patch_conflict"
        )
        self.assertEqual(target.read_text(), "before\n")

    def test_unsafe_paths_leave_other_files_unchanged_in_live_mode(self):
        target, patch = self.fixture_patch()
        clean = patch.read_bytes()
        external = self.work / "outside"
        external.mkdir()
        private = external / "private.ebuild"
        private.write_text("before\n")
        (self.repo / "linked").symlink_to(external, target_is_directory=True)
        for unsafe in (
            "linked/private.ebuild",
            "../outside/private.ebuild",
            ".git/config",
        ):
            with self.subTest(path=unsafe):
                change = (
                    f"diff --git a/{unsafe} b/{unsafe}\n--- a/{unsafe}\n+++ b/{unsafe}\n"
                    "@@ -1 +1 @@\n-before\n+after\n"
                ).encode()
                patch.write_bytes(clean + change)
                added = self.cli("--json", "add", patch.name, "--live")
                self.assertEqual(added.returncode, 0, added.stdout)
                rejected = self.cli("--json", "apply")
                self.assertNotEqual(rejected.returncode, 0)
                self.assertEqual(
                    json.loads(rejected.stdout)["errors"][0]["code"], "unsafe_path"
                )
                self.assertEqual(target.read_text(), "before\n")
                self.assertEqual(private.read_text(), "before\n")
                entry = json.loads(added.stdout)["results"][0]["id"]
                self.assertEqual(self.cli("remove", entry).returncode, 0)

    def test_gnu_matching_options_persist_and_validate_effective_paths(self):
        self.git("init", "-qb", "target")
        target = self.repo / "plain.ebuild"
        target.write_text("left   right\n")
        self.commit()
        patch = self.work / "Fix"
        patch.write_text(
            "--- plain.ebuild\n+++ plain.ebuild\n@@ -1 +1 @@\n-left right\n+replacement\n"
        )
        options = "--patch-args=-p0 -l -F 0"
        added = self.cli("--json", "add", patch.name, options)
        self.assertEqual(added.returncode, 0, added.stdout)
        target.write_text("upstream\n")
        self.commit()
        target.write_text("left   right\n")
        self.commit()
        rejected = self.cli("--json", "apply")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(
            json.loads(rejected.stdout)["errors"][0]["code"], "baseline_conflict"
        )
        refreshed = self.cli("--json", "add", patch.name, "--force", options)
        self.assertEqual(refreshed.returncode, 0, refreshed.stdout)
        index = self.state / "registry.json"
        before = index.read_bytes()
        for option in (
            "-p0 -F",
            "-p0 -d /",
            "-o file",
            "-i input",
            "-l ; echo forbidden",
        ):
            with self.subTest(option=option):
                failed = self.cli(
                    "--json", "add", patch.name, "--force", "--patch-args=" + option
                )
                self.assertNotEqual(failed.returncode, 0)
                self.assertEqual(
                    json.loads(failed.stdout)["errors"][0]["code"], "patch_args"
                )
                self.assertEqual(index.read_bytes(), before)
        patch.unlink()
        applied = self.cli("--json", "apply")
        self.assertEqual(applied.returncode, 0, applied.stdout)
        self.assertEqual(target.read_text(), "replacement\n")
        (entry,) = json.loads(index.read_bytes())["entries"]
        self.assertEqual(entry["patch_args"], ["-p0", "-l", "-F", "0"])

    def test_gnu_hunk_failure_never_publishes_rejects_or_partial_changes(self):
        target, patch = self.fixture_patch()
        second = self.repo / "second.ebuild"
        second.write_text("second original\n")
        self.commit()
        patch.write_bytes(
            patch.read_bytes()
            + b"diff --git a/second.ebuild b/second.ebuild\n--- a/second.ebuild\n"
            b"+++ b/second.ebuild\n@@ -1 +1 @@\n-wrong\n+second patched\n"
        )
        self.assertEqual(
            self.cli("add", patch.name, "--patch-args=-p1 -F 0").returncode, 0
        )
        rejected = self.cli("--json", "apply")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(
            json.loads(rejected.stdout)["errors"][0]["code"], "patch_conflict"
        )
        self.assertEqual(target.read_text(), "before\n")
        self.assertEqual(second.read_text(), "second original\n")
        self.assertEqual(
            sorted(p.name for p in self.repo.iterdir()),
            [".git", "package.ebuild", "second.ebuild"],
        )

    def test_apply_uses_registration_order_and_force_moves_entry_to_tail(self):
        self.git("init", "-qb", "target")
        for name in ("a", "b", "c"):
            (self.repo / f"{name}.ebuild").write_text("before\n")
        self.commit()
        ids = {}
        for name in ("a", "b", "c"):
            target = self.repo / f"{name}.ebuild"
            target.write_text(f"{name} applied\n")
            patch = self.work / name
            patch.write_bytes(self.git("diff", "--", target.name))
            target.write_text("before\n")
            added = self.cli("--json", "gentoozh", "add", name)
            self.assertEqual(added.returncode, 0, added.stdout)
            ids[name] = json.loads(added.stdout)["results"][0]["id"]
        self.assertEqual(self.cli("other", "add", "b", "--live").returncode, 0)
        first = self.cli("--json", "apply", "gentoozh")
        self.assertEqual(first.returncode, 0, first.stdout)
        self.assertEqual(
            [r["id"] for r in json.loads(first.stdout)["results"]],
            [ids[n] for n in "abc"],
        )
        registry = self.state / "registry.json"
        previous = registry.read_bytes()
        self.assertNotEqual(self.cli("add", "b").returncode, 0)
        self.assertNotEqual(self.cli("add", "missing/b", "--force").returncode, 0)
        self.assertEqual(registry.read_bytes(), previous)
        refreshed = self.cli("--json", "add", "b", "--force")
        self.assertEqual(refreshed.returncode, 0, refreshed.stdout)
        self.assertEqual(json.loads(refreshed.stdout)["results"][0]["id"], ids["b"])
        second = self.cli("--json", "apply", "gentoo-zh")
        self.assertEqual(second.returncode, 0, second.stdout)
        self.assertEqual(
            [r["id"] for r in json.loads(second.stdout)["results"]],
            [ids[n] for n in "acb"],
        )

    def test_forced_replacement_can_replay_over_previous_owned_copy(self):
        target, patch = self.fixture_patch()
        self.assertEqual(self.cli("add", patch.name).returncode, 0)
        self.assertEqual(self.cli("apply").returncode, 0)
        self.assertEqual(target.read_text(), "after\n")
        patch.write_bytes(patch.read_bytes().replace(b"+after\n", b"+replacement\n"))
        self.assertEqual(self.cli("add", patch.name, "--force").returncode, 0)
        self.assertEqual(target.read_text(), "after\n")
        replay = self.cli("--json", "apply")
        self.assertEqual(replay.returncode, 0, replay.stdout)
        self.assertEqual(target.read_text(), "replacement\n")

    def test_two_separate_hunks_on_same_file_compose_and_replay_without_writes(self):
        self.git("init", "-qb", "target")
        target = self.repo / "fields.ebuild"
        original = "".join(f"# line {i:02d}\n" for i in range(1, 41))
        target.write_text(original)
        self.commit()
        first, second = (self.work / name for name in ("A", "B"))

        def make_patch(path, line, value):
            saved = target.read_text()
            target.write_text(original.replace(f"# line {line:02d}", f"# {value}"))
            path.write_bytes(self.git("diff", "--", target.name))
            target.write_text(saved)

        make_patch(first, 3, "patch A")
        make_patch(second, 34, "patch B")
        for source in (first, second):
            self.assertEqual(self.cli("add", source.name).returncode, 0)
        applied = self.cli("--json", "apply")
        self.assertEqual(applied.returncode, 0, applied.stdout)
        self.assertIn("# patch A", target.read_text())
        self.assertIn("# patch B", target.read_text())
        result = target.read_bytes()
        stat = target.stat()
        second_run = self.cli("--json", "apply")
        self.assertEqual(second_run.returncode, 0, second_run.stdout)
        self.assertEqual(
            [r["status"] for r in json.loads(second_run.stdout)["results"]],
            ["unchanged", "unchanged"],
        )
        self.assertEqual(
            (target.stat().st_ino, target.stat().st_mtime_ns),
            (stat.st_ino, stat.st_mtime_ns),
        )
        self.assertEqual(target.read_bytes(), result)
        make_patch(first, 3, "patch A revised")
        self.assertEqual(self.cli("add", first.name, "--force").returncode, 0)
        updated = self.cli("--json", "apply")
        self.assertEqual(updated.returncode, 0, updated.stdout)
        self.assertEqual(
            [r["source"] for r in json.loads(updated.stdout)["results"]], ["B", "A"]
        )
        self.assertIn("# patch A revised", target.read_text())
        self.assertIn("# patch B", target.read_text())
        target.write_text(target.read_text() + "# hand-written change\n")
        saved = target.read_bytes()
        rejected = self.cli("--json", "apply")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(target.read_bytes(), saved)

    def test_canceling_queue_uses_terminal_state_without_rewriting(self):
        target, first = self.fixture_patch()
        revert = self.work / "Revert"
        target.write_text("after\n")
        original_diff = first.read_bytes()
        revert.write_bytes(
            original_diff.replace(b"-before\n+after\n", b"-after\n+before\n")
        )
        target.write_text("before\n")
        for source in (first, revert):
            self.assertEqual(self.cli("add", source.name).returncode, 0)

        def replay_without_writes(expected):
            before = target.stat()
            result = self.cli("--json", "apply")
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(target.read_text(), expected)
            self.assertEqual(
                [row["status"] for row in json.loads(result.stdout)["results"]],
                ["unchanged"] * len(json.loads(result.stdout)["results"]),
            )
            self.assertEqual(
                (target.stat().st_ino, target.stat().st_mtime_ns),
                (before.st_ino, before.st_mtime_ns),
            )

        replay_without_writes("before\n")
        replay_without_writes("before\n")
        third = self.work / "Third"
        third.write_bytes(original_diff.replace(b"+after\n", b"+end\n"))
        self.assertEqual(self.cli("add", third.name).returncode, 0)
        self.assertEqual(self.cli("apply").returncode, 0)
        replay_without_writes("end\n")

    def test_removed_participant_is_not_undone_when_another_entry_updates(self):
        target, first = self.fixture_patch()
        target.write_text("after\n")
        second = self.work / "Second"
        second.write_bytes(
            first.read_bytes().replace(b"-before\n+after\n", b"-after\n+composed\n")
        )
        target.write_text("before\n")
        self.assertEqual(self.cli("add", first.name).returncode, 0)
        added = self.cli("--json", "add", second.name)
        self.assertEqual(added.returncode, 0, added.stdout)
        self.assertEqual(self.cli("apply").returncode, 0)
        self.assertEqual(target.read_text(), "composed\n")
        self.assertEqual(
            self.cli("remove", json.loads(added.stdout)["results"][0]["id"]).returncode,
            0,
        )
        first.write_bytes(first.read_bytes().replace(b"+after\n", b"+updated\n"))
        self.assertEqual(self.cli("add", first.name, "--force").returncode, 0)

        other = self.repo / "independent.ebuild"
        other.write_text("plain\n")
        self.git("add", other.name)
        self.git("commit", "-qm", "unrelated upstream file")
        other.write_text("applied independently\n")
        source = self.work / "Third"
        source.write_bytes(self.git("diff", "--", other.name))
        other.write_text("plain\n")
        self.assertEqual(self.cli("add", source.name).returncode, 0)
        rejected = self.cli("--json", "apply")
        self.assertNotEqual(rejected.returncode, 0)
        report = json.loads(rejected.stdout)
        self.assertEqual(
            [row["status"] for row in report["results"]], ["failed", "applied"]
        )
        self.assertEqual(report["errors"][0]["code"], "patch_conflict")
        self.assertEqual(target.read_text(), "composed\n")
        self.assertEqual(other.read_text(), "applied independently\n")

    def test_force_reorder_uses_gnu_fuzz_for_adjacent_changes(self):
        self.git("init", "-qb", "target")
        target = self.repo / "fields.ebuild"
        base = "first\nsecond\nthird\nfourth\n"
        target.write_text(base)
        self.commit()
        for name, old in (("A", "second"), ("B", "third")):
            target.write_text(base.replace(old, name))
            (self.work / name).write_bytes(self.git("diff", "-U1", "--", target.name))
            target.write_text(base)
            self.assertEqual(
                self.cli("add", name, "--patch-args=-p1 -F 1").returncode, 0
            )
        first = self.cli("--json", "apply")
        self.assertEqual(first.returncode, 0, first.stdout)
        self.assertEqual(target.read_text(), "first\nA\nB\nfourth\n")
        self.assertEqual(
            self.cli("add", "A", "--force", "--patch-args=-p1 -F 1").returncode, 0
        )
        before = target.stat()
        reordered = self.cli("--json", "apply")
        self.assertEqual(reordered.returncode, 0, reordered.stdout)
        self.assertEqual(
            [row["source"] for row in json.loads(reordered.stdout)["results"]],
            ["B", "A"],
        )
        self.assertEqual(target.read_text(), "first\nA\nB\nfourth\n")
        self.assertEqual(
            (target.stat().st_ino, target.stat().st_mtime_ns),
            (before.st_ino, before.st_mtime_ns),
        )

    def test_overlapping_independent_entries_do_not_undo_first_success(self):
        target, first = self.fixture_patch()
        second = self.work / "Overlap"
        second.write_bytes(
            first.read_bytes().replace(b"+after\n", b"+overwrite first result\n")
        )
        for source in (first, second):
            self.assertEqual(self.cli("add", source.name).returncode, 0)
        replay = self.cli("--json", "apply")
        self.assertNotEqual(replay.returncode, 0)
        report = json.loads(replay.stdout)
        self.assertEqual(
            [row["status"] for row in report["results"]], ["applied", "failed"]
        )
        self.assertEqual(report["errors"][0]["code"], "patch_conflict")
        self.assertEqual(target.read_text(), "after\n")

    def test_failed_second_hunk_does_not_publish_first_or_overwrite_success_record(
        self,
    ):
        target, patch = self.fixture_patch()
        other = self.repo / "second.ebuild"
        other.write_text("second original\n")
        self.commit()
        first = self.cli("--json", "add", patch.name)
        self.assertEqual(first.returncode, 0, first.stdout)
        self.assertEqual(self.cli("apply").returncode, 0)
        registry = self.state / "registry.json"
        (original,) = json.loads(registry.read_text())["entries"]
        patch.write_bytes(
            patch.read_bytes()
            + b"diff --git a/second.ebuild b/second.ebuild\n--- a/second.ebuild\n"
            b"+++ b/second.ebuild\n@@ -1 +1 @@\n-does not match\n+second patched\n"
        )
        self.assertEqual(self.cli("add", patch.name, "--force").returncode, 0)
        previous = registry.read_bytes()
        rejected = self.cli("--json", "apply")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(
            json.loads(rejected.stdout)["errors"][0]["code"], "patch_conflict"
        )
        (retained,) = json.loads(registry.read_text())["entries"]
        self.assertEqual(retained["last_success"], original["last_success"])
        self.assertEqual(registry.read_bytes(), previous)
        self.assertEqual(target.read_text(), "after\n")
        self.assertEqual(other.read_text(), "second original\n")

    def test_nonpatch_is_registered_but_reported_on_apply(self):
        target, patch = self.fixture_patch()
        patch.write_bytes(b"not a patch\n")
        self.assertEqual(self.cli("add", patch.name).returncode, 0)
        failed = self.cli("--json", "apply")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(
            "patch_conflict", [e["code"] for e in json.loads(failed.stdout)["errors"]]
        )
        self.assertEqual(target.read_text(), "before\n")

    def test_strict_replay_checks_add_delete_and_both_rename_paths(self):
        self.git("init", "-qb", "target")
        (self.repo / "old.ebuild").write_text("rename source\n")
        (self.repo / "removed.ebuild").write_text("delete this\n")
        self.commit()
        original = self.git("rev-parse", "HEAD").decode().strip()
        self.git("switch", "-qc", "change")
        self.git("mv", "old.ebuild", "new.ebuild")
        (self.repo / "removed.ebuild").unlink()
        (self.repo / "added.ebuild").write_text("new file\n")
        self.commit()
        patch = self.work / "TreeChange"
        patch.write_bytes(self.git("diff", "-M", original, "HEAD"))
        self.assertIn(b"rename from old.ebuild", patch.read_bytes())
        self.git("switch", "-q", "target")
        for changed in ("old.ebuild", "new.ebuild", "removed.ebuild", "added.ebuild"):
            with self.subTest(changed=changed):
                self.git("reset", "--hard", original)
                code = self.cli("--json", "add", patch.name)
                self.assertEqual(code.returncode, 0, code.stdout)
                name = json.loads(code.stdout)["results"][0]["id"]
                (self.repo / changed).write_text("upstream changed independently\n")
                self.commit()
                replay = self.cli("--json", "apply")
                self.assertNotEqual(replay.returncode, 0)
                self.assertEqual(
                    json.loads(replay.stdout)["errors"][0]["code"], "baseline_conflict"
                )
                self.assertEqual(
                    (self.repo / changed).read_text(),
                    "upstream changed independently\n",
                )
                self.assertEqual(self.cli("remove", name).returncode, 0)
        self.git("reset", "--hard", original)
        self.assertEqual(self.cli("add", patch.name).returncode, 0)
        replay = self.cli("--json", "apply")
        self.assertEqual(replay.returncode, 0, replay.stdout)
        self.assertFalse((self.repo / "old.ebuild").exists())
        self.assertFalse((self.repo / "removed.ebuild").exists())
        self.assertEqual((self.repo / "new.ebuild").read_text(), "rename source\n")
        self.assertEqual((self.repo / "added.ebuild").read_text(), "new file\n")

    def test_retired_remote_shorthand_can_be_an_explicit_local_filename(self):
        patch = self.work / "PR#123"
        patch.write_bytes(b"local bytes")
        added = self.cli("--json", "add", f"./{patch.name}")
        self.assertEqual(added.returncode, 0, added.stdout)
        before = (self.state / "registry.json").read_bytes()
        self.assertEqual(self.cli("add", patch.name, "--force").returncode, 2)
        self.assertEqual((self.state / "registry.json").read_bytes(), before)
        self.assertEqual(
            (self.state / "patches" / "gentoo-zh" / patch.name).read_bytes(),
            patch.read_bytes(),
        )

    def test_add_requires_a_configured_destination(self):
        result = self.cli("--json", "missing", "add", "Fix")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["errors"][0]["code"], "unknown_repo")
        self.assertFalse(self.state.exists())
