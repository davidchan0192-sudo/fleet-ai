"""Show exactly what a batch of accepted rows would change, before anyone publishes it.

"preview" reads two files, a batch (JSON Lines) and a snapshot of what is live (JSON), and writes nothing.
Every batch row ends in exactly one place: new, changed, already_there, repeated or refused.
Names are compared letter by letter, so write accents the same way (Unicode NFC) in both files.
"rehearse" plays the same batch through a local model of one publisher and several readers.
"""
import collections
import datetime
import decimal
import json
from pathlib import Path

from fleet_ai.contract import InputError, digest, receipt

KEY = ("entity", "measure", "scope", "period_start", "period_end")
MEANING = ("value", "unit", "currency")
EVIDENCE = ("source_url", "source_sha256", "locator", "licence", "credit")
OPTIONAL = {"scope", "period_start", "currency", "locator"}
REVIEW = ("review_status", "review_ref")          # about the check, not the figure, so never part of the comparison
FIELDS = KEY + MEANING + EVIDENCE


def _object(pairs):
    seen = dict(pairs)
    if len(seen) != len(pairs):
        raise ValueError("a field appears twice")
    return seen


def _constant(name):
    raise ValueError(f"{name} is not a number")


def _number(text):
    try:
        return decimal.Decimal(text)
    except decimal.InvalidOperation:        # valid JSON, but too large an exponent to hold
        raise ValueError("a number is out of range") from None


def parse(text):
    return json.loads(text, parse_float=_number, parse_int=_number, parse_constant=_constant, object_pairs_hook=_object)


def number(value):
    """One spelling for equal numbers (30.6 and 30.60), without rounding. None when it is not a finite number."""
    if isinstance(value, bool) or not isinstance(value, (str, decimal.Decimal)):
        return None
    if isinstance(value, str) and (value != value.strip() or "_" in value or not value.isascii()):
        return None
    try:
        sign, digits, exponent = decimal.Decimal(value).as_tuple()
    except decimal.InvalidOperation:
        return None
    if not isinstance(exponent, int):
        return None
    text = "".join(map(str, digits)).lstrip("0")
    if not text:
        return "0"
    short = text.rstrip("0")
    exponent += len(text) - len(short)
    return f"{'-' if sign else ''}{short}" + (f"e{exponent}" if exponent else "")


def day(value):
    try:
        date = datetime.date.fromisoformat(value)
    except ValueError:
        return None
    return date if date.isoformat() == value else None


def check(row, reviewed):
    """Return (clean row, reasons it cannot be used)."""
    if not isinstance(row, dict):
        return None, ["NOT_AN_OBJECT"]
    why = set()
    if set(row) - set(FIELDS) - set(REVIEW):
        why.add("UNKNOWN_FIELD")
    clean = {}
    for name in FIELDS:
        value = row.get(name)
        if value is None:
            if name not in OPTIONAL:
                why.add(f"MISSING_{name.upper()}")
            clean[name] = None
        elif name == "value":
            clean[name] = str(value)
            if number(value) is None:
                why.add("VALUE_NOT_A_NUMBER")
        elif not isinstance(value, str) or not value or value != value.strip():
            why.add(f"BAD_{name.upper()}")
            clean[name] = None
        else:
            clean[name] = value
    start, end = clean["period_start"], clean["period_end"]
    if start and not day(start):
        why.add("BAD_PERIOD_START")
    if end and not day(end):
        why.add("BAD_PERIOD_END")
    if start and end and day(start) and day(end) and day(start) > day(end):
        why.add("PERIOD_ENDS_BEFORE_IT_STARTS")
    sha = clean["source_sha256"]
    if sha and (len(sha) != 64 or set(sha) - set("0123456789abcdef")):
        why.add("BAD_SOURCE_SHA256")
    if reviewed and (row.get("review_status") != "accepted" or not isinstance(row.get("review_ref"), str)
                     or not row["review_ref"].strip()):
        why.add("NOT_ACCEPTED")
    return clean, sorted(why)


def key(row):
    return tuple(row[name] for name in KEY)


def without_start(where):
    return tuple(part for name, part in zip(KEY, where) if name != "period_start")


def content(row):
    """What makes two rows the same record: equal numbers count as equal however they are written."""
    return {**row, "value": number(row["value"])}


def read_text(path, what):
    try:
        raw = Path(path).read_bytes()
        return digest(raw), raw.decode("utf-8-sig")
    except OSError:         # the system's own message carries the whole path, so it is not passed on
        raise InputError("INPUT_UNREADABLE", f"the {what} file could not be opened") from None
    except UnicodeDecodeError:
        raise InputError("INPUT_UNREADABLE", f"the {what} file is not UTF-8 text") from None


def read_batch(path):
    sha, text = read_text(path, "batch")
    rows, said = [], set()
    for line_number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            clean, why = check(parse(line), reviewed=True)
        except (ValueError, RecursionError):
            clean, why = None, ["UNREADABLE_LINE"]
        rows.append((line_number, clean, why))
        # What the batch says, whatever its spelling: a row that cannot be used counts as written.
        said.add(digest(["refused", line.strip()] if why else ["row", content(clean)]))
    return sha, digest(sorted(said)), rows


def read_snapshot(path):
    sha, text = read_text(path, "snapshot")
    try:
        body = parse(text)
    except (ValueError, RecursionError):
        raise InputError("SNAPSHOT_INVALID", "the snapshot is not readable JSON") from None
    if not isinstance(body, dict) or not isinstance(body.get("release"), str) or not body["release"].strip() \
            or not isinstance(body.get("rows"), list):
        raise InputError("SNAPSHOT_INVALID", "the snapshot needs a release name and a list of rows")
    live = collections.defaultdict(list)
    for position, row in enumerate(body["rows"], 1):
        clean, why = check(row, reviewed=False)
        if why:         # a gap here could make a live figure look new, so nothing is guessed
            raise InputError("SNAPSHOT_INVALID", f"snapshot row {position}: {', '.join(why)}")
        live[key(clean)].append(clean)
    return sha, body["release"], live


def compare(rows, live):
    delta = {"new": [], "changed": [], "already_there": [], "repeated": [], "refused": []}
    named = lambda line, row: {"line": line, "key": dict(zip(KEY, key(row)))}
    groups = collections.defaultdict(list)
    for line, row, why in rows:
        if why:
            delta["refused"].append({"line": line, "reasons": why})
        else:
            groups[key(row)].append((line, row))
    # One side with a start date and one without may be the same figure, so it is never called new.
    starts = collections.defaultdict(set)
    for where in groups:
        starts[without_start(where)].add(bool(where[KEY.index("period_start")]))
    live_starts = collections.defaultdict(set)
    for where in live:
        live_starts[without_start(where)].add(bool(where[KEY.index("period_start")]))
    for where, group in groups.items():
        if len({digest(content(row)) for _, row in group}) > 1:      # which one is right is not for this tool to say
            delta["refused"] += [{**named(line, row), "reasons": ["CONFLICTS_INSIDE_BATCH"]} for line, row in group]
            continue
        has_start = bool(where[KEY.index("period_start")])
        if len(starts[without_start(where)]) > 1 or where not in live and (not has_start) in live_starts[without_start(where)]:
            delta["refused"] += [{**named(line, row), "reasons": ["PERIOD_START_ON_ONE_SIDE_ONLY"]} for line, row in group]
            continue
        (line, row), *repeats = group
        delta["repeated"] += [{**named(n, r), "same_as_line": line} for n, r in repeats]
        there = live.get(where, [])
        if len(there) > 1:
            delta["refused"].append({**named(line, row), "reasons": ["LIVE_HAS_MORE_THAN_ONE"]})
        elif not there:
            delta["new"].append({**named(line, row), "record_id": digest(content(row)), "after": row})
        else:
            before, after = content(there[0]), content(row)
            fields = [name for name in MEANING + EVIDENCE if before[name] != after[name]]
            if not fields:
                delta["already_there"].append(named(line, row))
            elif {"unit", "currency"} & set(fields):
                delta["refused"].append({**named(line, row), "reasons": ["UNIT_OR_CURRENCY_DIFFERS_FROM_LIVE"]})
            else:
                delta["changed"].append({**named(line, row), "record_id": digest(after), "fields": fields,
                                         "before": there[0], "after": row})
    for part in delta.values():
        part.sort(key=lambda item: item["line"])
    return delta


def preview(batch, snapshot):
    batch_sha, inputs, rows = read_batch(batch)
    if not snapshot:
        return receipt("publish", inputs, "blocked", reason_codes=["NO_LIVE_SNAPSHOT"],
                       next_action="Give a snapshot of what is live (--live). Without it every row would look new.")
    live_sha, release, live = read_snapshot(snapshot)
    delta = compare(rows, live)
    counts = {"input": len(rows), **{name: len(part) for name, part in delta.items()}}
    if counts["input"] != sum(counts[name] for name in delta):
        raise RuntimeError("a row was lost or counted twice")
    writes = delta["new"] + delta["changed"]
    refused = len(delta["refused"])
    reasons = [f"ROWS_{name.upper()}" for name in ("changed", "repeated", "refused") if delta[name]]
    status = "usable"
    if not rows:
        status, step = "blocked", "The batch has no rows."
        reasons.append("EMPTY_BATCH")
    elif writes:
        step = f"Hand {len(writes)} records to the one publisher, to apply only while {release} is still live."
    elif refused:
        status, step = "blocked", "Nothing can be handed over."
    else:
        step = "Nothing to do: every row is already live."
        reasons.append("NOTHING_TO_PUBLISH")
    if refused:
        step += f" Refused rows to correct: {refused}."
    evidence = sorted({(item["after"]["source_url"], item["after"]["source_sha256"]) for item in writes})
    return receipt("publish", inputs, status, reason_codes=reasons, next_action=step,
                   evidence_refs=[{"source_url": url, "source_sha256": sha} for url, sha in evidence],
                   delta={"based_on": {"release": release, "snapshot_sha256": live_sha, "batch_sha256": batch_sha},
                          "counts": counts, **delta})


def add_arguments(parser):
    parser.add_argument("action", choices=["preview", "rehearse"],
                        help="preview: show what a batch would change; rehearse: play it through a local model of the readers")
    parser.add_argument("--batch", required=True, metavar="FILE", help="accepted rows, one JSON object per line")
    parser.add_argument("--live", metavar="FILE", help='what is live now, {release, rows}; or "live" in the settings file')
    parser.add_argument("--readers", metavar="FILE", help="rehearse: the readers and what each one needs")
    parser.add_argument("--store", metavar="FOLDER", help="rehearse: a folder of this tool's own for the model")
    parser.add_argument("--apply", action="store_true", help="rehearse: write to that folder; nothing else is ever written")


def setting(args, name, command="publish"):
    """From the command line, or else from the settings file, whose paths start at its own folder."""
    given = getattr(args, name)
    if given or args.settings.get(name) is None:
        return given
    if not isinstance(args.settings[name], str):
        raise InputError("SETTINGS_INVALID", f'settings for {command}: "{name}" must be a file name')
    return args.settings_dir / args.settings[name]


def run(args):
    if args.action == "preview":
        if args.apply or args.readers or args.store:
            raise InputError("USAGE", "preview writes nothing: --readers, --store and --apply belong to rehearse")
        return preview(args.batch, setting(args, "live"))
    readers, store = setting(args, "readers"), setting(args, "store")
    if not readers or not store:
        raise InputError("USAGE", "rehearse needs --readers and --store")
    from fleet_ai.readers import rehearse
    return rehearse(args.batch, setting(args, "live"), readers, store, args.apply)
