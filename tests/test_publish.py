import contextlib
import io
import json
import pathlib
import random
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import cli, contract
from fleet_ai.commands import publish  # noqa: E402

BUCKETS = ("new", "changed", "already_there", "repeated", "refused")


def row(entity="example-a", value="10.5", **more):
    return {"entity": entity, "measure": "example_share", "period_start": "2030-01-01", "period_end": "2030-06-30",
            "value": value, "unit": "percent", "source_url": "https://example.org/report", "source_sha256": "a" * 64,
            "licence": "Example Licence 1.0", "credit": "Example Office", "review_status": "accepted",
            "review_ref": "review-1", **more}


def live_row(**more):
    return {k: v for k, v in row(**more).items() if not k.startswith("review")}


class Preview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)

    def go(self, rows, live=(), release="release-1"):
        batch, snapshot = self.folder / "batch.jsonl", self.folder / "live.json"
        batch.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows), encoding="utf-8")
        snapshot.write_text(json.dumps({"release": release, "rows": list(live)}), encoding="utf-8")
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        out = publish.preview(str(batch), str(snapshot))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.folder.iterdir()}, "preview wrote something")
        json.dumps(out)
        self.assertIsNone(out["live_receipt"])
        return out

    def why(self, *rows, live=()):
        out = self.go(rows, live)
        return [r["reasons"] for r in out["delta"]["refused"]]

    def test_each_kind(self):
        out = self.go([row("new"), row("changed", "11"), row("same", "10.50"), row("same"), row("bad", "n/a")],
                      [live_row(entity="changed"), live_row(entity="same"), live_row(entity="untouched")])
        self.assertEqual(out["delta"]["counts"], {"input": 5, **{b: 1 for b in BUCKETS}})
        self.assertEqual(out["status"], "usable")
        change = out["delta"]["changed"][0]
        self.assertEqual((change["fields"], change["before"]["value"], change["after"]["value"]), (["value"], "10.5", "11"))
        self.assertNotIn("untouched", json.dumps(out))

    def test_second_run_after_publishing_has_no_new_records(self):
        rows = [row(f"e{n}", str(n)) for n in range(1500)]
        first = self.go(rows)
        self.assertEqual(first["delta"]["counts"]["new"], 1500)
        random.Random(1).shuffle(rows)
        second = self.go(rows, [r["after"] for r in first["delta"]["new"]], "release-2")
        self.assertEqual(second["operation_id"], first["operation_id"])
        self.assertNotEqual(second["delta"]["based_on"], first["delta"]["based_on"])
        self.assertEqual((second["delta"]["counts"]["new"], second["delta"]["counts"]["already_there"]), (0, 1500))
        self.assertEqual((second["status"], second["reason_codes"]), ("usable", ["NOTHING_TO_PUBLISH"]))

    def test_operation_id_follows_the_content(self):
        one = self.go([row()])["operation_id"]
        self.assertEqual(one, self.go([row(value=10.50), row()])["operation_id"])
        self.assertNotEqual(one, self.go([row(value="10.51")])["operation_id"])
        self.assertNotEqual(one, self.go([row(credit="Other Office")])["operation_id"])

    def test_conflict_refuses_both_whatever_the_order(self):
        for rows in ([row(), row(value="99")], [row(value="99"), row()]):
            self.assertEqual(self.why(*rows), [["CONFLICTS_INSIDE_BATCH"]] * 2)

    def test_refused_rows_do_not_hold_back_good_ones(self):
        out = self.go([row("good"), row("held", review_status="held"), "{broken", '{"entity":"a","entity":"b"}', "[]"])
        self.assertEqual((out["status"], out["delta"]["counts"]["new"], out["delta"]["counts"]["refused"]), ("usable", 1, 4))

    def test_reasons(self):
        self.assertEqual(self.why(row(review_ref=" ")), [["NOT_ACCEPTED"]])
        self.assertEqual(self.why(row(licence=None)), [["MISSING_LICENCE"]])
        self.assertEqual(self.why(row(note="extra")), [["UNKNOWN_FIELD"]])
        self.assertEqual(self.why(row(period_end="20300630")), [["BAD_PERIOD_END"]])
        self.assertEqual(self.why(row(period_end="2030-W27-7")), [["BAD_PERIOD_END"]])
        self.assertEqual(self.why(row(period_start="2031-01-01")), [["PERIOD_ENDS_BEFORE_IT_STARTS"]])
        self.assertEqual(self.why(row(source_sha256="A" * 64)), [["BAD_SOURCE_SHA256"]])
        for value in ("NaN", "Infinity", "", "1,000", " 1", True, "1_0"):
            self.assertEqual(self.why(row(value=value)), [["VALUE_NOT_A_NUMBER"]], value)
        self.assertEqual(self.why(row(unit="count"), live=[live_row()]), [["UNIT_OR_CURRENCY_DIFFERS_FROM_LIVE"]])
        self.assertEqual(self.why(row(), live=[live_row(), live_row()]), [["LIVE_HAS_MORE_THAN_ONE"]])

    def test_period_and_scope_are_part_of_the_record(self):
        out = self.go([row(period_start="2030-03-01"), row(scope="group")], [live_row()])
        self.assertEqual(out["delta"]["counts"]["new"], 2)

    def test_a_start_date_on_one_side_only_is_never_new(self):
        bare, reason = row(period_start=None), ["PERIOD_START_ON_ONE_SIDE_ONLY"]
        self.assertEqual(self.why(bare, live=[live_row()]), [reason])
        self.assertEqual(self.why(row(), live=[live_row(period_start=None)]), [reason])
        self.assertEqual(self.why(bare, row()), [reason] * 2)
        self.assertEqual(self.why(bare, live=[live_row(period_start=None)]), [])
        self.assertEqual(self.why(row(), live=[live_row(), live_row(period_start=None)]), [])
        self.assertEqual(self.why(bare, live=[live_row(entity="other"), live_row(scope="group")]), [])

    def test_a_number_too_large_to_hold_stops_only_its_own_row(self):
        huge = json.dumps(row("huge")).replace('"10.5"', "1e99999999999999999999")
        out = self.go([row(), huge])
        self.assertEqual((out["delta"]["counts"]["new"], out["delta"]["refused"][0]["reasons"]), (1, ["UNREADABLE_LINE"]))
        snapshot = self.folder / "huge.json"
        snapshot.write_text('{"release": "r", "rows": [' + huge + "]}", encoding="utf-8")
        with self.assertRaises(contract.InputError) as stop:
            publish.preview(self.folder / "batch.jsonl", snapshot)
        self.assertEqual(stop.exception.code, "SNAPSHOT_INVALID")

    def test_accepted_and_unaccepted_never_share_an_id(self):
        clean, _ = publish.check(row(value="21"), reviewed=True)
        bare = json.dumps(publish.content(clean), sort_keys=True, separators=(",", ":"))
        self.assertNotEqual(self.go([bare])["operation_id"], self.go([row(value="21")])["operation_id"])

    def test_numbers_are_never_rounded(self):
        long = "1." + "0" * 40 + "1"
        self.assertNotEqual(publish.number(long), publish.number("1"))
        self.assertEqual(publish.number("-0.0"), "0")
        self.assertEqual({publish.number(x) for x in ("1000", "1e3", "1000.0")}, {"1e3"})
        self.assertEqual(publish.number("1e999999999"), "1e999999999")

    def test_credit_change_is_shown(self):
        out = self.go([row(credit="New Office")], [live_row()])
        self.assertEqual(out["delta"]["changed"][0]["fields"], ["credit"])

    def test_blocked_and_error(self):
        self.assertEqual(self.go([])["reason_codes"], ["EMPTY_BATCH"])
        self.assertEqual(self.go([row(value="x")])["status"], "blocked")
        with self.assertRaises(contract.InputError):        # a gap in the snapshot could make a live figure look new
            self.go([row()], [live_row(value="x")])
        with self.assertRaises(contract.InputError) as missing:
            publish.preview(self.folder / "absent", None)
        self.assertNotIn(str(self.folder), str(missing.exception))

    def test_rehearse_through_the_shell(self):
        example, store = ROOT / "examples" / "publish", self.folder / "store"
        line = ["publish", "rehearse", "--batch", str(example / "batch.jsonl"), "--live", str(example / "live.json"), "--json"]
        full = line + ["--readers", str(example / "readers.json"), "--store", str(store)]
        preview = [x if x != "rehearse" else "preview" for x in line]
        for argv, code, made in ((full, 0, False), (line, 1, False), (preview + ["--apply"], 1, False), (full + ["--apply"], 0, True)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(argv), code, out.getvalue())
            self.assertEqual(store.exists(), made)
        shown = {r["reader"]: r["now"] for r in json.loads(out.getvalue())["delta"]["readers"]}
        self.assertEqual(shown, {"pages": 2, "summary": 2, "stream": None})

    def test_a_tampered_pointer_never_ends_the_run(self):
        example, store = ROOT / "examples" / "publish", self.folder / "store"
        line = ["publish", "rehearse", "--batch", str(example / "batch.jsonl"), "--live", str(example / "live.json"), "--json",
                "--readers", str(example / "readers.json"), "--store", str(store), "--apply"]
        foreign = self.folder / "foreign.json"
        foreign.write_bytes(b"foreign")
        pointer = store / "readers" / "reader-summary" / "current.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(line), 0)
        good = pointer.read_bytes()
        named = json.dumps({**json.loads(good), "file": str(foreign), "sha256": contract.digest(b"foreign")})
        for text, state in ((named, "moved"), ("[" * 30000, "held"), ('{"release": NaN}', "held")):
            pointer.write_text(text, encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):       # 2: the example has a refused row and nothing moved
                self.assertEqual(cli.main(line), 0 if state == "moved" else 2)
            self.assertEqual([r["state"] for r in json.loads(out.getvalue())["delta"]["readers"]], ["already_there", state, "held"])
            self.assertEqual(pointer.read_bytes() == good, state == "moved")

    def test_through_the_shell_with_the_example(self):
        example = ROOT / "examples" / "publish"
        settings = self.folder / "settings.json"
        settings.write_text(json.dumps({"publish": {"live": str(example / "live.json")}}), encoding="utf-8")
        line = ["publish", "preview", "--batch", str(example / "batch.jsonl"), "--json"]
        for more, code in ((["--live", str(example / "live.json")], 0), (["--config", str(settings)], 0), ([], 2),
                           (["--live", str(self.folder / "absent")], 1)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(line + more), code)
            if code == 0:
                self.assertEqual(json.loads(out.getvalue())["delta"]["counts"], {"input": 5, **{b: 1 for b in BUCKETS}})


if __name__ == "__main__":
    unittest.main()
