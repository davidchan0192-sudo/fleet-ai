"""Turn a published table into one standard shape, or say why not. Read-only.

validate --mapping FILE --input FILE   check every value of a CSV file against a mapping

The mapping is a JSON file that says how to read one source:

  name, version   what this mapping is called, and its own version
  source          title, url, licence, attribution, sha256 (of the exact input file)
  identity        column, pattern (the whole id must match), ignore (characters to drop, optional)
  period          kind "date" with column and format, such as "%d/%m/%Y"
                  kind "label" with column and pattern, for periods that are not dates
                  either kind may have fixed and stated_in instead, when no column holds it
  values[]        measure, column, numbers, not_published [marks] (optional), and unit
                  numbers is "1,234.5" or "1.234,5": how this column writes them
                  unit is one of
                    {fixed, scale, stated_in}
                    {column, known {text in the source: {unit, scale}}}

Every value cell ends up in exactly one list: "values", with its citation, or "refused", with
its citation, its reasons and its whole row. The text as published is always kept; "value" is that number times the scale,
exact. Nothing is guessed. A column has one role: only a unit column may serve several measures.
A blank or a "not published" mark never becomes zero, a label never
becomes dates, and when two rows give the same identity, period and measure, both are refused.

If the file is not the one the mapping was made for, or a column is missing or named twice,
no value is read. "usable" means at least one value was accepted: check "refused" too.
"""
import csv
import io
import json
import re
from collections import Counter
from datetime import date, datetime
from decimal import Context, Decimal
from pathlib import Path

from fleet_ai import contract

SOURCE = ("title", "url", "licence", "attribution", "sha256")
NUMBER = re.compile(r"-?(0|[1-9][0-9]*|[1-9][0-9]{0,2}(,[0-9]{3})+)(\.[0-9]+)?")
# How the source writes numbers, and what turns that into the first way.
STYLES = {"1,234.5": {}, "1.234,5": str.maketrans(",.", ".,")}


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="validate")
    check = actions.add_parser("validate", help="check every value of a file", allow_abbrev=False)
    check.add_argument("--mapping", metavar="FILE", required=True, help="how to read it, as JSON")
    check.add_argument("--input", metavar="FILE", required=True, help="the source table, as CSV")


def run(args):
    mapping_raw, mapping = load_mapping(args.mapping)
    try:
        raw = Path(args.input).read_bytes()
    except OSError as problem:
        raise contract.InputError("INPUT_UNREADABLE", f"input: {problem}") from None
    source = mapping["source"]
    base = {"mapping": {"name": mapping["name"], "version": mapping["version"],
                        "sha256": contract.digest(mapping_raw)}}

    def answer(status, reasons, action, delta):
        both = contract.digest([contract.digest(mapping_raw), contract.digest(raw)])
        return contract.receipt("adapter-validate", both, status, reason_codes=reasons,
                                next_action=action, delta={**base, **delta},
                                evidence_refs=[f"{source['url']} sha256:{source['sha256']}"])

    if contract.digest(raw) != source["sha256"]:
        return answer("blocked", ["SOURCE_CHANGED"], "this is not the file the mapping was made "
                      "for: check its columns, period and units, then update the mapping",
                      {"input_sha256": contract.digest(raw)})
    header, rows, blank = table(raw)
    named = Counter(header)
    wanted = columns(mapping)
    wrong = {"COLUMN_MISSING": [c for c in wanted if not named[c]],
             "COLUMN_REPEATED": [c for c in wanted if named[c] > 1]}
    if any(wrong.values()):
        return answer("blocked", [code for code, found in wrong.items() if found],
                      "make the mapping name columns that stand once in the file",
                      {code.lower(): found for code, found in wrong.items()})

    values, refused = judge(mapping, header, rows)
    reasons = Counter(reason for cell in refused for reason in cell["reasons"])
    delta = {"rows": len(rows), "blank_lines": blank, "cells": len(values) + len(refused),
             "accepted": len(values), "refused_count": len(refused),
             "refused_by_reason": dict(sorted(reasons.items())),
             "columns_not_used": [c for c in header if c not in wanted],
             "values": values, "refused": refused}
    if not values:
        return answer("blocked", list(reasons) or ["NO_ROWS"], "no value can be used: see why each "
                      "was refused", delta)
    return answer("usable", list(reasons), f"{len(refused)} of {delta['cells']} values were refused: "
                  "read their reasons before using the rest" if refused else "", delta)


def table(raw):
    """The header, then (record number, first line, cells) for every row, and the blank lines."""
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        rows, blank, line = [], 0, 1
        for cells in reader:
            if cells:
                rows.append((len(rows), line, cells))
            else:
                blank += 1
            line = reader.line_num + 1
    except (UnicodeDecodeError, csv.Error) as problem:
        raise contract.InputError("INPUT_UNREADABLE", f"input: {problem}") from None
    if not rows:
        raise contract.InputError("INPUT_UNREADABLE", "input: the file is empty")
    return rows[0][2], rows[1:], blank


def judge(mapping, header, rows):
    at = {name: place for place, name in enumerate(header)}
    by_number = {number: row for number, _, row in rows}
    cells, keys = [], Counter()
    for number, line, row in rows:
        fits = len(row) == len(header)
        get = (lambda name, row=row: row[at[name]]) if fits else None
        who, period, reasons = None, None, ["ROW_SHAPE"]
        if fits:
            who, why_id = identity(mapping["identity"], get)
            period, why_period = when(mapping["period"], get)
            reasons = [r for r in (why_id, why_period) if r]
        for spec in mapping["values"]:
            own, unit, scale, amount = list(reasons), None, None, None
            if fits:
                unit, scale, why_unit = measured(spec["unit"], get)
                amount, why_value = number_in(get(spec["column"]), spec)
                own += [r for r in (why_unit, why_value) if r]
            key = (who, json.dumps(period), spec["measure"]) if who and period else None
            keys[key] += 1
            cells.append((key, own, {
                "identity": who, "period": period, "measure": spec["measure"],
                "value": None if own else plain(amount, scale), "unit": unit, "scale": scale,
                "as_published": get(spec["column"]) if fits else None,
                "citation": {**mapping["source"], "row": number, "line": line,
                             "column": spec["column"]}}))
    values, refused = [], []
    for key, reasons, cell in cells:
        if key and keys[key] > 1:
            reasons = [*reasons, "KEY_REPEATED"]
        if reasons:
            del cell["value"]
            refused.append({**cell, "reasons": sorted(reasons),
                            "row_as_published": by_number[cell["citation"]["row"]]})
        else:
            values.append(cell)
    return values, refused


def identity(spec, get):
    text = get(spec["column"]).strip()
    for character in spec.get("ignore", ""):
        text = text.replace(character, "")
    if not text:
        return None, "IDENTITY_MISSING"
    return (text, None) if re.fullmatch(spec["pattern"], text) else (None, "IDENTITY_UNCLEAR")


def when(spec, get):
    if "fixed" in spec:
        return {"kind": spec["kind"], "value": spec["fixed"]}, None
    text = get(spec["column"]).strip()
    if not text:
        return None, "PERIOD_MISSING"
    if spec["kind"] == "date":
        try:
            found = datetime.strptime(text, spec["format"]) if text.isascii() else None
        except ValueError:
            found = None
        # Without separators, 1122030 could be 1 December or 11 February: it must be in full.
        if found and re.search("%.%", spec["format"]) and found.strftime(spec["format"]) != text:
            found = None
        text = found.date().isoformat() if found else ""
    elif not re.fullmatch(spec["pattern"], text):
        text = ""
    return ({"kind": spec["kind"], "value": text}, None) if text else (None, "PERIOD_UNCLEAR")


def measured(spec, get):
    if "fixed" in spec:
        return spec["fixed"], spec["scale"], None
    text = get(spec["column"]).strip()
    if text in spec["known"]:
        return spec["known"][text]["unit"], spec["known"][text]["scale"], None
    return None, None, "UNIT_UNCLEAR" if text else "UNIT_MISSING"


def number_in(text, spec):
    text = text.strip()
    if text in spec.get("not_published", ()):
        return None, "VALUE_NOT_PUBLISHED"
    if not text:
        return None, "VALUE_MISSING"
    text = text.translate(STYLES[spec["numbers"]])
    return (text.replace(",", ""), None) if NUMBER.fullmatch(text) else (None, "VALUE_UNCLEAR")


def plain(text, scale):
    """The exact product as plain digits: no rounding and no exponent, whatever the length."""
    number = Decimal(text)
    exact = Context(prec=len(text) + len(str(scale)) + 1).multiply(number, Decimal(scale))
    digits = format(exact if exact else abs(exact), "f")
    return digits.rstrip("0").rstrip(".") if "." in digits else digits


def columns(mapping):
    found = [mapping["identity"]["column"], mapping["period"].get("column")]
    for spec in mapping["values"]:
        found += [spec["column"], spec["unit"].get("column")]
    return [name for name in dict.fromkeys(found) if name is not None]


# The mapping is checked in full before any value is read.

def bad(message):
    raise contract.InputError("MAPPING_INVALID", f"mapping: {message}")


def load_mapping(path):
    def once(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            bad("a key stands twice in one object")
        return dict(pairs)

    try:
        raw = Path(path).read_bytes()
        mapping = json.loads(raw, object_pairs_hook=once)
    except contract.InputError:
        raise
    except (OSError, ValueError) as problem:
        raise contract.InputError("MAPPING_UNREADABLE", f"mapping: {problem}") from None
    shape("the mapping", mapping, {"name", "version", "source", "identity", "period", "values"})
    texts("the mapping", mapping, "name", "version")
    source = shape("source", mapping["source"], set(SOURCE))
    texts("source", source, *SOURCE)
    if not re.fullmatch(r"[0-9a-f]{64}", source["sha256"]):
        bad("source sha256 must be a lower-case sha256 of the input file")
    if not re.fullmatch(r"https?://[^\s/]+\S*", source["url"]):
        bad("source url must be a web address")
    check_identity(mapping["identity"])
    check_period(mapping["period"])
    if not isinstance(mapping["values"], list) or not mapping["values"]:
        bad("values must be a list with at least one measure")
    for spec in mapping["values"]:
        check_value(spec)
    if len({spec["measure"] for spec in mapping["values"]}) != len(mapping["values"]):
        bad("each measure stands once in values")
    alone = [mapping["identity"]["column"], mapping["period"].get("column"),
             *(spec["column"] for spec in mapping["values"])]
    units = {spec["unit"].get("column") for spec in mapping["values"]}
    for name, times in Counter(name for name in alone if name is not None).items():
        if times > 1 or name in units:
            bad(f"column {name!r} has two roles; a column has one")
    return raw, mapping


def shape(name, value, needs, may=frozenset()):
    if not isinstance(value, dict):
        bad(f"{name} must be an object")
    if needs - set(value):
        bad(f"{name} needs {', '.join(sorted(needs - set(value)))}")
    if set(value) - needs - may:
        bad(f"{name} has an unknown key: {', '.join(sorted(set(value) - needs - may))}")
    return value


def texts(name, value, *keys):
    for key in keys:
        if not (isinstance(value[key], str) and value[key].strip()):
            bad(f"{name}: {key} must be text")


def pattern(name, value):
    texts(name, value, "pattern")
    try:
        re.compile(value["pattern"])
    except (re.error, OverflowError, RecursionError) as problem:
        bad(f"{name}: pattern: {problem}")


def check_identity(spec):
    shape("identity", spec, {"column", "pattern"}, {"ignore"})
    texts("identity", spec, "column")
    pattern("identity", spec)
    if not isinstance(spec.get("ignore", ""), str) or re.search(r"\w", spec.get("ignore", "")):
        bad("identity: ignore may hold spaces and punctuation only")


def check_period(spec):
    if not isinstance(spec, dict) or spec.get("kind") not in ("date", "label"):
        bad("period kind must be date or label")
    rule = "format" if spec["kind"] == "date" else "pattern"
    if "fixed" in spec:
        shape("period", spec, {"kind", "fixed", "stated_in"})
        texts("period", spec, "fixed", "stated_in")
        if spec["kind"] == "date":
            try:
                real = date.fromisoformat(spec["fixed"]).isoformat() == spec["fixed"]
            except ValueError:
                real = False
            if not real:
                bad("period: a fixed date is written like 2030-06-30")
        return
    shape("period", spec, {"kind", "column", rule})
    texts("period", spec, "column", rule)
    if rule == "pattern":
        pattern("period", spec)
    elif sorted(re.findall(r"%(.?)", spec["format"])) not in (["Y", "d", "m"], ["B", "Y", "d"],
                                                              ["Y", "b", "d"]):
        bad("period: format needs %d, %Y and one of %m, %b or %B, once each")
    elif re.search("[0-9]", spec["format"]):
        bad("period: format may not hold a digit, which could be read as part of the date")


def check_value(spec):
    shape("a value", spec, {"measure", "column", "numbers", "unit"}, {"not_published"})
    texts("a value", spec, "measure", "column", "numbers")
    name, marks, unit = spec["measure"], spec.get("not_published", []), spec["unit"]
    if not isinstance(marks, list) or not all(isinstance(m, str) and m.strip() == m and m
                                              for m in marks):
        bad(f"{name}: not_published must be a list of marks")
    if spec["numbers"] not in STYLES:
        bad(f"{name}: numbers must be one of {', '.join(map(repr, STYLES))}")
    if any(NUMBER.fullmatch(mark.translate(way)) for mark in marks for way in STYLES.values()):
        bad(f"{name}: a not_published mark cannot be a number")
    if isinstance(unit, dict) and "fixed" in unit:
        shape(f"{name}: unit", unit, {"fixed", "scale", "stated_in"})
        texts(f"{name}: unit", unit, "fixed", "stated_in")
        scales = [unit["scale"]]
    else:
        shape(f"{name}: unit", unit, {"column", "known"})
        texts(f"{name}: unit", unit, "column")
        if not isinstance(unit["known"], dict) or not unit["known"]:
            bad(f"{name}: known units must be an object")
        for text, known in unit["known"].items():
            if not text or text != text.strip():
                bad(f"{name}: a known unit is the text in the source, without outer spaces")
            shape(f"{name}: unit {text}", known, {"unit", "scale"})
            texts(f"{name}: unit {text}", known, "unit")
        scales = [known["scale"] for known in unit["known"].values()]
    if not all(type(scale) is int and scale > 0 for scale in scales):
        bad(f"{name}: scale must be a whole number above zero")
