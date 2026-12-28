"""Kill a real process at every write of a release, then run the same command again."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
from test_release import ROOT, ReleaseCase, release, tree  # noqa: E402

# The child is the ordinary command with one change: it kills itself just before or just after its Nth rename.
CHILD = """
import os, signal, sys
from fleet_ai import cli
real, left, when = os.replace, [int(sys.argv[1])], sys.argv[2]
def die(): os.kill(os.getpid(), getattr(signal, "SIGKILL", signal.SIGTERM))
def replace(a, b):
    left[0] -= 1
    if left[0] == 0 and when == "before": die()
    real(a, b)
    if left[0] == 0: die()
os.replace = replace
sys.exit(cli.main(sys.argv[3:]))
"""


class CrashCase(ReleaseCase):
    def run_child(self, action, nth=0, when="before", **how):
        return subprocess.run([sys.executable, "-B", "-c", CHILD, str(nth), when, "release", *self.words(action, **how), "--json"],
                              env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, capture_output=True, text=True)


class Crash(CrashCase):
    def every_write(self, action, prepare):
        """The writes of an uninterrupted run, in order, and a crash-and-resume at each side of each of them."""
        names, write = [], release.ReleaseStore.write

        def note(store, path, raw):
            names.append(path.relative_to(self.store).as_posix())
            write(store, path, raw)

        self.store = self.folder / "whole"
        prepare()
        before = self.releases() if self.store.exists() else []
        with mock.patch.object(release.ReleaseStore, "write", note):
            self.ok(action)
        whole, commit = tree(self.store), next(i for i, n in enumerate(names, 1) if n.startswith("releases/"))
        for nth in range(1, len(names) + 1):
            for when in ("before", "after"):
                with self.subTest(action=action, write=names[nth - 1], when=when):
                    self.store = self.folder / f"{nth}-{when}"
                    prepare()
                    dead = self.run_child(action, nth, when)
                    self.assertLess(dead.returncode, 0 if os.name == "posix" else 99, dead.stderr)
                    self.assertEqual(dead.stdout, "", "the killed run gave a receipt")
                    committed = nth > commit or nth == commit and when == "after"
                    self.assertEqual(len(self.releases()) - len(before), int(committed))
                    if action == "rehearse":
                        self.shown()            # every surface still serves a whole file
                        self.assertEqual(self.ok("plan")["committed"], committed)
                    served = tree(self.store / "readers")
                    done = self.ok(action)
                    self.assertEqual(done["mutations"], int(not committed))
                    self.assertFalse(done["review_requested"])
                    if action != "start":       # a surface already right before the resume is not built again
                        for line in done["surfaces"]:
                            pointer = f"reader-{line['surface']}/current.json"
                            self.assertEqual(line["built"], served[pointer] != whole["readers/" + pointer])
                    self.assertEqual(tree(self.store), whole, "not the same as an uninterrupted run")
        return names

    def test_a_release_killed_anywhere_is_finished_once(self):
        names = self.every_write("rehearse", lambda: self.ok("start"))
        self.assertEqual([n.split("/")[0] for n in names], ["intents", "releases"] + ["verified", "readers", "readers", "verified"] * 2)

    def test_an_inverse_killed_anywhere_is_finished_once(self):
        self.every_write("inverse", lambda: (self.ok("start"), self.ok("rehearse")))

    def test_a_start_killed_anywhere_is_finished(self):
        self.every_write("start", lambda: None)

    def test_a_reversal_works_on_a_release_that_never_finished(self):
        self.ok("start")
        before = self.shown()
        self.run_child("rehearse", 5, "after")      # committed, one of two surfaces moved
        self.assertNotEqual(self.shown(), before)
        self.assertEqual(self.ok("inverse")["mutations"], 1)
        self.assertEqual(self.shown(), before)

    def test_a_fault_during_the_commit_is_not_retried_in_the_same_run(self):
        real = release.ReleaseStore.add_release
        for reached in (False, True):
            self.store = self.folder / str(reached)
            self.ok("start")
            calls = []

            def fault(store, *what):
                calls.append(1)
                if reached:
                    real(store, *what)
                raise OSError("made-up fault")

            with mock.patch.object(release.ReleaseStore, "add_release", fault):
                out = self.go("rehearse")
            self.assertEqual((out["reason_codes"], out["delta"]["applied"], len(calls)), (["COMMIT_NOT_CONFIRMED"], None, 1))
            self.assertEqual(self.ok("rehearse")["mutations"], int(not reached))
            self.assertEqual(self.releases(), ["0001.json", "0002.json"])

    def test_an_unknown_outcome_is_left_to_a_person(self):
        for spoil in ("unreadable", "changed", "someone else"):
            with self.subTest(spoil):
                self.store = self.folder / spoil
                self.ok("start")
                self.run_child("rehearse", 2, "before" if spoil == "someone else" else "after")
                newest = self.store / "releases" / "0002.json"
                if spoil == "unreadable":
                    newest.write_bytes(b"{")
                elif spoil == "changed":
                    newest.write_bytes(newest.read_bytes().replace(b'"21"', b'"22"'))
                else:
                    body = json.loads((self.store / "releases" / "0001.json").read_bytes())
                    body.update(operation_id="release-another", rows=body["rows"][:1])
                    newest.write_text(json.dumps(body), "utf-8")
                self.stops("OUTCOME_UNKNOWN", "rehearse")
                self.stops("OUTCOME_UNKNOWN", "plan")

    def test_runs_at_the_same_time_make_one_release(self):
        self.ok("start")
        runs = [subprocess.Popen([sys.executable, "-B", "-m", "fleet_ai", "release", *self.words("rehearse"), "--json"],
                                 env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, stdout=subprocess.PIPE, text=True)
                for _ in range(4)]
        outs = [json.loads(r.communicate()[0]) for r in runs]
        self.assertEqual(sum(o["delta"].get("mutations", 0) for o in outs), 1)
        self.assertTrue(all(o["status"] == "usable" or o["reason_codes"] == ["STORE_BUSY"] for o in outs), outs)
        self.assertEqual(self.releases(), ["0001.json", "0002.json"])


if __name__ == "__main__":
    unittest.main()
