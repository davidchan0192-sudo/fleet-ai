"""The shell: finds the commands, runs one, prints one receipt.

A command is a file in commands/ with add_arguments(parser) and run(args) -> receipt.
--json and --config FILE belong to the shell and may stand anywhere on the line.
A command reads its own section of the settings file from args.settings, and the
folder that relative paths start from is args.settings_dir.
"""
import argparse
import importlib
import json
import sys
from pathlib import Path

from fleet_ai import contract

COMMANDS = Path(__file__).parent / "commands"


class Parser(argparse.ArgumentParser):
    """argparse ends with code 2 on a wrong line; here 2 means blocked, so raise instead."""

    def error(self, message):
        raise contract.InputError("USAGE", f"{message} (see {self.prog} --help)")


def files():
    """Command names and their files, unopened."""
    return {path.stem: path for path in sorted(COMMANDS.glob("*.py")) if not path.stem.startswith("_")}


def commands():
    """Command names and their first line of help, without importing them. Slow: it parses every file."""
    import ast  # only the listing needs it
    found = {}
    for name, path in files().items():
        try:
            text = ast.get_docstring(ast.parse(path.read_text("utf-8"))) or ""
        except (SyntaxError, UnicodeDecodeError):
            text = "(this file cannot be read)"
        found[name] = text.split("\n")[0]
    return found


def load_settings(path, command):
    if path is None:
        return {}, Path.cwd()
    try:
        value = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError) as problem:
        raise contract.InputError("SETTINGS_UNREADABLE", f"settings file: {problem}") from None
    section = value.get(command, {}) if isinstance(value, dict) else None
    if not isinstance(section, dict):
        raise contract.InputError("SETTINGS_INVALID", f"settings for {command} must be an object")
    return section, Path(path).resolve().parent


def shared_options():
    shared = Parser(prog="fleet-ai", add_help=False, allow_abbrev=False)
    shared.add_argument("--json", action="store_true", help="print the receipt as JSON")
    shared.add_argument("--config", metavar="FILE", help="settings file you made")
    return shared


def run(argv):
    shared, rest = shared_options().parse_known_args(argv)
    named = rest and not rest[0].startswith("-")
    known = dict.fromkeys(files(), "") if named else commands()  # only a line without a command can show the listing
    listing = "commands:\n" + "\n".join(f"  {n:<10} {t}" for n, t in known.items())
    top = Parser(prog="fleet-ai", parents=[shared_options()], allow_abbrev=False,
                 formatter_class=argparse.RawDescriptionHelpFormatter,
                 epilog=listing + "\n\nexit codes: 0 usable, 2 blocked, 1 error")
    top.add_argument("command", choices=known, metavar="command")
    if not named:
        top.parse_args(rest)
    name = top.parse_args(rest[:1]).command
    module = importlib.import_module(f"fleet_ai.commands.{name}")
    parser = Parser(prog=f"fleet-ai {name}", description=module.__doc__, allow_abbrev=False,
                    formatter_class=argparse.RawDescriptionHelpFormatter,
                    epilog="also: --json, --config FILE")
    module.add_arguments(parser)
    args = parser.parse_args(rest[1:])
    args.settings, args.settings_dir = load_settings(shared.config, name)
    return contract.check(module.run(args))


def show(value, as_json):
    if as_json:
        print(json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False))
        return
    print(f"{value['status']}: {value['next_action'] or 'nothing more to do'}")
    if value["reason_codes"]:
        print("reasons: " + ", ".join(value["reason_codes"]))
    for name, item in value["delta"].items():
        if not isinstance(item, (list, dict)):
            print(f"{name}: {item}")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        value = run(argv)
    except contract.InputError as problem:
        value = failed(argv, problem.code, str(problem))
    except Exception as problem:  # a broken command still leaves one receipt
        value = failed(argv, "INTERNAL_ERROR", f"{type(problem).__name__}: {problem}")
    show(value, "--json" in argv)
    return contract.EXIT_CODES[value["status"]]


def failed(argv, code, message):
    return contract.receipt("fleet-ai", contract.digest(argv), "error",
                            reason_codes=[code], next_action=message)
