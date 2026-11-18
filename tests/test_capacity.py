import unittest

from scripts import capacity
from scripts.schema import validate_plan

MEMINFO = "MemTotal:       16000000 kB\nMemAvailable:    4000000 kB\nSwapTotal:       2097152 kB\nSwapFree:        1048576 kB\n"


class CapacityTest(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(capacity.parse_macos_free_pct("System-wide memory free percentage: 63%"), 63.0)
        self.assertEqual(capacity.parse_macos_swap_mb("vm.swapusage: total = 2048.00M  used = 1.5G  free = 1.0M"), 1536.0)
        self.assertEqual(capacity.parse_meminfo(MEMINFO), (25.0, 1024.0))
        self.assertEqual(capacity.parse_meminfo("garbage"), (None, None))

    def test_decide(self):
        self.assertEqual(capacity.decide(40, 0, 15, None)[0], True)
        self.assertEqual(capacity.decide(10, 0, 15, None)[0], False)
        self.assertEqual(capacity.decide(40, 5000, 15, 4096)[0], False)
        self.assertEqual(capacity.decide(40, 5000, 15, None)[0], True)  # swap only counts when a limit is set
        self.assertIsNone(capacity.decide(None, None, 15, None)[0])

    def test_max_parallel_validation(self):
        base = {"id": "p", "title": "p", "tasks": []}
        bad = 'plan.max_parallel must be "auto" or a whole number, 1 or more'
        for v in (0, -1, True, "many", 2.5):
            self.assertIn(bad, validate_plan({**base, "max_parallel": v}), v)
        for v in ("auto", 1, 8):
            self.assertNotIn(bad, validate_plan({**base, "max_parallel": v}), v)


if __name__ == "__main__":
    unittest.main()
