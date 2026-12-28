"""Pick the saved work most worth finishing next. Read-only.

next    saved candidates ranked by how many missing figures each would still add

The store is a JSON file named by --store, or by "store" in the settings. Every part is required,
because a missing list of live figures or claims would make finished work look new:

  gaps[]        subject_ref, target_id, period_end (or null), reason: figures known to be missing
  refused[]     gap reasons that mean "do not offer this"
  candidates[]  id, sha256 (exact revision), figures [{subject_ref, target_id, period_end}]
  reviews[]     candidate, sha256, verdict "PASS" or "FAIL", ref
  claims[]      owner, state "open" or "closed", and what is claimed: candidate, or any of
                subject_ref, target_id, period_end
  live          release, ledger [figures], served [figures]

Names are compared letter by letter. A figure counts as expected new only when its exact subject,
target and period is a listed gap, is not live, and is not claimed. It counts once, however many
candidates hold it. A review speaks for one exact revision only.
"""
import collections
import datetime
import heapq
import json
import re
from pathlib import Path

from fleet_ai.contract import InputError, digest, receipt

KEY = ("subject_ref", "target_id", "period_end")
PARTS = {"gaps": (KEY + ("reason",), ()), "candidates": (("id", "sha256", "figures"), ()),
         "reviews": (("candidate", "sha256", "verdict", "ref"), ()),
         "claims": (("owner", "state"), ("candidate",) + KEY)}
HASH = re.compile(r"[0-9a-f]{64}")
# Where each figure of a candidate ends up: exactly one of these, checked in this order.
PLACES = ("repeated", "served", "ledger", "review_failed", "reviews_disagree", "claimed", "refused", "no_gap",
          "in_a_better_item", "expected_new")


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="next")
    ahead = actions.add_parser("next", help="rank the saved work still worth finishing", allow_abbrev=False)
    ahead.add_argument("--store", metavar="FILE", help="gaps, candidates, reviews, claims and live figures, as JSON")
    ahead.add_argument("--limit", type=int, default=20, help="items to show (default 20)")


def bad(message):
    raise InputError("STORE_INVALID", message)


def _object(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a field appears twice")
    return dict(pairs)


def text(value, where):
    if not isinstance(value, str) or not value or value != value.strip():
        bad(f"{where} must be text without spaces around it")
    return value


def period(value, where):
    try:
        if datetime.date.fromisoformat(text(value, where)).isoformat() == value:
            return value
    except ValueError:
        pass
    bad(f"{where} must be a date like 2030-06-30")


def fields(row, where, needed, optional=()):
    if not isinstance(row, dict) or not set(needed) <= set(row) <= set(needed) | set(optional):
        bad(f"{where} needs exactly: {', '.join(needed)}" + (f"; and may have: {', '.join(optional)}" if optional else ""))


def figure(row, where):
    fields(row, where, KEY)
    return text(row[KEY[0]], where), text(row[KEY[1]], where), period(row[KEY[2]], f"{where} period_end")


def rows(value, where):
    if not isinstance(value, list):
        bad(f"{where} must be a list")
    return [(row, f"{where} {n}") for n, row in enumerate(value, 1)]


def read(path, what="the store"):
    try:
        return json.loads(Path(path).read_bytes().decode("utf-8-sig"), object_pairs_hook=_object)
    except OSError:         # the system's own message carries the whole path, so it is not passed on
        raise InputError("STORE_UNREADABLE", f"{what} file could not be opened") from None
    except (ValueError, RecursionError):
        raise InputError("STORE_UNREADABLE", f"{what} file is not readable JSON") from None


def validate(store):
    fields(store, "the store", (*PARTS, "refused", "live"))
    fields(store["live"], "live", ("release", "ledger", "served"))
    text(store["live"]["release"], "live release")
    for part, (needed, optional) in PARTS.items():
        for row, where in rows(store[part], part):
            fields(row, where, needed, optional)
            for name in set(row) - {"figures", "period_end"}:
                text(row[name], f"{where} {name}")
            if "sha256" in row and not HASH.fullmatch(row["sha256"]):
                bad(f"{where} sha256 must be 64 small hex letters")
            if row.get("period_end") is not None or part == "claims" and "period_end" in row:
                period(row["period_end"], f"{where} period_end")
    for row, where in rows(store["refused"], "refused"):
        text(row, where)
    for row, where in rows(store["reviews"], "reviews"):
        if row["verdict"] not in ("PASS", "FAIL"):
            bad(f"{where} verdict must be PASS or FAIL")
    for row, where in rows(store["claims"], "claims"):
        if row["state"] not in ("open", "closed"):
            bad(f"{where} state must be open or closed")
        if ("candidate" in row) == bool(set(KEY) & set(row)):       # neither would claim nothing, or everything
            bad(f"{where} must name a candidate, or a subject_ref, target_id or period_end")
    seen = set()
    for row, where in rows(store["candidates"], "candidates"):
        if row["id"] in seen:
            bad(f"{where} repeats an id")
        seen.add(row["id"])
        row["keys"] = [figure(f, w) for f, w in rows(row["figures"], f"{where} figures")]
    return store


def classify(store):
    """Put every figure of every candidate in one place. What is still worth offering stays in item["left"]."""
    live = {name: {figure(f, w) for f, w in rows(store["live"][name], f"live {name}")} for name in ("ledger", "served")}
    reasons = collections.defaultdict(set)
    for row in store["gaps"]:
        reasons[tuple(row[name] for name in KEY)].add(row["reason"])
    refused = {key for key, why in reasons.items() if why & set(store["refused"])}
    verdicts = collections.defaultdict(dict)
    for row in store["reviews"]:
        verdicts[row["candidate"], row["sha256"]].setdefault(row["verdict"], row["ref"])

    # A claim on a candidate covers its figures too, so the same figure is not offered through another one.
    held = {row["id"]: row["keys"] for row in store["candidates"]}
    claims = [row for row in store["claims"] if row["state"] == "open"]
    unknown = sorted({row["candidate"] for row in claims if "candidate" in row} - set(held))
    taken = {key for row in claims for key in held.get(row.get("candidate"), ())}
    parts = collections.defaultdict(set)        # which parts of a key are claimed: the claimed values
    for row in claims:
        if "candidate" not in row:
            where = tuple(n for n, name in enumerate(KEY) if name in row)
            parts[where].add(tuple(row[KEY[n]] for n in where))
    claimed = lambda key: key in taken or any(tuple(key[n] for n in where) in values for where, values in parts.items())

    items = []
    for row in store["candidates"]:
        said = verdicts.get((row["id"], row["sha256"]), {})
        review = "reviews_disagree" if len(said) > 1 else "review_failed" if "FAIL" in said else None
        item = {"id": row["id"], "sha256": row["sha256"], "stage": "reviewed" if "PASS" in said else "candidate",
                "review_ref": said.get("PASS"), "places": dict.fromkeys(PLACES, 0), "left": set(),
                "found": collections.defaultdict(list)}
        done = set()
        for key in row["keys"]:
            place = ("repeated" if key in done else "served" if key in live["served"] else "ledger" if key in live["ledger"]
                     else review or ("claimed" if claimed(key) else "refused" if key in refused
                                     else "no_gap" if key not in reasons else None))
            done.add(key)
            if place:
                item["places"][place] += 1
                item["found"][place].append(key)
            else:
                item["left"].add(key)
        items.append(item)
    return items, live, reasons, unknown


def pick(items, order, weigh=lambda key: 1):
    """Best first. Each pick takes its figures, so what the next one adds is counted without them.

    order(item) must end in the id and may only get worse as item["worth"] falls. So an old place in the
    queue is never too low, and an item is counted again only when it reaches the front.
    """
    holders = collections.defaultdict(list)
    for item in items:
        item["worth"] = sum(map(weigh, item["left"]))
        for key in item["left"]:
            holders[key].append(item)
    chosen, waiting = [], [(order(item), item) for item in items if item["left"]]
    heapq.heapify(waiting)
    while waiting:
        was, best = heapq.heappop(waiting)
        if not best["left"]:
            continue
        if order(best) != was:
            heapq.heappush(waiting, (order(best), best))
            continue
        chosen.append(best)
        best["places"]["expected_new"] = len(best["left"])
        for key in best["left"]:
            for item in holders[key]:
                if item is not best:
                    item["left"].remove(key)
                    item["worth"] -= weigh(key)
                    item["places"]["in_a_better_item"] += 1
    return chosen


def plan(store, limit):
    items, live, reasons, unknown = classify(store)
    chosen = pick(items, lambda item: (-item["worth"], item["stage"] != "reviewed", item["id"]))
    waiting, out = [], []
    for item in items:
        places = item["places"]
        if not places["expected_new"]:
            if places["ledger"] and not (places["review_failed"] or places["reviews_disagree"]):
                item["stage"] = "ledger"
                waiting.append(item)
            else:
                item["stage"] = "served" if places["served"] and places["served"] + places["repeated"] == sum(places.values()) else item["stage"]
                out.append(item)

    def show(item, **more):
        return {"id": item["id"], "sha256": item["sha256"], "stage": item["stage"], "review_ref": item["review_ref"], **more,
                "figures": {name: n for name, n in item["places"].items() if n}}

    figures = collections.Counter()
    for item in items:
        figures.update(item["places"])
    if sum(figures.values()) != sum(len(row["keys"]) for row in store["candidates"]) or len(chosen) + len(waiting) + len(out) != len(items):
        raise RuntimeError("a figure or a candidate was lost or counted twice")
    covered = {key for row in store["candidates"] for key in row["keys"]}
    return {"based_on": {"release": store["live"]["release"]},
            "counts": {"candidates": len(items), "offered": len(chosen), "shown": min(limit, len(chosen)),
                       "waiting_for_pages": len(waiting), "left_out": len(out),
                       "figures": {name: figures[name] for name in PLACES},
                       "gaps_with_no_candidate": sum(key not in covered and key not in live["ledger"] | live["served"] for key in reasons)},
            "next": [show(item, rank=n, expected_new=item["places"]["expected_new"]) for n, item in enumerate(chosen[:limit], 1)],
            "waiting_for_pages": [show(item) for item in sorted(waiting, key=lambda item: item["id"])],
            "left_out": [show(item) for item in sorted(out, key=lambda item: item["id"])],
            "claims_on_unknown_candidates": unknown}


def run(args):
    if args.limit < 1:
        raise InputError("USAGE", "--limit must be 1 or more")
    path = args.store
    if not path:
        if not isinstance(args.settings.get("store"), str):
            raise InputError("NO_STORE", 'name a store with --store, or "store" in the settings')
        path = args.settings_dir / args.settings["store"]
    store = validate(read(path))
    inputs = digest([{**store, "candidates": [{k: v for k, v in row.items() if k != "keys"} for row in store["candidates"]]}, args.limit])
    delta = plan(store, args.limit)
    codes = [code for code, there in (("CLAIM_ON_UNKNOWN_CANDIDATE", delta["claims_on_unknown_candidates"]),
                                      ("WAITING_FOR_PAGES", delta["waiting_for_pages"]), ("NOTHING_TO_OFFER", not delta["next"])) if there]
    if delta["next"]:
        first = delta["next"][0]
        step = ("Hand over" if first["stage"] == "reviewed" else "Get a review of") + f" {first['id']}: {first['expected_new']} expected new figures."
    else:
        step = "Nothing saved is ready to offer."
    return receipt("salvage", inputs, "usable", reason_codes=codes, next_action=step, delta=delta,
                   evidence_refs=[{"candidate": item["id"], "sha256": item["sha256"], "review_ref": item["review_ref"]}
                                  for item in delta["next"] if item["review_ref"]])
