"""Bot mode: closing an accepted task, the panel file, and the fixes found in the first bot runs."""
import json
import os
import subprocess
import tempfile
import unittest

from scripts import close_task, ledger, panel, retry

PLAN = {"id": "p", "title": "Plan", "tasks": [
    {"id": "A", "title": "a", "deps": [], "change": "do a", "acceptance": "a works", "touch_paths": ["a/"],
     "checks": ["true"]},
    {"id": "B", "title": "b", "deps": ["A"]}, {"id": "C", "title": "c", "deps": ["B"]},
    {"id": "D", "title": "d", "deps": []}]}


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


class LedgerRefusalTest(unittest.TestCase):
    def test_attempt_end_without_executor_or_outcome_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "l.jsonl")
            for ev in ({"task": "A", "event": "attempt_end", "outcome": "qa_failed"},
                       {"task": "A", "event": "attempt_end", "executor": "x"}):
                with self.assertRaises(ValueError):
                    ledger.add(p, ev)
            self.assertEqual(ledger.read(p), [])


class FreshBriefTest(unittest.TestCase):
    def test_fresh_brief_carries_the_whole_task_before_the_findings(self):
        v = {"checks": [{"name": "scope", "passed": False, "detail": "out of scope: x"}]}
        t = PLAN["tasks"][0]
        fresh = retry.brief(t, v, 2, fresh=True)
        for text in ("do a", "a works", "a/", "true"):
            self.assertIn(text, fresh)
        self.assertLess(fresh.index("do a"), fresh.index("out of scope: x"))
        self.assertNotIn("do a", retry.brief(t, v, 2))


class PanelTest(unittest.TestCase):
    def test_status_waves_notes_and_atomic_write(self):
        st = {"accepted": ["A"], "active": ["B"], "review_pending": [], "paused": ["D"]}
        out = panel.build(PLAN, st, {"A": "ok"})
        self.assertEqual([(t["id"], t["status"], t["wave"]) for t in out["tasks"]],
                         [("A", "done", "1"), ("B", "running", "2"), ("C", "pending", "3"), ("D", "attention", "1")])
        self.assertEqual(out["tasks"][0]["note"], "ok")
        with tempfile.TemporaryDirectory() as d:
            dst = os.path.join(d, "panel.json")
            panel.write_atomic(dst, out)
            self.assertEqual(json.loads(open(dst).read())["key"], "p")
            self.assertEqual(os.listdir(d), ["panel.json"])


class CloseTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.repo = os.path.join(self.tmpdir.name, "repo")
        os.mkdir(self.repo)
        git(self.repo, "init", "-q", "-b", "trunk")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "init")
        git(self.repo, "branch", "integ")
        self.wt = os.path.join(self.tmpdir.name, "wt")
        git(self.repo, "worktree", "add", "-q", "-b", "t1", self.wt, "integ")
        with open(os.path.join(self.wt, "one.txt"), "w") as f:
            f.write("1\n")
        self.ledger = os.path.join(self.tmpdir.name, "l.jsonl")
        self.calls = []

    def run_orca(self):
        def run(args):
            self.calls.append(args[1] if args[0] == "orchestration" else args[0])
            return 0
        return run

    def close(self, run, dispatches=("d1", "d2")):
        return close_task.close(self.ledger, "A", self.wt, "integ", "A: accepted", list(dispatches), run=run)

    def test_refuses_a_task_the_ledger_does_not_call_accepted(self):
        ledger.add(self.ledger, {"task": "A", "event": "started", "executor": "x"})
        r = self.close(self.run_orca())
        self.assertFalse(r["ok"])
        self.assertEqual(self.calls, [])
        self.assertTrue(os.path.isdir(self.wt))
        self.assertEqual(git(self.repo, "rev-parse", "integ"),
                         git(self.repo, "rev-parse", "trunk"))

    def test_integrates_then_ends_every_dispatch_then_removes_the_worktree(self):
        ledger.add(self.ledger, {"task": "A", "event": "accepted"})
        r = self.close(self.run_orca())
        self.assertTrue(r["ok"], r)
        self.assertEqual(git(self.repo, "show", "integ:one.txt"), "1")
        self.assertEqual(self.calls, ["worker-release", "worker-release", "worktree"])

    def test_an_open_dispatch_is_stopped_before_the_worktree_goes(self):
        ledger.add(self.ledger, {"task": "A", "event": "accepted"})
        results = iter([1, 0, 0, 0])  # first release refused, stop ok, release ok, worktree ok
        self.calls = []
        r = close_task.close(self.ledger, "A", self.wt, "integ", "m", ["d1"],
                             run=lambda a: (self.calls.append(a[1] if a[0] == "orchestration" else a[0]), next(results))[1])
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.calls, ["worker-release", "worker-stop", "worker-release", "worktree"])

    def test_a_worker_that_cannot_be_ended_keeps_the_worktree(self):
        ledger.add(self.ledger, {"task": "A", "event": "accepted"})
        r = close_task.close(self.ledger, "A", self.wt, "integ", "m", ["d1"], run=lambda a: 1)
        self.assertFalse(r["ok"])
        self.assertNotIn("worktree", r["step"])

    def test_failed_integration_removes_nothing(self):
        ledger.add(self.ledger, {"task": "A", "event": "accepted"})
        os.remove(os.path.join(self.wt, "one.txt"))  # nothing to commit: integrate refuses
        r = self.close(self.run_orca())
        self.assertFalse(r["ok"])
        self.assertEqual(self.calls, [])
        self.assertTrue(os.path.isdir(self.wt))


if __name__ == "__main__":
    unittest.main()
