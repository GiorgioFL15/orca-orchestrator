import os
import subprocess
import sys
import tempfile
import unittest

from scripts.fingerprint import fingerprint
from tests.test_verify import hide_edits_with_fsmonitor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "fingerprint.py")


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def write(cwd, rel, data):
    p = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


class FingerprintTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.wt = self._tmp.name
        git(self.wt, "init", "-q", "-b", "trunk")
        git(self.wt, "config", "user.email", "t@example.com")
        git(self.wt, "config", "user.name", "t")
        write(self.wt, "src/a.txt", b"one\n")
        write(self.wt, "src/img.bin", b"\x00\x01\x02" * 50)
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "base")
        write(self.wt, "src/new.txt", b"draft\n")  # untracked, like a worker's new file

    def changes(self, mutate):
        before = fingerprint(self.wt)
        mutate()
        self.assertNotEqual(before, fingerprint(self.wt))

    def test_stable_when_nothing_changes(self):
        self.assertEqual(fingerprint(self.wt), fingerprint(self.wt))
        self.assertRegex(fingerprint(self.wt), r"^[0-9a-f]{64}$")

    def test_tracked_edit_changes_it(self):
        self.changes(lambda: write(self.wt, "src/a.txt", b"two\n"))

    def test_untracked_content_edit_changes_it(self):
        self.changes(lambda: write(self.wt, "src/new.txt", b"edited\n"))

    def test_binary_edit_changes_it(self):
        write(self.wt, "src/img.bin", b"\x00\xff" * 50)
        self.changes(lambda: write(self.wt, "src/img.bin", b"\x00\xfe" * 50))

    def test_rename_changes_it(self):
        self.changes(lambda: git(self.wt, "mv", "src/a.txt", "src/b.txt"))

    def test_new_untracked_file_changes_it(self):
        self.changes(lambda: write(self.wt, "docs/extra.md", b"x\n"))

    def test_fsmonitor_hook_cannot_hide_a_tracked_edit(self):
        marker = os.path.join(self.wt, ".git", "marker")
        hide_edits_with_fsmonitor(self.wt, marker)
        self.changes(lambda: write(self.wt, "src/a.txt", b"two\n"))
        self.assertFalse(os.path.exists(marker), "fingerprint ran the worker's fsmonitor hook")

    def test_cli_prints_digest(self):
        p = subprocess.run([sys.executable, SCRIPT, "--worktree", self.wt], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), fingerprint(self.wt))

    def test_cli_non_git_directory_exits_2_cleanly(self):
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, SCRIPT, "--worktree", d], capture_output=True, text=True,
                               env={**os.environ, "GIT_CEILING_DIRECTORIES": os.path.dirname(d)})
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")
        self.assertNotIn("Traceback", p.stderr)
        self.assertTrue(p.stderr.startswith("error: "), p.stderr)


if __name__ == "__main__":
    unittest.main()
