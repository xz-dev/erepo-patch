import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


PROJECT = Path(__file__).resolve().parents[1]
HOOK = PROJECT / "src/erepo_patch/hooks/10-erepo-patch"


class SyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "file").write_text("left  right\n")
        self.log = self.root / "lookups"
        self.executable(
            "erepo-patch",
            "from erepo_patch.cli import main\nraise SystemExit(main())\n",
        )
        self.executable(
            "portageq",
            "import sys\nfrom pathlib import Path\n"
            "assert sys.argv[-1] == 'gentoo-zh'\n"
            f"with Path({str(self.log)!r}).open('a') as log: log.write('apply lookup\\n')\n"
            f"print({str(self.repo)!r})\n",
        )
        self.executable(
            "emerge",
            """import os, subprocess, sys, time
from pathlib import Path
assert sys.argv[1:] == ['--sync']
print('emerge log belongs off JSON stdout', flush=True)
if ready := os.environ.get('FIXTURE_READY'):
    ready_file = Path(ready + '.tmp')
    ready_file.write_text(os.environ['EREPO_PATCH_SYNC_MARKER'])
    ready_file.replace(ready)
    deadline = time.monotonic() + 10
    while not Path(ready + '.release').exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert Path(ready + '.release').exists()
if hook := os.environ.get('FIXTURE_HOOK'):
    subprocess.run([hook], check=True)
sys.exit(int(os.environ.get('FIXTURE_EXIT', '0')))
""",
        )
        self.env = dict(
            os.environ,
            PATH=f"{self.root}{os.pathsep}{os.environ['PATH']}",
            EREPO_PATCH_STATE_DIR=str(self.root / "state"),
            PYTHONPATH=str(PROJECT / "src"),
            TMPDIR=str(self.root),
        )
        self.env.pop("EREPO_PATCH_SYNC_MARKER", None)
        patch = self.root / "Fix"
        patch.write_text("--- file\n+++ file\n@@ -1 +1 @@\n-left right\n+applied\n")
        add = self.run_command(
            "erepo-patch", "add", "Fix", "--live", "--patch-args=-p0 -l"
        )
        self.assertEqual(add.returncode, 0, add.stderr)
        self.log.write_text("")

    def executable(self, name, source):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n" + source)
        path.chmod(0o755)

    def run_command(self, *args, **env):
        return subprocess.run(
            args,
            env={**self.env, **env},
            text=True,
            capture_output=True,
            check=False,
            cwd=self.root,
            timeout=15,
        )

    def test_wrapper_replays_once_with_or_without_hook_and_skips_failed_sync(self):
        for status, hook in ((0, ""), (0, str(HOOK)), (7, str(HOOK))):
            with self.subTest(status=status, hook=bool(hook)):
                self.log.write_text("")
                target = self.repo / "file"
                target.write_text("left  right\n")
                run = self.run_command(
                    "erepo-patch",
                    "--json",
                    "sync",
                    FIXTURE_EXIT=str(status),
                    FIXTURE_HOOK=hook,
                )
                self.assertEqual(
                    run.returncode == 0, status == 0, run.stdout + run.stderr
                )
                report = json.loads(run.stdout)
                self.assertIn("emerge log belongs off JSON stdout", run.stderr)
                self.assertEqual(report["sync_exit_code"], status)
                self.assertEqual(
                    len(self.log.read_text().splitlines()), 0 if status else 1
                )
                self.assertEqual(
                    target.read_text(), "left  right\n" if status else "applied\n"
                )
                if status:
                    self.assertEqual(report["errors"][0]["code"], "sync_failed")

    def test_json_prefix_is_valid_for_help_and_all_operations(self):
        registry = self.root / "state/registry.json"
        previous = registry.read_bytes()
        for command in ("add", "apply", "sync", "remove", "autoremove"):
            with self.subTest(command=command):
                help_result = self.run_command(
                    "erepo-patch", "--json", command, "--help"
                )
                self.assertEqual(help_result.returncode, 0, help_result.stderr)
                self.assertIn(command, json.loads(help_result.stdout)["help"])
                invalid = self.run_command("erepo-patch", command, "--json", "--help")
                self.assertEqual(invalid.returncode, 2)
                self.assertIn("first argument", invalid.stderr)
        units = self.run_command("erepo-patch", "--json", "apply", "--json")
        self.assertEqual(units.returncode, 2)
        self.assertEqual(json.loads(units.stdout)["errors"][0]["code"], "usage")
        self.assertEqual(registry.read_bytes(), previous)

    def test_remove_keeps_original_patch_source_and_previously_applied_files(self):
        source = self.root / "Fix"
        files = source.read_bytes()
        index = self.root / "state/registry.json"
        (entry,) = json.loads(index.read_text())["entries"]
        applied = self.run_command("erepo-patch", "--json", "apply")
        self.assertEqual(applied.returncode, 0, applied.stdout)
        pending = self.run_command("erepo-patch", "--json", "autoremove")
        self.assertEqual(pending.returncode, 0, pending.stdout)
        self.assertEqual(json.loads(pending.stdout)["results"], [])
        removed = self.run_command("erepo-patch", "--json", "remove", entry["id"])
        self.assertEqual(removed.returncode, 0, removed.stdout)
        self.assertEqual(json.loads(removed.stdout)["results"][0]["status"], "removed")
        after = self.run_command("erepo-patch", "--json", "apply")
        self.assertEqual(json.loads(after.stdout)["results"], [])
        self.assertEqual((self.repo / "file").read_text(), "applied\n")
        self.assertEqual(source.read_bytes(), files)

    def test_wrapper_emits_one_issue_update_with_clean_json(self):
        fixture = self.root / "sitecustomize.py"
        updated = self.root / "changed-comment"
        fixture.write_text(
            "from pathlib import Path\nfrom erepo_patch import forge\n"
            "forge.read_issue = lambda issue: 'open'\n"
            "def comments(issue):\n"
            "    result = [forge.Comment(1, '2026-11-27T00:00:00Z', issue.label + '#issuecomment-1')]\n"
            f"    if Path({str(updated)!r}).exists():\n"
            "        result.append(forge.Comment(2, '2026-11-27T01:00:00Z', issue.label + '#issuecomment-2'))\n"
            "    return result\nforge.issue_comments = comments\n"
        )
        env = {"PYTHONPATH": f"{self.root}{os.pathsep}{self.env['PYTHONPATH']}"}
        issue = "https://codeberg.org/Owner/Overlay/issues/8"
        add = self.run_command(
            "erepo-patch",
            "--json",
            "add",
            "Fix",
            "--force",
            "--live",
            "--patch-args=-p0 -l",
            "--link",
            issue,
            **env,
        )
        self.assertEqual(add.returncode, 0, add.stdout + add.stderr)
        updated.touch()
        self.log.write_text("")
        synced = self.run_command(
            "erepo-patch", "--json", "sync", FIXTURE_HOOK=str(HOOK), **env
        )
        self.assertEqual(synced.returncode, 0, synced.stdout + synced.stderr)
        report = json.loads(synced.stdout)
        self.assertEqual(
            [event["first_new_comment_url"] for event in report["updates"]],
            [issue + "#issuecomment-2"],
        )
        self.assertEqual(synced.stderr.count("issue update:"), 1)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        later = self.run_command(
            "erepo-patch", "--json", "sync", FIXTURE_HOOK=str(HOOK), **env
        )
        self.assertEqual(json.loads(later.stdout)["updates"], [])

    def test_other_hook_is_not_deferred_by_a_live_or_removed_marker(self):
        ready = self.root / "ready"
        wrapper = subprocess.Popen(
            ["erepo-patch", "--json", "sync"],
            cwd=self.root,
            text=True,
            env=dict(self.env, FIXTURE_READY=str(ready), FIXTURE_HOOK=str(HOOK)),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 5
            while (
                not ready.exists()
                and wrapper.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            self.assertTrue(ready.exists())
            marker = ready.read_text()
            self.assertTrue(Path(marker).exists())
            native = self.run_command(str(HOOK), EREPO_PATCH_SYNC_MARKER=marker)
            self.assertEqual(native.returncode, 0, native.stderr)
            self.assertEqual(len(self.log.read_text().splitlines()), 1)
            self.assertEqual((self.repo / "file").read_text(), "applied\n")
            (self.root / "ready.release").touch()
            output, errors = wrapper.communicate(timeout=10)
            self.assertEqual(wrapper.returncode, 0, output + errors)
            self.assertEqual(json.loads(output)["results"][0]["status"], "unchanged")
            self.assertFalse(Path(marker).exists())
            self.assertEqual(len(self.log.read_text().splitlines()), 2)
            stale = self.run_command(str(HOOK), EREPO_PATCH_SYNC_MARKER=marker)
            self.assertEqual(stale.returncode, 0, stale.stderr)
            self.assertEqual(len(self.log.read_text().splitlines()), 3)
        finally:
            if wrapper.poll() is None:
                wrapper.kill()
                wrapper.communicate()
