import unittest

from jarvis.tools import build_registry
from jarvis.tools.clock import CLOCK


class ClockTest(unittest.TestCase):
    def test_clock_returns_iso_time(self):
        result = CLOCK.handler({})
        self.assertTrue(result.ok)
        self.assertIn("iso", result.data)
        self.assertTrue(result.summary)

    def test_registry_exposes_clock(self):
        names = [spec["function"]["name"] for spec in build_registry().tool_specs()]
        self.assertIn("clock.now", names)

    def test_unknown_skill_errors(self):
        result = build_registry().dispatch("nope.nope", {})
        self.assertFalse(result.ok)
        self.assertEqual(result.error["code"], "unknown_skill")


if __name__ == "__main__":
    unittest.main()
