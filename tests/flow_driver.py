"""Test support, not product code: the coordinator loop of SKILL.md, played with the real scripts.

It calls an `orca` executable (the stub in tests/fake_orca.py), picks with scripts/pick.py and accepts only
what scripts/verify.py passes. Acceptance is its own set: Orca's task status never counts as accepted.
Not simulated: questions and escalations, the high-risk review, the 3-attempt cap, cards.
"""
import json
import re
import subprocess
from datetime import timedelta

from scripts import pick, verify

LIMIT = re.compile(r"usage limit", re.I)


class Coordinator:
    def __init__(self, orca, plan, cfg, repo, base, now, slots=2, forbidden=(".git/", ".env")):
        self.orca, self.plan, self.cfg, self.repo, self.base, self.now = orca, plan, cfg, repo, base, now
        self.slots, self.forbidden = slots, list(forbidden)
        self.tasks = {t["id"]: t for t in plan["tasks"]}
        self.ids, self.gates, self.resolved = {}, {}, set()  # plan id -> Orca task id, plan id -> gate id
        self.accepted, self.running, self.verdicts, self.starts = set(), {}, {}, 0

    def call(self, *args):
        p = subprocess.run([self.orca, "orchestration", *args, "--json"], capture_output=True, text=True)
        env = json.loads(p.stdout)
        if not env["ok"]:
            raise RuntimeError(f"orca {args[0]} refused: {env['error']}")
        return env["result"]

    def create(self):
        """Step 5. shortcut: assumes the plan lists dependencies first, as the examples do."""
        pid = self.plan["id"]
        self.call("run-create", "--objective", self.plan["title"], "--retry-request", f"{pid}/run")
        for tid, t in self.tasks.items():
            deps = json.dumps([self.ids[d] for d in t["deps"]])
            self.ids[tid] = self.call("task-create", "--task-title", t["title"], "--spec", t["change"], "--deps", deps,
                                      "--retry-request", f"{pid}/{tid}/create")["task"]["id"]
            if t["deps"]:
                self.gates[tid] = self.call("gate-create", "--task", self.ids[tid], "--question",
                                            "Did every dependency pass QA?", "--retry-request", f"{pid}/{tid}/gate")["gate"]["id"]

    def dispatch(self):
        """Steps 6.1-6.3: fill the free slots from the tasks whose dependencies we accepted."""
        active = [p for tid in self.running for p in self.tasks[tid]["touch_paths"]]
        for tid in pick.ready_tasks(self.plan, self.accepted, active):
            if len(self.running) >= self.slots:
                return
            eid = pick.pick_executor(self.tasks[tid], self.cfg, self.now)
            if eid is None:
                raise RuntimeError(f"no executor fits {tid}: ask the operator")
            agent, model = eid.split(":", 1)
            self.starts += 1
            r = self.call("worker-start", "--task", self.ids[tid], "--agent", agent, "--model", model,
                          "--worktree", "new-top-level", "--repo", self.repo, "--base-branch", self.base,
                          "--retry-request", f"{self.plan['id']}/{tid}/start/{self.starts}")
            self.running[tid] = {"dispatch": r["dispatchId"], "worktree": r["worktreePath"], "executor": eid}

    def handle(self):
        """Steps 6.4-6.7 for one mailbox batch. shortcut: every retry starts fresh from the pool."""
        for m in self.call("check", "--wait", "--types", "worker_done,question,escalation",
                           "--timeout-ms", "300000")["messages"]:
            if m["type"] != "worker_done":
                continue
            tid = next(t for t, r in self.running.items() if r["dispatch"] == m["payload"]["dispatchId"])
            run = self.running.pop(tid)
            ok = m["payload"]["outcome"] == "succeeded"
            if ok:  # the worker's word is not evidence: QA decides
                v = self.verdicts[tid] = verify.verify(run["worktree"], self.tasks[tid], self.base, self.forbidden)
                ok, reason = v["passed"], ", ".join(c["name"] for c in v["checks"] if not c["passed"])
            else:
                reason = self.call("worker-read", "--dispatch", run["dispatch"])["output"] or "worker failed"
                if LIMIT.search(reason):  # block the executor; the next ladder rung takes the retry
                    until = (self.now + timedelta(days=1)).date().isoformat()
                    self.cfg = pick.mark_blocked(self.cfg, run["executor"], until)
            self.call("worker-release", "--dispatch", run["dispatch"])
            if ok:
                self._accept(tid)
            else:
                self.call("task-update", "--id", self.ids[tid], "--status", "failed", "--result", reason)
                self.call("task-update", "--id", self.ids[tid], "--status", "ready")

    def _accept(self, tid):
        self.accepted.add(tid)
        for dependent, gate in self.gates.items():  # a gate opens only when all its task's deps are accepted
            if gate not in self.resolved and all(d in self.accepted for d in self.tasks[dependent]["deps"]):
                self.call("gate-resolve", "--id", gate, "--resolution", "dependencies passed QA")
                self.resolved.add(gate)
