import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "research"))
from refresh_state import normalise  # noqa: E402


class ChipStatusTest(unittest.TestCase):
    def chips(self, raw_chips):
        rows = normalise({"picks": [], "chips": raw_chips, "transfers": {}})["chips"]
        return {r["name"]: r["status"] for r in rows}

    def test_available_played_and_blocked(self):
        got = self.chips([
            {"name": "3xc", "status_for_entry": "active", "played_by_entry": [16]},
            {"name": "freehit", "status_for_entry": "unavailable", "played_by_entry": []},
            {"name": "bboost", "status_for_entry": "available", "played_by_entry": []},
        ])
        self.assertEqual(got["3xc"], "played@16")
        self.assertEqual(got["bboost"], "available")
        # blocked by the active chip, not spent
        self.assertTrue(got["freehit"].startswith("blocked"))


if __name__ == "__main__":
    unittest.main()
