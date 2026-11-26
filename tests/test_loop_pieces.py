"""Ledger, single-instance lock, the loop's decision step and the end-to-end plan rule."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

from scripts import ledger, lock, step
from scripts.schema import plan_warnings, validate_plan

NOW = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
CFG = {"executors": [{"id": i, "tier": t, "max_complexity": m, "capabilities": [], "blocked_until": None}
                     for i, t, m in (("claude:haiku", "cheap", "low"), ("claude:sonnet", "standard", "medium"))],
       "ladder": ["claude:haiku", "claude:sonnet"], "allowed_models": []}


def t(tid, paths, deps=(), **kw):
    return {"id": tid, "title": tid, "change": "c", "acceptance": "a", "touch_paths": paths, "deps": list(deps),
            "checks": ["true"], "complexity": "low", "risk": "low", "executor_hint": None, **kw}


def ev(task, event, **kw):
    return {"ts": "x", "task": task, "event": event, **kw}


class LedgerTest(unittest.TestCase):
    def test_add_read_state_and_card_hints(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "ledger.jsonl")
            for e in (dict(task="A", event="started", executor="claude:haiku", attempt=1),
                      dict(task="A", event="attempt_end", executor="claude:haiku", outcome="qa_failed", attempt=1),
                      dict(task="A", event="started", executor="claude:haiku", attempt=2),
                      dict(task="B", event="started", executor="claude:haiku", attempt=1),
                      dict(task="B", event="review_pending"), dict(task="B", event="accepted"),
                      dict(task="C", event="paused", detail="needs a person")):
                ledger.add(path, e, NOW)
            events = ledger.read(path)
            self.assertEqual(ledger.state(events), {"accepted": ["B"], "active": ["A"], "review_pending": [],
                                                    "paused": ["C"]})
            self.assertEqual(ledger.card_update(events[1])["result"], "attempt 1: qa_failed")
            self.assertEqual(ledger.card_update(events[-2]), {"key": "B", "status": "done"})
            self.assertEqual(ledger.card_update(events[-1])["status"], "blocked")

    def test_validation_and_resume_resets_the_attempts(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "l.jsonl")
            with self.assertRaises(ValueError):
                ledger.add(path, dict(task="A", event="attempt_end"), NOW)  # no outcome
            with self.assertRaises(ValueError):
                ledger.add(path, dict(task="A", event="done"), NOW)
            for e in (dict(task="A", event="attempt_end", executor="x", outcome="exited"),
                      dict(task="A", event="resumed"),
                      dict(task="A", event="attempt_end", executor="x", outcome="qa_failed")):
                ledger.add(path, e, NOW)
            self.assertEqual([a["outcome"] for a in ledger.attempts(ledger.read(path), "A")], ["qa_failed"])

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "l.jsonl")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(ledger.main(["add", "--file", path, "--task", "A", "--event", "accepted"]), 0)
            self.assertEqual(json.loads(out.getvalue())["card"]["status"], "done")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ledger.main(["add", "--file", path, "--task", "A", "--event", "nope"]), 2)


class LockTest(unittest.TestCase):
    def test_live_holder_is_refused_and_dead_one_is_taken_over(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x", "coordinator.lock")
            self.assertEqual(lock.acquire(path, os.getpid()), (True, None))
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            try:
                self.assertEqual(lock.acquire(path, child.pid), (False, os.getpid()))  # held by a live process
            finally:
                child.kill()
                child.wait()
            self.assertTrue(lock.release(path, os.getpid()))
            self.assertEqual(lock.acquire(path, child.pid), (True, None))  # now the holder is dead
            self.assertEqual(lock.acquire(path, os.getpid()), (True, None))  # taken over from the dead pid
            self.assertFalse(lock.release(path, child.pid))  # not the holder any more

    def test_unreadable_lock_file_counts_as_stale(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "l")
            with open(path, "w") as f:
                f.write("not a pid")
            self.assertEqual(lock.acquire(path, os.getpid()), (True, None))


OK = {"ok": True}


class StepTest(unittest.TestCase):
    PLAN = {"id": "p", "title": "p", "tasks": [t("A", ["a/"]), t("B", ["b/"]), t("C", ["c/"], deps=["A", "B"])]}

    def run_step(self, events, cap=OK, plan=None):
        return step.step(plan or self.PLAN, CFG, events, cap, NOW)

    def test_starts_every_ready_task_on_a_fresh_plan(self):
        acts = self.run_step([])
        self.assertEqual([(a["task"], a["executor"], a["attempt"], a["retry"]) for a in acts],
                         [("A", "claude:haiku", 1, False), ("B", "claude:haiku", 1, False)])

    def test_active_and_review_pending_are_not_started_again(self):
        acts = self.run_step([ev("A", "started"), ev("B", "started"), ev("B", "review_pending")])
        self.assertEqual(acts, [])

    def test_dependents_wait_and_then_start(self):
        done = [ev("A", "started"), ev("A", "accepted"), ev("B", "started"), ev("B", "accepted")]
        self.assertEqual([a["task"] for a in self.run_step(done)], ["C"])

    def test_a_failed_task_is_retried_with_its_history(self):
        past = [ev("A", "started"), ev("A", "attempt_end", executor="claude:haiku", outcome="qa_failed",
                                       verdict={"checks": [{"name": "scope", "passed": False, "detail": "x"}]}),
                ev("A", "started"), ev("A", "attempt_end", executor="claude:haiku", outcome="qa_failed",
                                       verdict={"checks": [{"name": "scope", "passed": False, "detail": "x"}]}),
                ev("B", "started")]
        (a,) = self.run_step(past)
        self.assertEqual((a["task"], a["executor"], a["attempt"], a["retry"]), ("A", "claude:sonnet", 3, True))

    def test_only_generated_files_out_of_scope_is_a_coordinator_fix_not_a_start(self):
        gen = {"checks": [{"name": "scope", "passed": False, "detail": "out of scope: a/__pycache__/x.pyc (rule)"}]}
        end = ev("A", "attempt_end", executor="claude:haiku", outcome="qa_failed", verdict=gen)
        acts = self.run_step([end, ev("B", "started")])
        self.assertEqual([(a["action"], a["task"]) for a in acts], [("coordinator_fix", "A")])
        self.assertIn("no new dispatch", acts[0]["reason"])
        # a fix that keeps coming back is the same failure repeated: it ends in a pause, never a loop
        acts = self.run_step([end] * 4 + [ev("B", "started")])
        self.assertEqual([a["action"] for a in acts], ["pause"])

    def test_a_coordinator_fix_uses_no_room_of_max_parallel(self):
        gen = {"checks": [{"name": "scope", "passed": False, "detail": "out of scope: .DS_Store (rule)"}]}
        end = ev("A", "attempt_end", executor="claude:haiku", outcome="qa_failed", verdict=gen)
        plan = dict(self.PLAN, max_parallel=1)
        acts = self.run_step([end], plan=plan)
        self.assertEqual([(a["action"], a["task"]) for a in acts], [("coordinator_fix", "A"), ("start", "B")])

    def test_workers_that_keep_dying_pause_and_the_pause_is_reported_until_resumed(self):
        dead = [ev("A", "attempt_end", executor="claude:haiku", outcome="exited") for _ in range(3)]
        acts = self.run_step(dead + [ev("B", "started")])
        self.assertEqual([a["action"] for a in acts], ["pause"])
        acts = self.run_step(dead + [ev("A", "paused"), ev("B", "started")])
        self.assertEqual([a["reason"] for a in acts], ["A is paused and waits for the operator"])  # keeps asking
        acts = self.run_step(dead + [ev("A", "paused"), ev("B", "accepted")])
        self.assertEqual([a["action"] for a in acts], ["ask_operator"])
        acts = self.run_step(dead + [ev("A", "paused"), ev("A", "resumed"), ev("B", "started")])
        self.assertEqual([a["task"] for a in acts], ["A"])  # resumed: a fresh count

    def test_capacity_holds_starts_back_and_unknown_capacity_asks(self):
        self.assertEqual(self.run_step([], {"ok": False, "reason": "free memory 8% is below 15%"})[0]["action"], "wait")
        self.assertEqual(self.run_step([], {"ok": None})[0]["action"], "ask_operator")
        capped = {**self.PLAN, "max_parallel": 1}
        acts = self.run_step([], {"ok": None}, capped)
        self.assertEqual([a["action"] for a in acts], ["start", "wait"])

    def test_no_executor_asks_the_operator(self):
        cfg = {**CFG, "ladder": []}
        acts = step.step(self.PLAN, cfg, [], OK, NOW)
        self.assertEqual({a["action"] for a in acts}, {"ask_operator"})

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            paths = {k: os.path.join(d, k) for k in ("plan", "cfg", "cap", "ledger")}
            for k, v in (("plan", self.PLAN), ("cfg", CFG), ("cap", OK)):
                with open(paths[k], "w") as f:
                    json.dump(v, f)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = step.main(["--plan", paths["plan"], "--executors", paths["cfg"], "--ledger", paths["ledger"],
                                "--capacity-file", paths["cap"]])
            self.assertEqual(rc, 0)
            self.assertEqual(len(json.loads(out.getvalue())["actions"]), 2)  # a missing ledger is an empty one
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(step.main(["--plan", "none", "--executors", "x", "--ledger", "y"]), 2)


class EndToEndPlanTest(unittest.TestCase):
    def plan(self, n, final=None):
        tasks = [t(f"T{i}", [f"p{i}/"]) for i in range(n)]
        if final is not None:
            tasks.append(t("E2E", ["e2e/"], deps=final, end_to_end=True))
        return {"id": "p", "title": "p", "tasks": tasks}

    def test_a_large_plan_without_an_end_to_end_task_is_warned_not_rejected(self):
        p = self.plan(5)
        self.assertEqual(validate_plan(p), [])
        self.assertEqual(len(plan_warnings(p)), 1)
        self.assertEqual(plan_warnings(self.plan(4)), [])
        self.assertEqual(plan_warnings(self.plan(5, [f"T{i}" for i in range(5)])), [])

    def test_the_end_to_end_task_must_wait_for_every_other_task(self):
        errs = validate_plan(self.plan(3, ["T0", "T1"]))
        self.assertEqual(len(errs), 1)
        self.assertIn("missing: T2", errs[0])
        self.assertEqual(validate_plan(self.plan(3, ["T0", "T1", "T2"])), [])

    def test_flag_must_be_boolean(self):
        p = self.plan(1)
        p["tasks"][0]["end_to_end"] = "yes"
        self.assertEqual(len(validate_plan(p)), 1)


if __name__ == "__main__":
    unittest.main()
