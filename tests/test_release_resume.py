"""Kill a real process at every write, then finish the SAME release, by the same command and by the other mode."""
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
from test_release import release, tree  # noqa: E402
from test_release_crash import CrashCase  # noqa: E402


class ResumeCase(CrashCase):
    def every_kill(self, action, full=False, modes=(False, True), released=False):
        """Afterwards every surface must equal a full refresh, with one release made in all."""
        ready = self.store = self.folder / "ready"
        self.ok("start")
        if action == "inverse" or released:
            self.ok("rehearse")
        made = len(self.releases()) + (not released)
        self.store = self.folder / "whole"
        shutil.copytree(ready, self.store)
        self.ok(action, full=full)
        whole, nth, dead, repaired = self.shown(), 0, True, 0
        while dead:
            nth += 1
            for when in ("before", "after"):
                killed = self.store = self.folder / f"{nth}-{when}"
                shutil.copytree(ready, killed)
                dead = self.run_child(action, nth, when, full=full).returncode != 0
                if not dead:
                    break
                for mode in modes:
                    with self.subTest(action=action, full=full, write=nth, when=when, resumed_full=mode):
                        self.store = self.folder / f"{nth}-{when}-{mode}"
                        shutil.copytree(killed, self.store)
                        committed = len(self.releases()) == made
                        if action == "rehearse":
                            planned = self.ok("plan")
                        done = self.ok(action, full=mode)
                        self.assertEqual((done["mutations"], len(self.releases())), (int(not committed), made))
                        self.assertEqual(self.shown(), whole)
                        if action == "rehearse":
                            self.assertEqual([s["surface"] for s in done["repaired"]], planned["repair"])
                            self.assertLessEqual(set(planned["repair"]), {"counts"})
                            repaired += len(planned["repair"])
                        for name in whole:      # every key vouches for its surface again
                            self.assertIsNotNone(release.ReleaseStore(self.store).read("verified", name + ".json")["key"])
                        before = tree(self.store)
                        self.assertEqual(self.ok(action)["mutations"], 0)
                        self.assertEqual(tree(self.store), before)
        self.assertGreater(nth, 8)
        return repaired


class Resume(ResumeCase):
    def test_a_killed_release(self):
        self.assertEqual(self.every_kill("rehearse"), 0)

    def test_a_killed_inverse(self):
        self.every_kill("inverse", modes=(False,))

    def test_one_write_fault_after_a_completed_release(self):
        self.ok("start")
        self.ok("rehearse")
        ready, good, write = self.store, self.shown(), release.ReleaseStore.write

        def fail(store, path, raw):
            if path.parent.name == "reader-counts":
                raise OSError("made-up fault")
            write(store, path, raw)

        for mode in (False, True):
            self.store = self.folder / f"resumed-{mode}"
            shutil.copytree(ready, self.store)
            with mock.patch.object(release.ReleaseStore, "write", fail):
                for _ in range(2):              # still there on the second attempt
                    out = self.go("rehearse", full=True)
                    self.assertEqual((out["reason_codes"], self.shown()), (["SURFACES_HELD"], good))
            done = self.ok("rehearse", full=mode)
            self.assertEqual(([s["surface"] for s in done["surfaces"]], [s["surface"] for s in done["repaired"]]),
                             (["pages", "shares"], ["counts"]))
            self.assertEqual((done["mutations"], done["untouched"], self.shown()), (0, [], good))
            self.assertEqual(self.ok("rehearse")["untouched"], ["counts"])

    def test_before_the_commit_a_withdrawn_surface_must_still_be_named(self):
        self.ok("start")
        (self.store / "verified" / "counts.json").write_text('{"key": null}', "utf-8")
        for full in (False, True):
            self.assertEqual(self.stops("AFFECTED_SURFACES_DIFFER", "rehearse", full=full)["found"]["counts"], ["not_read_back"])

    def test_a_resume_repairs_only_withdrawn_surfaces(self):
        self.ok("start")
        self.ok("rehearse")
        with mock.patch.object(release, "SCHEMA", "other"):
            self.stops("AFFECTED_SURFACES_DIFFER", "rehearse")

    def test_a_damaged_commit_note_is_named(self):
        self.ok("start")
        before = self.shown()
        self.ok("rehearse")
        note = next((self.store / "intents").iterdir())
        good = json.loads(note.read_bytes())
        for raw in (b"{", b"\xff", b"[]", b"{}"):
            note.write_bytes(raw)
            self.stops("COMMIT_NOTE_UNREADABLE", "rehearse")
            self.stops("COMMIT_NOTE_UNREADABLE", "plan")
        note.unlink()
        self.stops("COMMIT_NOTE_UNREADABLE", "rehearse")
        note.write_text(json.dumps({**good, "affected": ["pages"]}), "utf-8")
        self.stops("AFFECTED_SURFACES_DIFFER", "rehearse")
        note.write_bytes(b"{")
        self.ok("inverse")
        self.assertEqual(self.shown(), before)


if __name__ == "__main__":
    unittest.main()
