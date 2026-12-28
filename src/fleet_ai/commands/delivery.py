"""Show who has each piece of work, its exact revision, and whether it is live. Read-only.

status    every item: engineer, reviewer, revision, state, live 1 or 0, and who acts next

The store is a JSON file named by --store, or by "store" in the settings:

  items[]    id, engineer, reviewer (someone else), pages [where it must be seen]
  events[]   id, item, seq (order within the item), at (time with its offset), by, action, ref,
             revision (sha256 or git id; every action but "claimed"), page ("served" only)

Actions and the one change each can make:

  claimed    engineer   assigned -> building
  submitted  engineer   building, changes_needed, in_review, passed or withdrawn -> in_review,
                        or straight to passed or changes_needed when that revision has its verdict
  passed     reviewer   in_review -> passed
  failed     reviewer   in_review or passed -> changes_needed
  released   anyone     passed -> released
  served     anyone     the revision one page really gave when it was read back
  withdrawn  anyone     any state with a revision -> withdrawn

An item is live only when it is released and the latest readback of every one of its pages gave the
exact revision. A repeated event changes nothing. An event that fits none of the changes above makes
its item "unclear", never live, until the store is corrected. To change released work, withdraw it
or open a new item.

Times must not go backwards along seq: if a later event has an earlier time, the item is "unclear".
Equal times are fine. A gap in seq is allowed and not reported, so a lost event goes unnoticed.
The readbacks are as recorded in the store: this command opens no page itself,
so live_receipt stays null, and it does not judge how old a readback is.
"""
import collections
import datetime
import json
import re
from pathlib import Path

from fleet_ai.contract import InputError, digest, receipt

ITEM = ("id", "engineer", "reviewer", "pages")
EVENT = ("id", "item", "seq", "at", "by", "action", "ref")
ACTIONS = ("claimed", "submitted", "passed", "failed", "released", "served", "withdrawn")
STATES = ("assigned", "building", "in_review", "changes_needed", "passed", "released", "live", "withdrawn", "unclear")
REVISION = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# Nearest to a reader first; the receipt's own next step is the first of these.
FIRST = ("unclear", "released", "passed", "in_review", "changes_needed", "building", "assigned", "withdrawn", "live")


class Unclear(Exception):
    """This event does not fit what came before it."""


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="status")
    status = actions.add_parser("status", help="who has what, and is it live", allow_abbrev=False)
    status.add_argument("--store", metavar="FILE", help="items and events, as JSON")


def bad(message):
    raise InputError("STORE_INVALID", message)


def _object(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("a field appears twice")
    return dict(pairs)


def text(value, where):
    if not isinstance(value, str) or not value or value != value.strip():
        bad(f"{where} must be text without spaces around it")


def fields(row, where, needed):
    if not isinstance(row, dict) or set(row) != set(needed):
        bad(f"{where} needs exactly: {', '.join(needed)}")


def rows(value, where):
    if not isinstance(value, list):
        bad(f"{where} must be a list")
    return [(row, f"{where} {n}") for n, row in enumerate(value, 1)]


def load(path):
    try:
        store = json.loads(Path(path).read_bytes().decode("utf-8-sig"), object_pairs_hook=_object)
    except OSError:         # the system's own message carries the whole path, so it is not passed on
        raise InputError("STORE_UNREADABLE", "the store file could not be opened") from None
    except (ValueError, RecursionError):
        raise InputError("STORE_UNREADABLE", "the store file is not readable JSON") from None
    fields(store, "the store", ("items", "events"))
    seen = set()
    for row, where in rows(store["items"], "items"):
        fields(row, where, ITEM)
        for name in ITEM[:3]:
            text(row[name], f"{where} {name}")
        for page, at in rows(row["pages"], f"{where} pages"):
            text(page, at)
        if not row["pages"] or len(set(row["pages"])) != len(row["pages"]):
            bad(f"{where} needs at least one page, each named once")
        if row["engineer"] == row["reviewer"]:
            bad(f"{where} has the same engineer and reviewer")
        if row["id"] in seen:
            bad(f"{where} repeats an id")
        seen.add(row["id"])
    for row, where in rows(store["events"], "events"):
        action = row.get("action") if isinstance(row, dict) else None
        if action not in ACTIONS:
            bad(f"{where} action must be one of: {', '.join(ACTIONS)}")
        fields(row, where, EVENT + (() if action == "claimed" else ("revision",)) + (("page",) if action == "served" else ()))
        for name in set(row) - {"seq"}:
            text(row[name], f"{where} {name}")
        if type(row["seq"]) is not int or row["seq"] < 1:
            bad(f"{where} seq must be a whole number from 1")
        if "revision" in row and not REVISION.fullmatch(row["revision"]):
            bad(f"{where} revision must be a full sha256 or git id, in small letters")
        try:
            known = datetime.datetime.fromisoformat(row["at"]).tzinfo
        except ValueError:
            known = None
        if known is None:
            bad(f"{where} at must be a time with its offset, like 2030-06-30T09:00:00+00:00")
    return store


def follow(item, events):
    """Walk one item's events in order. Returns its state and what led there."""
    state, revision, verdicts, readings = "assigned", None, {}, {}
    repeats, not_counted, refs = 0, [], []
    for event in events:
        action, now = event["action"], event.get("revision")
        needed = {"claimed": "engineer", "submitted": "engineer", "passed": "reviewer", "failed": "reviewer"}.get(action)
        if needed and event["by"] != item[needed]:
            raise Unclear("WRONG_PERSON", event["id"])
        if action == "claimed":
            if state != "assigned":
                repeats += 1
                continue
            state = "building"
        elif action == "submitted":
            if state == "assigned":
                raise Unclear("NOT_CLAIMED", event["id"])
            if now == revision and state != "withdrawn":
                repeats += 1
                continue
            if state == "released":
                raise Unclear("CHANGED_AFTER_RELEASE", event["id"])
            revision, readings = now, {}
            verdicts.setdefault(now, None)
            state = {None: "in_review", "passed": "passed", "failed": "changes_needed"}[verdicts[now]]
        elif action in ("passed", "failed"):
            if now not in verdicts:
                raise Unclear("REVISION_NOT_SUBMITTED", event["id"])
            if verdicts[now] == action:
                repeats += 1
                continue
            if verdicts[now] == "failed":       # a failed revision is not passed later; a new one is submitted
                raise Unclear("PASSED_AFTER_FAILED", event["id"])
            if now == revision and state == "released":
                raise Unclear("FAILED_AFTER_RELEASE", event["id"])
            verdicts[now] = action
            if now == revision and state != "withdrawn":
                state = {"passed": "passed", "failed": "changes_needed"}[action]
        elif action == "served":
            if state != "released" or event["page"] not in item["pages"]:
                not_counted.append(event["id"])
                continue
            readings[event["page"]] = event     # the latest readback of a page speaks for it
            continue
        else:
            if now != revision:
                raise Unclear("OTHER_REVISION", event["id"])
            if state == {"released": "released", "withdrawn": "withdrawn"}[action]:
                repeats += 1
                continue
            if action == "released" and state != "passed":
                raise Unclear("RELEASED_WITHOUT_PASS", event["id"])
            state, readings = action, {}
        refs.append(event["ref"])
    pages = {page: "not_read" if page not in readings else "served" if readings[page]["revision"] == revision
             else "other_revision" for page in item["pages"]}
    if state == "released" and set(pages.values()) == {"served"}:
        state = "live"
    return {"state": state, "revision": revision, "pages": pages, "repeats": repeats, "not_counted": not_counted,
            "refs": refs + [readings[page]["ref"] for page in item["pages"] if page in readings]}


def next_step(item, row):
    unread = [page for page, said in row["pages"].items() if said != "served"]
    return {"assigned": (item["engineer"], "claim it"),
            "building": (item["engineer"], "submit an exact revision"),
            "in_review": (item["reviewer"], "review this exact revision"),
            "changes_needed": (item["engineer"], "fix it and submit a new revision"),
            "passed": (item["engineer"], "release this exact revision"),
            "released": (item["engineer"], "read back " + ", ".join(unread)),
            "withdrawn": (item["engineer"], "submit a revision, or leave it withdrawn"),
            "unclear": (item["engineer"], "correct the recorded events"),
            "live": (None, None)}[row["state"]]


def moment(event):
    return datetime.datetime.fromisoformat(event["at"])     # these compare as instants, whatever their offsets


def project(store):
    versions, unknown = collections.defaultdict(dict), set()
    known = {item["id"] for item in store["items"]}
    copies = collections.Counter()
    for event in store["events"]:
        body = digest(event)
        copies[event["item"]] += body in versions[event["id"]]
        versions[event["id"]][body] = event
        if event["item"] not in known:
            unknown.add(event["id"])
    mine, clash = collections.defaultdict(list), collections.defaultdict(set)
    for name, bodies in versions.items():
        for event in bodies.values():
            mine[event["item"]].append(event)
            if len(bodies) > 1:
                clash[event["item"]].add(name)

    out = []
    for item in store["items"]:
        events = sorted(mine[item["id"]], key=lambda event: (event["seq"], event["id"]))
        try:
            if clash[item["id"]]:
                raise Unclear("EVENT_ID_REUSED", min(clash[item["id"]]))
            for one, two in zip(events, events[1:]):
                if one["seq"] == two["seq"]:
                    raise Unclear("SAME_PLACE_TWICE", two["id"])
                if moment(two) < moment(one):
                    raise Unclear("TIME_GOES_BACKWARDS", two["id"])
            row = {**follow(item, events), "reason": None, "event": None}
        except Unclear as problem:
            row = {"state": "unclear", "revision": None, "pages": dict.fromkeys(item["pages"], "not_read"), "repeats": 0,
                   "not_counted": [], "refs": [], "reason": problem.args[0], "event": problem.args[1]}
        who, step = next_step(item, row)
        out.append({"id": item["id"], "engineer": item["engineer"], "reviewer": item["reviewer"],
                    "revision": row["revision"], "state": row["state"], "live": int(row["state"] == "live"),
                    "pages": row["pages"], "next_who": who, "next_step": step, "reason": row["reason"], "event": row["event"],
                    "repeats_ignored": row["repeats"] + copies[item["id"]], "readbacks_not_counted": row["not_counted"],
                    "refs": row["refs"]})
    out.sort(key=lambda row: (FIRST.index(row["state"]), row["id"]))
    return out, sorted(unknown)


def run(args):
    path = args.store
    if not path:
        if not isinstance(args.settings.get("store"), str):
            raise InputError("NO_STORE", 'name a store with --store, or "store" in the settings')
        path = args.settings_dir / args.settings["store"]
    store = load(path)
    items, unknown = project(store)
    counts = collections.Counter(row["state"] for row in items)
    codes = [code for code, there in (("ITEM_UNCLEAR", counts["unclear"]), ("EVENT_ON_UNKNOWN_ITEM", unknown),
                                      ("NO_ITEMS", not items)) if there]
    todo = [row for row in items if row["next_who"]]
    return receipt("delivery.status", digest(store), "usable" if len(items) > counts["unclear"] else "blocked",
                   reason_codes=codes,
                   next_action=f"{todo[0]['next_who']}: {todo[0]['next_step']} ({todo[0]['id']})" if todo
                   else "Add the missing items, or correct the events that name them." if unknown
                   else "Everything recorded is live." if items else "Add an item to the store.",
                   evidence_refs=[{"item": row["id"], "revision": row["revision"], "refs": row["refs"]}
                                  for row in items if row["live"]],
                   delta={"items_count": len(items), "live_count": counts["live"],
                          "states": {state: counts[state] for state in STATES},
                          "items": [{k: v for k, v in row.items() if k != "refs"} for row in items],
                          "events_on_unknown_items": unknown})
