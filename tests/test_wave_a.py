"""Wave A: waiting on the operator, the self-refreshing panel, `not_started`, lock status, the close sweep."""
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from scripts import close_task, coordinator, ledger, lock, monitor, panel

T0 = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
PLAN = {"id": "p", "title": "Plan", "tasks": [
    {"id": "A", "title": "a", "deps": [], "change": "c", "acceptance": "a", "touch_paths": ["a.txt"], "checks": ["true"]},
    {"id": "B", "title": "b", "deps": ["A"]}]}


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


def dump(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)


class WaitingTest(unittest.TestCase):
    def test_escalated_marks_waiting_without_changing_the_task_and_resumed_clears_it(self):
        ev = lambda t, e: {"task": t, "event": e, "ts": "x"}  # noqa: E731
        evs = [ev("A", "started"), ev("A", "escalated"), ev("C", "paused")]
        self.assertEqual(ledger.waiting(evs), ["A", "C"])
        self.assertEqual(ledger.state(evs)["active"], ["A"])  # the worker still runs
        evs += [ev("A", "resumed")]
        self.assertEqual(ledger.waiting(evs), ["C"])
        self.assertEqual(ledger.state(evs)["active"], ["A"])  # `resumed` on a live task does not restart it
        self.assertEqual(ledger.card_update({"task": "A", "event": "escalated", "detail": "which db?"}),
                         {"key": "A", "status": "blocked", "result": "which db?"})
        with self.assertRaises(ValueError):
            ledger.add("/nonexistent/x", {"task": "A", "event": "nope"})
        self.assertEqual(ledger.waiting(evs + [ev("A", "accepted")]), ["C"])


class PanelRefreshTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.plan, self.led, self.out, self.manual = (os.path.join(self.d, n) for n in
                                                      ("plan.json", "l.jsonl", "panel.json", "manual.json"))
        dump(self.plan, PLAN)
        self.addCleanup(setattr, ledger, "on_add", None)

    def read(self):
        with open(self.out, encoding="utf-8") as f:
            return json.load(f)

    def test_every_ledger_add_rewrites_the_panel_with_since_waiting_and_manual_tasks(self):
        dump(self.manual, [{"id": "M1", "title": "by hand"}])
        ledger.on_add = ledger.panel_hook(self.plan, self.led, self.out, self.manual)
        ledger.add(self.led, {"task": "A", "event": "started", "executor": "x"}, T0)
        first = self.read()
        a = next(t for t in first["tasks"] if t["id"] == "A")
        self.assertEqual((a["status"], a["since"], a["waiting_on_operator"]), ("running", T0.isoformat(), False))
        ledger.add(self.led, {"task": "A", "event": "escalated", "detail": "q"}, T0 + timedelta(hours=1))
        out = self.read()
        a, b, m = out["tasks"]
        self.assertEqual((a["status"], a["since"], a["waiting_on_operator"]), ("attention", T0.isoformat(), True))
        self.assertEqual((b["since"], out["waiting_on_operator"]), ("", ["A"]))
        self.assertEqual((m["id"], m["status"], m["wave"], m["note"]), ("M1", "running", "1", ""))

    def test_output_only_gains_fields(self):
        st = {"accepted": ["A"], "active": [], "review_pending": [], "paused": []}
        old = {"key", "title", "tasks"}
        out = panel.build(PLAN, st)
        self.assertTrue(old <= set(out))
        self.assertTrue({"id", "title", "status", "note", "wave"} <= set(out["tasks"][0]))

    def test_cli_add_with_panel_and_a_broken_panel_does_not_lose_the_event(self):
        args = ["add", "--file", self.led, "--task", "A", "--event", "started", "--executor", "x"]
        self.assertEqual(ledger.main(args + ["--panel", self.out, "--plan", self.plan]), 0)
        self.assertEqual(self.read()["tasks"][0]["status"], "running")
        ledger.on_add = None
        self.assertEqual(ledger.main(args + ["--panel", self.out, "--plan", os.path.join(self.d, "missing")]), 0)
        self.assertEqual(len(ledger.read(self.led)), 2)

    def test_coordinator_flags_pass_the_panel_through(self):
        sd = os.path.join(self.d, "s")
        os.makedirs(sd)
        repo = os.path.join(self.d, "r")
        os.mkdir(repo)
        git(repo, "init", "-q", "-b", "trunk")
        git(repo, "commit", "-q", "--allow-empty", "-m", "i")
        dump(os.path.join(sd, "map.json"), {"A": {"executor": "x", "dispatch": "d", "worktree": repo,
                                                  "base": git(repo, "rev-parse", "HEAD")}})
        with open(os.path.join(repo, "a.txt"), "w") as f:
            f.write("1")
        self.assertEqual(coordinator.main(["qa", "--plan", self.plan, "--state-dir", sd, "--task", "A",
                                           "--panel", self.out]), 0)
        # no worker_done anywhere in the ledger, and QA still ran and accepted
        self.assertEqual(self.read()["tasks"][0]["status"], "done")


class NotStartedTest(unittest.TestCase):
    def snap(self, **kw):
        return [{"task": "A", "dispatch": "d", "state": "running", "output": "0 msgs | {}", "no_output": True,
                 "terminal": "term_1", **kw}]

    def run_ticks(self, snaps, minutes=5):
        state, now, acts = {}, T0, []
        for s in snaps:
            now += timedelta(minutes=minutes)
            a, state, _ = monitor.tick({"id": "p", "title": "p", "monitor_minutes": 1, "tasks": [{"id": "A"}]}, s, state, now)
            acts.append(a[0])
        return acts

    def test_silent_worker_gets_one_submit_then_the_normal_stuck_path(self):
        acts = self.run_ticks([self.snap()] * 8)
        # after the restart the worker is a new one, so it may get its own single submit
        self.assertEqual([a["action"] for a in acts], ["none", "submit", "none", "nudge", "restart", "none", "submit", "none"])
        self.assertEqual((acts[1]["verdict"], acts[1]["terminal"]), ("not_started", "term_1"))

    def test_grace_period_and_output_both_matter(self):
        self.assertEqual([a["action"] for a in self.run_ticks([self.snap()] * 3, minutes=1)], ["none", "none", "submit"])
        moving = [self.snap(output=f"0 msgs | {i}") for i in range(4)]
        self.assertNotIn("submit", [a["action"] for a in self.run_ticks(moving)])
        self.assertNotIn("submit", [a["action"] for a in self.run_ticks([self.snap(no_output=False)] * 4)])


class LockStatusTest(unittest.TestCase):
    def test_free_held_and_stale(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.lock")
            self.assertEqual(lock.status(p), ("free", None))
            lock.acquire(p, os.getpid())
            self.assertEqual(lock.status(p), ("held", os.getpid()))
            self.assertEqual(lock.main(["status", "--file", p]), 0)
            child = subprocess.Popen(["true"])
            child.wait()
            with open(p, "w") as f:
                f.write(str(child.pid))
            self.assertEqual(lock.status(p), ("stale", child.pid))
            self.assertEqual(lock.main(["status", "--file", p]), 1)


class SweepTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.repo = os.path.join(self.d, "repo")
        os.mkdir(self.repo)
        git(self.repo, "init", "-q", "-b", "trunk")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "init")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.sd = os.path.join(self.d, "state")
        os.mkdir(self.sd)
        self.m = {}
        for t in ("clean", "dirty", "closed"):
            wt = os.path.join(self.d, t)
            git(self.repo, "worktree", "add", "-q", "-b", t, wt, "trunk")
            self.m[t] = {"executor": "x", "dispatch": f"d-{t}", "worktree": wt, "base": self.base}
        with open(os.path.join(self.m["dirty"]["worktree"], "f.txt"), "w") as f:
            f.write("work")
        self.m["closed"]["worktree"] = os.path.join(self.d, "removed-long-ago")
        self.foreign = os.path.join(self.d, "foreign")  # a worktree the run did not create: not in map.json
        git(self.repo, "worktree", "add", "-q", "-b", "foreign", self.foreign, "trunk")
        dump(os.path.join(self.sd, "map.json"), self.m)
        self.calls = []

    def run_orca(self, args):
        self.calls.append(args)
        return 0

    def test_removes_clean_keeps_changed_skips_closed_and_never_touches_the_rest(self):
        r = close_task.sweep(self.sd, run=self.run_orca)
        self.assertTrue(r["ok"], r)
        self.assertEqual([x["task"] for x in r["removed"]], ["clean"])
        self.assertEqual([x["task"] for x in r["kept"]], ["dirty"])
        self.assertEqual(r["gone"], ["closed"])
        self.assertEqual([c[:3] for c in self.calls], [["orchestration", "worker-release", "--dispatch"], ["worktree", "rm", "--worktree"]])
        self.assertEqual(self.calls[0][3], "d-clean")
        self.assertIn("path:" + self.m["clean"]["worktree"], self.calls[1])
        self.assertTrue(all("foreign" not in " ".join(c) and "dirty" not in " ".join(c) for c in self.calls))

    def test_a_worktree_whose_head_moved_counts_as_changed_and_a_failed_end_is_reported(self):
        wt = self.m["clean"]["worktree"]
        git(wt, "commit", "-q", "--allow-empty", "-m", "moved")
        r = close_task.sweep(self.sd, run=self.run_orca)
        self.assertEqual(sorted(x["task"] for x in r["kept"]), ["clean", "dirty"])
        self.assertEqual(self.calls, [])
        os.remove(os.path.join(self.m["dirty"]["worktree"], "f.txt"))
        git(wt, "reset", "-q", "--hard", self.base)
        r = close_task.sweep(self.sd, run=lambda a: 1)
        self.assertFalse(r["ok"])
        self.assertEqual(r["removed"], [])

    def test_cli(self):
        self.assertEqual(close_task.main(["sweep", "--state-dir", os.path.join(self.d, "none")]), 2)


class QaNeedsNoWorkerDoneTest(unittest.TestCase):
    def test_qa_runs_from_map_and_worktree_alone_even_after_an_exit_was_recorded(self):
        with tempfile.TemporaryDirectory() as d:
            repo, sd = os.path.join(d, "r"), os.path.join(d, "s")
            os.mkdir(repo)
            os.mkdir(sd)
            git(repo, "init", "-q", "-b", "trunk")
            git(repo, "commit", "-q", "--allow-empty", "-m", "i")
            dump(os.path.join(sd, "map.json"), {"A": {"executor": "x", "dispatch": "d", "worktree": repo,
                                                      "base": git(repo, "rev-parse", "HEAD")}})
            led = os.path.join(sd, "ledger.jsonl")
            ledger.add(led, {"task": "A", "event": "started", "executor": "x"})
            ledger.add(led, {"task": "A", "event": "attempt_end", "executor": "x", "outcome": "exited"})
            with open(os.path.join(repo, "a.txt"), "w") as f:
                f.write("1")
            self.assertTrue(coordinator.qa(PLAN, sd, "A")["ok"])
            self.assertEqual(ledger.read(led)[-1]["event"], "accepted")


if __name__ == "__main__":
    unittest.main()
