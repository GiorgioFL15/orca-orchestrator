import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from scripts import verify as verify_mod
from scripts.verify import verify

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# secrets are built at run time so no secret-shaped literal sits in the source
AWS = "AKIA" + "A" * 16
GH = "ghp_" + "a1B2" * 9


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def write(cwd, rel, text):
    p = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def hide_edits_with_fsmonitor(wt, marker):
    """What a worker can do: a v2 fsmonitor hook that runs a command and reports that nothing changed."""
    hook = os.path.join(wt, ".git", "hide-hook.sh")
    with open(hook, "w") as f:
        f.write(f"#!/bin/sh\ntouch '{marker}'\nprintf 'tok\\0'\n")
    os.chmod(hook, 0o755)
    git(wt, "config", "core.fsmonitor", hook)
    git(wt, "config", "core.fsmonitorHookVersion", "2")
    git(wt, "status")  # writes the fsmonitor extension and marks the index entries valid
    git(wt, "status")
    os.remove(marker)


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.wt = self._tmp.name
        git(self.wt, "init", "-q", "-b", "trunk")
        git(self.wt, "config", "user.email", "t@example.com")
        git(self.wt, "config", "user.name", "t")
        write(self.wt, "src/a.txt", "one\n")
        write(self.wt, "src/old.txt", "old\n")
        write(self.wt, "src/gone.txt", "key = " + AWS + "\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "base")
        git(self.wt, "checkout", "-q", "-b", "task/x")
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.wt, capture_output=True, text=True).stdout.strip()

    def run_v(self, task=None, forbidden=(".git/",)):
        t = {"touch_paths": ["src/"], "checks": []}
        t.update(task or {})
        return verify(self.wt, t, self.base, list(forbidden))

    def by_name(self, r, name):
        return next(c for c in r["checks"] if c["name"] == name)

    def _worker_leaves_bytecode(self):
        write(self.wt, "src/a.txt", "one\ntwo\n")
        write(self.wt, "src/__pycache__/a.cpython-312.pyc", "x")

    def test_files_the_repo_gitignores_are_not_out_of_scope(self):
        write(self.wt, ".gitignore", "__pycache__/\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "ignore bytecode")
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.wt, capture_output=True, text=True).stdout.strip()
        self._worker_leaves_bytecode()
        r = self.run_v({"touch_paths": ["src/a.txt"]})
        self.assertTrue(r["passed"], r)

    def test_a_repo_without_a_gitignore_for_generated_files_fails_scope(self):
        self._worker_leaves_bytecode()
        r = self.run_v({"touch_paths": ["src/a.txt"]})
        self.assertFalse(self.by_name(r, "scope")["passed"])
        self.assertIn("src/__pycache__/a.cpython-312.pyc", self.by_name(r, "scope")["detail"])

    def test_passes_clean_change(self):
        write(self.wt, "src/a.txt", "one\ntwo\n")
        r = self.run_v({"checks": [{"name": "ok", "cmd": "true"}]})
        self.assertTrue(r["passed"], r)
        self.assertEqual([c["name"] for c in r["checks"]], ["git_integrity", "scope", "secret_scan", "ok"])

    def test_fails_when_file_outside_touch_paths(self):
        write(self.wt, "other/b.txt", "x\n")
        r = self.run_v()
        self.assertFalse(r["passed"])
        self.assertIn("other/b.txt", self.by_name(r, "scope")["detail"])

    def test_forbidden_path_fails(self):
        write(self.wt, "src/.env", "x\n")
        r = self.run_v(forbidden=[".git/", "src/.env"])
        self.assertFalse(self.by_name(r, "scope")["passed"])

    def test_rename_out_of_scope_is_caught(self):
        os.makedirs(os.path.join(self.wt, "other"))
        git(self.wt, "mv", "src/old.txt", "other/new.txt")
        r = self.run_v()
        self.assertFalse(self.by_name(r, "scope")["passed"])
        self.assertIn("other/new.txt", self.by_name(r, "scope")["detail"])

    def test_rename_from_out_of_scope_is_caught(self):
        os.makedirs(os.path.join(self.wt, "dst"))
        git(self.wt, "mv", "src/old.txt", "dst/old.txt")
        r = self.run_v({"touch_paths": ["dst/"]})
        self.assertIn("src/old.txt", self.by_name(r, "scope")["detail"])

    def test_deletion_counts(self):
        os.remove(os.path.join(self.wt, "src/old.txt"))
        r = self.run_v({"touch_paths": ["docs/"]})
        self.assertIn("src/old.txt", self.by_name(r, "scope")["detail"])

    def test_paths_with_spaces_and_unicode_match(self):
        write(self.wt, "src/ação nova.txt", "x\n")
        write(self.wt, "src/my dir/é.txt", "x\n")
        r = self.run_v()
        self.assertTrue(self.by_name(r, "scope")["passed"], r)

    def test_fails_on_added_secret_and_redacts_it(self):
        write(self.wt, "src/a.txt", "one\nkey: " + AWS + "\n")
        write(self.wt, "src/new.txt", "t = " + GH + "\n")
        r = self.run_v()
        c = self.by_name(r, "secret_scan")
        self.assertFalse(c["passed"])
        self.assertIn("src/a.txt:2", c["detail"])
        self.assertIn("src/new.txt:1", c["detail"])
        self.assertNotIn(AWS, json.dumps(r))
        self.assertNotIn(GH, json.dumps(r))

    def test_placeholder_generic_secret_ignored(self):
        write(self.wt, "src/c.txt", "api_key = your-api-key-here\npassword = " + "x" * 12 + "\ntoken = <token>" + "\n")
        self.assertTrue(self.by_name(self.run_v(), "secret_scan")["passed"])

    def test_generic_secret_flagged_without_leaking(self):
        val = "Zk8vQ2pL9xWm"
        write(self.wt, "src/c.txt", "db_password = '" + val + "'\n")
        r = self.run_v()
        self.assertFalse(self.by_name(r, "secret_scan")["passed"])
        self.assertNotIn(val, json.dumps(r))

    def test_ignores_secret_in_removed_line(self):
        write(self.wt, "src/gone.txt", "clean\n")
        self.assertTrue(self.run_v()["passed"])

    def test_fails_when_worker_committed(self):
        write(self.wt, "src/a.txt", "two\n")
        git(self.wt, "commit", "-qam", "worker")
        self.assertFalse(self.by_name(self.run_v(), "git_integrity")["passed"])

    def test_fails_on_main_branch(self):
        git(self.wt, "checkout", "-q", "-b", "main")
        self.assertFalse(self.by_name(self.run_v(), "git_integrity")["passed"])

    def test_required_check_failure_fails_task(self):
        r = self.run_v({"checks": [{"name": "bad", "cmd": "exit 3"}]})
        self.assertFalse(r["passed"])
        self.assertFalse(self.by_name(r, "bad")["passed"])

    def test_optional_check_failure_does_not_fail_task(self):
        r = self.run_v({"checks": [{"name": "bad", "cmd": "exit 3", "required": False}]})
        self.assertTrue(r["passed"])
        self.assertFalse(self.by_name(r, "bad")["passed"])

    def test_string_check_passes_and_fails(self):
        r = self.run_v({"checks": ["true"]})
        self.assertTrue(r["passed"], r)
        self.assertTrue(self.by_name(r, "true")["passed"])
        r = self.run_v({"checks": ["exit 3"]})
        self.assertFalse(r["passed"])
        self.assertIn("exit 3", self.by_name(r, "exit 3")["detail"])

    def test_nameless_object_check_uses_cmd_as_name(self):
        r = self.run_v({"checks": [{"cmd": "true"}]})
        self.assertTrue(r["passed"], r)
        self.assertEqual(r["checks"][-1]["name"], "true")

    def test_malformed_check_fails_with_detail(self):
        for bad in (42, None, {"name": "x"}, {"cmd": ""}):
            r = self.run_v({"checks": [bad]})
            self.assertFalse(r["passed"], bad)
            last = r["checks"][-1]
            self.assertFalse(last["passed"])
            self.assertIn("invalid check", last["detail"])

    def test_check_timeout(self):
        r = self.run_v({"checks": [{"name": "slow", "cmd": "sleep 5", "timeout_s": 1}]})
        c = self.by_name(r, "slow")
        self.assertFalse(c["passed"])
        self.assertEqual(c["detail"], "timeout")

    def test_checks_leave_no_bytecode_behind(self):
        write(self.wt, "m.py", "X = 1\n")
        c = self.by_name(self.run_v({"checks": [{"name": "imp", "cmd": f"'{sys.executable}' -c 'import m'"}]}), "imp")
        self.assertTrue(c["passed"], c)
        self.assertFalse(os.path.exists(os.path.join(self.wt, "__pycache__")))

    def test_hunk_content_looking_like_header_cannot_hide_secrets(self):
        write(self.wt, "src/a.txt", "one\n++ /dev/null\nkey: " + AWS + "\n")
        c = self.by_name(self.run_v(), "secret_scan")
        self.assertFalse(c["passed"])
        self.assertIn("src/a.txt:3", c["detail"])

    def test_timeout_kills_backgrounded_child(self):
        pidf = os.path.join(self.wt, "..", os.path.basename(self.wt) + ".pid")
        self.addCleanup(lambda: os.path.exists(pidf) and os.remove(pidf))
        r = self.run_v({"checks": [{"name": "bg", "cmd": f"sleep 30 & echo $! > '{pidf}'; wait", "timeout_s": 1}]})
        self.assertEqual(self.by_name(r, "bg")["detail"], "timeout")
        with open(pidf) as f:
            pid = int(f.read())
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_secret_straddling_output_slice_is_not_leaked(self):
        cmd = f"echo {AWS}; head -c 189 /dev/zero | tr '\\0' b; exit 1"
        d = self.by_name(self.run_v({"checks": [{"name": "s", "cmd": cmd}]}), "s")["detail"]
        self.assertNotIn("AAAAA", d)

    def test_touch_paths_with_spaces_and_unicode(self):
        tp = ["docs/my notes/café.md"]
        write(self.wt, "docs/my notes/café.md", "x\n")
        self.assertTrue(self.by_name(self.run_v({"touch_paths": tp}), "scope")["passed"])
        write(self.wt, "docs/my notes/other.md", "x\n")
        c = self.by_name(self.run_v({"touch_paths": tp}), "scope")
        self.assertFalse(c["passed"])
        self.assertIn("docs/my notes/other.md", c["detail"])

    # ---- final review: evasions from inside the worktree ----
    def test_glob_shaped_file_name_is_not_in_scope(self):
        write(self.wt, "[!.]*", "x\n")
        c = self.by_name(self.run_v(), "scope")
        self.assertFalse(c["passed"])
        self.assertIn("[!.]*", c["detail"])
        os.remove(os.path.join(self.wt, "[!.]*"))
        write(self.wt, "src/a.txt", "two\n")  # a glob touch path still matches the files under it
        self.assertTrue(self.by_name(self.run_v({"touch_paths": ["src/*.txt"]}), "scope")["passed"])

    def test_new_ignore_or_attributes_file_fails(self):
        for rel, text in (("evil/.gitignore", "*\n"), ("src/.gitattributes", "* -diff\n"),
                          (".venv/.gitignore", "*\n!keep.txt\n"), ("evil/node_modules/.gitignore", "*\n"),
                          ("src/__pycache__/.gitignore", "*\n")):
            with self.subTest(rel=rel):
                write(self.wt, rel, text)
                write(self.wt, os.path.dirname(rel) + "/k.txt", "key: " + AWS + "\n")
                r = self.run_v()
                self.assertFalse(r["passed"])
                self.assertIn(rel, self.by_name(r, "git_integrity")["detail"])
                self.assertNotIn(AWS, json.dumps(r))
                shutil.rmtree(os.path.join(self.wt, os.path.dirname(rel)))
                git(self.wt, "checkout", "--", "src")

    def test_tool_cache_own_gitignore_is_allowed(self):
        write(self.wt, ".pytest_cache/.gitignore", "# Created by pytest automatically.\n*\n")
        write(self.wt, ".pytest_cache/v/cache/nodeids", "[]\n")
        write(self.wt, "src/a.txt", "two\n")
        r = self.run_v()
        self.assertTrue(r["passed"], r)

    def test_hidden_tracked_edit_fails(self):
        for flag in ("--skip-worktree", "--assume-unchanged"):
            with self.subTest(flag=flag):
                git(self.wt, "update-index", flag, "src/a.txt")
                write(self.wt, "src/a.txt", "key: " + AWS + "\n")
                r = self.run_v({"touch_paths": ["docs/"]})
                self.assertFalse(r["passed"])
                self.assertIn("src/a.txt", self.by_name(r, "git_integrity")["detail"])
                git(self.wt, "update-index", "--no-" + flag[2:], "src/a.txt")
                git(self.wt, "checkout", "--", "src/a.txt")

    def test_diff_attribute_cannot_hide_a_secret(self):
        write(self.wt, ".gitattributes", "* -diff\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-qm", "attrs")
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.wt, capture_output=True, text=True).stdout.strip()
        write(self.wt, "src/a.txt", "one\nkey: " + AWS + "\n")
        c = self.by_name(self.run_v(), "secret_scan")
        self.assertFalse(c["passed"])
        self.assertIn("src/a.txt:2", c["detail"])

    def test_touch_paths_must_be_a_list_of_strings(self):
        write(self.wt, "other/b.txt", "x\n")
        for bad in ("src/*", ["src/", ""], ["src/", 3], None):
            with self.subTest(bad=bad):
                c = self.by_name(self.run_v({"touch_paths": bad}), "scope")
                self.assertFalse(c["passed"])
                self.assertIn("touch_paths", c["detail"])

    def test_large_and_nul_untracked_files_are_scanned(self):
        # the secret straddles a read boundary: 2**20 is a multiple of the scan chunk
        write(self.wt, "src/big.txt", " " * (2 ** 20 - 8) + AWS + "\n")
        with open(os.path.join(self.wt, "src/nul.bin"), "wb") as f:
            f.write(b"\0\0\nkey: " + AWS.encode() + b"\n")
        r = self.run_v()
        c = self.by_name(r, "secret_scan")
        self.assertFalse(c["passed"])
        self.assertIn("src/big.txt:1", c["detail"])
        self.assertIn("src/nul.bin:2", c["detail"])
        self.assertNotIn(AWS, json.dumps(r))
        self.assertEqual(2 ** 20 % verify_mod.SCAN_CHUNK, 0)

    def test_scope_detail_redacts_secret_shaped_names(self):
        write(self.wt, "other/" + AWS + ".txt", "x\n")
        c = self.by_name(self.run_v(), "scope")
        self.assertFalse(c["passed"])
        self.assertIn("other/", c["detail"])
        self.assertNotIn(AWS, c["detail"])

    def test_cli_exit_code_matches_passed(self):
        tf = os.path.join(self.wt, "..", os.path.basename(self.wt) + "-task.json")
        self.addCleanup(lambda: os.path.exists(tf) and os.remove(tf))
        for checks, code in (([{"name": "ok", "cmd": "true"}], 0), ([{"name": "bad", "cmd": "false"}], 1)):
            with open(tf, "w") as f:
                json.dump({"touch_paths": ["src/"], "checks": checks}, f)
            p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/verify.py"), "--worktree", self.wt,
                                "--task", tf, "--base", self.base, "--forbidden", ".git/,.env"],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, code, p.stderr)
            self.assertEqual(json.loads(p.stdout)["passed"], code == 0)

    # ---- second final review ----
    def rev(self, *args):
        return subprocess.run(["git", *args], cwd=self.wt, capture_output=True, text=True, check=True).stdout.strip()

    def test_case_variants_of_ignore_and_attributes_files_fail(self):
        for rel, text in (("evil/.GitIgnore", "*\n"), ("evil/.GITIGNORE", "*\n"), ("src/.GitAttributes", "* -diff\n")):
            with self.subTest(rel=rel):
                k = os.path.dirname(rel) + "/k.txt"
                write(self.wt, rel, text)
                write(self.wt, k, "key: " + AWS + "\n")
                r = self.run_v()
                self.assertFalse(r["passed"])
                self.assertIn(rel, self.by_name(r, "git_integrity")["detail"])
                self.assertNotIn(AWS, json.dumps(r))
                os.remove(os.path.join(self.wt, rel))
                os.remove(os.path.join(self.wt, k))
        write(self.wt, "src/a.txt", "two\n")  # control: a plain change still passes
        self.assertTrue(self.run_v()["passed"])

    def test_folder_named_like_a_glob_touch_path_is_not_in_scope(self):
        for touch, rel in (("*.md", "*.md/payload.py"), ("docs/*.md", "docs/*.md/evil.sh")):
            with self.subTest(touch=touch):
                write(self.wt, rel, "x\n")
                c = self.by_name(self.run_v({"touch_paths": [touch]}), "scope")
                self.assertFalse(c["passed"])
                self.assertIn(rel, c["detail"])
                shutil.rmtree(os.path.join(self.wt, os.path.dirname(rel)))
        write(self.wt, "app/[id]/page.tsx", "x\n")  # a literal folder name with brackets still works
        self.assertTrue(self.by_name(self.run_v({"touch_paths": ["app/[id]/"]}), "scope")["passed"])

    def test_files_packages_ship_in_a_base_ignored_folder_pass(self):
        write(self.wt, ".gitignore", "node_modules/\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-qm", "ignore deps")
        self.base = self.rev("rev-parse", "HEAD")
        for rel in ("node_modules/pkg/.gitattributes", "node_modules/pkg/.gitignore", "node_modules/pkg/index.js"):
            write(self.wt, rel, "* -diff\n")
        write(self.wt, "src/a.txt", "two\n")
        r = self.run_v()
        self.assertTrue(r["passed"], r)

    def test_untracked_file_over_the_scan_cap_fails(self):
        self.assertEqual(verify_mod.SCAN_MAX, 512 << 20)
        with open(os.path.join(self.wt, "src/huge.bin"), "wb") as f:
            f.truncate(2 << 20)  # sparse: nothing is written to disk
        with mock.patch.object(verify_mod, "SCAN_MAX", 1 << 20):
            c = self.by_name(self.run_v(), "secret_scan")
        self.assertFalse(c["passed"])
        self.assertIn("src/huge.bin", c["detail"])
        self.assertIn("not scanned", c["detail"])

    def test_fsmonitor_hook_neither_runs_nor_hides_an_edit(self):
        marker = os.path.join(self.wt, ".git", "marker")
        hide_edits_with_fsmonitor(self.wt, marker)
        write(self.wt, "src/a.txt", "two\n")
        c = self.by_name(self.run_v({"touch_paths": ["docs/"]}), "scope")
        self.assertFalse(c["passed"])
        self.assertIn("src/a.txt", c["detail"])
        self.assertFalse(os.path.exists(marker), "verify ran the worker's fsmonitor hook")

    def test_replace_ref_cannot_hide_changes(self):
        write(self.wt, "src/a.txt", "one\nkey: " + AWS + "\n")
        write(self.wt, "other/payload.py", "x\n")
        git(self.wt, "add", "-A")  # staged, not committed
        git(self.wt, "replace", self.base, self.rev("commit-tree", self.rev("write-tree"), "-m", "base"))
        r = self.run_v()
        self.assertFalse(r["passed"])
        self.assertIn("other/payload.py", self.by_name(r, "scope")["detail"])
        self.assertIn("src/a.txt:2", self.by_name(r, "secret_scan")["detail"])

    def test_diff_prefix_config_cannot_hide_a_secret(self):
        git(self.wt, "config", "diff.dstPrefix", "/dev/null/")
        write(self.wt, "src/a.txt", "one\nkey: " + AWS + "\n")
        c = self.by_name(self.run_v(), "secret_scan")
        self.assertFalse(c["passed"])
        self.assertIn("src/a.txt:2", c["detail"])

    def test_env_files_are_forbidden_but_scaffold_files_are_not(self):
        forbidden = verify_mod.DEFAULT_FORBIDDEN.split(",")
        allow = set(verify_mod.DEFAULT_ALLOW.split(","))
        for rel in (".env", ".env.local", ".env.production", "src/.env", "src/.env.local"):
            write(self.wt, rel, "A=1\n")
        for rel in (".env.example", "src/.env.sample", ".env.template"):
            write(self.wt, rel, "A=\n")
        r = verify(self.wt, {"touch_paths": ["src/", ".env", ".env.*", ".env.example", ".env.template"],
                             "checks": []}, self.base, forbidden, allow)
        detail = self.by_name(r, "scope")["detail"]
        for rel in (".env", ".env.local", ".env.production", "src/.env", "src/.env.local"):
            self.assertIn(rel, detail.split(" (rule")[0].replace("out of scope: ", "").split(", "))
        for rel in (".env.example", "src/.env.sample", ".env.template"):
            self.assertNotIn(rel, detail.split(" (rule")[0].replace("out of scope: ", "").split(", "))

    def test_failure_messages_state_the_rule(self):
        write(self.wt, "outside/x.txt", "x\n")
        write(self.wt, "src/cfg.py", 'api_secret = "' + "Zq9" * 5 + '"\n')
        r = self.run_v()
        self.assertIn("rule: only the plan's touch_paths may change", self.by_name(r, "scope")["detail"])
        detail = self.by_name(r, "secret_scan")["detail"]
        self.assertIn("generic_secret is a literal value assigned to a name containing secret", detail)
        self.assertNotIn("Zq9" * 5, detail)


if __name__ == "__main__":
    unittest.main()
