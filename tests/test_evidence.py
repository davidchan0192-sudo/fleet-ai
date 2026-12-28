import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import cli

A, B = "a" * 64, "b" * 64
NEEDS = ["source_url", "licence", "scope"]


def cell(name, document=A, **more):
    return {"id": name, "document": document, "report": "report-1", "table": "t1", "column": "c1",
            "missing": list(NEEDS), **more}


def decision(name="d1", state="approved", table=None, **values):
    values = values or {"source_url": "https://reports.example/a.pdf", "licence": "CC BY 4.0",
                        "scope": "group"}
    return {"id": name, "document": A, "table": table, "state": state,
            "facts": {k: {"value": v, "evidence": "page 2"} for k, v in values.items()}}


class Evidence(unittest.TestCase):
    def ask(self, cells, decisions=(), document=A, code=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.json"
            path.write_text(json.dumps({"cells": cells, "decisions": list(decisions)}), "utf-8")
            before, out = path.read_bytes(), io.StringIO()
            line = ["evidence", "plan", "--store", str(path), "--json"]
            with contextlib.redirect_stdout(out):
                got = cli.main(line + (["--document", document] if document else []))
            self.assertEqual((path.read_bytes(), len(list(Path(folder).iterdir()))), (before, 1))
        value = json.loads(out.getvalue())
        if code is not None:
            self.assertEqual(got, code, value)
        self.assertIsNone(value["live_receipt"])
        return value

    def held(self, value):
        return {row["id"]: row["reasons"] for row in value["delta"]["held"]}

    def test_one_decision_clears_every_cell_it_covers_and_no_other(self):
        cells = [cell("ok-1"), cell("ok-2", table="t2"),
                 cell("same-scope", missing=NEEDS[:2], stated={"scope": "group"}),
                 cell("other-edition", B), cell("override", overrides={"licence": "its own"}),
                 cell("other-fault", reasons=["LABEL_UNCLEAR"]),
                 cell("no-link", B, report="report-2")]
        value = self.ask(cells, [decision()], code=0)
        self.assertEqual(value["delta"]["clears"], ["ok-1", "ok-2", "same-scope"])
        self.assertEqual(self.held(value), {"other-edition": ["EDITION_DIFFERS"],
                         "override": ["LOCAL_OVERRIDE"], "other-fault": ["LABEL_UNCLEAR"]})
        self.assertEqual(value["evidence_refs"], ["decision:d1"])

    def test_another_scope_stays_held_and_stops_a_document_wide_scope(self):
        cells = [cell("parent", table="t2", missing=NEEDS[:2], stated={"scope": "standalone"}),
                 cell("unknown")]
        self.assertEqual(self.held(self.ask(cells, [decision()], code=2)),
                         {"parent": ["SCOPE_DIFFERS"], "unknown": ["SCOPE_MIXED"]})
        shared = decision(source_url="https://reports.example/a.pdf", licence="CC BY 4.0")
        value = self.ask(cells, [shared, decision("d2", table="t1", scope="group")], code=0)
        self.assertEqual(value["delta"]["clears"], ["parent", "unknown"])

    def test_nothing_is_guessed(self):
        self.assertEqual(self.held(self.ask([cell("x")], [decision(state="proposed")], code=2)),
                         {"x": ["LICENCE_MISSING", "SCOPE_MISSING", "SOURCE_URL_MISSING"]})
        weak = decision()
        weak["facts"]["licence"]["evidence"] = " "
        weak["facts"]["source_url"]["value"] = "a file on my desk"
        self.assertEqual(self.held(self.ask([cell("x")], [weak], code=2)),
                         {"x": ["LICENCE_UNPROVEN", "SOURCE_URL_UNPROVEN"]})
        clash = [decision(), decision("d2", licence="All rights reserved")]
        self.assertEqual(self.held(self.ask([cell("x")], clash, code=2)), {"x": ["LICENCE_CONFLICT"]})

    def test_one_period_does_not_cover_two_columns(self):
        cells = [cell("now", missing=["period"]), cell("before", missing=["period"], column="c2")]
        value = self.ask(cells, [decision(period="2025-06-30")], code=2)
        self.assertEqual(self.held(value), {"now": ["PERIOD_MIXED"], "before": ["PERIOD_MIXED"]})
        self.assertEqual(value["delta"]["possible_count"], 0)

    def test_a_table_decision_counts_before_and_after_it_is_recorded(self):
        ds = [decision(), decision("d2", table="t2", scope="standalone")]
        rest = [cell("c1"), cell("c3", table="t3")]
        for second in (cell("c2", table="t2"),
                       cell("c2", table="t2", missing=NEEDS[:2], stated={"scope": "standalone"})):
            held = self.held(self.ask([*rest, second], ds))
            self.assertEqual((held["c1"], held["c3"]), (["SCOPE_MIXED"], ["SCOPE_MIXED"]))
        self.assertEqual(self.ask([*rest, cell("c2", table="t2")], ds)["delta"]["clears"], ["c2"])

    def test_a_period_needs_one_known_column(self):
        beside = [cell("now", missing=[], stated={"period": "2025-06-30"}),
                  cell("x", missing=["period"], column="c2")]
        silent = [cell("now", missing=[]), beside[1]]
        unnamed = [cell("x", missing=["period"], column=None)]
        for cells in (beside, silent, unnamed):
            value = self.ask(cells, [decision(period="2025-06-30")], code=2)
            self.assertEqual(self.held(value), {"x": ["PERIOD_MIXED"]})
        one = [cell("x", missing=["period"]), cell("y", missing=["period"])]
        self.assertEqual(self.ask(one, [decision(period="2025-06-30")], code=0)["delta"]["clears"], ["x", "y"])

    def test_an_unproven_fact_must_be_corrected_first(self):
        weak = decision()
        weak["facts"]["licence"]["evidence"] = ""
        value = self.ask([cell("x")], [weak], code=2)
        weak_scope = decision("d2", scope="standalone")
        weak_scope["facts"]["scope"]["evidence"] = ""
        known = cell("x", missing=NEEDS[:2], stated={"scope": "group"})
        shared = decision(source_url="https://reports.example/a.pdf", licence="CC BY 4.0")
        self.assertEqual(self.held(self.ask([known], [shared, weak_scope], code=2)),
                         {"x": ["SCOPE_UNPROVEN"]})
        self.assertEqual(value["delta"]["possible_count"], 0)
        self.assertIn("correct the facts without evidence in d1", value["next_action"])
        self.assertEqual(self.ask([cell("x")], [weak], document=None, code=2)["reason_codes"],
                         ["NO_SHARED_DECISION"])

    def test_plan_says_what_one_decision_could_clear(self):
        cells = [cell("x"), cell("y"), cell("z", reasons=["SIGN_UNCLEAR"])]
        value = self.ask(cells, [decision(licence="CC BY 4.0")], code=2)
        self.assertEqual((value["delta"]["possible_count"], value["delta"]["facts_needed"]),
                         (2, ["source_url", "scope"]))

    def test_rank_puts_the_biggest_document_first(self):
        cells = [cell("a1"), cell("b1", B), cell("b2", B), cell("b3", B, reasons=["SIGN_UNCLEAR"])]
        rows = self.ask(cells, document=None, code=0)["delta"]["documents"]
        self.assertEqual([(r["document"], r["possible_count"], r["held_count"]) for r in rows],
                         [(B, 2, 3), (A, 1, 1)])
        self.assertEqual(len(self.ask(cells, [decision()], None)["delta"]["documents"]), 1)

    def test_bad_input_is_an_error(self):
        self.assertEqual(self.ask([cell("x")], document=B, code=2)["reason_codes"], ["DOCUMENT_UNKNOWN"])
        self.assertEqual(self.ask([cell("x")], document="abc", code=1)["reason_codes"], ["USAGE"])
        for cells in ([cell("x"), cell("x")], [cell("x", missing=["colour"])],
                      [cell("x", stated={"scope": "group"})], [cell("x", "short")],
                      [cell("x", override={"licence": "its own"})], [cell("x", reason=["A"])],
                      [cell("x", table=2)], [cell("x", column=" ")],
                      [cell("x", missing=[], stated={"scope": None})],
                      [cell("x", missing=[], stated={"source_url": ""})]):
            self.assertEqual(self.ask(cells, code=1)["reason_codes"], ["STORE_INVALID"])
        misspelt = {**decision(), "tabel": "t2"}
        self.assertEqual(self.ask([cell("x")], [misspelt], code=1)["reason_codes"], ["STORE_INVALID"])

    def test_example(self):
        folder, out = ROOT / "examples" / "evidence", io.StringIO()
        document = json.loads((folder / "store.json").read_text("utf-8"))["cells"][0]["document"]
        with contextlib.redirect_stdout(out):
            code = cli.main(["evidence", "plan", "--document", document, "--json",
                             "--config", str(folder / "settings.json")])
        value = json.loads(out.getvalue())["delta"]
        self.assertEqual((code, value["clears_count"], value["held_count"]), (0, 4, 3))


if __name__ == "__main__":
    unittest.main()
