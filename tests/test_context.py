"""The tests to run are always the whole suite. The hint puts test files near the change first and promises nothing."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from fleet_ai.commands import context  # noqa: E402

PLAIN = "python3 -B -m unittest discover -s tests"
TOML = f'[module]\nname = "made-up"\n[[test.suite]]\nname = "all"\nrun = "{PLAIN}"\n'
OTHER = "import unittest\nclass T(unittest.TestCase):\n    def test_other(self): pass\n"


class Tests(unittest.TestCase):
    def pack(self, files, change, suite=TOML):
        """Pack made-up files. change maps a path to its new text, or to None when it is deleted."""
        with tempfile.TemporaryDirectory() as folder:
            base, module = Path(folder).resolve() / "base", Path(folder).resolve() / "module"
            for name, text in {"module.toml": suite, "tests/test_other.py": OTHER, **files}.items():
                path = base / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, "utf-8")
            shutil.copytree(base, module)
            for name, text in change.items():
                path = module / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.unlink() if text is None else path.write_text(text, "utf-8")
            delta = context.pack(module, base)
        self.assertEqual((delta["tests"]["run"], delta["tests"]["note"]), ("full suite", context.HINT))
        return delta

    def first(self, files, change):
        return [Path(row["path"]).stem.removeprefix("test_") for row in self.pack(files, change)["tests"]["look_first"]]

    def test_the_whole_suite_whatever_changed(self):
        files = {"src/low.py": "X = 1\n", "tests/test_low.py": "import low\n", "README.md": "x"}
        for change in ({}, {"README.md": "y"}, {"src/low.py": "X = 2\n"}, {"src/low.py": None}, {"src/low.py": "def ("},
                       {"module.toml": TOML + "\n"}):
            delta = self.pack(files, change)
            self.assertEqual(set(delta["tests"]), {"run", "commands", "note", "suite_understood", "test_files", "look_first"})
            self.assertEqual([row["run"] for row in delta["route"]["suites"]], [PLAIN])
            self.assertEqual(delta["tests"]["test_files"], 2)
        self.assertIn("a test that is not in it may still fail", context.HINT)

    def test_fewest_steps_first_and_each_step_shown(self):
        files = {"src/pkg/low.py": "X = 1\n", "src/pkg/mid.py": "\nfrom . import low\n", "src/pkg/top.py": "import pkg.mid as m\n",
                 "tests/test_a.py": "from pkg.top import m\n", "tests/test_b.py": "def f():\n    from pkg import low\n",
                 "tests/test_c.py": "x('pkg.low.X')\n", "tests/test_d.py": "import pkg.mid\n"}
        change = {"src/pkg/low.py": "X = 2\n"}
        self.assertEqual(self.first(files, change), ["b", "c", "d", "a"])
        self.assertEqual(self.pack(files, change)["tests"]["look_first"][-1]["why"], [
            {"kind": "imports", "line": 1, "from": "tests/test_a.py", "to": "src/pkg/top.py"},
            {"kind": "imports", "line": 1, "from": "src/pkg/top.py", "to": "src/pkg/mid.py"},
            {"kind": "imports", "line": 2, "from": "src/pkg/mid.py", "to": "src/pkg/low.py"}])
        self.assertEqual(self.first(files, {"src/pkg/low.py": None}), ["b", "c", "d", "a"])  # deleted, still imported

    def test_the_line_that_holds_the_imported_name(self):
        files = {"src/pkg/__init__.py": "", "src/pkg/low.py": "", "tests/test_a.py": "from pkg import (\n    other,\n    low,\n)\n",
                 "tests/test_b.py": "import os, \\\n    pkg.low\n"}
        lines = {(row["from"], row["to"]): row["line"] for row in self.pack(files, {"src/pkg/low.py": "X = 1\n", "src/pkg/__init__.py": "\n"})["edges"]}
        self.assertEqual(lines, {("tests/test_a.py", "src/pkg/__init__.py"): 1, ("tests/test_a.py", "src/pkg/low.py"): 3,
                                 ("tests/test_b.py", "src/pkg/__init__.py"): 2, ("tests/test_b.py", "src/pkg/low.py"): 2})

    def test_names_of_files_and_commands(self):
        files = {"src/cmds/pay.py": "", "data/in/rows.json": "1", "more/rows.json": "1", "src/pkg/__init__.py": "", "src/pkg/__main__.py": "",
                 "src/pkg/one.py": "", "tests/test_a.py": "run(['pay', '--now'])\n", "tests/test_b.py": "p = HERE / 'rows.json'\n",
                 "tests/test_c.py": "open('../data/in/rows.json')\n", "tests/test_d.py": "import pkg.one\nif __name__ == '__main__': pass\n"}
        self.assertEqual(self.first(files, {"src/cmds/pay.py": "X = 1\n"}), ["a"])
        self.assertEqual(self.first(files, {"data/in/rows.json": "2"}), ["b", "c"])
        self.assertEqual(self.first(files, {"more/rows.json": "2"}), ["b"])
        self.assertEqual(self.first(files, {"src/pkg/__init__.py": "X = 1\n"}), ["d"])
        self.assertEqual(self.first(files, {"src/pkg/__main__.py": "X = 1\n"}), [])

    def test_a_changed_test_is_first(self):
        look = self.pack({}, {"tests/test_new.py": "import test_other\n", "tests/test_other.py": OTHER + "\n"})["tests"]["look_first"]
        self.assertEqual(look, [{"path": f"tests/test_{n}.py", "why": [{"kind": "changed", "from": f"tests/test_{n}.py"}]} for n in ("new", "other")])

    def test_only_the_plain_unittest_form_is_understood(self):
        files = {"src/low.py": "", "tests/test_low.py": "import low\n"}
        for run in ("python3 -B -W error::SyntaxWarning -m unittest discover -s tests", "py -3 -m unittest discover -s tests -p test*.py"):
            self.assertTrue(self.pack(files, {}, TOML.replace(PLAIN, run))["tests"]["suite_understood"], run)
        for run in ("make test", "python3 -m pytest tests", PLAIN + " && ./more.sh", PLAIN + " -k low", PLAIN + " -s src", PLAIN + "; x",
                    "python3 -m unittest discover -s ../tests", "python3 -m unittest discover 'tests", "python3 wrap.py -m unittest discover -s tests",
                    "python3 -W error::low.Warn -m unittest discover -s tests", "./python3 -m unittest discover -s tests",
                    "X=1 " + PLAIN, "python3 -c 1 -m unittest discover -s tests", "python3 -m unittest discover -s $HOME"):
            delta = self.pack(files, {"src/low.py": "X = 1\n"}, TOML.replace(PLAIN, run))
            self.assertEqual((delta["tests"]["suite_understood"], delta["tests"]["test_files"]), (False, None), run)
            self.assertEqual([row["path"] for row in delta["tests"]["look_first"]], ["tests/test_low.py"])


if __name__ == "__main__":
    unittest.main()
