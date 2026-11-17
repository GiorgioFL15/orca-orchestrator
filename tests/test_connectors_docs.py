import json
import os
import re
import shutil
import subprocess
import unittest

from scripts import leakscan

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONNECTORS = os.path.join(REPO, "connectors")
STATE = os.path.join(REPO, ".orca-orchestrator")
EXAMPLE = os.path.join(STATE, "board.example.json")
UNTESTED = "Contract defined, not tested."


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


class ConnectorDocsTest(unittest.TestCase):
    def test_contract_lists_four_operations(self):
        text = _read(os.path.join(CONNECTORS, "CONTRACT.md"))
        for op in ("read_board", "create_card", "update_card", "archive_card"):
            self.assertIn(op, text)
        self.assertRegex(text, r"update_card[^\n]*`key`")
        self.assertIn("adoptable", text)
        self.assertRegex(text, r"parent equals")
        for word in ("todo", "doing", "done", "blocked", "pr_link", "executor", "result", "board.json"):
            self.assertIn(word, text)
        self.assertRegex(text.lower(), r"never starts? work")

    def test_skill_applies_card_lifecycle(self):
        skill = _read(os.path.join(REPO, "skills", "orca-orchestrator", "SKILL.md"))
        for word in ("board.json", "`doing`", "`done`", "`blocked`", "archive_card", "create_card"):
            self.assertIn(word, skill)
        self.assertNotIn("Notion is tested", skill)
        self.assertLessEqual(len(skill.splitlines()), 125)

    def test_untested_connectors_are_marked(self):
        for name in ("jira.md", "trello.md"):
            self.assertEqual(_read(os.path.join(CONNECTORS, name)).splitlines()[0], UNTESTED, name)

    def test_notion_status_is_pending_or_dated(self):
        text = _read(os.path.join(CONNECTORS, "notion.md"))
        self.assertRegex(text, r"(?m)^Status: (contract written; manual run by the maintainer pending\.|"
                               r"tested manually on \d{4}-\d{2}-\d{2}\b.*)$")

    def test_notion_doc_has_no_ids_or_urls(self):
        self.assertEqual(leakscan.scan(CONNECTORS, None), [])
        self.assertEqual(leakscan.scan(STATE, None), [])
        notion = _read(os.path.join(CONNECTORS, "notion.md"))
        self.assertNotRegex(notion, r"https?://")
        self.assertIn("equals filter", notion)
        self.assertIn("parent equals", notion)

    def test_board_example_is_valid_json(self):
        with open(EXAMPLE, encoding="utf-8") as f:
            data = json.load(f)
        for key in ("connector", "board", "status_values", "fields"):
            self.assertIn(key, data)
        self.assertIn("id", data["board"])
        self.assertEqual(set(data["status_values"]), {"todo", "doing", "done", "blocked"})
        self.assertEqual(set(data["fields"]), {"key", "status", "executor", "pr_link", "result"})
        for s in _strings(data):
            self.assertNotIn("://", s)
            self.assertTrue(re.fullmatch(r"<[a-z0-9-]+>|[A-Za-z_]+", s), s)

    def test_board_json_is_gitignored_but_example_is_not(self):
        if shutil.which("git") is None:
            self.skipTest("git is not available")
        if subprocess.run(["git", "-C", REPO, "rev-parse", "--is-inside-work-tree"],
                          capture_output=True, text=True).stdout.strip() != "true":
            self.skipTest("the checkout is not inside a git work tree, so .gitignore rules do not apply")

        def ignored(rel):
            return subprocess.run(["git", "-C", REPO, "check-ignore", "-q", rel],
                                  capture_output=True).returncode == 0
        self.assertTrue(ignored(".orca-orchestrator/board.json"))
        self.assertFalse(ignored(".orca-orchestrator/board.example.json"))


if __name__ == "__main__":
    unittest.main()
