"""The existing Fleet pieces, used as they are: the shell, `delivery status` and the team check."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from support import ENV, FIXTURES, R1, R2, ROOT, StoreCase, cli, continuity

PACKAGE = Path(cli.__file__).resolve().parent
TEAM = os.environ.get("FLEET_PATH_TEAM_CHECK")  # an optional private team-check file; not part of this repository


class Reuse(StoreCase):
    def shell(self, *words, src=PACKAGE.parent):
        done = subprocess.run([sys.executable, "-B", "-m", "fleet_ai", *map(str, words)], capture_output=True, text=True,
                              env={**ENV, "PYTHONPATH": str(src)})
        self.assertEqual(done.stderr, "")
        return done

    def test_the_real_delivery_status_reads_the_export(self):
        self.passed()
        self.checkpoint()
        self.yes("resume", profile="profile-b", authority="made-up:yes")
        release = {"profile": "profile-b", "operation": "op-1"}
        self.yes("effect intend", kind="release", target="module-1", digest=R1, **release)
        self.passed("W-2", 2, R2)
        self.yes("block", "W-2", reason="made-up")

        def read():
            out = self.folder / f"{self.event()}.json"
            said = self.ok("export-delivery", out=out)
            value = json.loads(self.shell("delivery", "status", "--store", out, "--json").stdout)
            self.assertEqual(value["reason_codes"], [])
            return said, {row["id"]: row for row in value["delta"]["items"]}
        said, items = read()
        self.assertEqual(said["held"], {"W-1": ["EFFECT_UNRESOLVED"], "W-2": ["TASK_BLOCKED"]})
        self.assertEqual({k: (v["state"], v["revision"], v["live"]) for k, v in items.items()},
                         {"W-1": ("passed", R1, 0), "W-2": ("passed", R2, 0)})
        self.yes("effect record", outcome="receipted", evidence="made-up:receipt", **release)
        said, items = read()
        self.assertEqual((items["W-1"]["state"], items["W-1"]["live"]), ("released", 0))  # released, never called live
        self.assertEqual(said["held"], {"W-2": ["TASK_BLOCKED"]})
        self.assertEqual(self.do("export-delivery", out=next(self.folder.glob("ev-*.json")))["reason_codes"], ["OUT_EXISTS"])

    def test_the_real_shell_finds_the_command_in_a_copy(self):
        src = self.folder / "src"
        shutil.copytree(PACKAGE, src / "fleet_ai", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "continuity.py", src / "fleet_ai/commands")
        self.assertIn(continuity.__doc__.split("\n")[0], self.shell("--help", src=src).stdout)
        self.add()
        settings = self.folder / "settings.json"
        settings.write_text(json.dumps({"continuity": {"store": "store.db"}}), "utf-8")
        done = self.shell("continuity", "status", "--config", settings, "--json", src=src)
        value = json.loads(done.stdout)
        self.assertEqual((done.returncode, value["status"], len(value["delta"]["tasks"])), (0, "usable", 1))
        refused = self.shell("continuity", "claim", "W-1", "--store", self.store, "--seat", "engineer-2", "--profile", "profile-a",
                             "--generation", "1", "--event", "x", "--json", src=src)
        self.assertEqual((refused.returncode, json.loads(refused.stdout)["reason_codes"]), (2, ["WRONG_SEAT"]))
        wrong = self.shell("continuity", "claim", "W-1", "--json", src=src)
        self.assertEqual((wrong.returncode, json.loads(wrong.stdout)["reason_codes"]), (1, ["USAGE"]))

    @unittest.skipUnless(TEAM, "FLEET_PATH_TEAM_CHECK is not set")
    def test_the_real_team_check_accepts_the_seat_template(self):
        spec = importlib.util.spec_from_file_location("team_check", TEAM)
        team = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(team)
        seats = json.loads((FIXTURES / "seats.json").read_text("utf-8"))["seats"]
        full = [{**dict.fromkeys(team.SEAT, ""), **seat, "order": n, "name": seat["id"], "title": f"Made-up {seat['id']}"}
                for n, seat in enumerate(seats)]
        self.assertEqual(len(team.check_team({"seats": full}, sealed=False)), 14)


if __name__ == "__main__":
    unittest.main()
