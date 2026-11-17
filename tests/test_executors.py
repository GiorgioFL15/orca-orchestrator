import contextlib
import io
import unittest

from scripts import executors, schema

CURSOR_SAMPLE = (
    "Available models\n\n"
    "composer-2.5 - Composer 2.5​\n"
    "gpt-x-high - GPT X High\n"
    "opus-x - Opus X\n"
)


def fake_run(claude=(0, "1.0"), cursor=(0, CURSOR_SAMPLE)):
    def run(argv):
        return claude if argv[0] == "claude" else cursor
    return run


class ExecutorTests(unittest.TestCase):
    def test_discover_parses_cursor_model_list(self):
        ids = [e["id"] for e in executors.discover(fake_run())]
        self.assertIn("cursor:composer-2.5", ids)
        self.assertIn("cursor:gpt-x-high", ids)
        self.assertNotIn("cursor:Available models", ids)

    def test_discover_marks_cursor_unavailable_when_cli_errors(self):
        found = executors.discover(fake_run(cursor=(127, "")))
        self.assertFalse([e for e in found if e["id"].startswith("cursor:")])
        self.assertTrue(found)

    def test_discover_finds_claude_when_binary_runs(self):
        ids = [e["id"] for e in executors.discover(fake_run(cursor=(127, "")))]
        self.assertEqual(ids, ["claude:opus", "claude:sonnet", "claude:haiku"])
        self.assertEqual(executors.discover(fake_run((127, ""), (127, ""))), [])

    def test_propose_orders_by_tier(self):
        cfg = executors.propose_ladder(executors.discover(fake_run()))
        self.assertEqual(schema.validate_executors(cfg), [])
        tiers = {e["id"]: e["tier"] for e in cfg["executors"]}
        order = [tiers[i] for i in cfg["ladder"]]
        self.assertEqual(order, sorted(order, key=["cheap", "standard", "strong"].index))
        self.assertEqual(tiers["claude:haiku"], "cheap")
        self.assertEqual(tiers["claude:opus"], "strong")
        self.assertEqual(tiers["cursor:gpt-x-high"], "standard")

    def test_strong_words_win_over_cheap_words(self):
        self.assertEqual(executors.tier_of("cursor:opus-x-fast"), "strong")
        self.assertEqual(executors.tier_of("cursor:composer-max"), "strong")
        self.assertEqual(executors.tier_of("cursor:gpt-x-low"), "cheap")
        self.assertEqual(executors.tier_of("cursor:gpt-x-fast"), "standard")  # "fast" says nothing about cost

    def test_propose_respects_allowed_models(self):
        found = executors.discover(fake_run())
        cfg = executors.propose_ladder(found, allowed=["claude:sonnet"])
        self.assertEqual([e["id"] for e in cfg["executors"]], ["claude:sonnet"])
        self.assertEqual(cfg["allowed_models"], ["claude:sonnet"])
        self.assertEqual(schema.validate_executors(cfg), [])

    def test_propose_raises_when_nothing_discovered(self):
        with self.assertRaisesRegex(ValueError, "no executors"):
            executors.propose_ladder(executors.discover(fake_run((127, ""), (127, ""))))

    def test_propose_raises_when_allowlist_filters_everything(self):
        with self.assertRaisesRegex(ValueError, "no executors"):
            executors.propose_ladder(executors.discover(fake_run()), allowed=["claude:nope"])

    def test_cli_propose_exits_nonzero_when_empty(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(executors.main(["propose"], run=fake_run((127, ""), (127, ""))), 1)
        self.assertIn("error:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
