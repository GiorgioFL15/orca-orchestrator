import os
import subprocess
import sys
import tempfile
import unicodedata
import unittest
import time

from scripts import leakscan

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AWS = "AKIA" + "B7" * 8
HOME = "/Us" + "ers/jane"
NOTION = "https://www.notion" + ".so/Page-" + "0123456789abcdef" * 2


class LeakscanTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = self._td.name

    def put(self, rel, text, mode="w"):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, mode) as f:
            f.write(text)
        return p

    def rules(self, deny=None):
        return [(f["file"], f["line"], f["rule"]) for f in leakscan.scan(self.root, deny)]

    def test_flags_secret_pattern(self):
        self.put("a.txt", "ok\nkey = " + AWS + "\n")
        self.assertEqual(self.rules(), [("a.txt", 2, "secret")])

    def test_flags_denylist_term_without_printing_it(self):
        term = "Acme" + "Corp"
        self.put("a.txt", "hello\nwe love " + term.lower() + "\n")
        with tempfile.TemporaryDirectory() as other:
            deny = os.path.join(other, "deny.lst")
            with open(deny, "w") as f:
                f.write("# c\n\n" + term + "\n")
            self.assertEqual(self.rules(deny), [("a.txt", 2, "denylist")])
            r = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "leakscan.py"), "--root", self.root,
                                "--denylist", deny], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn(term.lower(), (r.stdout + r.stderr).lower())
        self.assertIn("a.txt:2 denylist", r.stdout)

    def test_flags_notion_page_url(self):
        self.put("a.md", "see " + NOTION + "\n")
        self.assertEqual(self.rules(), [("a.md", 1, "notion_url")])

    def test_flags_home_path_but_not_generic(self):
        self.put("a.md", HOME + "/x\n/Us" + "ers/you/x\n/ho" + "me/jane/x\n/ho" + "me/user/x\n")
        self.assertEqual(self.rules(), [("a.md", 1, "home_path"), ("a.md", 3, "home_path")])

    def test_allow_marker_skips_path_and_url_only(self):
        self.put("a.md", HOME + " leakscan:allow\n" + NOTION + " leakscan:allow\nk=" + AWS + " leakscan:allow\n")
        self.assertEqual(self.rules(), [("a.md", 3, "secret")])

    def test_clean_repo_passes(self):
        self.put("a.md", "nothing here\n")
        self.assertEqual(self.rules(), [])

    def test_skips_git_directory_and_binary_files(self):
        self.put(".git/config", AWS + "\n")
        self.put("__pycache__/x.txt", AWS + "\n")
        self.put("bin.dat", b"\x00" + AWS.encode(), mode="wb")
        self.assertEqual(self.rules(), [])

    def test_skips_git_file_of_a_linked_worktree(self):
        self.put(".git", "gitdir: /" + "Users/someone/repo/.git/worktrees/x\n")
        self.assertEqual(self.rules(), [])

    def test_missing_denylist_raises(self):
        with self.assertRaises(leakscan.DenylistError):
            leakscan.scan(self.root, os.path.join(self.root, "nope"))

    def test_cli_missing_denylist_exit_2(self):
        r = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "leakscan.py"), "--root", self.root,
                            "--denylist", os.path.join(self.root, "nope")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr)

    def test_cli_clean_exit_0(self):
        self.put("a.md", "fine\n")
        r = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "leakscan.py"), "--root", self.root, "--no-denylist"],
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_own_scripts_and_templates_are_clean(self):
        for d in ("scripts", "templates"):
            self.assertEqual(leakscan.scan(os.path.join(REPO, d), None), [])

    # ---- fix round 1 ----
    def cli(self, *args):
        return subprocess.run([sys.executable, os.path.join(REPO, "scripts", "leakscan.py"), *args],
                              capture_output=True, text=True)

    def deny_file(self, text, mode="w", encoding=None):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = os.path.join(d.name, "deny.lst")
        with open(p, mode, encoding=encoding) as f:
            f.write(text)
        return p

    def test_bom_denylist_first_term_matches(self):
        self.put("a.txt", "hello zzterm\n")
        deny = self.deny_file("zzterm\n", encoding="utf-8-sig")
        self.assertEqual(self.rules(deny), [("a.txt", 1, "denylist")])

    def test_unicode_normalization_and_casefold(self):
        term = unicodedata.normalize("NFC", "caf" + "\u00e9" + "term")
        self.put("a.txt", unicodedata.normalize("NFD", term) + "\nSTRASSE\n")
        self.assertEqual(self.rules(self.deny_file(term + "\n")), [("a.txt", 1, "denylist")])
        self.assertEqual(self.rules(self.deny_file("stra\u00dfe\n")), [("a.txt", 2, "denylist")])

    def test_term_in_file_name_flagged_and_not_printed(self):
        self.put("zzclient-notes.txt", "fine " + HOME + "\n")
        deny = self.deny_file("ZZClient\n")
        self.assertIn(("zzclient-notes.txt", 0, "denylist"), self.rules(deny))
        r = self.cli("--root", self.root, "--denylist", deny)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("zzclient", (r.stdout + r.stderr).lower())
        self.assertIn("<redacted>:1 home_path", r.stdout)

    def test_term_in_directory_name_with_clean_content(self):
        self.put("zzclient/sub/a.txt", "fine\n")
        r = self.cli("--root", self.root, "--denylist", self.deny_file("zzclient\n"))
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("zzclient", r.stdout.lower())
        self.assertIn("denylist", r.stdout)

    def test_newline_in_name_cannot_forge_line(self):
        self.put("x\nfake.txt:9 denylist\n.txt", HOME + "\n")
        r = self.cli("--root", self.root, "--no-denylist")
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith(":1 home_path"))

    def test_secret_shaped_file_name_not_printed(self):
        self.put(AWS + ".txt", HOME + "\n")
        r = self.cli("--root", self.root, "--no-denylist")
        self.assertNotIn(AWS, r.stdout)
        self.assertIn("home_path", r.stdout)

    def test_long_line_is_fast_and_secret_at_end_found(self):
        self.put("long.txt", "a" * 1_000_000 + " " + AWS + "\n")
        t = time.time()
        found = self.rules()
        self.assertLess(time.time() - t, 5)
        self.assertEqual(found, [("long.txt", 1, "secret")])

    def test_missing_root_exits_2(self):
        r = self.cli("--root", os.path.join(self.root, "nope"), "--no-denylist")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("nope", r.stderr)

    def test_utf16_file_scanned(self):
        self.put("u.txt", "k = " + AWS + "\n", mode="w") 
        with open(os.path.join(self.root, "u.txt"), "w", encoding="utf-16") as f:
            f.write("k = " + AWS + "\n")
        self.assertEqual(self.rules(), [("u.txt", 1, "secret")])

    def test_unreadable_file_is_error(self):
        p = self.put("a.txt", "x\n")
        os.chmod(p, 0)
        self.addCleanup(os.chmod, p, 0o600)
        if os.access(p, os.R_OK):
            self.skipTest("running as a user that can read anything")
        r = self.cli("--root", self.root, "--no-denylist")
        self.assertEqual(r.returncode, 2)

    def test_skip_counts_on_stderr_without_paths(self):
        self.put("bin.dat", b"\x00abc", mode="wb")
        self.put("big.txt", "a" * (1024 * 1024 + 1))
        r = self.cli("--root", self.root, "--no-denylist")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stderr.startswith("skipped: "), "the release gate looks for this prefix")
        self.assertIn("binary=1", r.stderr)
        self.assertIn("too_large=1", r.stderr)
        self.assertNotIn("bin.dat", r.stderr)

    def _git_root(self, ignore):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        if ignore:
            self.put(".gitignore", ".superpowers/\n.orca-orchestrator/\n")
        self.put(".superpowers/n.md", HOME + "\n")
        self.put(".orca-orchestrator/n.md", HOME + "\n")

    def test_ignored_state_dirs_skipped_in_git_repo(self):
        self._git_root(True)
        self.assertEqual(self.rules(), [])

    def test_unignored_state_dirs_scanned(self):
        self._git_root(False)
        self.assertEqual(self.rules(), [(".orca-orchestrator/n.md", 1, "home_path"),
                                        (".superpowers/n.md", 1, "home_path")])

    def test_state_dirs_scanned_outside_git(self):
        self.put(".superpowers/n.md", HOME + "\n")
        self.assertEqual(self.rules(), [(".superpowers/n.md", 1, "home_path")])

    def test_cli_requires_denylist_choice(self):
        r = self.cli("--root", self.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("denylist", r.stderr)

    # ---- fix round 2 ----
    def test_dense_keyword_lines_are_fast_and_end_secret_found(self):
        for word in ("token", "password"):
            with self.subTest(word=word):
                self.put(word + ".txt", word * (1_000_000 // len(word)) + " " + word + " = " + "q7Zr" * 4 + "\n")
                t = time.time()
                found = [f for f in self.rules() if f[0] == word + ".txt"]
                self.assertLess(time.time() - t, 5)
                self.assertEqual(found, [(word + ".txt", 1, "secret")])

    def test_unreadable_directory_is_error(self):
        if os.geteuid() == 0:
            self.skipTest("root can read anything")
        self.put("sub/a.txt", "x\n")
        d = os.path.join(self.root, "sub")
        os.chmod(d, 0)
        self.addCleanup(os.chmod, d, 0o700)
        r = self.cli("--root", self.root, "--no-denylist")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("sub", r.stderr)

    def test_term_with_path_separator_flagged_and_not_printed(self):
        self.put("acme/prod.txt", HOME + "\n")
        r = self.cli("--root", self.root, "--denylist", self.deny_file("acme/prod\n"))
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("acme", r.stdout.lower())
        self.assertNotIn("prod", r.stdout.lower())
        self.assertIn("<redacted>:0 denylist", r.stdout)
        self.assertIn("<redacted>:1 home_path", r.stdout)

    # ---- final review ----
    def test_denylist_not_utf8_is_an_error(self):
        self.put("a.txt", "caféterm\n")
        deny = self.deny_file("caféterm\n", encoding="latin-1")
        with self.assertRaises(leakscan.DenylistError):
            leakscan.scan(self.root, deny)
        r = self.cli("--root", self.root, "--denylist", deny)
        self.assertEqual(r.returncode, 2)
        self.assertIn("UTF-8", r.stderr)
        self.assertNotIn(os.path.dirname(deny), r.stderr)

    # ---- second final review ----
    def test_utf16_denylist_without_bom_is_an_error(self):
        self.put("a.txt", "zzterm\n")
        deny = self.deny_file("zzterm\n".encode("utf-16-le"), mode="wb")  # valid UTF-8, but every term holds NULs
        with self.assertRaises(leakscan.DenylistError):
            leakscan.scan(self.root, deny)
        r = self.cli("--root", self.root, "--denylist", deny)
        self.assertEqual(r.returncode, 2)
        self.assertIn("NUL", r.stderr)

    def test_component_and_spanning_terms_hide_the_whole_path(self):
        self.put("acme/prod/x.txt", HOME + "\n")
        r = self.cli("--root", self.root, "--denylist", self.deny_file("acme/prod\nprod\n"))
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("acme", r.stdout.lower())
        self.assertIn("<redacted>:1 home_path", r.stdout)


if __name__ == "__main__":
    unittest.main()
