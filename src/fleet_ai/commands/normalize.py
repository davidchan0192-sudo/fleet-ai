"""Settle a table's shared facts once and hand each cell only the ones that are supported.

records --input FILE                give every cell its facts, or say which fact is unknown and why
records --input FILE --batch NEW    also write the eligible rows, one per line, for "publish preview"

Nothing is written but that one new file. The input is a JSON file:

  measures     {measure: unit it must have}, such as {"revenue": "currency", "staff": "count"}
  decisions[]  id, document (edition sha256), report, state "approved" or "proposed", facts,
               and what it speaks for: the document; or table, column, or both; or cells [ids]
  cells[]      id, document, report, page, table, row, column, measure, text (exactly as printed),
               stated {fact: text the source prints for this cell}, exceptions {fact or "value": why},
               review {status, ref}, facets {anything to carry along}

A fact is {value, evidence} and, for some, more:

  source_url  issuer  edition  entity  scope    text
  licence     one exact licence this command knows, such as "CC BY 4.0"; may add reuse "granted" or
              "refused"; without it reuse is unknown, never assumed
  basis       "original" or "restated"
  currency    three capital letters; needed only when the unit is "currency"
  units       value as printed ("$'000"), unit ("currency", "count" or "percent"), scale (1000)
  period      value as printed, end and start as 2030-06-30; or at_date true for a balance on one day,
              whose printed value then names that day ("At 30 June 2030")
  notation    "1,234.5" or "1.234,5"; may add brackets "negative" and marks {"-": "zero"}

The narrowest approved decision wins: cells, then table with column, then table or column, then
document. Equals that disagree are a conflict and hold the cell. So does a decision without evidence,
a wildcard, a licence or unit this command does not know, a stated text that differs, or an exception.
Where one cell prints something else, the silent cells of its table wait too. Only a decision naming
the cell answers an exception or that doubt. Blank, dash and zero are never taken for one another.

state      raw: nothing approved speaks for it. held: a fact is unknown. qualified: all are supported.
eligible   separate: may this qualified record go to the publisher? It also needs an accepted review,
           a licence that grants reuse, a number, a year-long period or one day, and no rival for its key.
"""
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from fleet_ai import contract
from fleet_ai.commands import adapter, publish
from fleet_ai.commands.evidence import HASH, filled, proven

SCHEMA = "annual-record/1"
FACTS = {"source_url": set(), "issuer": set(), "edition": set(), "entity": set(), "scope": set(),
         "licence": {"reuse"}, "basis": set(), "units": {"unit", "scale"}, "currency": set(),
         "period": {"start", "end", "at_date"}, "notation": {"brackets", "marks"}}
CELL = {"id", "document", "report", "page", "table", "row", "column", "measure", "text", "stated",
        "exceptions", "review", "facets"}
DECISION = {"id", "document", "report", "state", "facts", "table", "column", "cells"}
MEANINGS = ("zero", "missing", "not published", "not applicable")
RANK = {"document": 0, "table": 1, "column": 1, "table and column": 2, "cells": 3}
UNITS = ("currency", "count", "percent")
PLACEHOLDERS = {"any", "all", "various", "unknown", "none", "n/a", "tbc", "tbd"}
# Licences and printed units are known or they are held. A new one is added here, never guessed.
RESERVED = "All rights reserved"
LICENCE = re.compile(r"CC[ -]BY(-(SA|NC|ND|NC-SA|NC-ND))?[ -](1\.0|2\.0|2\.5|3\.0|4\.0)([ -]([A-Z]{2}|IGO|International))?"
                     r"|CC0[ -]1\.0|OGL-UK-[123]\.0|Open Government Licence v[123]\.0"
                     r"|ODbL-1\.0|ODC-By-1\.0|PDDL-1\.0|" + RESERVED)
WORDS = {1000: r"['\u2018\u2019]?000(['\u2019]?s)?|thousands?", 10 ** 6: r"['\u2018\u2019]?000[, ]000(['\u2019]?s)?|millions?",
         10 ** 9: "billions?", 10 ** 12: "trillions?"}
LETTERS = {1000: "k", 10 ** 6: "mn?", 10 ** 9: "bn?"}      # only straight after a currency: "m" alone may be metres
# The currencies a sign can stand for. A plain $ stays open between the dollars, and is never anything else.
DOLLARS = "USD AUD NZD CAD HKD SGD TWD FJD BND BBD BMD BSD BZD GYD JMD KYD LRD NAD SBD SRD TTD XCD"
SIGNS = {"US$": "USD", "A$": "AUD", "AU$": "AUD", "NZ$": "NZD", "C$": "CAD", "HK$": "HKD", "S$": "SGD",
         "$": DOLLARS, "\u20ac": "EUR", "\u00a3": "GBP FKP GIP SHP", "\u00a5": "JPY CNY"}
MONEY = re.compile("(" + "|".join(map(re.escape, SIGNS)) + r"|[A-Z]{3})\s?(.*)")
NAMES = {"currency": "", "count": r"(number|count|no\.|#)", "percent": r"(%|per ?cent|percentage)"}
PLAIN = "|".join(filter(None, NAMES.values()))
# The period text of a balance: one written-out day, on its own or after one of these openings.
ONE_DAY = re.compile(r"(?:(?:(?:balance|position) )?(?:as at|as of|at)|on)? ?(.+)", re.I)
DAYS = ("%Y-%m-%d", "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%d/%m/%Y", "%m/%d/%Y")
# Row and column labels are free text, so there it is only a list of words. "Year end" is a day.
DURATION = re.compile(r"\b((years?|periods?)(?![- ]end\b)|yearly|annual(ly)?|half|quarters?|quarterly|months?|monthly|mths?|mos?|weeks?|weekly"
                      r"|days?|daily|fiscal|fye|fy ?\d+|ytd|ttm|ltm|during|average|ended|ending|[hq][1-4]|[1-4][hq]\d*|\d+ ?m)\b"
                      r"|\b(19|20)\d\d ?([-/\u2010-\u2015]|to) ?\d\d(\d\d)?\b(?![-/])"
                      r"|\b(19|20)\d\d\b.*\b(19|20)\d\d\b", re.I)
# More of them, tried on the label in small letters with single spaces. No rule may scan the label again from every
# word: a long label must not take long.
MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?" \
        r"|nov(?:ember)?|dec(?:ember)?)(?![a-z])\.?"
NOT_A_NAME = "(?! ?[a-z&]|['\u2019]s)"                      # "May Group", "March & Sons" and "2030 prices" are no dates
YEAR = r"(?:19|20)\d\d\b"
NTH = r"\d\d?(?:st|nd|rd|th)?"
SHORT = r"\d\d?[./]\d\d?[./](?:\d\d)?\d\d\b"                # 30/06/30
DATE = rf"(?:(?:{NTH} )?{MONTH}(?: {NTH}\b)?(?:,? {YEAR}|{NOT_A_NAME})|{YEAR}{NOT_A_NAME}|{SHORT}|\d{{4}}-\d\d\b)"
DASH = "[-\u2010-\u2015]"
UNTIL = rf"(?: ?{DASH} ?| (?:to|through(?: to)?|thru|until|till) )(?:the )?"
FROM_A_LETTER = "|".join((
    # a stretch of time, or a figure that was scaled to one
    r"annuali[sz](?:ed|ing|ation)\b", r"annum\b", r"(?:se|bi|tri|quadri)mesters?\b", r"fortnight(?:s|ly)?\b", r"decades?\b",
    r"(?:bi|semi)(?:annual|month|week)(?:ly)?\b", r"(?:bi|tri|quadr|quinqu)enni(?:al|um)\b", r"half-?y(?:ea)?r(?:ly)?\b",
    r"full-?y(?:ea)?r\b", r"since\b", r"(?<!up[- ])to[- ]date\b", r"(?:rolling|trailing) (?:\d+|three|six|nine|twelve)\b",
    r"pro[- ]?rata\b", r"pro-?rated\b", r"run[- ]rate\b", r"per (?:hour|night)\b", r"act(?:ual)?/36[05]\b", r"yoy\b", r"qoq\b",
    r"(?<![a-z]\.)p\.a\b(?!\. ?[a-z])", r"(?:(?<=%)|(?<=% ))p\.?a\b",              # not "S.p.A." or "P.A. Example Ltd"
    # short forms: qtr 3, FYTD, L12M, H1FY30, FY'30, HY30
    r"(?:yrs?|yrly)\b(?![- ]end\b)", r"wk(?:s|ly)?\b", r"mthly\b", r"qt(?:rs?|r?ly)\b", r"sem [12]\b", r"[fc]?ytd\d*\b", r"[qmi]td\d*\b",
    r"[lnt]tm\d*\b", r"[lnt](?:3|6|9|12|18|24|36)m\b", r"[hq][1-4](?:[fc]y ?\d\d(?:\d\d)?|20\d\d)\b", r"fy\b(?![- ]end\b)",
    r"fy ?['\u2019]?\d+[a-z]?\b", r"[ch]y ?['\u2019]?\d\d(?:\d\d)?\b", r"\Ahy\Z", rf"calendar {YEAR}",
    # from one date to another, or one end of it where the label begins
    rf"(?=[adfjmnos]){MONTH}[ ,\d'\u2019]{{0,10}}{UNTIL}(?:{NTH} )?{MONTH}",
    rf"between (?:{NTH} )?{MONTH}[ ,\d]{{0,10}} and (?:{NTH} )?{MONTH}",
    rf"\A(?:for|from|in|to|up to|until|till|through|thru|throughout|beginning|commencing|starting) (?:the )?{DATE}"))
FROM_A_NUMBER = "|".join((
    # 52wk, 6months, 90d, 3QFY30, 9M2030, 1HY30, 30/360
    r"\d+ ?(?=[dmqwy])(?:yrs?\b(?![- ]end\b)|(?:wks?|qtrs?|years?|months?|mths?|mos?|weeks?|days?)\b)", r"(?:30|60|90|120|180|36[05])d\b",
    r"5[23]w\b", r"(?:[1-4][hq]|(?:3|6|9|12)m)(?:[fc]y ?\d\d(?:\d\d)?|20\d\d)\b", r"(?:3|6|9|12)m\d\d\b", r"[12]hy ?\d*\b",
    r"30/36[05]\b",
    # 1-30 June, 01/07/29 - 30/06/30, '29/'30
    rf"{NTH}(?:{DASH}| to ){NTH} {MONTH}{NOT_A_NAME}", SHORT + UNTIL + SHORT, rf"\d\d ?(?:/|{DASH}) ?['\u2019]\d\d\b"))
STRETCH = re.compile(rf"\b(?:(?=[a-z])(?:{FROM_A_LETTER})|(?=\d)(?:{FROM_A_NUMBER}))|\A(?>.*?\bfrom\b).*\bto\b")
MAX_LENGTH = 1000       # characters in one printed number


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="records")
    records = actions.add_parser("records", help="settle facts and build records", allow_abbrev=False)
    records.add_argument("--input", metavar="FILE", required=True, help="decisions and cells, as JSON")
    records.add_argument("--batch", metavar="NEW", help="write the eligible rows here; never overwrites")


def run(args):
    raw, body = load(args.input)
    delta, rows = normalize(body)
    lines = "".join(json.dumps(row) + "\n" for row in rows).encode()
    written = bool(args.batch and rows)
    if written:
        write(Path(args.batch), lines)
    delta["batch"] = {"rows": len(rows), "sha256": contract.digest(lines), "written": written}
    counts, reasons = delta["counts"], {u["reason"] for u in delta["unknowns"]}
    if not body["cells"]:
        reasons, step = {"NO_CELLS"}, "the input has no cells"
    elif delta["unknowns"]:
        first = delta["unknowns"][0]
        step = f"{first['cells']} cells wait for {first['fact']} ({first['reason']}): {first['next_action']}"
    else:
        step = f"preview {len(rows)} eligible rows with publish" if rows else \
            "every fact is supported, but no record is eligible: see not_eligible_because"
    if not counts["eligible"]:
        reasons |= set(delta["not_eligible_because"])
    return contract.receipt(
        "normalize-records", contract.digest([contract.digest(raw), written]),
        "usable" if counts["qualified"] else "blocked", reason_codes=reasons, next_action=step,
        evidence_refs=[f"decision:{name}" for name in delta["decisions"]], delta=delta)


def write(path, lines):
    try:
        with path.open("xb") as out:
            out.write(lines)
    except FileExistsError:
        if not path.is_file() or path.read_bytes() != lines:
            raise contract.InputError("OUTPUT_EXISTS", "the batch file exists with other content") from None
    except OSError as problem:
        raise contract.InputError("OUTPUT_UNWRITABLE", f"batch: {problem}") from None


def normalize(body):
    """(what the receipt shows, rows for the publisher). Every cell ends as raw, held or qualified."""
    decisions, spans, editions = defaultdict(list), defaultdict(set), defaultdict(set)
    for decision in body["decisions"]:
        decisions[decision["document"]].append(decision)
        editions[decision.get("report")].add(decision["document"])
    for cell in body["cells"]:
        editions[cell.get("report")].add(cell["document"])
        for where in (None, cell.get("table")):
            spans[cell["document"], where].add(cell.get("column"))
    # A fact settled for one edition of a report is only ever a hint for another edition.
    hints = {(report, name): sorted(d["id"] for sha in shas for d in decisions[sha]
                                    if d["state"] == "approved" and name in d["facts"])
             for report, shas in editions.items() if report and len(shas) > 1 for name in FACTS}
    judged = [judge(cell, decisions[cell["document"]], body["measures"], spans, hints) for cell in body["cells"]]
    hold_mixed(judged)
    records = [record(item) for item in judged if not item["unknown"]]
    hold_rivals(records)
    settle_eligibility(records)
    kept = sorted((r for r in records if r["state"] == "qualified"), key=lambda r: r["id"])
    held = sorted((shown(item) for item in judged if item["unknown"]), key=lambda h: h["id"])

    groups, used = defaultdict(list), {}
    known = {d["id"]: d for d in body["decisions"]}
    for item in judged:
        for u in item["unknown"]:
            groups[item["cell"]["document"], u["fact"], u["reason"], u["next_action"]].append(item["cell"].get("table"))
        for name, fact in item["facts"].items():
            used.setdefault(fact["from"].removeprefix("decision:"), set()).add(name)
    names = ("document", "fact", "reason", "next_action")
    unknowns = [{**dict(zip(names, group)), "cells": len(tables), "tables": sorted(set(tables) - {None})}
                for group, tables in groups.items()]
    unknowns.sort(key=lambda u: (-u["cells"], *(u[name] for name in names)))
    states = Counter(item["state"] for item in held)
    rows = [r["row"] for r in kept if r["eligible"]]
    return {
        "counts": {"cells": len(judged), "raw": states["raw"], "held": states["held"],
                   "qualified": len(kept), "eligible": len(rows), "decisions_used": len(used),
                   "facts_supplied": sum(len(item["facts"]) for item in judged),
                   "facts_unknown": sum(len(item["unknown"]) for item in judged),
                   "questions_open": len(unknowns)},
        "not_eligible_because": dict(sorted(Counter(w for r in kept for w in r["why_not"]).items())),
        "unknowns": unknowns,
        # The evidence stands here once; a record only names the decision.
        "decisions": {name: {fact: known[name]["facts"][fact]["evidence"] for fact in sorted(used[name])}
                      for name in sorted(used)},
        "annual_records": [{k: v for k, v in r.items() if k != "item"} for r in kept],
        "held": held}, rows


def judge(cell, decisions, measures, spans, hints):
    """One cell's supported facts, each with its decision, and every fact it still lacks."""
    item = {"cell": cell, "facts": {}, "unknown": [], "number": None,
            "expected": measures.get(cell["measure"])}
    if item["expected"] not in UNITS:
        item["expected"] = None
    facts, expected = item["facts"], item["expected"]
    for name in FACTS:
        if name == "currency" and (expected or facts.get("units", {}).get("unit")) != "currency":
            continue
        fact, reason, ids = resolve(cell, name, decisions)
        if reason == "MISSING" and hints.get((cell.get("report"), name)):
            reason, ids = "OTHER_EDITION_ONLY", hints[cell["report"], name][:3]
        if name == "period" and fact and fact["level"] in ("document", "table"):
            # This year and last year stand side by side, so one period cannot speak for both.
            columns = spans[cell["document"], cell.get("table") if fact["level"] == "table" else None]
            if len(columns) > 1:
                reason = "MIXED"
        if name == "period" and fact and fact.get("at_date"):
            # A decision naming the cell has seen its row and column.
            if fact["level"] != "cells" and any(names_a_stretch(cell.get(k) or "") for k in ("row", "column")):
                reason = "STATES_A_DURATION"
        if name == "units" and fact and expected and fact["unit"] != expected:
            reason = "NOT_FOR_MEASURE"
        if reason:
            unknown(item, name, reason, ids, decisions)
        else:
            facts[name] = fact
    if "units" in facts and "currency" in facts:
        signs = printed(facts["units"]["value"], "currency")[1]
        if signs and facts["currency"]["value"] not in signs.split():
            ids = sorted({facts[name]["from"].removeprefix("decision:") for name in ("units", "currency")})
            del facts["currency"]
            unknown(item, "currency", "NOT_AS_PRINTED", ids)
    if expected is None:
        unknown(item, "measure", "UNKNOWN")
    if "value" in cell["exceptions"]:
        unknown(item, "value", "BLOCKED")
    elif "notation" in facts:
        item["number"], reason = read(cell["text"], facts["notation"])
        if reason:
            unknown(item, "value", reason)
    return item


def covers(decision, cell):
    """How narrowly the decision speaks for this cell, or None."""
    if "cells" in decision:
        return "cells" if cell["id"] in decision["cells"] else None
    named = [k for k in ("table", "column") if decision.get(k) is not None]
    return (" and ".join(named) or "document") if all(decision[k] == cell.get(k) for k in named) else None


def resolve(cell, name, decisions):
    """(fact, None, its decision) or (None, reason, decisions in the way). The narrowest level decides."""
    found = defaultdict(list)
    for decision in decisions:
        level = covers(decision, cell) if decision["state"] == "approved" and name in decision["facts"] else None
        if level:
            found[RANK[level]].append((decision["id"], level, decision["facts"][name]))
    if name in cell["exceptions"] and 3 not in found:
        return None, "BLOCKED", []
    if not found:
        return None, "MISSING", []
    top = sorted(found.pop(max(found)), key=lambda one: one[0])
    ids = [one[0] for one in top]
    for _, _, fact in top:
        if reason := unsupported(name, fact):
            return None, reason, ids
    if any(meaning(fact) != meaning(top[0][2]) for _, _, fact in top):
        return None, "CONFLICT", ids
    first, level, fact = top[0]
    if name in cell["stated"] and cell["stated"][name] != fact["value"]:
        return None, "DIFFERS", ids
    wider = sorted(i for rank in found.values() for i, _, other in rank if meaning(other) != meaning(fact))
    return {**meaning(fact), "from": f"decision:{first}", "level": level,
            **({"agrees": ids[1:]} if ids[1:] else {}), **({"overrides": wider} if wider else {})}, None, ids


def meaning(fact):
    return {k: v for k, v in fact.items() if k != "evidence"}


def printed(text, unit):
    """(scale, currencies it can mean or None) for a printed unit, or None when any part is not understood."""
    signs, rest, sizes = None, text.strip(), dict(WORDS)
    if unit == "currency" and (money := MONEY.fullmatch(rest)):
        sign, rest = money.groups()
        signs = SIGNS.get(sign, sign)
        sizes = {size: "|".join(filter(None, (words, LETTERS.get(size)))) for size, words in WORDS.items()}
        if not rest:
            return 1, signs
    elif unit != "currency" and (name := re.match(NAMES[unit], rest, re.I)):
        rest = rest[name.end():].strip()
        if not rest:
            return 1, None
    if unit == "percent":
        return None
    return next(((size, signs) for size, words in sizes.items() if re.fullmatch(words, rest, re.I)), None)


def unsupported(name, fact):
    """Why an approved fact still cannot be passed on, or None."""
    value = fact.get("value")
    if filled(value) and name != "notation" and (
            "*" in value or "\uff0a" in value or value.strip().casefold() in PLACEHOLDERS):
        return "WILDCARD"
    if not proven(name, fact) or fact["evidence"].strip().casefold() in PLACEHOLDERS:
        return "UNPROVEN"
    if name == "licence":
        if not LICENCE.fullmatch(value):
            return "UNRECOGNISED"
        return "GRANT_DISAGREES" if value == RESERVED and fact.get("reuse") == "granted" else None
    if name == "basis" and value not in ("original", "restated") \
            or name == "currency" and not re.fullmatch("[A-Z]{3}", value) \
            or name == "notation" and value not in adapter.STYLES \
            or name == "units" and not (filled(fact.get("unit")) and "scale" in fact):
        return "UNPROVEN"
    if name == "units":
        if fact["unit"] not in UNITS:
            return "UNRECOGNISED"
        found = printed(value, fact["unit"])
        if not found:
            return "UNRECOGNISED"
        if found[0] != fact["scale"]:
            return "SCALE_DISAGREES"
    if name == "period":
        start, end = fact.get("start"), fact.get("end")
        if not end or not publish.day(end) or start and (not publish.day(start) or start > end or fact.get("at_date")):
            return "UNPROVEN"
        if not start and not fact.get("at_date"):
            return "LENGTH_UNKNOWN"
        if not start and one_day(value) != end:
            return "NOT_ONE_DAY"
    return None


def one_day(text):
    """The date a text names, or None when it says anything else or 6/7/2030 could be two days."""
    text, found = ONE_DAY.fullmatch(text.strip()), set()
    for way in DAYS if text and text[1].isascii() else ():
        try:
            found.add(datetime.strptime(text[1], way).date().isoformat())
        except ValueError:
            pass
    return found.pop() if len(found) == 1 else None


def names_a_stretch(label):
    """Whether a row or column label has a wording for more than one day."""
    return bool(DURATION.search(label) or STRETCH.search(" ".join(label.lower().split())))


def read(text, notation):
    """((kind, number as printed), None), or (None, why it cannot be read). A mark is never a guess."""
    text = text.strip()
    marked = notation.get("marks", {}).get(text)
    if marked:
        return (marked, "0" if marked == "zero" else None), None
    if not text:
        return None, "BLANK"
    below = text.startswith("(") and text.endswith(")")
    if below:
        if notation.get("brackets") != "negative":
            return None, "BRACKETS_UNEXPLAINED"
        text = text[1:-1].strip()
    if len(text) > MAX_LENGTH:
        return None, "TOO_LONG"
    text = text.replace("\u2212", "-").translate(adapter.STYLES[notation["value"]])
    if not adapter.NUMBER.fullmatch(text) or below and text.startswith("-"):
        return None, "UNCLEAR"
    text = "-" * below + text.replace(",", "")
    zero = not text.strip("-0.")
    return ("zero" if zero else "negative" if text.startswith("-") else "positive", text), None


STEPS = {
    "MISSING": "approve one decision giving {fact}, with its evidence",
    "OTHER_EDITION_ONLY": "confirm {fact} for this edition: {ids} speaks for another file of the same report",
    "UNPROVEN": "correct {ids}: {fact} needs a usable value and its evidence",
    "WILDCARD": "correct {ids}: name the exact {fact}; a wildcard grants nothing",
    "LICENCE_UNRECOGNISED": "correct {ids}: name one exact licence with its version, or have this one added to LICENCE",
    "GRANT_DISAGREES": "correct {ids}: all rights reserved and a granted reuse cannot both stand",
    "UNITS_UNRECOGNISED": "correct {ids}: unit is currency, count or percent, and the printed text must be a known "
                          "spelling of it; have a new spelling added to WORDS or NAMES",
    "NOT_AS_PRINTED": "correct one of {ids}: the printed unit names another currency",
    "PERIOD_LENGTH_UNKNOWN": "correct {ids}: give the start, or at_date true if this is a balance on one day",
    "NOT_ONE_DAY": "correct {ids}: with at_date the printed period must name one day, the same as end, such as "
                   "\"At 30 June 2030\"; for a stretch of time give the start instead",
    "STATES_A_DURATION": "correct {ids}: at_date is for a balance on one day, but the row or column names a stretch "
                         "of time; give the start, or decide period for this cell by name",
    "PERIOD_MIXED": "decide period for each column: {ids} covers more than one",
    "SCALE_DISAGREES": "correct {ids}: the printed unit and the scale say different things",
    "CONFLICT": "withdraw or correct one of {ids}: they disagree",
    "DIFFERS": "the source prints \"{stated}\" here, not what {ids} says: decide {fact} for these cells",
    "MIXED": "decide {fact} by naming these cells: others in the table print something else, so {ids} is not enough",
    "NOT_FOR_MEASURE": "decide {fact} for the cells of this measure: {ids} gives another kind of unit",
    "BLOCKED": "settle the exception recorded on the cell",
    "UNKNOWN": "give the measure its unit in measures: currency, count or percent",
    "BLANK": "look at the source: nothing says what a blank means there",
    "BRACKETS_UNEXPLAINED": "decide notation: nothing says that brackets mean negative",
    "UNCLEAR": "look at the source: the text is neither a number nor an explained mark",
    "TOO_LONG": f"look at the source: a printed number has at most {MAX_LENGTH} characters",
    "RIVALS": "compare the cells: they give one figure with different values"}


def unknown(item, name, reason, ids=(), decisions=()):
    cell = item["cell"]
    code = f"{name.upper()}_{reason}"
    step = STEPS.get(code, STEPS.get(reason)).format(fact=name, ids=", ".join(ids), stated=cell["stated"].get(name))
    waiting = sorted(d["id"] for d in decisions if d["state"] == "proposed" and name in d["facts"] and covers(d, cell))
    if waiting:
        step += f"; proposed and not yet approved: {', '.join(waiting)}"
    item["unknown"].append({"fact": name, "value": None, "reason": code, "next_action": step})


def hold_mixed(judged):
    """Where a cell prints something else than its table inherits, the silent cells of that table wait too.

    What is printed counts as it stands, whatever became of the cell that prints it: unmapped, wrongly
    mapped, raw, held or settled by name. Nobody has spoken for the others. For a unit, only naming a cell
    answers the doubt. For the other facts a table or column decision that agrees with the print does too:
    this year and last year may differ, and it drew that line."""
    says = defaultdict(set)
    for item in judged:
        for name, text in item["cell"]["stated"].items():
            if name == "units" or item["facts"].get(name, {"level": "cells"})["level"] == "cells":
                says[item["cell"]["document"], item["cell"].get("table"), name].add(text)
    for item in judged:
        for name, fact in list(item["facts"].items()):
            others = says.get((item["cell"]["document"], item["cell"].get("table"), name), ())
            if fact["level"] != "cells" and name not in item["cell"]["stated"] \
                    and any(contradicts(name, text, fact) for text in others):
                del item["facts"][name]
                unknown(item, name, "MIXED", [fact["from"].removeprefix("decision:")])


def contradicts(name, text, fact):
    """Only a bare "number" or "per cent" beside another kind of unit says nothing about it: that line is its own."""
    if text == fact["value"]:
        return False
    return not (name == "units" and re.fullmatch(PLAIN, text.strip(), re.I) and not printed(text, fact["unit"]))


def original(item):
    cell = item["cell"]
    return {k: cell.get(k) for k in ("text", "page", "table", "row", "column", "stated", "exceptions")}


def shown(item):
    """A cell that is not qualified, with what is known so far and what is not."""
    cell = item["cell"]
    return {"id": cell["id"], "state": "held" if item["facts"] or any(
                not u["reason"].endswith(("_MISSING", "_OTHER_EDITION_ONLY")) for u in item["unknown"]) else "raw",
            "document": cell["document"], "measure": cell["measure"], "original": original(item),
            "facts": item["facts"], "unknown": item["unknown"], "facets": cell["facets"]}


def record(item):
    cell, facts = item["cell"], item["facts"]
    kind, number = item["number"]
    units, period = facts["units"], facts["period"]
    place = [f"{k} {cell[k]}" for k in ("page", "table", "row", "column") if cell.get(k)]
    review = cell["review"]
    return {
        "schema": SCHEMA, "id": cell["id"], "state": "qualified", "eligible": False, "why_not": [], "same_as": None,
        "kind": kind,
        "row": {"entity": facts["entity"]["value"], "measure": cell["measure"], "scope": facts["scope"]["value"],
                "period_start": period.get("start") or None, "period_end": period["end"],
                "value": None if number is None else adapter.plain(number, units["scale"]),
                "unit": units["unit"], "currency": facts.get("currency", {}).get("value"),
                "source_url": facts["source_url"]["value"], "source_sha256": cell["document"],
                # The publisher has no field for the basis, so it travels where a reader will see it.
                "locator": ", ".join([*place, f"{facts['basis']['value']} basis"]),
                "licence": facts["licence"]["value"], "credit": facts["issuer"]["value"],
                "review_status": review.get("status"), "review_ref": review.get("ref")},
        "basis": facts["basis"]["value"], "edition": facts["edition"]["value"],
        "original": {**original(item), "number": number, "units": units["value"], "scale": units["scale"]},
        "facts": facts, "facets": cell["facets"], "item": item}


def hold_rivals(records):
    """Two values for one figure on one basis: nobody here can say which is right, so both are held."""
    groups = defaultdict(list)
    for one in records:
        if one["row"]["value"] is not None:
            groups[(*publish.key(one["row"]), one["basis"])].append(one)
    for group in groups.values():
        if len({figure(one) for one in group}) > 1:
            for one in group:
                unknown(one["item"], "value", "RIVALS")
                one["state"] = "held"


def figure(one):
    return publish.number(one["row"]["value"]), one["row"]["unit"], one["row"]["currency"]


def settle_eligibility(records):
    """Qualified means supported. Eligible means the publisher can take it without losing anything."""
    alike = defaultdict(list)
    for one in records:
        if one["state"] != "qualified":
            continue
        row, why = one["row"], set()
        reuse = one["facts"]["licence"].get("reuse")
        if reuse != "granted":
            why.add("REUSE_REFUSED" if reuse == "refused" else "REUSE_UNKNOWN")
        start, end = publish.day(row["period_start"] or ""), publish.day(row["period_end"])
        if start and not 364 <= (end - start).days + 1 <= 371:      # 52 or 53 weeks, or a calendar year
            why.add("NOT_A_YEAR")
        if row["value"] is None:
            why.add("NO_NUMBER")
        else:
            alike[publish.without_start(publish.key(row))].append(one)
        why |= set(publish.check(row, reviewed=True)[1]) - {"MISSING_VALUE"}
        one["why_not"] = sorted(why)
    for group in alike.values():
        if len({one["basis"] for one in group}) > 1:
            add(group, "TWO_BASES_ONE_KEY")
        if len({one["row"]["period_start"] is None for one in group}) > 1:
            add(group, "PERIOD_START_ON_ONE_SIDE_ONLY")
        first = {}
        for one in sorted(group, key=lambda one: one["id"]):        # the order of the input decides nothing
            if not one["why_not"]:
                one["same_as"] = first.get(publish.key(one["row"]))
                if one["same_as"]:
                    add([one], "REPEATS_ANOTHER_CELL")
                else:
                    first[publish.key(one["row"])] = one["id"]
    for one in records:
        one["eligible"] = one["state"] == "qualified" and not one["why_not"]


def add(group, reason):
    for one in group:
        one["why_not"] = sorted({*one["why_not"], reason})


# The input is checked in full before any fact is used.

def bad(message):
    raise contract.InputError("INPUT_INVALID", f"input: {message}")


def no_float(text):
    raise ValueError(f"{text[:20]} is not a whole number; write figures as text")


def load(path):
    try:
        raw = Path(path).read_bytes()
        body = json.loads(raw, object_pairs_hook=publish._object, parse_float=no_float, parse_constant=no_float)
    except (OSError, ValueError, RecursionError) as problem:
        raise contract.InputError("INPUT_UNREADABLE", f"input: {problem}") from None
    if not isinstance(body, dict) or set(body) - {"note"} != {"measures", "decisions", "cells"}:
        bad("it needs measures, decisions and cells, and may have a note")
    if not isinstance(body["measures"], dict) or not all(map(filled, body["measures"].values())):
        bad("measures must give each measure its unit")
    cells = index("cells", body["cells"], CELL)
    for name, cell in cells.items():
        check_cell(name, cell)
    for name, decision in index("decisions", body["decisions"], DECISION).items():
        check_decision(name, decision, cells)
    return raw, body


def index(kind, rows, keys):
    if not isinstance(rows, list):
        bad(f"{kind} must be a list")
    found = {}
    for row in rows:
        name = row.get("id") if isinstance(row, dict) else None
        if not filled(name) or name in found:
            bad(f"every row in {kind} needs its own id ({name!r})")
        if set(row) - keys:
            bad(f"{name}: unknown key {', '.join(sorted(set(row) - keys))}")
        if not isinstance(row.get("document"), str) or not HASH.fullmatch(row["document"]):
            bad(f"{name}: document must be a lower-case sha256")
        if not all(row.get(k) is None or filled(row[k]) for k in ("report", "page", "table", "row", "column")):
            bad(f"{name}: report, page, table, row and column must be text or null")
        found[name] = row
    return found


def check_cell(name, cell):
    if not isinstance(cell.get("text"), str) or not filled(cell.get("measure")):
        bad(f"{name}: a cell needs a measure and its text exactly as printed")
    for key in ("stated", "exceptions", "review", "facets"):
        if not isinstance(cell.setdefault(key, {}), dict):
            bad(f"{name}: {key} must be an object")
    if set(cell["stated"]) - set(FACTS) or set(cell["exceptions"]) - set(FACTS) - {"value"} \
            or set(cell["review"]) - {"status", "ref"}:
        bad(f"{name}: stated, exceptions or review names something unknown")
    if not all(map(filled, [*cell["stated"].values(), *cell["exceptions"].values()])):
        bad(f"{name}: stated and exceptions need text")


def check_decision(name, decision, cells):
    if decision.get("state") not in ("approved", "proposed"):
        bad(f"{name}: state must be approved or proposed")
    if "cells" in decision:
        ids = decision["cells"]
        if decision.get("table") is not None or decision.get("column") is not None:
            bad(f"{name}: name cells, or a table and column, not both")
        if not isinstance(ids, list) or not ids or not all(
                isinstance(i, str) and i in cells and cells[i]["document"] == decision["document"] for i in ids):
            bad(f"{name}: cells must list cells of its own document")
    if any("*" in (decision.get(k) or "") for k in ("table", "column")):
        bad(f"{name}: name one table or column, or leave it out; a wildcard is not a place")
    facts = decision.get("facts")
    if not isinstance(facts, dict) or not facts or set(facts) - set(FACTS):
        bad(f"{name}: facts must be an object of known facts")
    for key, fact in facts.items():
        if not isinstance(fact, dict) or set(fact) - {"value", "evidence"} - FACTS[key]:
            bad(f"{name}: {key} has an unknown part")
        marks = fact.get("marks", {})
        if "scale" in fact and not (type(fact["scale"]) is int and fact["scale"] > 0):
            bad(f"{name}: scale must be a whole number above zero")
        if fact.get("at_date", True) is not True:
            bad(f"{name}: at_date is true or left out")
        if fact.get("reuse", "granted") not in ("granted", "refused") or fact.get("brackets", "negative") != "negative":
            bad(f"{name}: reuse is granted or refused, and brackets can only be negative")
        if not isinstance(marks, dict) or not all(m in MEANINGS for m in marks.values()) or any(
                m != m.strip() or any(map(str.isnumeric, m)) for m in marks):
            bad(f"{name}: a mark is text without any digit, and means {', '.join(MEANINGS)}")
        if not all(fact.get(k) is None or isinstance(fact[k], str) for k in ("value", "evidence", "start", "end", "unit")):
            bad(f"{name}: {key} must be text")
