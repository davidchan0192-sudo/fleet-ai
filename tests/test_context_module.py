"""The pack for this module itself. It copies the whole folder."""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE / "src"))
from fleet_ai import cli  # noqa: E402


class RealModule(unittest.TestCase):
    def test_one_command_of_this_module(self):
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "copy"
            shutil.copytree(MODULE, copy, ignore=shutil.ignore_patterns("__pycache__"))
            with open(copy / "src/fleet_ai/commands/salvage.py", "a", encoding="utf-8") as file:
                file.write("# a comment\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(["context", "pack", "--module", str(copy), "--base", str(MODULE), "--json"])
        value = json.loads(out.getvalue())
        self.assertEqual((value["status"], value["reason_codes"]), ("usable", []))
        self.assertIn("run the full suite", value["next_action"])
        self.assertTrue(value["delta"]["tests"]["suite_understood"])
        self.assertIn("tests/test_salvage.py", [row["path"] for row in value["delta"]["tests"]["look_first"]])


if __name__ == "__main__":
    unittest.main()
