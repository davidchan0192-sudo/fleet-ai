"""The same as test_release_next, after a killed inverse; a file of its own so that both can run at once."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_release_next import NextCase  # noqa: E402


class NextInverse(NextCase):
    def test_after_a_killed_inverse(self):
        self.every_kill("inverse")


if __name__ == "__main__":
    unittest.main()
