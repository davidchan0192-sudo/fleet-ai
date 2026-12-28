import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import cli, contract  # noqa: E402
from fleet_ai.commands import release  # noqa: E402

PARSER = cli.Parser(prog="release", allow_abbrev=False)
release.add_arguments(PARSER)


def tree(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in Path(folder).rglob("*")
            if p.is_file() and p.name != "writer.lock"} if Path(folder).exists() else {}


class ReleaseCase(unittest.TestCase):
    """One made-up release per test: the bundled example, copied to a disposable folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.files, self.store = self.folder / "files", self.folder / "store"
        shutil.copytree(ROOT / "examples/release", self.files)

    def words(self, action, store=True, apply=None, full=False):
        apply = action in ("start", "rehearse", "inverse") if apply is None else apply
        return [action, "--profile", str(self.files / "profile.json"), "--guide", str(self.files / "guide.json"),
                *(["--store", str(self.store)] if store else []), *["--apply"] * apply, *["--full"] * full]

    def go(self, action, **how):
        args = PARSER.parse_args(self.words(action, **how))
        args.settings, args.settings_dir = {}, self.folder
        out = contract.check(release.run(args))
        self.assertIsNone(out["live_receipt"])
        self.assertEqual((out["delta"]["live"], out["delta"]["note"]), (False, release.NOTE))
        return out

    def ok(self, action, **how):
        out = self.go(action, **how)
        self.assertEqual((out["status"], out["reason_codes"]), ("usable", []), out)
        return out["delta"]

    def stops(self, reason, action, **how):
        """Blocked for exactly this reason, with the store as it was."""
        before = tree(self.store)
        out = self.go(action, **how)
        self.assertEqual((out["status"], out["reason_codes"]), ("blocked", [reason]), out)
        self.assertEqual(tree(self.store), before, "a stopped run wrote something")
        return out["delta"]["details"]

    def edit(self, name, change):
        path = self.files / name
        body = json.loads(path.read_text("utf-8"))
        change(body)
        path.write_text(json.dumps(body), "utf-8")

    def approve(self, **more):
        """Make the profile agree with the files as they now are, as its author would."""
        def change(body):
            body.update(more)
            job = release.Job(self.files / "profile.json", self.files / "guide.json")
            body["approval"]["revision"] = job.revision
        self.edit("profile.json", change)

    def releases(self):
        return sorted(p.name for p in (self.store / "releases").glob("*.json"))

    def shown(self, store=None):
        return {name: release.ReleaseStore(store or self.store).served(name)[0] for name in ("pages", "shares", "counts")}


OPENED, WATCH = [], []


def _hear(event, args):
    if WATCH and event in ("open", "os.rename", "os.listdir", "os.scandir"):
        OPENED.extend(str(a) for a in args[:2])


sys.addaudithook(_hear)


class Release(ReleaseCase):
    def test_one_release_is_made_and_read_back(self):
        self.assertEqual(self.ok("plan", store=False)["untouched"], ["counts"])
        self.assertFalse(self.store.exists())
        self.ok("start")
        first = tree(self.store)
        planned = self.ok("plan")
        self.assertEqual((planned["committed"], planned["differing"]), (False, {"pages": ["input"], "shares": ["input"]}))
        self.assertEqual(self.ok("rehearse", apply=False), planned)
        self.assertEqual(tree(self.store), first)
        done = self.ok("rehearse")
        self.assertEqual((done["mutations"], done["release"], done["untouched"]), (1, 2, ["counts"]))
        self.assertEqual({s["surface"]: s["state"] for s in done["surfaces"]}, {"pages": "moved", "shares": "moved"})
        self.assertEqual([a["served"] for s in done["surfaces"] for a in s["answers"]], ["21", "21", "30.6"])
        for name, raw in first.items():
            if "counts" in name or "0001" in name:
                self.assertEqual(tree(self.store)[name], raw)
        self.assertTrue(all(s["as_expected"] for s in self.ok("readback")["surfaces"]))

    def test_again_changes_nothing_and_asks_for_no_review(self):
        self.ok("start")
        first, before = self.go("rehearse"), tree(self.store)
        again = self.go("rehearse")
        self.assertEqual(tree(self.store), before)
        self.assertEqual(again["operation_id"], first["operation_id"])
        self.assertEqual((again["delta"]["mutations"], again["delta"]["work"]["files_written"]), (0, 0))
        self.assertFalse(first["delta"]["review_requested"] or again["delta"]["review_requested"])
        self.ok("start", apply=False)
        self.stops("ALREADY_STARTED", "start")

    def test_untouched_surfaces_are_neither_read_nor_written(self):
        self.ok("start")
        for action in ("plan", "rehearse", "rehearse", "readback", "inverse"):
            OPENED.clear()
            WATCH.append(1)
            try:
                self.ok(action)
            finally:
                WATCH.clear()
            self.assertTrue(any("reader-pages" in p for p in OPENED) or action == "plan")
            self.assertEqual([p for p in OPENED if "reader-counts" in p], [], action)

    def test_unknown_routes_are_named_and_never_guessed(self):
        self.edit("profile.json", lambda p: p.update(route="website"))
        self.assertEqual(self.stops("ROUTE_UNKNOWN", "plan"), {"named": "website"})
        self.edit("profile.json", lambda p: p.update(route="local-rehearsal", module="example-maps"))
        self.stops("ROUTE_UNSUPPORTED", "plan")
        self.edit("profile.json", lambda p: p.update(module="example-other"))
        self.stops("MODULE_NOT_IN_GUIDE", "start")
        self.edit("profile.json", lambda p: p.update(module="example-figures"))
        self.edit("guide.json", lambda g: g["modules"][0].update(route="other"))
        self.stops("ROUTE_MISMATCH", "start")
        self.assertFalse(self.store.exists())

    def test_a_wrong_target_stops_before_any_write(self):
        self.ok("start")
        self.edit("profile.json", lambda p: p.update(target="elsewhere"))
        self.stops("TARGET_MISMATCH", "rehearse")
        self.edit("guide.json", lambda g: g["modules"][0].update(target="elsewhere"))
        self.assertEqual(self.stops("TARGET_MISMATCH", "rehearse")["found"]["target"], "example-figures-rehearsal")
        self.stops("TARGET_MISMATCH", "start")
        self.stops("TARGET_MISMATCH", "inverse")

    def test_a_wrong_preimage_or_postimage_stops_before_any_write(self):
        good = json.loads((self.files / "profile.json").read_text("utf-8"))["pre"]
        self.edit("profile.json", lambda p: p.update(pre="1" * 64))
        self.stops("PREIMAGE_MISMATCH", "plan", store=False)
        self.stops("PREIMAGE_MISMATCH", "start")
        self.assertFalse(self.store.exists())
        self.edit("profile.json", lambda p: p.update(pre=good))
        self.ok("start")
        self.edit("profile.json", lambda p: p.update(post="1" * 64))
        self.stops("POSTIMAGE_MISMATCH", "rehearse")
        self.edit("profile.json", lambda p: p.update(pre="1" * 64))
        self.assertEqual(self.stops("PREIMAGE_MISMATCH", "rehearse")["named"], "1" * 64)

    def test_the_surfaces_named_must_be_the_ones_affected(self):
        self.ok("start")
        ask = json.loads((self.files / "profile.json").read_text())["readback"]
        self.edit("profile.json", lambda p: p.update(affected=["pages"], readback=ask[:1]))
        self.assertEqual(self.stops("AFFECTED_SURFACES_DIFFER", "rehearse")["found"], {"pages": ["input"], "shares": ["input"]})
        extra = {"surface": "counts", "where": {"entity": "example-a"}, "value": "7"}
        self.edit("profile.json", lambda p: p.update(affected=["pages", "shares", "counts"], readback=ask + [extra]))
        self.stops("AFFECTED_SURFACES_DIFFER", "rehearse")

    def test_each_part_of_the_key_alone_prevents_reuse(self):
        self.ok("start")
        with mock.patch.object(release, "exporter", lambda: "other"):
            self.assertEqual(self.stops("AFFECTED_SURFACES_DIFFER", "rehearse")["found"]["counts"], ["exporter"])
        with mock.patch.object(release, "SCHEMA", "other"):
            self.assertEqual(self.stops("AFFECTED_SURFACES_DIFFER", "rehearse")["found"]["counts"], ["schema"])
        self.edit("readers.json", lambda r: r["readers"][2].update(needs=["unit"]))
        self.stops("REVISION_NOT_APPROVED", "rehearse")         # the approval covered the readers file too
        self.approve()
        self.assertEqual(self.stops("AFFECTED_SURFACES_DIFFER", "rehearse")["found"],
                         {"pages": ["input"], "shares": ["input"], "counts": ["config"]})

    def test_only_the_approved_files_are_released(self):
        self.ok("start")
        batch = self.files / "batch.jsonl"
        good = batch.read_bytes()
        batch.write_bytes(good.replace(b'"21"', b'"22"'))
        self.stops("REVISION_NOT_APPROVED", "rehearse")
        batch.write_bytes(good)
        self.edit("profile.json", lambda p: p["approval"].update(verdict="FAIL"))
        self.stops("REVISION_NOT_APPROVED", "rehearse")

    def test_faults_in_the_revision_stop_before_any_write(self):
        self.ok("start")
        batch = self.files / "batch.jsonl"
        good = batch.read_text("utf-8")
        batch.write_text(good.replace('"accepted"', '"held"', 1), "utf-8")
        self.approve()
        self.stops("REVISION_HAS_REFUSED_ROWS", "rehearse")
        batch.write_text(good, "utf-8")
        self.approve()
        self.edit("profile.json", lambda p: p["readback"][0].update(value="20"))
        self.stops("READBACK_CONTRADICTS_CHANGE", "rehearse")
        self.edit("readers.json", lambda r: r["readers"][0].update(needs=["currency"]))
        self.approve()
        self.stops("SURFACE_CANNOT_BE_BUILT", "rehearse")
        self.edit("guide.json", lambda g: g["modules"][0].update(surfaces=["pages"]))
        self.stops("SURFACES_DIFFER_FROM_GUIDE", "rehearse")

    def test_a_revision_already_there_is_not_a_release(self):
        batch = self.files / "batch.jsonl"
        self.ok("start")
        batch.write_text(batch.read_text("utf-8").splitlines()[0].replace('"21"', '"20.0"') + "\n", "utf-8")
        self.approve()
        self.stops("NOTHING_TO_RELEASE", "rehearse")

    def test_one_inverse_puts_the_previous_content_back(self):
        self.ok("start")
        before = self.shown()
        self.stops("NOTHING_TO_REVERSE", "inverse")
        self.ok("rehearse")
        self.assertEqual(self.ok("inverse", apply=False)["committed"], False)
        self.assertEqual((self.ok("inverse")["mutations"], self.ok("inverse")["mutations"]), (1, 0))
        self.assertEqual((self.shown(), len(self.releases())), (before, 3))
        self.assertEqual(self.go("readback")["reason_codes"], ["READBACK_DIFFERS"])
        self.stops("ALREADY_REVERSED", "rehearse")

    def test_an_inverse_that_cannot_be_verified_is_not_started(self):
        self.ok("start")
        self.ok("rehearse")
        old = self.store / "releases" / "0001.json"
        good = old.read_bytes()
        old.write_bytes(good.replace(b'"20"', b'"19"'))
        self.stops("INVERSE_NOT_VERIFIED", "inverse")
        old.unlink()
        self.stops("INVERSE_NOT_VERIFIED", "inverse")

    def test_a_later_release_is_left_alone(self):
        self.ok("start")
        self.ok("rehearse")
        store = release.ReleaseStore(self.store)
        store.add_release(3, None, "release-another", release.rows_in(self.store / "releases" / "0001.json"))
        self.stops("SUPERSEDED", "rehearse")
        self.stops("PREIMAGE_MISMATCH", "inverse")

    def test_a_failed_surface_keeps_its_last_good_file_and_is_finished_later(self):
        self.ok("start")
        before, write = self.shown(), release.ReleaseStore.write

        def fail(store, path, raw):
            if path.parent.name == "reader-shares":
                raise OSError("made-up fault")
            write(store, path, raw)

        with mock.patch.object(release.ReleaseStore, "write", fail):
            out = self.go("rehearse")
        self.assertEqual((out["status"], out["reason_codes"], out["delta"]["mutations"]), ("blocked", ["SURFACES_HELD"], 1))
        held = out["delta"]["surfaces"][1]
        self.assertEqual((held["reasons"], held["served_sha256"]), (["SURFACE_FILES_UNUSABLE"], contract.digest(before["shares"])))
        self.assertEqual(self.shown()["shares"], before["shares"])
        self.assertEqual(self.go("readback")["reason_codes"], ["READBACK_DIFFERS"])
        self.assertEqual(self.ok("plan")["differing"], {"shares": ["not_read_back"]})
        done = self.ok("rehearse")
        self.assertEqual((done["mutations"], [s["built"] for s in done["surfaces"]]), (0, [False, True]))

    def test_a_surface_waits_for_the_one_it_follows(self):
        self.ok("start")
        with mock.patch.object(release.ReleaseStore, "show", side_effect=OSError):
            out = self.go("rehearse")
        self.assertEqual([s["reasons"] for s in out["delta"]["surfaces"]], [["SURFACE_FILES_UNUSABLE"], ["WAITS_FOR_PAGES"]])

    def test_the_answer_comes_from_the_surface_not_from_the_write(self):
        self.ok("start")
        show = release.ReleaseStore.show

        def lie(store, name, number, rules, raw):       # reports success, serves the old value
            show(store, name, number, rules, raw.replace(b'"21"', b'"20"'))

        with mock.patch.object(release.ReleaseStore, "show", lie):
            out = self.go("rehearse")
        self.assertEqual(out["delta"]["surfaces"][0]["reasons"], ["SERVES_SOMETHING_ELSE"])
        self.assertEqual(out["delta"]["surfaces"][0]["answers"][0]["served"], "20")
        self.assertNotEqual(out["status"], "usable")
        self.assertEqual(self.ok("rehearse")["mutations"], 0)

    def test_a_damaged_affected_surface_is_found_and_built_again(self):
        self.ok("start")
        self.ok("rehearse")
        good = self.shown()
        for path in (self.store / "readers" / "reader-pages").glob("0002-*"):
            path.write_bytes(b"{}")
        self.assertEqual(self.go("readback")["reason_codes"], ["READBACK_DIFFERS"])
        self.assertEqual([s["built"] for s in self.ok("rehearse")["surfaces"]], [True, False])
        self.assertEqual(self.shown(), good)

    def test_full_refresh_gives_the_same_surfaces(self):
        self.ok("start")
        part = self.ok("rehearse")
        few, self.store = self.shown(), self.folder / "other"
        self.ok("start")
        whole = self.ok("rehearse", full=True)
        self.assertEqual(self.shown(), few)
        self.assertEqual((part["work"]["surfaces_built"], whole["work"]["surfaces_built"], whole["mutations"]), (2, 3, 1))

    def test_the_inverse_works_out_its_own_surfaces(self):
        self.ok("start")
        before = self.shown()
        self.ok("rehearse")
        self.edit("profile.json", lambda p: p.update(affected=["pages"], readback=p["readback"][:1]))
        self.stops("AFFECTED_SURFACES_DIFFER", "rehearse")      # a resume must name what was committed
        self.assertEqual(self.ok("inverse", apply=False)["affected"], ["pages", "shares"])
        done = self.ok("inverse")
        self.assertEqual(([s["surface"] for s in done["surfaces"]], done["untouched"]), (["pages", "shares"], ["counts"]))
        self.assertEqual(self.shown(), before)

    def test_only_surfaces_of_the_module_are_opened(self):
        self.ok("start")
        self.ok("rehearse")
        evil = self.folder / "evil"
        evil.mkdir()
        (evil / "current.json").write_text('{"file": "0001-0123456789abcdef.json", "rules": {}}', "utf-8")
        (evil / "0001-0123456789abcdef.json").write_bytes(self.shown()["pages"])
        for name in ("pages/../../../evil", "other"):
            self.edit("profile.json", lambda p: (p["affected"].__setitem__(0, name), p["readback"][0].update(surface=name)))
            for action in ("plan", "start", "readback", "rehearse", "inverse"):
                self.assertEqual(self.stops("SURFACE_UNKNOWN", action)["named"], [name])

    def test_a_pointer_out_of_the_surface_is_not_followed(self):
        self.ok("start")
        self.ok("rehearse")
        good, pointer = self.shown(), self.store / "readers" / "reader-pages" / "current.json"
        whole = json.loads(pointer.read_bytes())
        outside = self.folder / whole["file"]
        outside.write_bytes(good["pages"])
        for file in (str(outside), "../../../" + whole["file"], "../reader-pages/" + whole["file"], 7):
            pointer.write_text(json.dumps({**whole, "file": file}), "utf-8")
            out = self.go("readback")
            self.assertEqual((out["reason_codes"], out["delta"]["surfaces"][0]["served_sha256"]), (["READBACK_DIFFERS"], None))
            self.assertEqual([s["built"] for s in self.ok("rehearse")["surfaces"]], [True, False])
            self.assertEqual(self.shown(), good)

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs links")
    def test_links_in_the_store_are_never_followed(self):
        victim, away = self.folder / "victim.txt", self.folder / "away"
        victim.write_text("precious", "utf-8")
        places = ["releases/0002.json.part", "releases/0002.json", "intents", "verified/pages.json", "verified/pages.json.part",
                  "releases", "verified", "readers", "readers/reader-pages", "readers/reader-counts", "writer.lock",
                  release.ReleaseStore.mark]
        for place in places:
            with self.subTest(place):
                self.store = self.folder / place.replace("/", "-")
                self.ok("start")
                path, away = self.store / place, self.folder / ("away-" + place.replace("/", "-"))
                if path.exists():
                    path.rename(away)
                path.symlink_to(away if away.exists() else victim)
                before = tree(self.folder)
                for action in ("rehearse", "inverse", "start", "readback", "plan"):
                    self.assertEqual(self.stops("STORE_HAS_LINKS", action)["found"], [place])
                self.assertEqual(tree(self.folder), before)

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs links")
    def test_links_inside_a_surface_folder_are_replaced_not_followed(self):
        self.ok("start")
        victim = self.folder / "victim.txt"
        victim.write_text("precious", "utf-8")
        folder = self.store / "readers" / "reader-pages"
        (folder / "current.json.part").symlink_to(victim)
        (self.store / "releases" / "0002.json.part").hardlink_to(victim)
        self.ok("rehearse")
        good, file = self.shown(), next(folder.glob("0002-*"))
        for path in (folder / "current.json", file):
            outside = self.folder / path.name
            path.rename(outside)
            path.symlink_to(outside)
            copy = outside.read_bytes()
            self.assertEqual(self.go("readback")["reason_codes"], ["READBACK_DIFFERS"])
            self.ok("rehearse")
            self.assertEqual((self.shown(), path.is_symlink(), outside.read_bytes()), (good, False, copy))
        self.assertEqual(victim.read_text("utf-8"), "precious")

    def test_other_folders_and_other_stores_are_left_alone(self):
        self.store.mkdir()
        (self.store / "notes.txt").write_text("mine", "utf-8")
        with self.assertRaises(contract.InputError) as stop:
            self.go("start")
        self.assertEqual((stop.exception.code, tree(self.store)), ("NOT_A_STORE", {"notes.txt": b"mine"}))
        (self.store / "notes.txt").unlink()
        self.stops("START_NOT_FINISHED", "rehearse")
        self.assertEqual(list(self.store.iterdir()), [])

    def test_one_writer_at_a_time(self):
        self.ok("start")
        with release.Lock(self.store):
            before = tree(self.store)
            with self.assertRaises(contract.InputError) as stop:
                self.go("rehearse")
            self.assertEqual((stop.exception.code, tree(self.store)), ("STORE_BUSY", before))
            self.ok("plan")
        self.ok("rehearse")

    def test_profiles_that_leave_something_out_are_refused(self):
        whole = json.loads((self.files / "profile.json").read_text("utf-8"))
        cases = [{k: v for k, v in whole.items() if k != name} for name in release.PROFILE]
        cases += [{**whole, **bad} for bad in ({"more": 1}, {"pre": "x"}, {"affected": []}, {"affected": ["pages"] * 2},
                                              {"readback": whole["readback"][:1]}, {"approval": {}}, {"change": " "},
                                              {"readback": [{"surface": "pages", "where": {"value": "21"}, "value": "21"}]})]
        for case in cases:
            (self.files / "profile.json").write_text(json.dumps(case), "utf-8")
            with self.assertRaises(contract.InputError) as stop:
                self.go("start")
            self.assertEqual(stop.exception.code, "PROFILE_INVALID")
        self.assertFalse(self.store.exists())

    def test_usage(self):
        for how in (dict(action="plan", apply=True), dict(action="readback", apply=True), dict(action="rehearse", store=False),
                    dict(action="rehearse", apply=False, full=True), dict(action="start", full=True)):
            with self.assertRaises(contract.InputError) as stop:
                self.go(**how)
            self.assertEqual(stop.exception.code, "USAGE")


if __name__ == "__main__":
    unittest.main()
