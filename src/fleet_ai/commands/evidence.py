"""Find the few document decisions that clear the most held cells. Read-only.

plan --document HASH   what the recorded decisions for one document clear, and what stays held
plan                   documents ranked by how many cells one full decision could clear

The store is a JSON file named by --store, or by "store" in the settings:

  cells[]      id, document (edition sha256), report, table, column,
               missing [facts], stated {fact: value}, overrides {fact: value}, reasons [other holds]
  decisions[]  id, document, table (optional), state "approved" or "proposed",
               facts {fact: {value, evidence}}

A fact is one of source_url, issuer, licence, scope, currency, units, period.
A decision without a table speaks for the whole document; one with a table speaks for that
table and wins there. Nothing is guessed: a cell clears only when an approved decision gives
every missing fact with its evidence, and nothing about the cell disagrees. An approved fact
without evidence holds the cells it touches until that decision is corrected.

"missing" must be complete: a fact that is neither missing nor stated is taken as settled.
Unknown keys and blank values are refused.
"""
import json
import re
from collections import defaultdict
from pathlib import Path

from fleet_ai import contract

FACTS = ("source_url", "issuer", "licence", "scope", "currency", "units", "period")
# Facts that can change inside one document, so a stated value elsewhere is a warning.
VARIES = ("scope", "currency", "units", "period")
HASH = re.compile(r"[0-9a-f]{64}")
KEYS = {"cells": {"id", "document", "report", "table", "column", "missing", "stated",
                  "overrides", "reasons"},
        "decisions": {"id", "document", "table", "state", "facts"}}


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="plan")
    plan = actions.add_parser("plan", help="show what document decisions clear", allow_abbrev=False)
    plan.add_argument("--document", metavar="HASH", help="sha256 of one edition")
    plan.add_argument("--store", metavar="FILE", help="cells and decisions, as JSON")
    plan.add_argument("--limit", type=int, default=20, help="documents to rank (default 20)")


def bad(message):
    raise contract.InputError("STORE_INVALID", message)


def load(path):
    try:
        raw = Path(path).read_bytes()
        store = json.loads(raw)
    except (OSError, ValueError) as problem:
        raise contract.InputError("STORE_UNREADABLE", f"store: {problem}") from None
    if not isinstance(store, dict) or not set(store) <= set(KEYS):
        bad("the store must be an object with cells and decisions only")
    for kind in ("cells", "decisions"):
        rows, seen = store.setdefault(kind, []), set()
        if not isinstance(rows, list):
            bad(f"{kind} must be a list")
        for row in rows:
            name = row.get("id") if isinstance(row, dict) else None
            if not isinstance(name, str) or not name or name in seen:
                bad(f"every row in {kind} needs its own id ({name!r})")
            seen.add(name)
            if not set(row) <= KEYS[kind]:
                bad(f"{name}: unknown key {', '.join(sorted(set(row) - KEYS[kind]))}")
            if not all(row.get(k) is None or filled(row[k]) for k in ("report", "table", "column")):
                bad(f"{name}: report, table and column must be text or null")
            if not HASH.fullmatch(str(row.get("document"))):
                bad(f"{name}: document must be a lower-case sha256")
            (check_cell if kind == "cells" else check_decision)(name, row)
    return store, contract.digest(raw)


def filled(value):
    return isinstance(value, str) and bool(value.strip())


def check_cell(name, cell):
    for key, kind in (("missing", list), ("reasons", list), ("stated", dict), ("overrides", dict)):
        if not isinstance(cell.setdefault(key, kind()), kind):
            bad(f"{name}: {key} has the wrong shape")
        if key != "reasons" and not set(cell[key]) <= set(FACTS):
            bad(f"{name}: {key} names an unknown fact")
    for value in [*cell["stated"].values(), *cell["overrides"].values(), *cell["reasons"]]:
        if not filled(value):
            bad(f"{name}: stated, overrides and reasons need text; put an unknown fact in missing")
    if set(cell["missing"]) & set(cell["stated"]):
        bad(f"{name}: a fact is both missing and stated")


def check_decision(name, decision):
    if decision.get("state") not in ("approved", "proposed"):
        bad(f"{name}: state must be approved or proposed")
    facts = decision.get("facts")
    if not isinstance(facts, dict) or not set(facts) <= set(FACTS):
        bad(f"{name}: facts must be an object of known facts")
    if not all(isinstance(fact, dict) and set(fact) <= {"value", "evidence"}
               for fact in facts.values()):
        bad(f"{name}: each fact has a value and its evidence, nothing else")


def proven(name, fact):
    value, evidence = fact.get("value"), fact.get("evidence")
    if not (filled(value) and filled(evidence)):
        return False
    return name != "source_url" or re.fullmatch(r"https?://[^\s/]+\S*", value) is not None


def facts_for(cell, decisions):
    """Approved facts that speak for this cell, and the reasons some of them cannot."""
    facts, used, reasons = {}, {}, set()
    for table in (None, cell.get("table")):
        level = defaultdict(dict)
        for decision in decisions:
            if decision["state"] == "approved" and decision.get("table") == table:
                for name, fact in decision["facts"].items():
                    if proven(name, fact):
                        level[name][decision["id"]] = fact["value"]
                    elif name in cell["missing"] or (
                            name in cell["stated"] and cell["stated"][name] != fact.get("value")):
                        reasons.add(f"{name.upper()}_UNPROVEN")
        for name, values in level.items():
            facts.pop(name, None)
            reasons.discard(f"{name.upper()}_CONFLICT")
            if len(set(values.values())) > 1:
                if name in cell["missing"] or name in cell["stated"]:
                    reasons.add(f"{name.upper()}_CONFLICT")
            else:
                facts[name] = next(iter(values.values()))
                used[name] = (table, sorted(values))
        if table is None and cell.get("table") is None:
            break
    return facts, used, reasons


def judge(cell, decisions, cells):
    """(reasons it stays held, decisions it relies on). No reasons means it clears."""
    facts, used, reasons = facts_for(cell, decisions)
    reasons |= {str(reason) for reason in cell["reasons"]}
    if cell["overrides"]:
        reasons.add("LOCAL_OVERRIDE")
    for name, value in facts.items():
        if name in cell["stated"] and cell["stated"][name] != value:
            reasons.add(f"{name.upper()}_DIFFERS")
    for name in cell["missing"]:
        if name not in facts:
            if not {f"{name.upper()}_CONFLICT", f"{name.upper()}_UNPROVEN"} & reasons:
                reasons.add(f"{name.upper()}_MISSING")
        elif name in VARIES and varied(name, used[name][0], cells, decisions, facts[name]):
            reasons.add(f"{name.upper()}_MIXED")
    relied = {i for name in cell["missing"] if name in used for i in used[name][1]}
    return reasons, relied


def varied(name, table, cells, decisions, value=None):
    """True when one value cannot speak for all cells of this document, or of this table."""
    near = [c for c in cells if table is None or c.get("table") == table]
    values = {contract.digest(c[kind][name]) for c in near for kind in ("stated", "overrides")
              if name in c[kind]}
    values |= {contract.digest(d["facts"][name].get("value")) for d in decisions
               if d["state"] == "approved" and name in d["facts"]
               and d.get("table") is not None and table in (None, d["table"])}
    if value is not None:
        values.add(contract.digest(value))
    if len(values) > 1:
        return True
    # A period belongs to a column: this year and last year stand side by side.
    columns = {(c.get("table"), c.get("column")) for c in near}
    return name == "period" and (len(columns) > 1 or any(c is None for _, c in columns))


def possible(cells, judged, decisions):
    """Held cells one more document decision could clear, and the facts it would have to give."""
    clear, needs = [], set()
    for cell in cells:
        lacks = {n for n in FACTS if f"{n.upper()}_MISSING" in judged[cell["id"]]}
        if (lacks and len(lacks) == len(judged[cell["id"]]) and not cell["reasons"]
                and not any(n in VARIES and varied(n, None, cells, decisions) for n in lacks)):
            clear.append(cell)
            needs |= lacks
    return clear, [n for n in FACTS if n in needs]


def run(args):
    path = args.store or args.settings.get("store")
    if not isinstance(path, str) or not path:
        raise contract.InputError("STORE_NOT_SET", "give --store FILE, or \"store\" in the settings")
    if args.limit < 1:
        raise contract.InputError("USAGE", "--limit must be 1 or more")
    store, read = load(path if args.store else args.settings_dir / path)
    asked = contract.digest([read, args.document, None if args.document else args.limit])
    return plan(store, args.document, asked) if args.document else rank(store, args.limit, asked)


def plan(store, document, asked):
    if not HASH.fullmatch(document):
        raise contract.InputError("USAGE", "--document needs a full lower-case sha256")
    cells = [c for c in store["cells"] if c["document"] == document]
    if not cells:
        return contract.receipt("evidence.plan", asked, "blocked", reason_codes=["DOCUMENT_UNKNOWN"],
                                next_action="no cell comes from this edition; check the hash")
    decisions = [d for d in store["decisions"] if d["document"] == document]
    clears, held, ready, relied, judged = [], [], [], set(), {}
    for cell in cells:
        reasons, ids = judge(cell, decisions, cells)
        judged[cell["id"]] = reasons
        if reasons:
            held.append({"id": cell["id"], "reasons": sorted(reasons)})
        elif cell["missing"]:
            clears.append(cell["id"])
            relied |= ids
        else:
            ready.append(cell["id"])
    reports = {c.get("report") for c in cells} - {None}
    held += [{"id": c["id"], "reasons": ["EDITION_DIFFERS"]} for c in store["cells"]
             if c["document"] != document and c.get("report") in reports]
    still, needs = possible(cells, judged, decisions)
    weak = sorted(d["id"] for d in decisions if d["state"] == "approved"
                  and not all(proven(n, f) for n, f in d["facts"].items()))
    if clears:
        step = f"record these {len(clears)} cells as cleared through your own decision tool"
    elif still:
        step = f"one approved decision giving {', '.join(needs)} could clear {len(still)} cells"
    elif weak:
        step = f"correct the facts without evidence in {', '.join(weak)}"
    elif held:
        step = "settle the reasons listed for each held cell; one document decision is not enough"
    else:
        step = ""
    return contract.receipt(
        "evidence.plan", asked, "usable" if clears or not held else "blocked",
        reason_codes={r for h in held for r in h["reasons"]}, next_action=step,
        evidence_refs=[f"decision:{i}" for i in sorted(relied)],
        delta={"document": document, "clears_count": len(clears), "held_count": len(held),
               "already_clear_count": len(ready), "possible_count": len(still),
               "facts_needed": needs, "clears": sorted(clears),
               "held": sorted(held, key=lambda h: h["id"]), "applied": False})


def rank(store, limit, asked):
    groups = defaultdict(list)
    for cell in store["cells"]:
        groups[cell["document"]].append(cell)
    rows = []
    for document, cells in groups.items():
        decisions = [d for d in store["decisions"] if d["document"] == document]
        judged = {c["id"]: judge(c, decisions, cells)[0] for c in cells}
        clear, needs = possible(cells, judged, decisions)
        if clear:
            rows.append({"document": document, "possible_count": len(clear),
                         "held_count": sum(map(bool, judged.values())), "facts_needed": needs})
    rows.sort(key=lambda r: (-r["possible_count"], r["document"]))
    total = sum(r["possible_count"] for r in rows)
    return contract.receipt(
        "evidence.rank", asked, "usable" if rows else "blocked",
        reason_codes=[] if rows else ["NO_SHARED_DECISION"],
        next_action=(f"decide document {rows[0]['document']} first; it could clear "
                     f"{rows[0]['possible_count']} cells") if rows else
                    "no cell is held only for facts a document decision can give",
        delta={"documents_count": len(rows), "possible_count": total,
               "shown_possible_count": sum(r["possible_count"] for r in rows[:limit]),
               "documents": rows[:limit], "applied": False})
