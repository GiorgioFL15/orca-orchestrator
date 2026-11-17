import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from scripts import monitor
from scripts.pick import pick_executor
from scripts.schema import validate_plan

T0 = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
PLAN = {"id": "p", "title": "p", "monitor_minutes": 5, "tasks": [
    {"id": "A", "monitor_minutes": 2}, {"id": "B"}]}


def w(task="A", output="x", **kw):
    return {"task": task, "dispatch": "d-" + task, "state": "running", "output": output, **kw}


class Run:
    """Drives ticks a given number of minutes apart."""
    def __init__(self, plan=PLAN):
        self.plan, self.state, self.now = plan, {}, T0

    def tick(self, snap, minutes=5):
        self.now += timedelta(minutes=minutes)
        actions, self.state, wait = monitor.tick(self.plan, snap, self.state, self.now)
        return actions, wait


class MonitorTest(unittest.TestCase):
    def test_changing_output_is_working(self):
        r = Run()
        r.tick([w("B", "one")])
        a, _ = r.tick([w("B", "two")])
        self.assertEqual((a[0]["verdict"], a[0]["action"]), ("working", "none"))

    def test_stuck_ladder_nudge_restart_then_escalate_once(self):
        r, acts = Run(), []
        for _ in range(12):
            a, _ = r.tick([w("B", "same")])
            acts += [x["action"] for x in a if x["action"] != "none"]
        self.assertEqual(acts, ["nudge", "restart", "nudge", "restart", "nudge", "escalate"])

    def test_progress_after_nudge_clears_stuck(self):
        r = Run()
        r.tick([w("B", "same")])
        r.tick([w("B", "same")])
        a, _ = r.tick([w("B", "same")])
        self.assertEqual(a[0]["action"], "nudge")
        a, _ = r.tick([w("B", "moved")])
        self.assertEqual(a[0]["verdict"], "working")
        r.tick([w("B", "moved")])
        a, _ = r.tick([w("B", "moved")])
        self.assertEqual(a[0]["action"], "nudge")  # a new episode starts at the nudge again

    def test_question_is_answered_first_then_escalated_once(self):
        r, q = Run(), {"id": "m1", "text": "which db?"}
        a, _ = r.tick([w("B", question=q)])
        self.assertEqual((a[0]["verdict"], a[0]["action"]), ("needs_answer", "answer"))
        a, _ = r.tick([w("B", question=q)])
        self.assertEqual(a[0]["action"], "escalate")
        a, _ = r.tick([w("B", question=q)])
        self.assertEqual(a[0]["action"], "none")

    def test_agent_wait_goes_straight_to_the_operator(self):
        a, _ = Run().tick([w("B", agent_wait=True)])
        self.assertEqual(a[0]["action"], "escalate")

    def test_exited_worker_is_retried_and_limit_blocks_the_executor(self):
        a, _ = Run().tick([{**w("B"), "state": "exited"}])
        self.assertEqual((a[0]["verdict"], a[0]["action"]), ("exited", "retry"))
        a, _ = Run().tick([{**w("B", "You've hit your usage limit."), "state": "failed"}])
        self.assertEqual(a[0]["action"], "block_executor")

    def test_each_task_waits_its_own_interval(self):
        r = Run()
        r.tick([w("A"), w("B")], minutes=0)
        a, wait = r.tick([w("A"), w("B")], minutes=2)  # A (2 min) is due, B (plan default 5) is not
        self.assertEqual([x["task"] for x in a], ["A"])
        self.assertEqual(wait, 120)  # A is due again in 2 minutes, B in 3

    def test_cli_writes_state_and_reports_bad_input(self):
        with tempfile.TemporaryDirectory() as d:
            paths = {k: os.path.join(d, k) for k in ("plan", "snap", "state")}
            for k, v in (("plan", PLAN), ("snap", [w("B")])):
                with open(paths[k], "w") as f:
                    json.dump(v, f)
            args = ["tick", "--plan", paths["plan"], "--snapshot", paths["snap"], "--state", paths["state"]]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(monitor.main(args), 0)
            with open(paths["state"]) as f:
                self.assertIn("B", json.load(f))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(monitor.main(args[:-1] + [os.path.join(d, "none", "s")]), 2)


class RetryForeverTest(unittest.TestCase):
    CFG = {"executors": [{"id": i, "tier": t, "max_complexity": m, "capabilities": [], "blocked_until": None}
                         for i, t, m in (("claude:haiku", "cheap", "low"), ("claude:sonnet", "standard", "medium"),
                                         ("claude:opus", "strong", "high"))],
           "ladder": ["claude:haiku", "claude:sonnet", "claude:opus"], "allowed_models": []}
    TASK = {"id": "T", "complexity": "low", "risk": "low", "executor_hint": None}

    def test_two_failures_move_up_and_it_never_gives_up(self):
        pick = lambda f: pick_executor(self.TASK, self.CFG, T0, f)
        self.assertEqual(pick({}), "claude:haiku")
        self.assertEqual(pick({"claude:haiku": 2}), "claude:sonnet")
        self.assertEqual(pick({"claude:haiku": 2, "claude:sonnet": 2}), "claude:opus")
        worn = {"claude:haiku": 9, "claude:sonnet": 9, "claude:opus": 9}
        self.assertEqual(pick(worn), "claude:opus")  # keeps retrying on the strongest

    def test_monitor_minutes_validation(self):
        plan = {"id": "p", "title": "p", "tasks": []}
        self.assertEqual(validate_plan({**plan, "monitor_minutes": 0}), ["plan: monitor_minutes must be a whole number of minutes, 1 or more", "plan.tasks must be a non-empty list"])
        self.assertEqual(validate_plan({**plan, "monitor_minutes": 5}), ["plan.tasks must be a non-empty list"])


if __name__ == "__main__":
    unittest.main()
