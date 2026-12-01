"""Retry safeguards, exclusive and active tasks, status, integrate, queued workers, new plan fields."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from scripts import integrate, monitor, retry, status
from scripts.pick import ready_tasks
from scripts.schema import validate_plan

T0 = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)


def task(tid, paths, deps=(), **kw):
    return {"id": tid, "title": tid, "deps": list(deps), "touch_paths": paths, "checks": ["true"], **kw}


class ReadyTest(unittest.TestCase):
    PLAN = {"tasks": [task("A", ["a/"]), task("X", ["x/"], exclusive=True), task("B", ["b/"])]}

    def test_an_active_task_is_never_started_again(self):  # e.g. accepted by QA, waiting for its review
        self.assertEqual(ready_tasks({"tasks": [task("A", ["a/"])]}, set(), [], ["A"]), [])

    def test_active_task_keeps_its_paths_busy(self):
        plan = {"tasks": [task("A", ["s/"]), task("B", ["s/x.py"])]}
        self.assertEqual(ready_tasks(plan, set(), [], ["A"]), [])

    def test_exclusive_waits_until_alone_and_holds_back_the_rest(self):
        self.assertEqual(ready_tasks(self.PLAN, set(), []), ["A"])          # X drains: B does not start
        self.assertEqual(ready_tasks(self.PLAN, set(), [], ["A"]), [])
        self.assertEqual(ready_tasks(self.PLAN, {"A"}, []), ["X"])
        self.assertEqual(ready_tasks(self.PLAN, {"A", "X"}, [], ["B"]), [])

    def test_nothing_starts_beside_a_running_exclusive_task(self):
        self.assertEqual(ready_tasks(self.PLAN, {"A"}, [], ["X"]), [])

    def test_validation_of_the_new_fields(self):
        base = {"id": "p", "title": "p", "tasks": [{**task("A", ["a/"]), "change": "c", "acceptance": "a",
                "complexity": "low", "risk": "low", "executor_hint": None}]}
        self.assertEqual(validate_plan(base), [])
        bad = json.loads(json.dumps(base))
        bad["max_attempts"], bad["forbidden_resources"], bad["tasks"][0]["exclusive"] = 0, "db", "yes"
        errs = validate_plan(bad)
        self.assertEqual(len(errs), 3, errs)


def attempt(executor, outcome="qa_failed", detail="out of scope: a (rule)", name="scope"):
    return {"executor": executor, "outcome": outcome,
            "verdict": {"passed": False, "checks": [{"name": name, "passed": False, "detail": detail}]}}


class RetryTest(unittest.TestCase):
    def test_same_failure_twice_wears_the_executor_out_at_once(self):
        d = retry.decide([attempt("claude:haiku", detail="exit 1: line 7"),
                          attempt("claude:haiku", detail="exit 1: line 9")])
        self.assertEqual(d["failures"].split(",").count("claude:haiku"), 2)

    def test_a_different_failure_does_not(self):
        d = retry.decide([attempt("claude:haiku", name="scope"), attempt("claude:haiku", name="tests")])
        self.assertEqual(d["failures"], "claude:haiku,claude:haiku")  # two real failures, not extra ones
        d = retry.decide([attempt("claude:haiku", name="scope")])
        self.assertEqual(d["failures"], "claude:haiku")

    def test_the_same_failure_alerts_at_three_and_pauses_at_four(self):
        d = retry.decide([attempt("claude:haiku")] * 3)
        self.assertFalse(d["pause"])
        self.assertIn("same failure 3 times", d["alert"])
        self.assertTrue(retry.decide([attempt("claude:haiku")] * 5)["pause"])

    def test_workers_that_keep_dying_pause_the_task(self):
        dead = {"executor": "cursor:composer", "outcome": "exited"}
        self.assertFalse(retry.decide([dead, dead])["pause"])
        d = retry.decide([dead, dead, dead])
        self.assertTrue(d["pause"])
        self.assertIn("exited without reporting", d["reason"])
        self.assertFalse(retry.decide([dead, dead, attempt("cursor:composer"), dead])["pause"])  # streak broken

    def test_usage_limit_is_not_an_attempt(self):
        d = retry.decide([{"executor": "claude:haiku", "outcome": "limit"}])
        self.assertEqual((d["failures"], d["attempt"]), ("", 1))

    def test_last_resort_limit_is_off_unless_the_plan_sets_it(self):
        many = [attempt("claude:haiku", name=f"c{i}") for i in range(30)]
        self.assertFalse(retry.decide(many)["pause"])
        self.assertTrue(retry.decide(many, max_attempts=30)["pause"])

    def test_same_failure_four_times_pauses_for_triage(self):
        same = [attempt("claude:haiku", detail="exit 1: line 7")] * 3
        self.assertFalse(retry.decide(same)["pause"])
        d = retry.decide(same + [attempt("claude:sonnet", detail="exit 1: line 9")])
        self.assertTrue(d["pause"])
        self.assertIn("needs triage", d["reason"])
        self.assertEqual(d["triage"], "operator")

    def test_a_changing_failure_never_pauses_and_goes_back_to_develop(self):
        many = [attempt("claude:haiku", detail=f"exit 1: {'x' * i}", name=f"c{i}") for i in range(12)]
        d = retry.decide(many)
        self.assertEqual((d["pause"], d["triage"]), (False, "develop"))

    def test_only_generated_files_out_of_scope_is_the_coordinators(self):
        gen = attempt("claude:haiku", detail="out of scope: a/__pycache__/x.pyc, .DS_Store (rule)")
        self.assertEqual(retry.decide([gen])["triage"], "coordinator")
        mixed = attempt("claude:haiku", detail="out of scope: a/__pycache__/x.pyc, b.py (rule)")
        self.assertEqual(retry.decide([mixed])["triage"], "develop")
        self.assertEqual(retry.decide([attempt("x", detail="exit 1", name="lint")])["triage"], "develop")

    def test_brief_ends_with_the_generated_files_line(self):
        plan_task = {"id": "T-1", "change": "c", "acceptance": "a", "touch_paths": ["src/"], "checks": ["true"]}
        for fresh in (False, True):
            last = retry.brief(plan_task, attempt("x")["verdict"], 2, [], fresh).splitlines()[-1]
            self.assertIn("-B", last)
            self.assertIn("__pycache__", last)

    def test_brief_names_what_failed_and_the_commands_to_run(self):
        t = task("T-1", ["src/"], checks=["python3 -m unittest", {"cmd": "ruff check", "name": "lint"}])
        text = retry.brief(t, attempt("x")["verdict"], 2, ["a local test database"])
        for want in ("Attempt 2", "- scope: out of scope: a (rule)", "  python3 -m unittest", "  ruff check",
                     "Change only: src/", "Do not touch: a local test database"):
            self.assertIn(want, text)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.json")
            with open(path, "w") as f:
                json.dump([attempt("claude:haiku")], f)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(retry.main(["next", "--attempts", path]), 0)
            self.assertEqual(json.loads(out.getvalue())["attempt"], 2)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(retry.main(["next", "--attempts", os.path.join(d, "none")]), 2)


class QueuedAndStatusTest(unittest.TestCase):
    PLAN = {"id": "p", "title": "p", "tasks": [task("A", ["a/"]), task("B", ["b/"]), task("C", ["c/"], deps=["A"]),
                                               task("D", ["d/"]), task("E", ["e/"])]}

    def test_a_queued_worker_waits_for_capacity_and_is_not_stuck(self):
        state, now = {}, T0
        for _ in range(6):
            now += timedelta(minutes=5)
            acts, state, _ = monitor.tick(self.PLAN, [{"task": "A", "state": "queued"}], state, now)
            self.assertEqual((acts[0]["verdict"], acts[0]["action"]), ("waiting_capacity", "none"))

    def test_status_columns(self):
        snap = [{"task": "B", "state": "running", "executor": "claude:haiku", "output": "x"},
                {"task": "D", "state": "running", "executor": "cursor:composer", "output": "y"},
                {"task": "E", "state": "queued"}]
        state = {"B": {"changed_at": (T0 - timedelta(minutes=12)).isoformat()}, "D": {"verdict": "stuck"}}
        cols = status.stages(self.PLAN, {"A"}, set(), snap, state, T0)
        self.assertEqual(cols["done"], ["A  A"])
        self.assertEqual(cols["in progress"], ["B  B: claude:haiku, silent for 12 min",
                                                "E  E: queued, waiting for machine capacity"])
        self.assertEqual(cols["attention"], ["D  D: stuck (cursor:composer)"])
        self.assertEqual(cols["not started"], ["C  C: ready"])
        self.assertEqual(status.stages(self.PLAN, set(), set(), [], {}, T0, {"C"})["waiting on operator"], ["C  C"])
        self.assertIn("accepted by QA, waiting for its review",
                      status.stages(self.PLAN, set(), {"A"}, [], {}, T0)["in progress"][0])

    def test_changed_at_is_recorded_when_output_changes(self):
        _, state, _ = monitor.tick(self.PLAN, [{"task": "B", "state": "running", "output": "one"}], {}, T0)
        self.assertEqual(state["B"]["changed_at"], T0.isoformat())
        later = T0 + timedelta(minutes=5)
        _, state, _ = monitor.tick(self.PLAN, [{"task": "B", "state": "running", "output": "one"}], state, later)
        self.assertEqual(state["B"]["changed_at"], T0.isoformat())  # unchanged output keeps the old time


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class IntegrateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = os.path.join(tmp.name, "repo")
        os.mkdir(self.repo)
        git(self.repo, "init", "-q", "-b", "trunk")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        self.write(self.repo, "shared.txt", "base\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "branch", "integ")
        self.tmp = tmp.name

    def write(self, root, rel, text):
        with open(os.path.join(root, rel), "w") as f:
            f.write(text)

    def worktree(self, name):
        wt = os.path.join(self.tmp, name)
        git(self.repo, "worktree", "add", "-q", "-b", name, wt, "integ")
        return wt

    def test_commits_and_advances_the_branch_even_with_a_failing_hook(self):
        hook = os.path.join(self.repo, ".git", "hooks", "pre-commit")
        with open(hook, "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        wt = self.worktree("t1")
        self.write(wt, "one.txt", "1\n")
        r = integrate.integrate(wt, "integ", "task one")
        self.assertTrue(r["ok"], r)
        self.assertEqual(git(self.repo, "rev-parse", "integ"), r["commit"])
        self.assertEqual(git(self.repo, "show", "integ:one.txt"), "1")
        self.assertEqual(git(self.repo, "worktree", "list").count("\n"), 1)  # repo + t1, no leftover checkout

    def test_conflict_leaves_the_branch_untouched(self):
        a, b = self.worktree("ta"), self.worktree("tb")
        self.write(a, "shared.txt", "from a\n")
        self.write(b, "shared.txt", "from b\n")
        self.assertTrue(integrate.integrate(a, "integ", "a")["ok"])
        tip = git(self.repo, "rev-parse", "integ")
        r = integrate.integrate(b, "integ", "b")
        self.assertFalse(r["ok"])
        self.assertEqual(r["conflicts"], ["shared.txt"])
        self.assertEqual(git(self.repo, "rev-parse", "integ"), tip)
        self.assertEqual(git(self.repo, "worktree", "list").count("\n"), 2)

    def test_refuses_a_checked_out_branch_and_an_empty_worktree(self):
        wt = self.worktree("t1")
        r = integrate.integrate(wt, "trunk", "x")  # trunk is checked out in the main repo
        self.assertIn("checked out", r["error"])
        r = integrate.integrate(wt, "integ", "x")
        self.assertIn("nothing to commit", r["error"])


if __name__ == "__main__":
    unittest.main()
