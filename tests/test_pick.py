import json
import subprocess
import sys
import unittest
from datetime import datetime, timezone

from scripts.pick import mark_blocked, paths_overlap, pick_executor, ready_tasks

NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)


def ex(i, tier, mc, blocked=None):
    return {"id": i, "tier": tier, "max_complexity": mc, "capabilities": [], "blocked_until": blocked}


def cfg(**kw):
    c = {"executors": [ex("claude:haiku", "cheap", "low"), ex("claude:sonnet", "standard", "medium"),
                       ex("claude:opus", "strong", "high")],
         "ladder": ["claude:haiku", "claude:sonnet", "claude:opus"], "allowed_models": []}
    c.update(kw)
    return c


def task(c="low", r="low", hint=None, **kw):
    t = {"id": "T", "complexity": c, "risk": r, "executor_hint": hint, "touch_paths": [], "deps": []}
    t.update(kw)
    return t


class PickExecutor(unittest.TestCase):
    def test_picks_cheapest_that_fits(self):
        self.assertEqual(pick_executor(task("low"), cfg(), NOW), "claude:haiku")
        self.assertEqual(pick_executor(task("medium"), cfg(), NOW), "claude:sonnet")
        self.assertEqual(pick_executor(task("high"), cfg(), NOW), "claude:opus")

    def test_skips_blocked_until_in_future(self):
        c = cfg()
        c["executors"][0]["blocked_until"] = "2026-11-17"
        self.assertEqual(pick_executor(task("low"), c, NOW), "claude:sonnet")
        c["executors"][0]["blocked_until"] = "2026-11-16T00:00:00+00:00"  # expired exactly now
        self.assertEqual(pick_executor(task("low"), c, NOW), "claude:haiku")

    def test_returns_none_when_all_blocked(self):
        c = cfg()
        for e in c["executors"]:
            e["blocked_until"] = "2027-01-01"
        self.assertIsNone(pick_executor(task("low"), c, NOW))

    def test_high_risk_skips_cheap_tier(self):
        self.assertEqual(pick_executor(task("low", "high"), cfg(), NOW), "claude:sonnet")

    def test_allowlist(self):
        self.assertEqual(pick_executor(task("low"), cfg(allowed_models=["claude:opus"]), NOW), "claude:opus")

    def test_hint(self):
        self.assertEqual(pick_executor(task("low", hint="claude:sonnet"), cfg(), NOW), "claude:sonnet")
        # hint that does not fit is ignored
        self.assertEqual(pick_executor(task("high", hint="claude:haiku"), cfg(), NOW), "claude:opus")
        self.assertEqual(pick_executor(task("low", hint=7), cfg(), NOW), "claude:haiku")

    def test_mark_blocked(self):
        c = cfg()
        n = mark_blocked(c, "claude:haiku", "2026-12-01")
        self.assertEqual(n["executors"][0]["blocked_until"], "2026-12-01")
        self.assertIsNone(c["executors"][0]["blocked_until"])
        with self.assertRaises(ValueError):
            mark_blocked(c, "claude:nope", "2026-12-01")


def plan(*ts):
    return {"tasks": [dict(t) for t in ts]}


def T(i, deps=(), paths=()):
    return {"id": i, "deps": list(deps), "touch_paths": list(paths)}


class Ready(unittest.TestCase):
    def test_ready_tasks_requires_accepted_deps(self):
        p = plan(T("a"), T("b", ["a"]))
        self.assertEqual(ready_tasks(p, set(), set()), ["a"])
        self.assertEqual(ready_tasks(p, {"a"}, set()), ["b"])

    def test_ready_tasks_excludes_path_overlap(self):
        p = plan(T("a", paths=["src/a.py"]), T("b", paths=["docs"]))
        self.assertEqual(ready_tasks(p, set(), {"src"}), ["b"])

    def test_no_two_overlapping_in_one_call(self):
        p = plan(T("a", paths=["src"]), T("b", paths=["src/x.py"]), T("c", paths=["z"]))
        self.assertEqual(ready_tasks(p, set(), set()), ["a", "c"])


class Overlap(unittest.TestCase):
    def test_cases(self):
        self.assertTrue(paths_overlap("src", "src/a.py"))
        self.assertTrue(paths_overlap("src/", "src/a.py"))
        self.assertTrue(paths_overlap("src/a.py", "src/a.py"))
        self.assertFalse(paths_overlap("src", "srcx/a.py"))
        self.assertTrue(paths_overlap("src/*.py", "src/a.py"))
        self.assertTrue(paths_overlap("src/a.py", "src/*.py"))
        self.assertFalse(paths_overlap("src/a.py", "docs/a.py"))

    def test_spaces_and_unicode(self):
        self.assertTrue(paths_overlap("my docs", "my docs/ação.md"))
        self.assertTrue(paths_overlap("my docs/*.md", "my docs/ação.md"))
        self.assertFalse(paths_overlap("my docs", "my docs2/x"))


class Cli(unittest.TestCase):
    def test_cli(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            pp, cp = os.path.join(d, "p.json"), os.path.join(d, "c.json")
            with open(pp, "w") as f:
                json.dump(plan(T("a"), T("b", ["a"])), f)
            with open(cp, "w") as f:
                json.dump(cfg(), f)
            run = lambda *a: subprocess.run([sys.executable, "scripts/pick.py", *a], capture_output=True, text=True)
            r = run("ready", "--plan", pp, "--accepted", "a", "--active-paths", "")
            self.assertEqual(r.stdout.split(), ["b"])
            p2 = plan(dict(task("low"), id="a"))
            with open(pp, "w") as f:
                json.dump(p2, f)
            self.assertEqual(run("executor", "--plan", pp, "--task", "a", "--config", cp).stdout.strip(), "claude:haiku")
            r = run("block", "--config", cp, "--executor", "claude:haiku", "--until", "2027-01-01")
            self.assertEqual(json.loads(r.stdout)["executors"][0]["blocked_until"], "2027-01-01")


class BlockCli(unittest.TestCase):
    def setUp(self):
        import tempfile, os
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.cp = os.path.join(self._td.name, "c.json")
        with open(self.cp, "w") as f:
            json.dump(cfg(), f)
        self.script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "pick.py")

    def block(self, executor, until):
        return subprocess.run([sys.executable, self.script, "block", "--config", self.cp,
                               "--executor", executor, "--until", until], capture_output=True, text=True)

    def assert_clean_failure(self, r):
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertTrue(r.stderr.startswith("error: "), r.stderr)

    def test_unknown_executor_fails_cleanly(self):
        self.assert_clean_failure(self.block("claude:nope", "2027-01-01"))

    def test_bad_until_fails_cleanly(self):
        for bad in ("tomorrow", "2027-13-45", ""):
            self.assert_clean_failure(self.block("claude:haiku", bad))

    def test_good_call_prints_new_config(self):
        r = self.block("claude:haiku", "2027-01-01")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["executors"][0]["blocked_until"], "2027-01-01")


if __name__ == "__main__":
    unittest.main()
