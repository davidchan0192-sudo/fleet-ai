"""normalize: facts settled once, passed on only where supported. All data is made up."""
import contextlib
import copy
import importlib.util
import io
import json
import random
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import cli
from fleet_ai.commands import normalize, publish

A, B = "a" * 64, "b" * 64


def fact(value, **more):
    return {"value": value, "evidence": "page 2", **more}


YEAR = fact("Year to June 2030", start="2029-07-01", end="2030-06-30")
WHOLE = {
    "source_url": fact("https://reports.example/a.pdf"), "issuer": fact("Example Agency"),
    "edition": fact("first release"), "entity": fact("agency-a"), "scope": fact("consolidated"),
    "licence": fact("CC BY 4.0", reuse="granted"), "basis": fact("original"), "currency": fact("AUD"),
    "units": fact("$'000", unit="currency", scale=1000), "period": YEAR,
    "notation": fact("1,234.5", brackets="negative", marks={"-": "zero", "n/a": "not published"})}
MEASURES = {**{f"m{n}": "currency" for n in range(40)}, "staff": "count"}


def decision(name="d1", facts=None, state="approved", document=A, **where):
    return {"id": name, "document": document, "state": state, "facts": facts or WHOLE, **where}


def without(*names, **changed):
    return {**{k: v for k, v in WHOLE.items() if k not in names}, **changed}


def cell(name="c1", text="1,250", measure="m1", **more):
    return {"id": name, "document": A, "report": "r1", "table": "t1", "column": "2030", "measure": measure,
            "text": text, "review": {"status": "accepted", "ref": "made-up-review"}, **more}


# Row and column labels. OTHER state another duration or basis than one day; ORDINARY do not.
OTHER = tuple("""Annualised|Annualized revenue|Annualisation factor|Per annum|Interest, 5% p.a.|Yield % pa|Run-rate revenue|Pro rata
Pro-rata amount|Prorated fee|Semester|Second semester 2030|Trimester|1st trimester|Fortnight|Fortnightly pay|Biannual|Semiannual total
Bimonthly|Biweekly payroll|Biennium 2030|Triennial|Decade|52wk|52-wk|52 wks|52w|53-week|Wk 26|2 yrs|1 yr|3yr total|12mo|12mths|6months
90d|365d|365 days|Actual/365|30/360 basis|HY|HY30|HY 2030|1HY30|H1|1H|H1FY30|1HFY30|2H2030|Q3|3Q|Q3FY30|3QFY30|Q32030|3rd qtr|Qtr 3|QTD
MTD|YTD|YTD2030|FYTD|LTM|TTM|NTM|L12M|T12M|9M|9M30|9M2030|FY|FY'30|FY30A|CY2030|Calendar 2030|Halfyear|YoY change|Since July
Sales since 1 July 2029|Since inception|Inception to date|Spend to date|Project-to-date|Rolling 12|Trailing twelve|1 July to 30 June 2030
1 July - 30 June|July to June|Jan-Jun 2030|Jan.\u2013Jun.|Jul 29 - Jun 30|July 1 to June 30, 2030|January through June 2030
Between July and December|1-30 June 2030|1 to 30 June|01/07/29 - 30/06/30|01.07.29 to 30.06.30|From July 2029|From 1 July|To 30 June 2030
To June 2030|Until 30 June 2030|Up to June 2030|For 2030|In 2030|'29/'30|1\u00a0July to\u00a030\u00a0June|Six  months|MAT June 2030
Interim|S1 2030|Revenue to 30 June 2030|Prior yr|PY|29/30|Season""".replace("\n", "|").split("|"))
# Still taken for one day, as docs/normalize.md says.
MISSED = {"MAT June 2030", "Interim", "S1 2030", "Revenue to 30 June 2030", "PY", "29/30", "Season"}
ORDINARY = tuple("""Revenue|Quarry income|May Group Ltd|March Street property|August Example Fund|Loans from May Group Ltd|Gift to May & Co|June Smith Trust
April Holdings Pty Ltd|5-7 March Street|For May & Co|Total assets|Net assets|Cash at bank|Loans to customers|Receivables from associates
Term deposits|Long-term debt|Interim dividend payable|Rolling stock|Trailing commissions payable|Up-to-date licences|Up to 5 employees
Up to 2000 employees|Cumulative preference shares|Accumulated losses|Lifetime expected credit losses|Season tickets|HY bonds|High yield bonds
S.p.A. shares|Example S.p.A.|P.A. Example Ltd|H2O Example Ltd|H1N1 vaccine stock|Q235 steel|H125 helicopters|3D printers|2D scanners|100W lamps
Prorogued claims|Rates and taxes|Ratio 1.5-2.5|Grade 1.5 to 2.5|1/2 to 3/4 inch pipe|Levels 1 to 3|Level 1-2 assets|In 2030 prices
For 2030 claims|Brought forward from 30 June 2029|Restricted until 2032|Bonds due 2035|2030|June 2030|30 June 2030|At 30 June 2030
Note 5 - 30 June 2030|2030-06-30|30/06/2030|30.06.2030|At year-end|Year end 2030|Yr end 2030|At FY end|Long Ltd|LTD facilities|Standard stock
Std cost inventory|Weighted share count|Wtd avg shares|Matting and mats|Mom and baby units|Sincere Homes Ltd|Interest-bearing loans
Employee entitlements|Dayton office|Weekender magazine stock|Monthaven land|Decadent Desserts Ltd|Hourly employees|Overnight deposits
Cyprus branch|Cycle parking|Forward contracts|From customers|To related parties|In transit|Until sold|Through subsidiaries
For sale|Starting balance|Beginning inventory|Marches and Junes Pty|Annuities payable|Semi-finished goods|Semiconductors
Biological assets|Trimmed timber|Ytterbium|Pa Joe's Diner|Scope 1|Tier 2 capital|Class A units|Mayfair House
Octagon Centre|Decking|Marketing stock|Junee depot|Novated leases|Janitorial supplies|Septic tanks""".replace("\n", "|").split("|"))
# end of labels


class Normalize(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def call(self, *line):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main([*map(str, line), "--json"])
        return code, json.loads(out.getvalue())

    def ask(self, cells, decisions=None, code=0, batch=None, raw=None):
        path = self.folder / "in.json"
        body = {"measures": MEASURES, "decisions": [decision()] if decisions is None else decisions, "cells": cells}
        path.write_text(raw or json.dumps(body), "utf-8")
        if code is None:        # many small cases: the same work without the shell around it
            return {"delta": normalize.normalize(normalize.load(path)[1])[0]}
        got, value = self.call("normalize", "records", "--input", path, *(["--batch", batch] if batch else []))
        self.assertEqual(got, code, value)
        return value

    def why(self, value):
        return {h["id"]: [u["reason"] for u in h["unknown"]] for h in value["delta"]["held"]}

    def one(self, value):
        (record,) = value["delta"]["annual_records"]
        return record

    def test_every_inherited_fact_names_the_one_decision_that_gave_it(self):
        record = self.one(self.ask([cell()]))
        self.assertEqual({f["from"] for f in record["facts"].values()}, {"decision:d1"})
        self.assertEqual(set(record["facts"]), set(WHOLE))
        self.assertEqual((record["row"]["value"], record["row"]["unit"], record["row"]["currency"]),
                         ("1250000", "currency", "AUD"))
        self.assertEqual({k: record["original"][k] for k in ("text", "number", "units", "scale")},
                         {"text": "1,250", "number": "1250", "units": "$'000", "scale": 1000})
        self.assertTrue(record["eligible"])

    def test_two_decisions_that_agree_give_one_reference(self):
        record = self.one(self.ask([cell()], [decision("d2"), decision("d1")]))
        self.assertEqual((record["facts"]["scope"]["from"], record["facts"]["scope"]["agrees"]), ("decision:d1", ["d2"]))

    def test_the_narrowest_decision_wins_and_says_what_it_replaced(self):
        parent = {"scope": fact("parent")}
        for where in ({"table": "t1"}, {"column": "2030"}, {"table": "t1", "column": "2030"}, {"cells": ["c1"]}):
            value = self.ask([cell(), cell("c2", table="t2", column="2031")],
                             [decision(facts=without("period")), decision("p", {"period": YEAR}, cells=["c1", "c2"]),
                              decision("d2", parent, **where)])
            got = {r["id"]: r["facts"]["scope"] for r in value["delta"]["annual_records"]}
            self.assertEqual((got["c1"]["value"], got["c1"]["from"], got["c1"]["overrides"]),
                             ("parent", "decision:d2", ["d1"]))
            self.assertEqual(got["c2"]["value"], "consolidated")

    def test_a_conflict_is_held_at_the_narrowest_level(self):
        two = [decision(), decision("d2", {"scope": fact("parent")})]
        self.assertEqual(self.why(self.ask([cell()], two, code=2)), {"c1": ["SCOPE_CONFLICT"]})
        crossing = [decision(), decision("d2", {"scope": fact("parent")}, table="t1"),
                    decision("d3", {"scope": fact("group")}, column="2030")]
        self.assertEqual(self.why(self.ask([cell()], crossing, code=2)), {"c1": ["SCOPE_CONFLICT"]})
        self.assertEqual(self.ask([cell()], [*two, decision("d3", {"scope": fact("group")}, table="t1")])
                         ["delta"]["counts"]["qualified"], 1)
        scales = [decision(f"d{size}", without(units=fact(text, unit="currency", scale=size)))
                  for size, text in ((1, "$"), (1000, "$'000"))]
        self.assertEqual(self.why(self.ask([cell()], scales, code=2)), {"c1": ["UNITS_CONFLICT"]})

    def test_an_unsupported_narrow_fact_blocks_the_wide_one(self):
        weak = decision("d2", {"scope": {"value": "parent", "evidence": " "}}, table="t1")
        value = self.ask([cell()], [decision(), weak], code=2)
        self.assertEqual(self.why(value), {"c1": ["SCOPE_UNPROVEN"]})
        self.assertIn("correct d2", value["delta"]["unknowns"][0]["next_action"])

    def test_an_exception_blocks_until_a_decision_names_the_cell(self):
        odd = cell(exceptions={"period": "nine months only"})
        self.assertEqual(self.why(self.ask([odd], code=2)), {"c1": ["PERIOD_BLOCKED"]})
        nine = {"period": fact("Nine months to June 2030", start="2029-10-01", end="2030-06-30")}
        self.assertEqual(self.why(self.ask([odd], [decision(), decision("d2", nine, table="t1")], code=2)),
                         {"c1": ["PERIOD_BLOCKED"]})
        record = self.one(self.ask([odd], [decision(), decision("d2", nine, cells=["c1"])]))
        self.assertEqual((record["row"]["period_start"], record["eligible"], record["why_not"]),
                         ("2029-10-01", False, ["NOT_A_YEAR"]))
        self.assertEqual(record["original"]["exceptions"], {"period": "nine months only"})
        self.assertEqual(self.why(self.ask([cell(exceptions={"value": "smudged"})], code=2)), {"c1": ["VALUE_BLOCKED"]})

    def test_missing_facts_are_explicit_and_raw_is_not_held(self):
        value = self.ask([cell()], [decision(state="proposed")], code=2)
        (held,) = value["delta"]["held"]
        self.assertEqual((held["state"], held["facts"], len(held["unknown"])), ("raw", {}, len(WHOLE)))
        for item in held["unknown"]:
            self.assertIsNone(item["value"])
            self.assertTrue(item["reason"].endswith("_MISSING"))
            self.assertIn("not yet approved: d1", item["next_action"])
        value = self.ask([cell()], [decision(facts=without("scope"))], code=2)
        self.assertEqual((value["delta"]["held"][0]["state"], self.why(value)), ("held", {"c1": ["SCOPE_MISSING"]}))

    def test_a_decision_for_another_edition_is_only_a_hint(self):
        value = self.ask([cell(document=B)], [decision(report="r1")], code=2)
        self.assertEqual(value["delta"]["held"][0]["state"], "raw")
        self.assertIn("SCOPE_OTHER_EDITION_ONLY", self.why(value)["c1"])

    def test_zero_negative_missing_and_blank_stay_apart(self):
        texts = {"0": ("zero", "0"), "-": ("zero", "0"), "(0)": ("zero", "0"), "(75)": ("negative", "-75000"),
                 "\u221275": ("negative", "-75000"), "-75": ("negative", "-75000"), "n/a": ("not published", None),
                 "0.10": ("positive", "100"), "123456789012345678901234567890.123":
                 ("positive", "123456789012345678901234567890123")}
        value = self.ask([cell(f"c{n}", text, f"m{n}") for n, text in enumerate(texts)])
        got = {r["original"]["text"]: (r["kind"], r["row"]["value"]) for r in value["delta"]["annual_records"]}
        self.assertEqual(got, texts)
        self.assertEqual(value["delta"]["not_eligible_because"], {"NO_NUMBER": 1})
        bad = {"": "VALUE_BLANK", " ": "VALUE_BLANK", "75*": "VALUE_UNCLEAR", "(-75)": "VALUE_UNCLEAR",
               "\u2013": "VALUE_UNCLEAR", "1.234,5": "VALUE_UNCLEAR", "12,34": "VALUE_UNCLEAR", "1e3": "VALUE_UNCLEAR",
               "\u0661": "VALUE_UNCLEAR"}
        value = self.ask([cell(f"c{n}", text, f"m{n}") for n, text in enumerate(bad)], code=2)
        self.assertEqual({h["original"]["text"]: h["unknown"][0]["reason"] for h in value["delta"]["held"]}, bad)
        plain = decision(facts=without(notation=fact("1,234.5")))
        self.assertEqual(self.why(self.ask([cell(text="(75)"), cell("c2", "-", "m2")], [plain], code=2)),
                         {"c1": ["VALUE_BRACKETS_UNEXPLAINED"], "c2": ["VALUE_UNCLEAR"]})
        comma = decision(facts=without(notation=fact("1.234,5")))
        self.assertEqual(self.one(self.ask([cell(text="1.234,5")], [comma]))["row"]["value"], "1234500")

    def test_replay_wildcard_rights_grant_nothing(self):
        cells = [cell(f"c{n}", measure=f"m{n}") for n in range(5)]
        for name in ("*", "CC-*", "Any", "unknown", "Various"):
            value = self.ask(cells, [decision(facts=without(licence=fact(name, reuse="granted")))], code=2)
            self.assertEqual(set(map(tuple, self.why(value).values())), {("LICENCE_WILDCARD",)}, name)
            self.assertEqual((value["delta"]["counts"]["eligible"], value["delta"]["batch"]["rows"]), (0, 0))
        fixed = decision("d2", {"licence": fact("CC BY 4.0", reuse="granted")}, cells=["c0"])
        value = self.ask(cells, [decision(facts=without(licence=fact("*"))), fixed])
        self.assertEqual((self.one(value)["id"], value["delta"]["counts"]["held"]), ("c0", 4))

    def test_a_named_licence_qualifies_but_only_a_grant_makes_it_eligible(self):
        for more, why in (({}, "REUSE_UNKNOWN"), ({"reuse": "refused"}, "REUSE_REFUSED")):
            value = self.ask([cell()], [decision(facts=without(licence=fact("All rights reserved", **more)))])
            self.assertEqual((self.one(value)["state"], self.one(value)["why_not"]), ("qualified", [why]))
        # A grant belongs to its own licence: another licence on one cell does not borrow it.
        own = decision("d2", {"licence": fact("CC BY-NC 4.0")}, cells=["c1"])
        self.assertEqual(self.one(self.ask([cell()], [decision(), own]))["why_not"], ["REUSE_UNKNOWN"])
        self.assertEqual(self.one(self.ask([cell(review={})]))["why_not"], ["NOT_ACCEPTED"])

    def test_replay_thirty_cells_in_another_unit(self):
        """Thirty cells of one table print another unit. The figures and wording here are made up."""
        odd = [cell(f"odd{n}", measure=f"m{n}", stated={"units": "$ million"}) for n in range(30)]
        silent = [cell(f"silent{n}", measure=f"m{30 + n}") for n in range(3)]
        other = [cell("other", measure="m35", table="t2")]
        value = self.ask(odd + silent + other)
        reasons = self.why(value)
        self.assertEqual([reasons[c["id"]] for c in odd], [["UNITS_DIFFERS"]] * 30)
        self.assertEqual([reasons[c["id"]] for c in silent], [["UNITS_MIXED"]] * 3)
        self.assertEqual(self.one(value)["id"], "other")
        self.assertEqual([(u["cells"], u["reason"]) for u in value["delta"]["unknowns"]],
                         [(30, "UNITS_DIFFERS"), (3, "UNITS_MIXED")])
        # Settling only the cells that print it leaves their neighbours waiting; so does a decision for the table.
        right = decision("d2", {"units": fact("$ million", unit="currency", scale=10 ** 6)}, cells=[c["id"] for c in odd])
        for wide in ([], [decision("d3", {"units": WHOLE["units"]}, table="t1")]):
            value = self.ask(odd + silent + other, [decision(), right, *wide])
            self.assertEqual(self.why(value), {c["id"]: ["UNITS_MIXED"] for c in silent})
        rest = decision("d3", {"units": WHOLE["units"]}, cells=[c["id"] for c in silent])
        value = self.ask(odd + silent + other, [decision(), right, rest])
        got = {r["id"]: r for r in value["delta"]["annual_records"]}
        self.assertEqual((len(got), got["odd7"]["row"]["value"], got["odd7"]["original"]["text"],
                          got["silent1"]["row"]["value"]), (34, "1250000000", "1,250", "1250000"))

    def test_a_unit_must_fit_the_measure_and_its_own_words(self):
        self.assertEqual(self.why(self.ask([cell(measure="staff")], code=2)), {"c1": ["UNITS_NOT_FOR_MEASURE"]})
        count = decision("d2", {"units": fact("number", unit="count", scale=1)}, cells=["c1"])
        record = self.one(self.ask([cell(measure="staff")], [decision(), count]))
        self.assertEqual((record["row"]["value"], record["row"]["currency"], "currency" in record["facts"]),
                         ("1250", None, False))
        for text, scale in (("$'000", 1), ("$ million", 1000), ("US$m", 1000), ("$bn", 10 ** 6)):
            wrong = decision(facts=without(units=fact(text, unit="currency", scale=scale)))
            self.assertEqual(self.why(self.ask([cell()], [wrong], code=2)), {"c1": ["UNITS_SCALE_DISAGREES"]}, text)
        self.assertEqual(self.why(self.ask([cell(measure="new")], code=2)), {"c1": ["MEASURE_UNKNOWN"]})

    def test_doubt_about_a_unit_reaches_every_inherited_level(self):
        odd, silent = [cell(f"o{n}", measure=f"m{n}", stated={"units": "$ million"}) for n in range(30)], cell("s", measure="m31")
        for where in ({}, {"table": "t1"}, {"column": "2030"}, {"table": "t1", "column": "2030"}):
            wide = [decision(facts=without("units")), decision("d2", {"units": WHOLE["units"]}, **where)]
            value = self.ask([*odd, silent], wide, code=2)
            self.assertEqual((self.why(value)["s"], value["delta"]["counts"]["held"]), (["UNITS_MIXED"], 31), where)
        # A wide decision that says what the cells print leaves no doubt.
        same = decision("d2", {"units": fact("$ million", unit="currency", scale=10 ** 6)}, table="t1")
        self.assertEqual(self.ask([*odd, silent], [decision(), same])["delta"]["counts"]["qualified"], 31)

    def test_settling_one_column_does_not_settle_the_unit_of_the_other(self):
        cells = [cell(stated={"units": "$ million"}), cell("c2", measure="m2", column="2029")]
        period = decision("p", {"period": YEAR}, cells=["c1", "c2"])
        column = decision("d2", {"units": fact("$ million", unit="currency", scale=10 ** 6)}, table="t1", column="2030")
        self.assertEqual(self.why(self.ask(cells, [decision(), period, column])), {"c2": ["UNITS_MIXED"]})

    def test_a_print_raises_doubt_whatever_became_of_its_cell(self):
        prints, silent = {"stated": {"units": "$ million"}}, cell("s", measure="m31")
        fates = {"unmapped": cell("o", measure="nobody", **prints), "mapped as staff": cell("o", measure="staff", **prints),
                 "blank": cell("o", "", **prints), "exception": cell("o", exceptions={"units": "see note"}, **prints),
                 "smudged": cell("o", exceptions={"value": "smudged"}, **prints), "other column": cell("o", column=None, **prints)}
        for where in ({}, {"table": "t1"}, {"column": "2030"}, {"table": "t1", "column": "2030"}):
            decisions = [decision(facts=without("units", "period")), decision("p", {"period": YEAR}, cells=["s"]),
                         decision("d2", {"units": WHOLE["units"]}, **where)]
            for fate, odd in fates.items():
                self.assertEqual(self.why(self.ask([odd, silent], decisions, code=2))["s"], ["UNITS_MIXED"], (fate, where))
        for text in ("$ (millions)", "'000", "number '000", "$"):
            self.assertIn("s", self.why(self.ask([cell("o", measure="nobody", stated={"units": text}), silent], code=2)), text)
        for text in ("number", "per cent", "%"):        # a head count's own unit says nothing about the money beside it
            self.assertNotIn("s", self.why(self.ask([cell("o", measure="nobody", stated={"units": text}), silent])), text)

    def test_the_other_facts_are_doubted_the_same_way(self):
        for name, text in (("currency", "NZD"), ("scope", "parent"), ("basis", "restated"), ("edition", "second release"),
                           ("entity", "agency-b"), ("licence", "CC BY-NC 4.0")):
            for measure in ("m1", "staff", "nobody"):
                value = self.ask([cell("o", measure=measure, stated={name: text}), cell("s", measure="m31")], code=2)
                self.assertEqual(self.why(value)["s"], [f"{name.upper()}_MIXED"], (name, measure))

    def test_property_no_cell_is_eligible_against_a_print_in_its_table(self):
        """Random tables, checked against what each text means by hand, not against the command's own reading."""
        texts = {"$": ("currency", 1), "$'000": ("currency", 1000), "$000,000": ("currency", 10 ** 6), "$ million": ("currency", 10 ** 6),
                 "A$ m": ("currency", 10 ** 6), "$bn": ("currency", 10 ** 9), "$ (millions)": (None, 10 ** 6),
                 "USD k": ("other money", 1000), "\u00a3m": ("other money", 10 ** 6), "number": ("count", 1), "per cent": ("percent", 1)}
        kinds, pick, seen = ("currency", "count", "percent"), random.Random(20261228), {"eligible": 0, "beside another print": 0}
        for _ in range(1000):
            cells = [cell(f"c{n}", measure=pick.choice([f"m{n}", f"m{n}", "staff", "nobody"]), table=pick.choice(["t1", "t2"]),
                          text=pick.choice(["5", "5", ""]), exceptions=pick.choice([{}, {}, {}, {"units": "note"}]),
                          stated={"units": pick.choice(list(texts))} if pick.random() < .25 else {}) for n in range(5)]
            decisions, named = [decision(facts=without("units"))], set()
            for n, where in enumerate(({}, {"table": "t1"}, {"column": "2030"}, {"table": "t2", "column": "2030"}, {"cells": None})):
                if pick.random() < .5:
                    if "cells" in where:
                        named = set(pick.sample([c["id"] for c in cells], 2))
                        where = {"cells": sorted(named)}
                    text = pick.choice(["$'000", "$'000", "$ million", *texts])
                    kind, scale = texts[text]
                    unit = kind if kind in kinds and pick.random() < .9 else pick.choice(kinds)
                    decisions.append(decision(f"u{n}", {"units": fact(text, unit=unit, scale=pick.choice([scale, scale, 1000]))}, **where))
            by_id = {c["id"]: c for c in cells}
            for record in self.ask(cells, decisions, code=None)["delta"]["annual_records"]:
                own, units = by_id[record["id"]], record["facts"]["units"]
                mine = (units["unit"], units["scale"])
                self.assertEqual(texts[units["value"]], mine)
                self.assertEqual(own["stated"].get("units", units["value"]), units["value"])
                if not record["eligible"] or own["id"] in named or own["stated"]:
                    continue
                seen["eligible"] += 1
                for other in cells:
                    said = texts.get(other["stated"].get("units")) if other["table"] == own["table"] else None
                    if said:
                        seen["beside another print"] += 1
                        self.assertTrue(said == mine or said in (("count", 1), ("percent", 1)) and said[0] != mine[0], (record, other))
        self.assertGreater(min(seen.values()), 20, seen)

    def test_a_column_decision_settles_a_restated_heading(self):
        cells = [cell(), cell("c2", measure="m2", column="2029", stated={"basis": "restated"})]
        years = [decision(facts=without("period")), decision("d2", {"period": YEAR}, column="2030"),
                 decision("d3", {"period": YEAR}, column="2029")]
        self.assertEqual(self.why(self.ask(cells, years, code=2)), {"c1": ["BASIS_MIXED"], "c2": ["BASIS_DIFFERS"]})
        years[2]["facts"]["basis"] = fact("restated")
        self.assertEqual(self.ask(cells, years)["delta"]["counts"]["qualified"], 2)

    def units(self, text, scale, unit="currency", measure="m1", **more):
        value = self.ask([cell(measure=measure)], [decision(facts=without(units=fact(text, unit=unit, scale=scale, **more)))],
                         code=None)
        return self.why(value).get("c1", ["ok"])

    def test_a_printed_unit_is_fully_understood_or_held(self):
        known = {1: ("$", "AUD"), 1000: ("$'000", "$000s", "$\u2019000", "AUD k", "$ thousand", "thousands"),
                 10 ** 6: ("$'000,000", "$000,000", "$m", "AUD m", "AUDm", "$mn", "$ million", "$M"), 10 ** 9: ("$bn", "$ billions")}
        for right, texts in known.items():
            for text in texts:
                for scale in known:
                    self.assertEqual(self.units(text, scale), ["ok" if scale == right else "UNITS_SCALE_DISAGREES"], (text, scale))
        for text in ("$ thousand million", "hundreds", "m", "$ 1,000", "$'000,000,000", "$ lakh", "per 1,000 people", "$ (see note)",
                     "$ (millions)", "USD (millions)", "$ in millions, unaudited"):
            for scale in known:
                self.assertEqual(self.units(text, scale), ["UNITS_UNRECOGNISED"], (text, scale))
        for text, unit, measure in (("$ million", "count", "staff"), ("per cent", "count", "staff"), ("number", "currency", "m1")):
            self.assertEqual(self.units(text, 1, unit, measure), ["UNITS_UNRECOGNISED"], (text, unit))

    def test_a_printed_sign_must_fit_the_currency(self):
        fits = {"USD m": "USD", "US$m": "USD", "A$ m": "AUD", "$m": "USD AUD NZD CAD SGD", "\u20ac m": "EUR",
                "\u00a3m": "GBP", "\u00a5 million": "JPY CNY", "millions": "USD AUD NZD CAD SGD EUR GBP JPY CNY"}
        for text, right in fits.items():
            for code in fits["millions"].split():
                facts = without(units=fact(text, unit="currency", scale=10 ** 6), currency=fact(code))
                got = self.why(self.ask([cell()], [decision(facts=facts)], code=None)).get("c1", ["ok"])
                self.assertEqual(got, ["ok"] if code in right else ["CURRENCY_NOT_AS_PRINTED"], (text, code))

    def test_only_three_kinds_of_unit_are_known(self):
        for word in ("Currency", "USD", "currency ", "money"):
            self.assertEqual(self.units("$'000", 1000, unit=word), ["UNITS_UNRECOGNISED"], word)
            body = {"measures": {"m1": word}, "cells": [cell()],
                    "decisions": [decision(facts=without("currency", units=fact("$'000", unit=word, scale=1000)))]}
            self.assertEqual(self.why(self.ask([], raw=json.dumps(body), code=2)), {"c1": ["UNITS_UNRECOGNISED", "MEASURE_UNKNOWN"]})
        self.assertEqual(self.units("number", 1, "count", "staff"), ["ok"])
        self.assertEqual(self.units("employees", 1, "count", "staff"), ["UNITS_UNRECOGNISED"])

    def test_only_a_known_licence_gives_rights(self):
        ask = lambda name, **more: self.why(self.ask([cell()], [decision(facts=without(licence={
            **fact(name, reuse="granted"), **more}))], code=None)).get("c1", ["ok"])
        for name in ("CC BY 4.0", "CC-BY-4.0", "CC BY-SA 3.0 AU", "CC0 1.0", "ODbL-1.0"):
            self.assertEqual(ask(name), ["ok"], name)
        for name in ("Any licence", "all licences", "unspecified", "not stated", "CC BY", "CC BY %", "CC", "see website", "Photo Agency Terms"):
            self.assertEqual(ask(name), ["LICENCE_UNRECOGNISED"], name)
        for name in ("tbd", "\uff0a", "ANY "):
            self.assertEqual(ask(name), ["LICENCE_WILDCARD"], name)
        self.assertEqual(ask("All rights reserved"), ["LICENCE_GRANT_DISAGREES"])
        self.assertEqual(ask("CC BY 4.0", evidence="TBD"), ["LICENCE_UNPROVEN"])

    def test_a_period_without_a_start_is_explained_or_held(self):
        for more in ({}, {"start": None}, {"start": ""}):
            nine = decision(facts=without(period=fact("Nine months to June 2030", end="2030-06-30", **more)))
            value = self.ask([cell()], [nine], code=2)
            self.assertEqual(self.why(value), {"c1": ["PERIOD_LENGTH_UNKNOWN"]})
            self.assertIn("at_date", value["next_action"])
        on = lambda **more: decision(facts=without(period=fact("At 30 June 2030", end="2030-06-30", at_date=True, **more)))
        self.assertTrue(self.one(self.ask([cell()], [on()]))["eligible"])
        self.assertEqual(self.why(self.ask([cell()], [on(start="2029-07-01")], code=2)), {"c1": ["PERIOD_UNPROVEN"]})
        self.assertTrue(self.one(self.ask([cell()], [on(start="")]))["eligible"])

    def test_a_balance_on_one_day_may_not_name_a_stretch_of_time(self):
        on = lambda text, **where: decision("d2", {"period": fact(text, end="2030-06-30", at_date=True)}, **where)
        whole = decision(facts=without("period"))
        for text in ("Nine months to June 2030", "Year ended 30 June 2030", "2029-30", "2029/2030", "FY2030", "Q3", "9M 2030",
                     "from 1 July 2029 to 30 June 2030", "12 mths", "1 July 2029 to 30 June 2030", "1 July 2029 - 30 June 2030",
                     "July 2029 \u2013 June 2030", "2029 to 2030", "Period ended 30 June 2030", "Quarterly", "monthly average",
                     "TTM June 2030", "9 mos to June 2030", "1H30", "To 30 June 2030", "2030", "June 2030", "2030-06", "Year end 2030",
                     "At year-end", "At 30 June 2029", "At 30 June 2030 and 2029", "30 June 2030 (unaudited)", "At"):
            for where in ({}, {"cells": ["c1"]}):
                value = self.ask([cell()], [whole, on(text, **where)], code=None)
                self.assertEqual(self.why(value), {"c1": ["PERIOD_NOT_ONE_DAY"]}, text)
                self.assertIn("must name one day", value["delta"]["unknowns"][0]["next_action"])
        for text in ("30 June 2030", "At 30 June 2030", "at 30 Jun 2030", "As at 30 June 2030", "as of June 30, 2030", "On 30 June 2030",
                     "Balance at 30 June 2030", "Balance as at 30 June 2030", "Position at 30 June 2030", "2030-06-30", "30/06/2030",
                     "06/30/2030"):
            self.assertEqual(self.why(self.ask([cell()], [whole, on(text)], code=None)), {}, text)
        for text, end in (("At 6/7/2030", "2030-07-06"), ("At 6/7/2030", "2030-06-07")):        # two days at once
            both = decision("d2", {"period": fact(text, end=end, at_date=True)})
            self.assertEqual(self.why(self.ask([cell()], [whole, both], code=None)), {"c1": ["PERIOD_NOT_ONE_DAY"]})

    def test_a_label_may_not_name_a_stretch_of_time_either(self):
        whole = decision(facts=without("period"))
        on = lambda **where: decision("d2", {"period": fact("At 30 June 2030", end="2030-06-30", at_date=True)}, **where)
        for text in ("Year ended June 2030", "Cash received during the year", "1 July 2029 to 30 June 2030", "July 2029 \u2013 June 2030",
                     "2029 to 2030", "2029\u201430", "Period ended 30 June 2030", "Quarterly", "monthly average", "TTM June 2030",
                     "9 mos to June 2030", "1H30", "Fiscal 2030"):
            for label in ({"column": text}, {"row": text}):
                self.assertEqual(self.why(self.ask([cell(**label)], [whole, on()], code=None)),
                                 {"c1": ["PERIOD_STATES_A_DURATION"]}, text)
                self.assertEqual(self.why(self.ask([cell(**label)], [whole, on(cells=["c1"])], code=None)), {}, text)
        for text in ("2030", "30 June 2030", "2030-06-30", "At year-end", "Year end 2030", "Loans to customers", "Total assets"):
            self.assertEqual(self.why(self.ask([cell(row=text, column=text)], [whole, on()], code=None)), {}, text)

    def test_the_labelled_wordings_are_told_apart(self):
        self.assertEqual({text for text in OTHER if not normalize.names_a_stretch(text)}, MISSED)
        self.assertEqual([text for text in ORDINARY if normalize.names_a_stretch(text)], [])
        whole = decision(facts=without("period"))
        day = decision("d2", {"period": fact("At 30 June 2030", end="2030-06-30", at_date=True)}, table="t1", column="2030")
        for text in ("Annualised", "52wk", "SINCE JULY", "1 July\u00a0to\n30 June 2030"):
            self.assertEqual(self.why(self.ask([cell(row=text)], [whole, day], code=None)), {"c1": ["PERIOD_STATES_A_DURATION"]}, text)

    def test_every_wording_seen_before_is_still_seen(self):
        pick, words = random.Random(5), ["from", "to", "FROM", "year", "Year", "end", "ended", "2029", "2030", "30", "June", "May",
                                         "9", "m", "Q3", "1H", "half", "x", "FY", "\u017fince", "week\u017f", "TO", "p.a."]
        for _ in range(20000):
            text = "".join(pick.choice(words) + pick.choice((" ", " ", "  ", "-", "\n", "\u00a0", "/", "\u2013", "", "_"))
                           for _ in range(pick.randrange(1, 6)))
            if normalize.DURATION.search(text) or re.search(r"\bfrom\b.*\bto\b", text, re.I):
                self.assertTrue(normalize.names_a_stretch(text), repr(text))

    def test_a_long_label_does_not_take_long(self):
        for part in ("from ", "a ", "1 ", "1-", "may ", "up ", "y.t.", "'29", "between july ", "2030x ", "9"):
            text = (part * 40000)[:40000]
            start = time.process_time()
            self.assertFalse(normalize.names_a_stretch(text), part)
            self.assertLess(time.process_time() - start, 0.5, part)      # seconds; "from " once took about 2

    def test_a_bare_number_does_doubt_a_count_in_thousands(self):
        counts = decision(facts=without("currency", units=fact("number '000", unit="count", scale=1000)))
        cells = [cell("o", measure="nobody", stated={"units": "number"}), cell("s", measure="staff")]
        self.assertEqual(self.why(self.ask(cells, [counts], code=2))["s"], ["UNITS_MIXED"])

    def test_a_start_on_one_side_only_is_not_eligible(self):
        balance = decision("d2", {"period": fact("At 30 June 2030", end="2030-06-30", at_date=True)}, table="t2")
        value = self.ask([cell(), cell("c2", table="t2")], [decision(), balance])
        self.assertEqual([r["why_not"] for r in value["delta"]["annual_records"]], [["PERIOD_START_ON_ONE_SIDE_ONLY"]] * 2)
        self.assertEqual(value["delta"]["batch"]["rows"], 0)

    def test_a_number_too_long_to_hold_is_held(self):
        for text in ("9" * 1_000_001, "0." + "0" * 5000 + "1"):
            self.assertEqual(self.why(self.ask([cell(text=text)], code=2)), {"c1": ["VALUE_TOO_LONG"]})
        self.assertEqual(self.one(self.ask([cell(text="9" * 1000)]))["row"]["value"], "9" * 1000 + "000")

    def test_one_period_does_not_cover_two_columns(self):
        value = self.ask([cell(), cell("c2", measure="m2", column="2029")], code=2)
        self.assertEqual(self.why(value), {"c1": ["PERIOD_MIXED"], "c2": ["PERIOD_MIXED"]})

    def test_restated_and_original_are_both_kept_and_neither_is_published(self):
        cells = [cell("first"), cell("again", "1,300", table="t2")]
        again = decision("d2", {"basis": fact("restated")}, table="t2")
        value = self.ask(cells, [decision(), again])
        self.assertEqual([(r["basis"], r["why_not"]) for r in value["delta"]["annual_records"]],
                         [("restated", ["TWO_BASES_ONE_KEY"]), ("original", ["TWO_BASES_ONE_KEY"])])
        record = self.one(self.ask(cells[1:], [decision(), again]))
        self.assertTrue(record["eligible"] and record["row"]["locator"].endswith("restated basis"))

    def test_rival_values_are_held_and_equal_ones_go_once(self):
        value = self.ask([cell("a"), cell("b", "1,251", table="t2")], code=2)
        self.assertEqual(self.why(value), {"a": ["VALUE_RIVALS"], "b": ["VALUE_RIVALS"]})
        value = self.ask([cell("a", review={}), cell("b", "1,250.0", table="t2"), cell("c", table="t3")])
        self.assertEqual({r["id"]: r["why_not"] for r in value["delta"]["annual_records"]},
                         {"a": ["NOT_ACCEPTED"], "b": [], "c": ["REPEATS_ANOTHER_CELL"]})
        self.assertEqual([r["same_as"] for r in value["delta"]["annual_records"]], [None, None, "b"])

    def test_the_input_order_does_not_choose_the_source(self):
        cells = [cell("a", page="4"), cell("b", page="9", table="t2"), cell("c", measure="m2")]
        one, two = self.ask(cells)["delta"], self.ask(cells[::-1])["delta"]
        self.assertEqual(one, two)
        self.assertEqual([r["id"] for r in one["annual_records"] if r["eligible"]], ["a", "c"])

    def test_publish_previews_the_batch(self):
        batch, live = self.folder / "batch.jsonl", self.folder / "live.json"
        value = self.ask([cell(), cell("c2", "(3)", "m2"), cell("c3", "n/a", "m3"), cell("c4", "", "m4")], batch=batch)
        self.assertEqual(value["delta"]["batch"]["rows"], 2)
        live.write_text('{"release": "made-up", "rows": []}', "utf-8")
        code, seen = self.call("publish", "preview", "--batch", batch, "--live", live)
        self.assertEqual((code, seen["delta"]["counts"]["new"], seen["delta"]["counts"]["refused"]), (0, 2, 0))
        self.assertEqual(seen["delta"]["based_on"]["batch_sha256"], value["delta"]["batch"]["sha256"])
        self.ask([cell(), cell("c2", "(3)", "m2"), cell("c3", "n/a", "m3"), cell("c4", "", "m4")], batch=batch)
        before = batch.read_bytes()
        self.assertEqual(self.ask([cell()], batch=batch, code=1)["reason_codes"], ["OUTPUT_EXISTS"])
        self.assertEqual(batch.read_bytes(), before)

    def test_order_does_not_matter_and_facets_travel(self):
        cells = [cell(f"c{n}", measure=f"m{n}", facets={"source_run": "unknown"}) for n in range(4)]
        cells[3] |= {"stated": {"scope": "parent"}, "table": "t2"}
        decisions = [decision(), decision("d2", {"scope": fact("parent")}, table="t9")]
        one, two = self.ask(cells, decisions)["delta"], self.ask(cells[::-1], decisions[::-1])["delta"]
        self.assertEqual(one, two)
        self.assertEqual(one["held"][0]["facets"], {"source_run": "unknown"})

    def test_input_that_cannot_be_trusted_is_refused(self):
        def broken(change):
            body = copy.deepcopy({"measures": MEASURES, "decisions": [decision()], "cells": [cell()]})
            change(body)
            return json.dumps(body)

        d, c = (lambda b: b["decisions"][0]), (lambda b: b["cells"][0])
        for change in (lambda b: b.update(extra=1), lambda b: b["cells"].append(cell()), lambda b: c(b).update(text=5),
                       lambda b: c(b).update(document="*"), lambda b: c(b).update(stated={"colour": "x"}),
                       lambda b: c(b).update(value="1"), lambda b: d(b).update(table="*"), lambda b: d(b).update(cells=["c9"]),
                       lambda b: d(b).update(cells=["c1"], table="t1"), lambda b: d(b).update(state="maybe"),
                       lambda b: d(b)["facts"]["units"].update(scale=True), lambda b: d(b)["facts"]["units"].update(scale=0),
                       lambda b: d(b)["facts"]["licence"].update(reuse="yes"), lambda b: d(b)["facts"]["scope"].update(note="x"),
                       lambda b: d(b)["facts"]["notation"].update(marks={"0": "missing"}),
                       lambda b: d(b)["facts"]["notation"].update(marks={"\u22125": "zero"}),
                       lambda b: d(b)["facts"]["notation"].update(marks={"(5)": "zero"}),
                       lambda b: d(b)["facts"]["period"].update(at_date=False),
                       lambda b: d(b)["facts"]["notation"].update(marks={"-": "nil"})):
            self.assertEqual(self.ask([], raw=broken(change), code=1)["reason_codes"], ["INPUT_INVALID"])
        for raw in ("{", '{"measures": {}, "measures": {}}', broken(lambda b: d(b)["facts"]["units"].update(scale=1.5))):
            self.assertEqual(self.ask([], raw=raw, code=1)["reason_codes"], ["INPUT_UNREADABLE"])
        self.assertEqual(self.ask([], code=2)["reason_codes"], ["NO_CELLS"])


class Examples(unittest.TestCase):
    def test_the_small_example_reads_as_documented(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["normalize", "records", "--input", str(ROOT / "examples/normalize/input.json"), "--json"])
        counts = json.loads(out.getvalue())["delta"]["counts"]
        self.assertEqual([counts[k] for k in ("cells", "raw", "held", "qualified", "eligible")], [10, 0, 3, 7, 6])

    def test_synthetic_reports_against_their_known_truth(self):
        spec = importlib.util.spec_from_file_location("synthetic", ROOT / "examples/normalize/synthetic.py")
        synthetic = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(synthetic)
        for seed in (1, 2, 3):
            body, truth = synthetic.bundle(seed)
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "in.json"
                path.write_text(json.dumps(body), "utf-8")
                body = normalize.load(path)[1]
            delta, rows = normalize.normalize(body)
            self.assertFalse([row for row in rows if publish.check(row, reviewed=True)[1]])
            self.assertEqual(len({publish.key(row) for row in rows}), len(rows))
            got = synthetic.measure(delta, truth, len(body["decisions"]))
            self.assertEqual((got["cells"], got["raw"] + got["held"] + got["qualified"]), (1724, 1724))
            for name, count in got["faults"].items():       # everything but the fault no file gives away
                self.assertEqual(count["not_accepted"], 0 if name == "silent_unit" else count["planted"], name)
            self.assertEqual(got["qualified"] - got["accepted_right"], got["faults"]["silent_unit"]["planted"])


if __name__ == "__main__":
    unittest.main()
