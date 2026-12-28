import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import contract, readers  # noqa: E402
from fleet_ai.commands import publish  # noqa: E402


def row(entity, value="1", measure="example_share", **more):
    return {"entity": entity, "measure": measure, "period_end": "2030-06-30", "value": value, "unit": "percent",
            "source_url": "https://example.org/report", "source_sha256": "a" * 64, "licence": "Example Licence 1.0",
            "credit": "Example Office", "review_status": "accepted", "review_ref": "review-1", **more}


PLAIN = [{"name": "pages"}, {"name": "coverage"}, {"name": "stream", "needs": ["locator"]}]


OPENED, WATCH = [], []


def _hear(event, args):
    if WATCH and event == "open" and isinstance(args[0], (str, os.PathLike)):
        WATCH.clear()               # resolving the name must not be heard itself
        OPENED.append(os.path.realpath(args[0]))
        WATCH.append(1)


sys.addaudithook(_hear)


class Readers(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.store = self.folder / "store"
        self.live = self.folder / "live.json"
        old = {k: v for k, v in row("old", locator="page 1").items() if not k.startswith("review")}
        self.live.write_text(json.dumps({"release": "example-1", "rows": [old]}), encoding="utf-8")

    def go(self, rows, rules=PLAIN, apply=True, live=True):
        batch, rules_file = self.folder / "batch.jsonl", self.folder / "readers.json"
        batch.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        rules_file.write_text(json.dumps({"readers": rules}), encoding="utf-8")
        self.batch = batch
        out = contract.check(readers.rehearse(batch, self.live if live else None, rules_file, self.store, apply))
        self.assertIsNone(out["live_receipt"])
        self.assertTrue(out["delta"].get("model_only", True))
        return out

    def where(self, out):
        return {r["reader"]: (r["before"], r["now"], r["state"]) for r in out["delta"]["readers"]}

    def rows_shown(self, name):
        folder = self.store / "readers" / f"reader-{name}"
        pointer = json.loads((folder / "current.json").read_text())
        raw = (folder / pointer["file"]).read_bytes()
        self.assertEqual(contract.digest(raw), pointer["sha256"])
        return pointer["release"], sorted(r["entity"] for r in json.loads(raw)["rows"])

    def files(self):
        return {str(p.relative_to(self.store)): p.read_bytes() for p in self.store.rglob("*") if p.is_file()} \
            if self.store.exists() else {}

    def start(self):
        out = self.go([row("a", locator="page 2")])
        self.assertEqual(self.where(out), {n: (None, 2, "moved") for n in ("pages", "coverage", "stream")})

    def test_one_failure_leaves_the_others_on_the_new_release(self):
        self.start()
        out = self.go([row("b")])           # no locator, which only stream needs
        self.assertEqual(self.where(out), {"pages": (2, 3, "moved"), "coverage": (2, 3, "moved"), "stream": (2, 2, "held")})
        self.assertEqual((out["status"], out["delta"]["all_readers_there"]), ("usable", False))
        self.assertEqual(out["delta"]["readers"][2]["reasons"], ["NEEDS_LOCATOR"])
        self.assertEqual(self.rows_shown("pages"), (3, ["a", "b", "old"]))
        self.assertEqual(self.rows_shown("stream"), (2, ["a", "old"]))

    def test_a_held_reader_catches_up_without_new_records(self):
        self.start()
        first = self.go([row("b")])
        frozen = self.files()
        again = self.go([row("b")])
        self.assertEqual(self.files(), frozen, "a second run changed something")
        self.assertEqual((again["operation_id"], again["delta"]["record_ids"]), (first["operation_id"], []))
        self.assertEqual(again["delta"]["release"], {"before": 3, "now": 3})
        fixed = self.go([row("b")], PLAIN[:2] + [{"name": "stream"}])
        self.assertEqual(self.where(fixed)["stream"], (2, 3, "moved"))
        self.assertTrue(fixed["delta"]["all_readers_there"])
        self.assertEqual((fixed["delta"]["record_ids"], len(list((self.store / "releases").iterdir()))), ([], 3))
        for name, raw in frozen.items():
            if not name.endswith("current.json"):
                self.assertEqual(self.files()[name], raw, "an old file changed")

    def test_an_old_batch_never_undoes_a_later_one(self):
        old, new = [row("a", "1")], [row("a", "2", locator="page 5")]
        self.go(old)
        self.go(new)
        shown = self.files()
        for apply in (False, True):
            again = self.go(old, apply=apply)
            self.assertEqual(self.files(), shown)
            self.assertEqual((again["delta"]["release"], again["delta"]["applied_earlier_in"]), ({"before": 3, "now": 3}, 2))
            self.assertIn("BATCH_ALREADY_APPLIED", again["reason_codes"])
            self.assertNotIn("ROWS_CHANGED", again["reason_codes"])
            self.assertEqual((again["delta"]["record_ids"], len(again["delta"]["left_alone"])), ([], 1))

    def test_a_batch_that_was_already_live_is_remembered_too(self):
        old = [row("old", "1", locator="page 1")]
        self.assertIn("NO_NEW_RELEASE", self.go(old)["reason_codes"])
        self.go([row("old", "2", locator="page 1")])
        shown = self.files()
        again = self.go(old)
        self.assertEqual((again["delta"]["release"], len(again["delta"]["left_alone"])), ({"before": 2, "now": 2}, 1))
        self.assertIn("BATCH_ALREADY_APPLIED", again["reason_codes"])
        self.assertEqual(self.files(), shown)

    def test_a_batch_refused_whole_is_not_remembered(self):
        rows = [row("old", "3", locator="page 1", unit="count")]
        self.assertEqual(self.go(rows)["delta"]["compared"]["refused"], 1)
        self.assertFalse((self.store / "batches").exists())

    def test_an_old_batch_still_brings_a_held_reader_to_the_newest(self):
        self.go([row("a", "1")])
        self.go([row("a", "2")])
        out = self.go([row("a", "1")], PLAIN[:2] + [{"name": "stream"}])
        self.assertEqual(self.where(out)["stream"], (None, 3, "moved"))
        folder = self.store / "readers" / "reader-stream"
        shown = json.loads((folder / json.loads((folder / "current.json").read_text())["file"]).read_text())["rows"]
        self.assertEqual([r["value"] for r in shown if r["entity"] == "a"], ["2"])

    def test_a_catch_up_run_is_usable_even_with_a_refused_row(self):
        rows = [row("b"), row("c", review_status="held")]
        self.go(rows)
        out = self.go(rows, PLAIN[:2] + [{"name": "stream"}])
        self.assertEqual((out["status"], out["delta"]["all_readers_there"]), ("usable", True))
        self.assertIn("ROWS_REFUSED", out["reason_codes"])

    def test_an_empty_batch_is_blocked_before_anything_is_written(self):
        out = self.go([])
        self.assertEqual((out["status"], out["reason_codes"], self.store.exists()), ("blocked", ["EMPTY_BATCH"], False))

    def test_releases_count_past_four_digits(self):
        self.start()
        folder = self.store / "releases"
        (folder / "0002.json").rename(folder / "9999.json")
        for number in (10000, 10001):
            out = self.go([row(f"e{number}", locator="page 6")])
            self.assertEqual(out["delta"]["release"]["now"], number)
        self.assertEqual(self.rows_shown("pages"), (10001, ["a", "e10000", "e10001", "old"]))

    def test_a_crash_at_the_first_write_can_be_run_again(self):
        self.store.mkdir()
        (self.store / "fleet-ai-store.json.part").write_text("{", encoding="utf-8")
        self.start()

    def test_the_next_release_goes_ahead_while_one_reader_is_held(self):
        self.start()
        self.go([row("b")])
        out = self.go([row("c", locator="page 3")])
        self.assertEqual(self.where(out), {"pages": (3, 4, "moved"), "coverage": (3, 4, "moved"), "stream": (2, 2, "held")})
        out = self.go([row("b", locator="page 4")])
        self.assertEqual(self.where(out)["stream"], (2, 5, "moved"))
        self.assertEqual(self.rows_shown("stream"), (5, ["a", "b", "c", "old"]))

    def test_only_a_reader_that_depends_on_the_failed_one_waits(self):
        rules = [{"name": "stream", "needs": ["locator"]}, {"name": "summary", "after": ["stream"]}, {"name": "pages"}]
        out = self.go([row("b")], rules)
        self.assertEqual([r["reasons"] for r in out["delta"]["readers"]], [["NEEDS_LOCATOR"], ["WAITS_FOR_STREAM"], []])
        self.assertEqual(self.where(out)["pages"], (None, 2, "moved"))

    def test_a_broken_reader_folder_holds_only_that_reader(self):
        self.start()
        (self.store / "readers" / "reader-coverage" / "current.json").write_text("{", encoding="utf-8")
        out = self.go([row("b", locator="page 3")])
        self.assertEqual({n: s[2] for n, s in self.where(out).items()}, {"pages": "moved", "coverage": "held", "stream": "moved"})

    def test_a_damaged_shown_file_is_built_again(self):
        self.start()
        folder = self.store / "readers" / "reader-pages"
        shown = folder / json.loads((folder / "current.json").read_text())["file"]
        good = shown.read_bytes()
        shown.write_bytes(b"{}")
        self.go([row("a", locator="page 2")])
        self.assertEqual(shown.read_bytes(), good)

    def tampered(self, tamper):
        """Start afresh, let tamper(pointer, outside) change the pages reader, run again: (its state, its reasons)."""
        with tempfile.TemporaryDirectory() as folder:
            self.folder = pathlib.Path(os.path.realpath(folder))
            self.store, self.live, outside = self.folder / "store", self.folder / "live.json", self.folder / "outside"
            self.live.write_text(json.dumps({"release": "example-1", "rows": []}), encoding="utf-8")
            self.start()
            good = self.files()
            outside.mkdir()
            (outside / "foreign.json").write_bytes(b"foreign")
            tamper(self.store / "readers" / "reader-pages" / "current.json", outside)
            before = {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}
            OPENED.clear()
            WATCH.append(1)
            try:
                out = self.go([row("a", locator="page 2")])
            finally:
                WATCH.clear()
            mine = [str(self.store), *(str(self.folder / name) for name in ("live.json", "batch.jsonl", "readers.json"))]
            self.assertTrue(OPENED)
            self.assertEqual([p for p in OPENED if p.startswith(str(self.folder)) and not p.startswith(tuple(mine))], [])
            self.assertEqual({p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}, before)
            first, *others = out["delta"]["readers"]
            self.assertEqual([r["state"] for r in others], ["already_there"] * 2)
            if first["state"] != "held":        # then it shows its own rows again, from a file of its own
                self.assertEqual(first["state"], "moved")
                self.assertEqual({name: self.files()[name] for name in good}, good)
                self.assertFalse([name for name in good if (self.store / name).is_symlink()])
            return first["state"], first["reasons"]

    def test_a_pointer_to_anything_but_its_own_file_is_damage(self):
        sha = contract.digest(b"foreign")

        def names(file, sha=sha, **more):
            def tamper(pointer, outside):
                now = {**json.loads(pointer.read_text()), **more, "sha256": sha}
                now["file"] = file(pointer, outside) if callable(file) else file
                pointer.write_text(json.dumps(now), encoding="utf-8")
            return tamper

        def planted(name):
            def tamper(pointer, outside):
                (pointer.parent / name).write_bytes(b"foreign")
                names(name)(pointer, outside)
            return tamper

        def linked(pointer, outside):
            name = f"0002-{sha[:16]}.json"
            (pointer.parent / name).symlink_to(outside / "foreign.json")
            names(name)(pointer, outside)

        def spelled(pointer, outside):          # the name agrees with the digest, but the digest is a path
            (pointer.parent / "0002-").mkdir()
            names("0002-/../../../../out.json", "/../../../../out")(pointer, outside)
            (self.folder / "out.json").write_bytes(b"foreign")

        def shown_link(pointer, outside):
            shown = pointer.parent / json.loads(pointer.read_text())["file"]
            shown.replace(outside / "copy.json")
            shown.symlink_to(outside / "copy.json")

        for name, tamper in {
                "up": names("../../../outside/foreign.json"), "absolute": names(lambda _, outside: str(outside / "foreign.json")),
                "missing": names("../../../outside/none.json"), "planted": planted("notes.json"),
                "older release": planted(f"0001-{sha[:16]}.json"), "linked": linked, "shown file linked": shown_link,
                "digest is a path": spelled, "number": names(7), "list": names(["x"]), "nul": names("a\0b"),
                "empty": names(""), "long": names("a" * 9999), "digest a list": names("x", [1]), "digest null": names("x", None),
                "negative release": names("x", release=-1)}.items():
            with self.subTest(name):
                self.assertEqual(self.tampered(tamper), ("moved", []))

    def test_a_pointer_that_cannot_be_read_holds_only_its_reader(self):
        good = {"release": 2, "file": "x", "sha256": "y", "rules": "z"}
        texts = {repr(value): json.dumps(value) for value in (None, [], {}, "file", 3, [good])}
        for value in ("2", True, 2.0, None, [2], float("nan")):
            texts[f"release {value!r}"] = json.dumps({**good, "release": value})
        deep = "[" * 30000 + "]" * 30000
        texts.update({"deep": deep, "deep inside": '{"release": 2, "rules": %s}' % deep, "empty": "",
                      "digits": '{"release": %s}' % ("9" * 5000)})
        cases = {name: lambda pointer, _, text=text: pointer.write_text(text, encoding="utf-8") for name, text in texts.items()}

        def linked(pointer, outside):
            pointer.replace(outside / "copy.json")
            pointer.symlink_to(outside / "copy.json")

        def folder_linked(pointer, outside):
            pointer.parent.replace(outside / "moved")
            pointer.parent.symlink_to(outside / "moved")

        def pipe(pointer, outside):             # reading one would wait for ever
            pointer.unlink()
            os.mkfifo(pointer)

        cases.update({"huge": lambda pointer, _: pointer.write_bytes(pointer.read_bytes() + b" " * readers.POINTER_LIMIT),
                      "linked": linked, "folder linked": folder_linked})
        if hasattr(os, "mkfifo"):
            cases["pipe"] = pipe
        for name, tamper in cases.items():
            with self.subTest(name):
                self.assertEqual(self.tampered(tamper), ("held", ["READER_FILES_UNREADABLE"]))

    def test_a_repair_never_writes_through_a_link(self):
        def tamper(pointer, outside):
            pointer.unlink()
            pointer.symlink_to(outside / "none.json")
            (pointer.parent / "current.json.part").symlink_to(outside / "foreign.json")
        self.assertEqual(self.tampered(tamper), ("moved", []))

    def test_a_linked_readers_folder_holds_every_reader(self):
        self.start()
        (self.store / "readers").replace(self.folder / "elsewhere")
        (self.store / "readers").symlink_to(self.folder / "elsewhere")
        out = self.go([row("a", locator="page 2")])
        self.assertEqual({r["reasons"][0] for r in out["delta"]["readers"]}, {"READER_FILES_UNREADABLE"})

    def test_no_reader_goes_back(self):
        self.start()
        self.go([row("b", locator="page 3")])
        (self.store / "releases" / "0003.json").unlink()        # as an old copy of the store would look
        out = self.go([row("a", locator="page 2")])
        self.assertEqual({r["reasons"][0] for r in out["delta"]["readers"]}, {"SHOWS_A_NEWER_RELEASE"})
        self.assertEqual((out["status"], self.rows_shown("pages")[0]), ("blocked", 3))

    def test_without_apply_nothing_is_written(self):
        out = self.go([row("b")], apply=False)
        self.assertFalse(self.store.exists())
        self.assertEqual(self.where(out)["pages"], (None, None, "would_move"))
        self.start()
        frozen = self.files()
        self.go([row("b")], apply=False)
        self.assertEqual(self.files(), frozen)

    def test_same_operation_id_as_preview(self):
        out = self.go([row("b")])
        self.assertEqual(out["operation_id"], publish.preview(self.batch, self.live)["operation_id"])

    def test_refused_rows_stay_out(self):
        out = self.go([row("b"), row("c", review_status="held")])
        self.assertEqual((out["delta"]["compared"]["refused"], self.rows_shown("pages")), (1, (2, ["b", "old"])))

    def test_a_folder_with_other_files_is_left_alone(self):
        self.store.mkdir()
        (self.store / "notes.txt").write_text("mine", encoding="utf-8")
        with self.assertRaises(contract.InputError) as stop:
            self.go([row("b")])
        self.assertEqual((stop.exception.code, list(self.files())), ("NOT_A_STORE", ["notes.txt"]))

    def test_one_writer_at_a_time(self):
        self.start()
        lock = self.store / "writer.lock"
        self.assertFalse(lock.exists())
        lock.touch()
        frozen = self.files()
        with self.assertRaises(contract.InputError) as stop:
            self.go([row("b")])
        self.assertEqual((stop.exception.code, self.files()), ("STORE_BUSY", frozen))

    def test_bad_readers_files_are_refused(self):
        for rules in ([], [{"name": "../up"}], [{"name": "a"}, {"name": "a"}], [{"name": "a", "after": ["b"]}, {"name": "b"}],
                      [{"name": "a", "needs": ["nothing"]}], [{"name": "a", "measures": "x"}], [{"name": "a", "other": []}]):
            with self.assertRaises(contract.InputError):
                self.go([row("b")], rules)
        self.assertFalse(self.store.exists())

    def test_needs_a_start_and_keeps_to_it(self):
        self.assertEqual(self.go([row("b")], live=False)["reason_codes"], ["NO_LIVE_SNAPSHOT"])
        self.start()
        self.assertEqual(self.go([row("b")], live=False)["delta"]["release"], {"before": 2, "now": 3})
        self.live.write_text(json.dumps({"release": "example-2", "rows": []}), encoding="utf-8")
        with self.assertRaises(contract.InputError):
            self.go([row("c")])


if __name__ == "__main__":
    unittest.main()
