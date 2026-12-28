"""One disposable store per test, driven through the same parser and run() as the command line."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
MODULE = Path(__file__).resolve().parent.parent
ROOT = MODULE / "src/fleet_ai/commands"  # where continuity.py is
sys.path[:0] = [str(MODULE / "src"), str(ROOT)]
import continuity  # noqa: E402
from fleet_ai import cli  # noqa: E402

FIXTURES = MODULE / "examples/continuity"
R1, R2, R3 = "a" * 64, "b" * 64, "c" * 64
PARSER = cli.Parser(prog="continuity", allow_abbrev=False)
continuity.add_arguments(PARSER)
ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(MODULE / "src")}
TABLES = ("seat", "profile", "binding", "task", "event", "effect")


def options(values):
    return [part for name, value in values.items() if value is not None for part in ("--" + name, str(value))]


class StoreCase(unittest.TestCase):
    profiles = "ab"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = self.folder / "store.db"
        self.count = 0
        self.ok("init", template=FIXTURES / "seats.json")
        for letter in self.profiles:
            self.ok("roster load", FIXTURES / f"roster-{letter}.json")

    def words(self, action, *where, **values):
        return [*action.split(), *map(str, where), "--store", str(self.store), *options(values)]

    def do(self, action, *where, **values):
        args = PARSER.parse_args(self.words(action, *where, **values))
        args.settings, args.settings_dir = {}, self.folder
        return continuity.contract.check(continuity.run(args))

    def ok(self, action, *where, **values):
        value = self.do(action, *where, **values)
        self.assertEqual(value["status"], "usable", value)
        return value["delta"]

    def no(self, code, action, *where, **values):
        """Refused with exactly this code, a next action, and nothing changed."""
        before = self.rows()
        value = self.do(action, *where, **values)
        self.assertEqual((value["status"], value["reason_codes"]), ("blocked", [code]), value)
        self.assertTrue(value["next_action"])
        self.assertEqual(self.rows(), before)
        return value

    def event(self):
        self.count += 1
        return f"ev-{self.count}"

    def act(self, action, work="W-1", profile="profile-a", generation=1, **values):
        """A write's usual options; the result still goes through ok() or no()."""
        return (action, work), {"profile": profile, "generation": generation, "event": self.event(), **values}

    def yes(self, action, work="W-1", **values):
        where, named = self.act(action, work, **values)
        return self.ok(*where, **named)

    def refuse(self, code, action, work="W-1", **values):
        where, named = self.act(action, work, **values)
        return self.no(code, *where, **named)

    def add(self, work="W-1", lane=1):
        return self.yes("task add", work, module=f"module-{lane}", goal="made-up goal", engineer=f"engineer-{lane}")

    def passed(self, work="W-1", lane=1, digest=R1):
        self.add(work, lane)
        self.yes("claim", work, seat=f"engineer-{lane}")
        self.yes("submit", work, digest=digest)
        return self.yes("verdict", work, seat=f"reviewer-{lane}", digest=digest, result="pass", evidence="made-up:verdict")

    def checkpoint(self, work="W-1", digest=R1, reviewed=R1, **values):
        values = {"next": "engineer-1: release R1", "prior": self.task(work)["last_event"], **values}
        return self.yes("checkpoint", work, artifact=digest, reviewed=reviewed, **values)

    def task(self, work="W-1"):
        return self.ok("status", work)["tasks"][0]

    def events(self, work="W-1"):
        return self.ok("status", work)["events"]

    def sql(self, statement, *values):
        db = sqlite3.connect(self.store, isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            return db.execute(statement, values).fetchall()
        finally:
            db.close()

    def rows(self):
        return {name: self.sql(f"SELECT * FROM {name} ORDER BY 1, 2, 3") for name in TABLES}

    def roster(self, letter, change, hour=10):
        """A changed copy of a roster fixture, checked an hour later or at the hour given."""
        value = json.loads((FIXTURES / f"roster-{letter}.json").read_text("utf-8"))
        for row in (value["profile"], *value["bindings"]):
            row["verified_at"] = f"2030-01-01T{hour}:00:00+00:00"
        change(value)
        path = self.folder / f"changed-{self.event()}.json"
        path.write_text(json.dumps(value), "utf-8")
        return path
