import os
import re
import unittest

from scripts import leakscan

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS = os.path.join(REPO, "skills")
SKILL_DIR = os.path.join(SKILLS, "orca-orchestrator")
SKILL_MD = os.path.join(SKILL_DIR, "SKILL.md")
LINK = re.compile(r"\]\(([^)\s#]+)(?:#[^)]*)?\)")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _markdown_files(root):
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name.endswith(".md"):
                yield os.path.join(dirpath, name)


class SkillDocsTest(unittest.TestCase):
    def test_skill_has_frontmatter_name_and_description(self):
        text = _read(SKILL_MD)
        m = re.match(r"---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m, "SKILL.md must start with YAML frontmatter")
        front = m.group(1)
        self.assertRegex(front, r"(?m)^name: orca-orchestrator$")
        self.assertRegex(front, r"(?m)^description: \S.{40,}$")

    def test_every_script_cli_named_in_skill_exists(self):
        named = set()
        for path in _markdown_files(SKILLS):
            named.update(re.findall(r"scripts/([A-Za-z0-9_]+\.py)", _read(path)))
        self.assertTrue(named, "the skill must name the scripts it runs")
        missing = sorted(n for n in named if not os.path.isfile(os.path.join(REPO, "scripts", n)))
        self.assertEqual(missing, [])

    def test_references_linked_from_skill_exist(self):
        checked, missing = 0, []
        for path in _markdown_files(SKILL_DIR):
            for target in LINK.findall(_read(path)):
                if "://" in target or target.startswith("mailto:"):
                    continue
                full = os.path.normpath(os.path.join(os.path.dirname(path), target))
                checked += 1
                # the skill folder is installed alone, so a link out of it breaks after the copy
                if not os.path.exists(full) or not full.startswith(SKILL_DIR + os.sep):
                    missing.append(f"{os.path.relpath(path, REPO)} -> {target}")
        self.assertGreaterEqual(checked, 5, "SKILL.md must link its reference files")
        self.assertEqual(missing, [])

    def test_skill_states_queue_limit(self):
        sentences = re.split(r"(?<=[.!?])\s+", _read(SKILL_MD))
        self.assertTrue(any(all(w in s.lower() for w in ("queue", "coordinator", "limit")) for s in sentences),
                        "SKILL.md must state the accepted queue limit in one sentence")

    def test_docs_use_script_clis_not_inline_python(self):
        self.assertTrue("python3 scripts/schema.py plan plan.json" in _read(SKILL_MD),
                        "SKILL.md must validate the plan with the schema.py CLI")
        inline = [os.path.relpath(p, REPO) for p in _markdown_files(SKILLS) if "python3 -c" in _read(p)
                  and ("scripts.schema" in _read(p) or '["checks"]' in _read(p))]
        self.assertEqual(inline, [])

    def test_dependencies_are_ordering_only_unless_integrated(self):
        text = (_read(SKILL_MD) + _read(os.path.join(SKILL_DIR, "reference", "plan-format.md"))).lower()
        self.assertIn("ordering only", text)
        self.assertIn("integration branch", text)

    def test_config_writes_are_validated_before_replacing(self):
        for path in _markdown_files(SKILLS):
            text = _read(path)
            # a failed command must never leave an empty executors.json behind
            self.assertNotRegex(text, r">\s*executors\.json", path)
            self.assertNotRegex(text, r"(?<!&& )mv executors\.next\.json", path)
            for _ in re.finditer(r">\s*executors\.next\.json", text):
                self.assertIn("&& python3 scripts/schema.py executors executors.next.json && mv", text, path)

    def test_review_uses_fingerprint_script(self):
        self.assertIn("scripts/fingerprint.py", _read(os.path.join(SKILL_DIR, "reference", "qa-and-review.md")))

    def test_verify_base_is_the_merge_base_never_rev_parse_head(self):
        # HEAD read late absorbs a worker's commit, so the out-of-scope files in it pass as base
        for path in _markdown_files(SKILLS):
            self.assertNotIn("rev-parse HEAD", _read(path), path)
        self.assertIn('--base "$(git -C <worktree> merge-base <base-branch> HEAD)"',
                      _read(os.path.join(SKILL_DIR, "reference", "qa-and-review.md")))

    def test_no_private_terms(self):
        self.assertEqual(leakscan.scan(SKILLS, None), [])


if __name__ == "__main__":
    unittest.main()
