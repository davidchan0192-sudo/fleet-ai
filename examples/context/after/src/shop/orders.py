"""Made-up orders."""
import json
from pathlib import Path

from shop.prices import total

LIST = Path(__file__).resolve().parents[2] / "data" / "items.json"


def bill(names):
    items = json.loads(LIST.read_text("utf-8"))
    return sum(total(items[name]) for name in names)
