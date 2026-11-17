import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import schema

ROOT = Path(__file__).resolve().parent.parent


def task(i, deps=(), paths=None):
    return {"id": i, "title": "t", "change": "c", "acceptance": "a",
            "touch_paths": paths if paths is not None else [f"src/{i}.py"],
            "deps": list(deps), "checks": ["true"], "complexity": "low",
            "risk": "low", "executor_hint": "claude:sonnet"}


def plan(*tasks):
    return {"id": "p", "title": "P", "tasks": list(tasks)}


def execs():
    return {"executors": [
        {"id": "claude:sonnet", "tier": "standard", "max_complexity": "medium",
         "capabilities": ["edit"], "blocked_until": None},
        {"id": "cursor:composer", "tier": "cheap", "max_complexity": "low",
         "capabilities": [], "blocked_until": "2026-12-01"}],
        "ladder": ["cursor:composer", "claude:sonnet"], "allowed_models": []}


class PlanTests(unittest.TestCase):
    def test_valid_plan_has_no_errors(self):
        self.assertEqual(schema.validate_plan(plan(task("T-1"), task("T-2", ["T-1"]))), [])

    def test_plan_rejects_dependency_cycle(self):
        errs = schema.validate_plan(plan(task("T-1", ["T-2"]), task("T-2", ["T-1"])))
        self.assertTrue(any("cycle" in e for e in errs), errs)

    def test_plan_rejects_unknown_dep(self):
        errs = schema.validate_plan(plan(task("T-1", ["T-9"])))
        self.assertTrue(any("T-9" in e for e in errs), errs)

    def test_plan_rejects_overlapping_touch_paths_between_independent_tasks(self):
        errs = schema.validate_plan(plan(task("T-1", paths=["src/a.py"]), task("T-2", paths=["src/a.py"])))
        self.assertTrue(any("overlap" in e for e in errs), errs)

    def test_overlap_allowed_when_dependent_transitively(self):
        p = plan(task("T-1", paths=["a"]), task("T-2", ["T-1"]), task("T-3", ["T-2"], paths=["a"]))
        self.assertEqual(schema.validate_plan(p), [])

    def test_plan_rejects_bad_enum_and_missing_field(self):
        t = task("T-1")
        t["risk"] = "huge"
        del t["checks"]
        errs = schema.validate_plan(plan(t))
        self.assertTrue(any("risk" in e for e in errs) and any("checks" in e for e in errs), errs)

    def test_non_string_task_id_returns_error(self):
        for bad in (["T-1"], {"a": 1}):
            t = task("T-1")
            t["id"] = bad
            self.assertTrue(schema.validate_plan(plan(t, task("T-2"))))

    def test_non_string_dep_entry_returns_error(self):
        errs = schema.validate_plan(plan(task("T-1", [["T-1"]])))
        self.assertTrue(errs)

    def test_duplicate_task_id_returns_error(self):
        errs = schema.validate_plan(plan(task("T-1"), task("T-1")))
        self.assertTrue(any("duplicate" in e for e in errs), errs)

    def test_self_dependency_returns_cycle_error(self):
        errs = schema.validate_plan(plan(task("T-1", ["T-1"])))
        self.assertTrue(any("cycle" in e for e in errs), errs)

    def test_checks_accept_strings_and_objects(self):
        t = task("T-1")
        t["checks"] = ["true", {"cmd": "make test"}, {"name": "lint", "cmd": "make lint", "required": False}]
        self.assertEqual(schema.validate_plan(plan(t)), [])

    def test_checks_reject_malformed_entries(self):
        for bad in ("", "  ", 42, None, ["true"], {"name": "x"}, {"cmd": ""}, {"cmd": 1},
                    {"cmd": "x", "name": 3}, {"cmd": "x", "required": "no"}):
            t = task("T-1")
            t["checks"] = ["true", bad]
            errs = schema.validate_plan(plan(t))
            self.assertTrue(any("checks[1]" in e for e in errs), (bad, errs))


class ExecutorTests(unittest.TestCase):
    def test_valid_executors(self):
        self.assertEqual(schema.validate_executors(execs()), [])

    def test_executors_reject_unknown_provider(self):
        c = execs()
        c["executors"][0]["id"] = "openai:gpt"
        self.assertTrue(schema.validate_executors(c))

    def test_executors_ladder_must_reference_defined_ids(self):
        c = execs()
        c["ladder"].append("claude:ghost")
        self.assertTrue(any("ghost" in e for e in schema.validate_executors(c)))

    def test_executors_reject_bad_blocked_until(self):
        c = execs()
        c["executors"][0]["blocked_until"] = "tomorrow"
        self.assertTrue(schema.validate_executors(c))

    def test_non_string_ladder_entry_returns_error(self):
        c = execs()
        c["ladder"].append(["a"])
        self.assertTrue(schema.validate_executors(c))

    def test_duplicate_executor_id_returns_error(self):
        c = execs()
        c["executors"].append(dict(c["executors"][0]))
        self.assertTrue(any("duplicate" in e for e in schema.validate_executors(c)))


class TemplateTests(unittest.TestCase):
    def test_templates_are_valid(self):
        load = lambda n: json.loads((ROOT / "templates" / n).read_text())
        self.assertEqual(schema.validate_plan(load("plan.json")), [])
        self.assertEqual(schema.validate_executors(load("executors.json")), [])


class CliTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)

    def put(self, name, text):
        p = os.path.join(self._td.name, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = schema.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_valid_templates_exit_0(self):
        self.assertEqual(self.main("plan", str(ROOT / "templates" / "plan.json"))[0], 0)
        self.assertEqual(self.main("executors", str(ROOT / "templates" / "executors.json"))[0], 0)

    def test_script_runs_as_a_command(self):
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "schema.py"), "plan",
                            self.put("p.json", json.dumps(plan(task("T-1", ["T-9"]))))],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("unknown dep T-9", p.stdout)

    def test_invalid_plan_exits_1_with_errors_one_per_line(self):
        t = task("T-1", ["T-9"])
        t["risk"] = "huge"
        code, out, _ = self.main("plan", self.put("p.json", json.dumps(plan(t))))
        self.assertEqual(code, 1)
        lines = out.splitlines()
        self.assertTrue(any("unknown dep T-9" in x for x in lines), out)
        self.assertTrue(any("risk must be" in x for x in lines), out)

    def test_invalid_executors_exit_1(self):
        c = execs()
        c["ladder"].append("claude:ghost")
        code, out, _ = self.main("executors", self.put("e.json", json.dumps(c)))
        self.assertEqual(code, 1)
        self.assertIn("ghost", out)

    def test_missing_or_invalid_json_exits_2(self):
        for path in (os.path.join(self._td.name, "absent.json"), self.put("bad.json", "{not json")):
            code, out, err = self.main("plan", path)
            self.assertEqual(code, 2, path)
            self.assertEqual(out, "")
            self.assertIn("file", err)

    def test_unknown_subcommand_exits_2(self):
        self.assertEqual(self.main("bogus", str(ROOT / "templates" / "plan.json"))[0], 2)


if __name__ == "__main__":
    unittest.main()
