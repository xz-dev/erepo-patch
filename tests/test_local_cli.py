import json
import os
from pathlib import Path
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
            [sys.executable, "-c", "from erepo_patch.cli import main; raise SystemExit(main())", *args],
            cwd=self.work, env=self.env, capture_output=True, text=True, check=False,
        )

    def test_local_names_are_owned_per_repo_and_never_overwritten(self):
        for folder, body in (("sensitive-original-folder", b"first"), ("second", b"second")):
            path = self.work / folder / "Fix"
            path.parent.mkdir()
            path.write_bytes(body)
        first = self.cli("--json", "add", "sensitive-original-folder/Fix")
        self.assertEqual(first.returncode, 0, first.stderr or first.stdout)
        self.assertEqual(json.loads(first.stdout)["results"][0]["source"], "Fix")
        (self.work / "sensitive-original-folder/Fix").unlink()
        duplicate = self.cli("--json", "gentoozh", "add", "second/Fix")
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertEqual(json.loads(duplicate.stdout)["errors"][0]["code"], "duplicate_patch")
        second = self.cli("--json", "other", "add", "second/Fix")
        self.assertEqual(second.returncode, 0, second.stderr or second.stdout)
        self.assertNotEqual(json.loads(first.stdout)["results"][0]["id"], json.loads(second.stdout)["results"][0]["id"])
        self.assertCountEqual([p.read_bytes() for p in self.state.rglob("Fix")], [b"first", b"second"])
        for file in self.state.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"sensitive-original-folder", file.read_bytes())

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgSign=false", *args], check=True, capture_output=True,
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
        self.assertIn("baseline_conflict", [e["code"] for e in json.loads(failed.stdout)["errors"]])
        self.assertEqual(target.read_text(), "before\n")
        self.assertEqual(self.cli("remove", entry).returncode, 0)
        self.assertEqual(self.cli("add", patch.name).returncode, 0)
        self.assertEqual(self.cli("apply").returncode, 0)
        self.assertEqual(target.read_text(), "after\n")

    def test_nonpatch_is_registered_but_reported_on_apply(self):
        target, patch = self.fixture_patch()
        patch.write_bytes(b"not a patch\n")
        self.assertEqual(self.cli("add", patch.name).returncode, 0)
        failed = self.cli("--json", "apply")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("patch_conflict", [e["code"] for e in json.loads(failed.stdout)["errors"]])
        self.assertEqual(target.read_text(), "before\n")

    def test_add_requires_a_configured_destination(self):
        result = self.cli("--json", "missing", "add", "Fix")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["errors"][0]["code"], "unknown_repo")
        self.assertFalse(self.state.exists())
