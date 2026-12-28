import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from shop.prices import total  # noqa: E402


class Prices(unittest.TestCase):
    def test_prices(self):
        self.assertEqual(total(200), 220)
