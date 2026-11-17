"""The publish gate's automatic part: no leaks, honest README, a valid toy example."""
import json
import os
import re
import unittest

from scripts import leakscan
from scripts.schema import validate_executors, validate_plan

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOY = os.path.join(REPO, "examples", "toy-repo")
README = os.path.join(REPO, "README.md")
UNBACKED = ("tested with cursor", "was tested", "tested: limit detection")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class ReleaseTest(unittest.TestCase):
    def test_repo_is_clean_of_secrets_and_private_patterns(self):
        self.assertEqual(leakscan.scan(REPO, None), [])

    def test_readme_states_untested_items(self):
        readme = _read(os.path.join(REPO, "README.md"))
        self.assertIn("Contract defined, not tested.", readme)
        self.assertIn("not yet recorded", readme)
        self.assertNotIn("Notion connector: tested", readme)

    def test_notion_status_and_readme_row_agree(self):
        status = next(x for x in _read(os.path.join(REPO, "connectors", "notion.md")).splitlines()
                      if x.startswith("Status:"))
        row = next(x for x in _read(README).splitlines() if x.startswith("| Notion connector"))

        def state(s):  # "pending", or the run date(s) it names
            return "pending" if "pending" in s else re.findall(r"\d{4}-\d{2}-\d{2}", s)[:1]
        self.assertTrue(state(status), "notion.md must say pending or give the run date")
        self.assertEqual(state(status), state(row))

    def test_docs_make_no_unbacked_tested_claims(self):
        paths = [README] + [os.path.join(d, n) for d, _, ns in os.walk(os.path.join(REPO, "skills")) for n in ns]
        bad = [os.path.relpath(p, REPO) for p in paths if any(u in _read(p).lower() for u in UNBACKED)]
        self.assertEqual(bad, [])

    def test_toy_example_is_valid(self):
        plan = json.loads(_read(os.path.join(TOY, "plan.json")))
        self.assertEqual(validate_plan(plan), [])
        self.assertEqual(validate_executors(json.loads(_read(os.path.join(TOY, "executors.example.json")))), [])
        tasks = {t["id"]: t for t in plan["tasks"]}
        self.assertEqual(tasks["T-2"]["deps"], ["T-1"])
        self.assertFalse(set(tasks["T-1"]["touch_paths"]) & set(tasks["T-2"]["touch_paths"]))
        self.assertTrue(all("python3 -m unittest" in c for t in tasks.values() for c in t["checks"]))


if __name__ == "__main__":
    unittest.main()
