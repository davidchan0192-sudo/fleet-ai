"""A made-up set of annual reports with known answers, to measure "normalize". Nothing here is real.

python synthetic.py [SEED]    print the measured counts for one seed
bundle(seed)                  (input for normalize, truth by cell id)

Each cell has a true record and, where a fault was planted, the name of that fault. "silent_unit" is a
fault nothing in the file gives away: no tool that only reads the file can catch it.
"""
import hashlib
import json
import random
import sys
from collections import Counter
from pathlib import Path

CELLS = 1724
BASES = {"revenue": "currency", "expenses": "currency", "net_result": "currency", "total_assets": "currency",
         "total_debt": "currency", "staff": "count", "vacancy_rate": "percent"}
PRINTED = {"count": ("number", 1), "percent": ("per cent", 1)}
YEARS = {"2030": ("2029-07-01", "2030-06-30"), "2029": ("2028-07-01", "2029-06-30")}
# Which report carries which planted fault; reports 0, 4 and 13 carry none for the whole file or a table.
WILDCARD, PROPOSED, REVISED, REFUSED, MILLIONS = 5, 6, 7, 8, 9
CONFLICT, UNPROVEN, NO_ROW_UNIT, SILENT = 10, 11, 12, 13
TABLED = 2                              # here the unit of table t1 was decided for that table, and wrongly
UNMAPPED = 3                            # here the lines printed in millions have a measure nobody listed
IN_MILLIONS = {MILLIONS: 15, TABLED: 10, UNMAPPED: 10}   # so many lines of t1, two cells each, print "$ million"


def fact(value, page="page 2", **more):
    return {"value": value, "evidence": f"made-up {page}", **more}


def printed(number):
    text = f"{abs(number):,}"
    return f"({text})" if number < 0 else text


def bundle(seed=1):
    pick, cells, decisions, measures, truth = random.Random(seed), [], [], {}, {}
    for n in range(14):
        report, sha = f"report-{n:02}", hashlib.sha256(f"made-up {seed} {n}".encode()).hexdigest()
        decide = lambda name, facts, state="approved", **where: decisions.append(
            {"id": f"d{n:02}-{name}", "document": sha, "state": state, "facts": facts, **where})
        rights = fact("*") if n == WILDCARD else fact("All rights reserved", reuse="refused") if n == REFUSED \
            else fact("CC BY 4.0", reuse="granted")
        whole = {"source_url": fact(f"https://reports.example/{n}.pdf"), "issuer": fact(f"Example Agency {n}"),
                 "licence": rights, "edition": fact("first release"), "entity": fact(f"agency-{n:02}"),
                 "scope": fact("consolidated"), "basis": fact("original"), "currency": fact("AUD"),
                 "units": fact("$'000", unit="currency", scale=1000),
                 "notation": fact("1,234.5", brackets="negative", marks={"\u2013": "zero", "n/a": "not published"})}
        if n == REVISED:        # the decisions were made for the first file; the cells come from a revised one
            old = hashlib.sha256(f"made-up {seed} {n} first".encode()).hexdigest()
            decisions.append({"id": f"d{n:02}-whole", "document": old, "report": report, "state": "approved", "facts": whole})
        else:
            decide("whole", whole, "proposed" if n == PROPOSED else "approved")
            for year, (start, end) in YEARS.items():
                decide(f"period-{year}", {"period": fact(year, start=start, end=end)}, column=year)
        if n == CONFLICT:
            decide("scope-a", {"scope": fact("parent")}, table="t1")
            decide("scope-b", {"scope": fact("consolidated")}, table="t1")
        if n == UNPROVEN:
            decide("scope-c", {"scope": {"value": "parent", "evidence": " "}}, table="t1")
        if n == TABLED:
            decide("units-t1", {"units": whole["units"]}, table="t1")
        restated = n % 3 == 0
        if restated and n != PROPOSED:
            decide("restated", {"basis": fact("restated", "page 9")}, column="2029")
        size = CELLS // 14 + (n < CELLS % 14)
        rows = {"count": [], "percent": []}
        for i in range(size):
            table, line, year = f"t{i // 40}", i % 40 // 2, ("2030", "2029")[i % 2]
            base = list(BASES)[line % 7]
            name, unit, measure = f"c{n:02}-{i:03}", BASES[base], f"{base}_{i // 40}{line:02}"
            number = pick.randrange(1, 40) if unit == "percent" else pick.randrange(1, 900_000)
            if base == "net_result" and pick.random() < .4:
                number = -number
            text, value, fault, stated = printed(number), number, None, {}
            roll = pick.random()
            if roll < .02:
                text, value = pick.choice(["0", "\u2013"]), 0
            elif roll < .04:
                text, value = "n/a", None
            elif roll < .05:
                text, fault = "", "blank"
            elif roll < .06:
                text, fault = text + "*", "footnote"
            scale = 1000 if unit == "currency" else 1
            if table == "t1" and line < IN_MILLIONS.get(n, 0):
                stated, scale, unit, fault = {"units": "$ million"}, 10 ** 6, "currency", "unit_mismatch"
                measure = f"stage_value_{line:02}"
                if n == UNMAPPED:
                    measure, fault = f"unlisted_{line:02}", "unmapped_measure"
            elif unit != "currency":
                rows[unit].append(name)
                if n == NO_ROW_UNIT:
                    fault = fault or "row_unit"
                else:
                    stated = {"units": PRINTED[unit][0]}
            elif n in (TABLED, UNMAPPED) and table == "t1" and line < 15 and value and not fault:
                scale, fault = 10 ** 6, "silent_neighbour"      # in millions too, but only the lines above say so
            elif n == SILENT and i < 6 and value and not fault:
                scale, fault = 10 ** 6, "silent_unit"
            cell = {"id": name, "document": sha, "report": report, "page": str(4 + i // 40), "table": table,
                    "row": measure, "column": year, "measure": measure, "text": text, "stated": stated,
                    "review": {"status": "accepted", "ref": f"made-up-review-{n}"} if pick.random() < .9 else {}}
            if n == 1 and i % 20 == 7:
                cell["exceptions"], fault = {"period": "a note says this line covers nine months"}, "exception"
            whole_file = {WILDCARD: "licence_wildcard", PROPOSED: "not_approved", REVISED: "other_edition"}
            in_table = {CONFLICT: "scope_conflict", UNPROVEN: "scope_unproven"} if table == "t1" else {}
            if fault != "unmapped_measure":
                measures[measure] = unit
            truth[name] = {"fault": whole_file.get(n) or in_table.get(n) or fault, "entity": f"agency-{n:02}",
                           "value": None if value is None else str(value * scale), "unit": unit,
                           "currency": "AUD" if unit == "currency" else None, "scope": "consolidated",
                           "basis": "restated" if restated and year == "2029" else "original",
                           "period": list(YEARS[year]), "text": text}
            cells.append(cell)
        for unit, ids in rows.items():
            if n not in (NO_ROW_UNIT, REVISED):
                word, scale = PRINTED[unit]
                decide(f"rows-{unit}", {"units": fact(word, unit=unit, scale=scale)}, cells=ids)
    return {"note": "synthetic, made-up data", "measures": measures, "decisions": decisions, "cells": cells}, truth


def right(one, truth):
    """The record says exactly what the generator knows."""
    row = one["row"]
    return (row["value"], row["unit"], row["currency"], row["scope"], one["basis"], one["original"]["text"],
            row["entity"], [row["period_start"], row["period_end"]]) == tuple(
        truth[k] for k in ("value", "unit", "currency", "scope", "basis", "text", "entity", "period"))


def measure(delta, truth, decisions):
    """Counts against the known truth. "held" here means not qualified, so raw cells are in it."""
    kept, held = delta["annual_records"], delta["held"]
    good = sum(right(one, truth[one["id"]]) for one in kept)
    needed = sum(truth[one["id"]]["fault"] is not None for one in held)
    planted = Counter(t["fault"] for t in truth.values() if t["fault"])
    caught = Counter(truth[one["id"]]["fault"] for one in held)
    return {**delta["counts"], "decisions_recorded": decisions,
            "accepted_right": good, "accepted_precision": f"{good}/{len(kept)}",
            "held_with_a_planted_fault": needed, "held_precision": f"{needed}/{len(held)}",
            "faults": {k: {"planted": planted[k], "not_accepted": caught[k]} for k in sorted(planted)},
            "zero_kept_as_zero": sum(one["kind"] == "zero" for one in kept),
            "negative": sum(one["kind"] == "negative" for one in kept),
            "missing_with_a_reason": sum(one["row"]["value"] is None for one in kept)}


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from fleet_ai.commands import normalize
    import tempfile
    body, known = bundle(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "input.json"
        path.write_text(json.dumps(body), "utf-8")
        checked = normalize.load(path)[1]
    print(json.dumps(measure(normalize.normalize(checked)[0], known, len(body["decisions"])), indent=1))
