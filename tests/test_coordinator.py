"""coordinator.py (start, qa, retry, snapshot) against a simulated Orca and a real git worktree."""
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone

from scripts import coordinator, ledger, monitor

NOW = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
OK = {"ok": True}
CFG = {"executors": [{"id": i, "tier": t, "max_complexity": m, "capabilities": [], "blocked_until": None}
                     for i, t, m in (("claude:haiku", "cheap", "low"), ("claude:sonnet", "standard", "medium"))],
       "ladder": ["claude:haiku", "claude:sonnet"], "allowed_models": []}


def task(tid, **kw):
    return {"id": tid, "title": f"title {tid}", "change": f"do {tid}", "acceptance": f"{tid} works",
            "touch_paths": ["a.txt"], "deps": [], "checks": ["true"], "complexity": "low", "risk": "low", **kw}


PLAN = {"id": "p", "title": "Plan", "forbidden_resources": ["prod/"], "tasks": [task("A"), task("H", risk="high")]}


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


def rd(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def wr(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def failed(name, detail):
    return {"passed": False, "checks": [{"name": name, "passed": False, "detail": detail}]}


class CoordinatorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo, self.wt, self.sd = (os.path.join(tmp.name, n) for n in ("repo", "wt", "state"))
        os.mkdir(self.repo)
        git(self.repo, "init", "-q", "-b", "trunk")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "init")
        git(self.repo, "worktree", "add", "-q", "-b", "t1", self.wt, "trunk")
        self.base = git(self.repo, "rev-parse", "trunk")
        self.ledger = os.path.join(self.sd, "ledger.jsonl")
        self.calls, self.show, self.read, self.mail, self.rcs = [], {}, {}, {}, {}

    def orca(self, args):
        self.calls.append(args)
        cmd = args[1] if args[0] == "orchestration" else args[0]
        rc = self.rcs.get(cmd, 0)
        data = {"worker-start": {"dispatch": {"dispatchId": "d1"}},
                "worker-show": {"workspace": f"repo-id::{self.wt}", **self.show},
                "worker-read": self.read, "check": self.mail}.get(cmd, {})
        return rc, data

    def cmds(self):
        return [c[1] if c[0] == "orchestration" else c[0] for c in self.calls]

    def start(self, tid="A", executor="claude:haiku", attempt=1, spec=None):
        return coordinator.start(PLAN, self.sd, tid, executor, attempt, "trunk", "path:/r", spec, run=self.orca)

    def mapped(self, tid="A", executor="claude:haiku"):
        os.makedirs(self.sd, exist_ok=True)
        p = os.path.join(self.sd, "map.json")
        m = json.loads(rd(p)) if os.path.exists(p) else {}
        m[tid] = {"executor": executor, "dispatch": "d0", "worktree": self.wt, "base": self.base}
        wr(p, json.dumps(m))

    def last(self):
        return ledger.read(self.ledger)[-1]

    # start
    def test_start_dispatches_in_a_new_worktree_and_records_map_and_ledger(self):
        r = self.start()
        self.assertTrue(r["ok"], r)
        a = self.calls[0]
        for flag, val in (("--agent", "claude"), ("--model", "haiku"), ("--worktree", "new-top-level"),
                          ("--base-branch", "trunk"), ("--repo", "path:/r")):
            self.assertEqual(a[a.index(flag) + 1], val)
        spec = rd(a[a.index("--spec-file") + 1])
        for text in ("do A", "A works", "a.txt", "true", "Do not commit", "__pycache__", "prod/"):
            self.assertIn(text, spec)
        m = json.loads(rd(os.path.join(self.sd, "map.json")))["A"]
        self.assertEqual((m["dispatch"], m["worktree"], m["base"], m["executor"]), ("d1", self.wt, self.base, "claude:haiku"))
        self.assertEqual((self.last()["event"], self.last()["executor"], self.last()["attempt"]), ("started", "claude:haiku", 1))

    def test_start_uses_the_given_spec_and_records_nothing_when_orca_fails(self):
        spec = os.path.join(self.sd, "mine.md")
        os.makedirs(self.sd)
        wr(spec, "hi")
        self.rcs["worker-start"] = 1
        r = self.start(spec=spec)
        self.assertFalse(r["ok"])
        self.assertEqual(self.calls[0][self.calls[0].index("--spec-file") + 1], spec)
        self.assertEqual(ledger.read(self.ledger), [])

    def test_start_without_a_dispatch_id_in_the_answer_is_an_error(self):
        orig = self.orca
        self.orca = lambda a: (0, {"unexpected": "shape"}) if a[1] == "worker-start" else orig(a)
        self.assertFalse(self.start()["ok"])
        self.assertEqual(ledger.read(self.ledger), [])

    # qa
    def test_qa_pass_accepts_fail_records_the_attempt_and_high_risk_waits_for_review(self):
        self.mapped()
        r = coordinator.qa(PLAN, self.sd, "A")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.last()["event"], "accepted")
        os.makedirs(os.path.join(self.wt, "src"))
        wr(os.path.join(self.wt, "other.txt"), "x")  # outside touch_paths
        r = coordinator.qa(PLAN, self.sd, "A")
        self.assertFalse(r["ok"])
        self.assertEqual(r["failed"], ["scope"])
        ev = self.last()
        self.assertEqual((ev["event"], ev["executor"], ev["outcome"]), ("attempt_end", "claude:haiku", "qa_failed"))
        self.assertFalse(json.loads(rd(r["verdict"]))["passed"])
        os.remove(os.path.join(self.wt, "other.txt"))
        self.mapped("H")
        coordinator.qa(PLAN, self.sd, "H")
        self.assertEqual(self.last()["event"], "review_pending")

    # retry
    def end(self, verdict, n=1):
        for _ in range(n):
            ledger.add(self.ledger, {"task": "A", "event": "started", "executor": "claude:haiku"})
            ledger.add(self.ledger, {"task": "A", "event": "attempt_end", "executor": "claude:haiku",
                                     "outcome": "qa_failed", "verdict": verdict})
        wr(os.path.join(self.sd, "verdict-A.json"), json.dumps(verdict))

    def retry(self, plan=PLAN):
        return coordinator.retry(plan, CFG, self.sd, "A", "trunk", "path:/r", cap=OK, now=NOW, run=self.orca)

    def test_retry_ends_the_old_worker_and_redispatches_on_the_executor_step_picks(self):
        self.mapped()
        self.end(failed("t", "boom"), n=2)  # the same failure twice: haiku is worn out
        r = self.retry()
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.cmds(), ["worker-release", "worktree", "worker-start", "worker-show"])
        self.assertIn("path:" + self.wt, self.calls[1])
        a = self.calls[2]
        self.assertEqual((a[a.index("--agent") + 1], a[a.index("--model") + 1]), ("claude", "sonnet"))
        brief = rd(a[a.index("--spec-file") + 1])
        self.assertIn("do A", brief)  # fresh: the whole task before the findings
        self.assertIn("t: boom", brief)
        self.assertEqual(self.last()["attempt"], 3)

    def test_retry_stops_a_worker_that_will_not_release(self):
        self.mapped()
        self.end(failed("t", "boom"))
        self.rcs["worker-release"] = 1
        self.retry()
        self.assertEqual(self.cmds()[:4], ["worker-release", "worker-stop", "worker-release", "worktree"])

    def test_retry_pauses_without_touching_orca(self):
        self.mapped()
        self.end(failed("t", "boom"), n=4)
        r = self.retry()
        self.assertEqual(r["action"], "pause")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.last()["event"], "paused")

    def test_retry_only_generated_files_dispatches_nothing_and_says_what_to_clean(self):
        self.mapped()
        self.end(failed("scope", "out of scope: src/__pycache__/a.pyc (rule: x)"))
        r = self.retry()
        self.assertEqual(r["action"], "coordinator_fix")
        self.assertIn("out of scope: src/__pycache__/a.pyc", r["failed"][0])
        self.assertEqual(self.calls, [])

    def test_retry_keeps_the_old_worktree_when_no_executor_fits(self):
        self.mapped()
        self.end(failed("t", "boom"))
        r = coordinator.retry(PLAN, {**CFG, "ladder": []}, self.sd, "A", "trunk", "path:/r", cap=OK, now=NOW, run=self.orca)
        self.assertFalse(r["ok"])
        self.assertEqual(self.calls, [])

    # snapshot
    def test_snapshot_feeds_the_monitor_with_the_pending_question_and_the_wait_flag(self):
        self.mapped()
        self.mapped("H")
        ledger.add(self.ledger, {"task": "A", "event": "started", "executor": "claude:haiku"})
        self.show = {"waitingOnHuman": True, "liveness": "live", "terminal": "t9"}
        self.read = {"transcript": {"messages": [{"role": "assistant", "blocks": [{"type": "text", "text": "which db?"}]}]}}
        self.mail = {"messages": [{"id": "m1", "type": "question", "body": "Which db?", "payload": {"dispatchId": "d0"}},
                                  {"id": "m2", "type": "question", "body": "other", "payload": {"dispatchId": "dX"}}]}
        r = coordinator.snapshot(self.sd, run=self.orca)
        snap = json.loads(rd(r["snapshot"]))
        self.assertEqual(len(snap), 1)
        self.assertEqual((snap[0]["state"], snap[0]["agent_wait"], snap[0]["executor"]), ("running", True, "claude:haiku"))
        self.assertEqual(snap[0]["question"], {"id": "m1", "text": "Which db?"})
        self.assertIn("which db?", snap[0]["output"])
        self.assertEqual((snap[0]["terminal"], snap[0]["no_output"]), ("t9", False))
        acts, _, _ = monitor.tick(PLAN, snap, {}, NOW)
        self.assertEqual((acts[0]["verdict"], acts[0]["action"]), ("needs_answer", "answer"))

    def test_snapshot_marks_an_exited_worker_skips_a_finished_one_and_ignores_unknown_wait(self):
        self.mapped()
        ledger.add(self.ledger, {"task": "A", "event": "started", "executor": "claude:haiku"})
        self.show = {"waitingOnHuman": "unknown", "liveness": "exited", "state": "failed"}
        snap = json.loads(rd(coordinator.snapshot(self.sd, run=self.orca)["snapshot"]))
        self.assertEqual((snap[0]["state"], snap[0]["agent_wait"], "question" in snap[0]), ("exited", False, False))
        self.show = {"liveness": "exited", "state": "succeeded"}
        self.assertEqual(json.loads(rd(coordinator.snapshot(self.sd, run=self.orca)["snapshot"])), [])

    def test_cli_rejects_an_unknown_task(self):
        p = os.path.join(self.sd, "plan.json")
        os.makedirs(self.sd)
        wr(p, json.dumps(PLAN))
        self.assertEqual(coordinator.main(["qa", "--plan", p, "--state-dir", self.sd, "--task", "nope"]), 2)


if __name__ == "__main__":
    unittest.main()
