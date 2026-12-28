import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from shop.labels import label  # noqa: E402


class Labels(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(label("pen", 150), "PEN 1.50")
