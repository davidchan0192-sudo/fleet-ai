import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from shop.orders import bill  # noqa: E402


class Orders(unittest.TestCase):
    def test_orders(self):
        self.assertEqual(bill(["pen", "pad"]), 627)
