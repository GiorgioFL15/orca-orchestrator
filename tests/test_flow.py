"""The coordinator loop of the skill, simulated: the real scripts against a stub Orca (tests/fake_orca.py).

The plan and executors are the toy example's own files; the "worker" is the test writing files into the
worktree the stub created.
"""
import copy
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone

from tests.fake_orca import FakeOrca
from tests.flow_driver import Coordinator

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOY = os.path.join(REPO, "examples", "toy-repo")
NOW = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
LIMIT_REFUSAL = "Error: You've hit your usage limit. Your limit resets tomorrow."
OUT_OF_SCOPE = {"README.md": "edited by the worker\n"}
TEST = "import unittest\nfrom src.{m} import {f}\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n" \
       "        self.assertEqual({f}('Ada'), '{w}, Ada!')\n"
WORK = {  # what a well-behaved worker writes for each toy task
    "T-1": {"src/greeting.py": "def greet(name):\n    return f'Hello, {name}!'\n",
            "tests/test_greeting.py": TEST.format(m="greeting", f="greet", w="Hello")},
    "T-2": {"src/farewell.py": "def farewell(name):\n    return f'Goodbye, {name}!'\n",
            "tests/test_farewell.py": TEST.format(m="farewell", f="farewell", w="Goodbye")},
}


def _toy(name):
    with open(os.path.join(TOY, name), encoding="utf-8") as f:
        return json.load(f)


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class FlowTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = os.path.join(tmp.name, "toy")
        shutil.copytree(TOY, self.repo)
        git(self.repo, "init", "-q", "-b", "trunk")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        self.fake = FakeOrca(os.path.join(tmp.name, "orca"))
        self.plan, self.cfg = _toy("plan.json"), _toy("executors.example.json")

    def coordinator(self, plan=None):
        return Coordinator(self.fake.exe, plan or self.plan, self.cfg, self.repo, "trunk", NOW)

    def work(self, c, tid, extra=None):
        """Play the worker of a running task: write its files (and any extra ones) in its worktree."""
        for rel, text in {**WORK[tid], **(extra or {})}.items():
            path = os.path.join(c.running[tid]["worktree"], rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)

    def done(self, c, tid, outcome="succeeded", output=""):
        self.fake.finish(c.running[tid]["dispatch"], outcome, output)

    def commands(self):
        return [a[1] for a in self.fake.calls()]

    def starts(self):
        return [a for a in self.fake.calls() if a[1] == "worker-start"]

    def started(self):
        return [a[a.index("--task") + 1] for a in self.starts()]

    def test_independent_tasks_dispatched_together(self):
        plan = copy.deepcopy(self.plan)
        for t in plan["tasks"]:
            t["deps"] = []
        c = self.coordinator(plan)
        c.create()
        c.dispatch()
        self.assertEqual(sorted(self.started()), sorted(c.ids.values()))
        self.assertNotIn("check", self.commands())  # both started before either reported
        for tid in ("T-1", "T-2"):
            self.work(c, tid)
            self.done(c, tid)
        c.handle()
        self.assertEqual(c.accepted, {"T-1", "T-2"})

    def test_dependent_waits_for_accepted_dep(self):
        c = self.coordinator()
        c.create()
        c.dispatch()
        self.assertEqual(self.started(), [c.ids["T-1"]])
        self.work(c, "T-1", OUT_OF_SCOPE)
        self.done(c, "T-1")
        c.call("gate-resolve", "--id", c.gates["T-2"], "--resolution", "resolved early")
        self.assertEqual(self.fake.state()["tasks"][c.ids["T-1"]]["status"], "completed")
        self.assertIn(c.ids["T-2"], [t["id"] for t in c.call("task-list", "--ready")["tasks"]])
        c.handle()  # QA fails: T-1 is completed in Orca but not accepted
        c.dispatch()
        self.assertNotIn(c.ids["T-2"], self.started())
        self.work(c, "T-1")
        self.done(c, "T-1")
        c.handle()
        c.dispatch()
        self.assertEqual(self.started(), [c.ids["T-1"], c.ids["T-1"], c.ids["T-2"]])

    def test_failed_verify_does_not_resolve_gate(self):
        c = self.coordinator()
        c.create()
        c.dispatch()
        self.work(c, "T-1", OUT_OF_SCOPE)
        self.done(c, "T-1")
        c.handle()
        scope = next(x for x in c.verdicts["T-1"]["checks"] if x["name"] == "scope")
        self.assertFalse(scope["passed"])
        self.assertIn("README.md", scope["detail"])
        self.assertNotIn("gate-resolve", self.commands())
        self.assertEqual(self.fake.state()["gates"][c.gates["T-2"]]["status"], "pending")
        updates = [a for a in self.fake.calls() if a[1] == "task-update" and c.ids["T-1"] in a]
        self.assertIn("failed", updates[0])
        # control: a passing attempt does resolve it
        c.dispatch()
        self.work(c, "T-1")
        self.done(c, "T-1")
        c.handle()
        self.assertEqual(self.fake.state()["gates"][c.gates["T-2"]]["status"], "resolved")

    def test_limit_hit_falls_to_next_rung(self):
        first, second = self.cfg["ladder"][:2]
        c = self.coordinator()
        c.create()
        c.dispatch()
        self.assertEqual(c.running["T-1"]["executor"], first)
        self.done(c, "T-1", "failed", LIMIT_REFUSAL)
        c.handle()
        blocked = {e["id"]: e["blocked_until"] for e in c.cfg["executors"]}
        self.assertEqual(blocked[first], "2026-01-06")
        self.assertIsNone(blocked[second])
        c.dispatch()
        self.assertEqual(c.running["T-1"]["executor"], second)
        last = self.starts()[-1]
        self.assertEqual([last[last.index("--agent") + 1], last[last.index("--model") + 1]], second.split(":", 1))


if __name__ == "__main__":
    unittest.main()
