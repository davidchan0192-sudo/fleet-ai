import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from fleet_ai import cli, contract

COMMAND = '''"""A made-up command."""
from fleet_ai import contract
def add_arguments(parser):
    parser.add_argument("--answer", default="usable")
def run(args):
    if args.answer == "crash":
        raise RuntimeError("made-up fault")
    if args.answer in ("set", "nan"):
        return contract.receipt("sample", "", "usable",
                                delta={"x": {1} if args.answer == "set" else float("nan")})
    if args.answer == "wrong":
        return {"status": "usable"}
    return contract.receipt("sample", contract.digest(args.settings), args.answer,
                            reason_codes=[] if args.answer == "usable" else ["MADE_UP"])
'''


class Shell(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "sample_command.py").write_text(COMMAND, "utf-8")
        (self.folder / "broken_command.py").write_text("def (", "utf-8")
        import fleet_ai.commands as package
        for change in (mock.patch.object(cli, "COMMANDS", self.folder),
                       mock.patch.object(package, "__path__", [str(self.folder)])):
            change.start()
            self.addCleanup(change.stop)
        self.addCleanup(sys.modules.pop, "fleet_ai.commands.sample_command", None)

    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_status_decides_the_exit_code(self):
        for answer, code in (("usable", 0), ("blocked", 2), ("error", 1)):
            got, text = self.call("sample_command", "--answer", answer, "--json")
            self.assertEqual((got, json.loads(text)["status"]), (code, answer))
            self.assertEqual(set(json.loads(text)), set(contract.FIELDS))

    def test_every_failure_is_one_error_receipt(self):
        for argv, reason in ((["sample_command", "--nope"], "USAGE"), (["nope"], "USAGE"),
                             ([], "USAGE"), (["sample_command", "--answer", "crash"], "INTERNAL_ERROR"),
                             (["sample_command", "--answer", "wrong"], "INTERNAL_ERROR"),
                             (["sample_command", "--answer", "set"], "INTERNAL_ERROR"),
                             (["sample_command", "--answer", "nan"], "INTERNAL_ERROR"),
                             (["broken_command"], "INTERNAL_ERROR"),
                             (["sample_command", "--config", "absent.json"], "SETTINGS_UNREADABLE")):
            code, text = self.call(*argv, "--json")
            self.assertEqual((code, json.loads(text)["reason_codes"]), (1, [reason]), argv)

    def test_settings_and_shared_options_anywhere(self):
        path = self.folder / "settings.json"
        path.write_text('{"sample_command": {"a": 1}, "other": {"b": 2}}', "utf-8")
        for argv in (["--json", "--config", str(path), "sample_command"],
                     ["sample_command", "--config", str(path), "--json"]):
            code, text = self.call(*argv)
            self.assertEqual((code, json.loads(text)["input_digest"]), (0, contract.digest({"a": 1})))

    def test_help_lists_commands_even_when_one_is_broken(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as end:
            cli.main(["--help"])
        self.assertEqual(end.exception.code, 0)
        self.assertIn("A made-up command.", out.getvalue())
        self.assertIn("broken_command", out.getvalue())

    def test_same_input_same_receipt(self):
        self.assertEqual(contract.digest({"a": 1, "b": 2}), contract.digest({"b": 2, "a": 1}))
        self.assertEqual(self.call("sample_command", "--json"), self.call("sample_command", "--json"))


if __name__ == "__main__":
    unittest.main()
