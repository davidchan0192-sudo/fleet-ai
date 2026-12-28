"""Turn retained work into a queue of figures still missing from one generation. Read-only.

queue      what each saved candidate or new source would still add, as claimable and held items
detached   the same, whole, from an export that a manifest pins; may keep the last good result in a file

Neither claims anything, and queue writes nothing. --generation names the generation you expect to be current; an
extract of any other one is blocked. Every part of both files is required.

--extract, a fresh reading of one generation:
  generation     its name
  expected[]     subject_ref, target_id, period_end, unit, and maybe reason: every figure wanted
  refused[]      reasons that mean "do not offer this"
  live[]         subject_ref, target_id, period_end: figures already there
  denominators[] target_id, expected (how many figures are wanted), weight
  subjects[]     subject_ref, weight
  sources[]      source_ref, approved, ease (higher is easier), subject_refs[], target_ids[] it applies to
  claims[]       as in the salvage store: what is reserved now
--retained, the saved work:
  candidates[]   id, sha256, kind "salvage" or "new_source", source_ref, generation it was built on (or
                 null), denominators {target_id: sha256 this command printed then},
                 figures [subject_ref, target_id, period_end, unit]
  reviews[]      as in the salvage store

Salvage's own rules decide what is live, reserved, reviewed or not wanted. A null in a key matches
nothing, not even another null: it is counted and shown, never offered. Weights and ease are whole
numbers from 1. Salvage comes first, then new sources; in each, the highest sum of subject weight x
target weight over the figures only that item adds, times ease. Ties: more figures, reviewed, id.

--manifest, for detached, next to the two files it names:
  generation     its name
  versions       ledger, index, schema, mapping
  files          extract and retained: name, sha256, bytes
  counts         rows in each list above, and candidate_figures: the figures of all candidates together
  keys_sha256    of the full key set; docs/coverage.md says how it is made

You name the generation and the four versions you expect as well. Anything missing or different is
refused before ranking. --out FILE --apply replaces FILE in one step, or leaves it as it was.
"""
import collections
import contextlib
import hashlib
import json
import os
import stat
from pathlib import Path

from fleet_ai.commands import salvage
from fleet_ai.commands.salvage import KEY, bad, fields, rows, text
from fleet_ai.contract import InputError, digest, receipt

EXTRACT = ("generation", "expected", "refused", "live", "denominators", "subjects", "sources", "claims")
CANDIDATE = ("id", "sha256", "kind", "source_ref", "generation", "denominators", "figures")
KINDS = ("salvage", "new_source")
VERSIONS = ("ledger", "index", "schema", "mapping")
FILES = ("extract", "retained")
COUNTS = (*(part for part in EXTRACT if part != "generation"), "candidates", "candidate_figures", "reviews")
RESULT = ("format", "generation", "versions", "input_sha256", "keys_sha256", "coverage", "unmatched", "result_sha256")
FORMAT = "coverage-result-1"
# Why figures are held and what to do about it. The first one that fits a figure wins.
HOLDS = {
    "NULL_KEY": "Fill in the missing subject, target or period from the source.",
    "REVIEW_FAILED": "Fix the findings and have the new revision reviewed.",
    "REVIEWS_DISAGREE": "Settle the two verdicts on this exact revision.",
    "RESERVED": "Leave it to whoever reserved it, or wait until the claim is closed.",
    "GAP_REFUSED": "Clear the reason recorded on these figures first.",
    "NOT_IN_DENOMINATOR": "Drop these figures, or have them added to the denominator.",
    "STALE_GENERATION": "Rebuild the candidate on the current generation.",
    "SOURCE_UNKNOWN": "Have the source listed in the extract.",
    "SOURCE_NOT_APPROVED": "Get the source approved before using it.",
    "SOURCE_NOT_APPLICABLE": "Use a source that applies to this subject and target.",
    "DENOMINATOR_INCONSISTENT": "Take a new extract: the expected count and the listed figures differ.",
    "DENOMINATOR_CHANGED": "Check the candidate against the current denominator and rebuild it.",
    "UNIT_MISMATCH": "Correct the unit mapping at the source and rebuild the candidate.",
    "WEIGHT_MISSING": "Have the subject's weight added to the extract.",
}
FROM_SALVAGE = {"review_failed": "REVIEW_FAILED", "reviews_disagree": "REVIEWS_DISAGREE", "claimed": "RESERVED",
                "refused": "GAP_REFUSED", "no_gap": "NOT_IN_DENOMINATOR"}
STEPS = {("salvage", "reviewed"): "Claim these keys, then hand over the reviewed revision.",
         ("salvage", "candidate"): "Claim these keys, then get a review of this exact revision.",
         ("new_source", "reviewed"): "Claim these keys, then collect them as reviewed.",
         ("new_source", "candidate"): "Claim these keys, then get a review of this exact plan before collecting."}


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="queue|detached")
    queue = actions.add_parser("queue", help="list the work that can be claimed, and what is held and why", allow_abbrev=False)
    queue.add_argument("--extract", metavar="FILE", required=True, help="a fresh reading of one generation, as JSON")
    queue.add_argument("--retained", metavar="FILE", required=True, help="saved candidates and their reviews, as JSON")
    queue.add_argument("--generation", metavar="NAME", required=True, help="the generation you expect to be current")
    queue.add_argument("--limit", type=int, default=20, help="claimable items to show, and held ones (default 20 of each)")
    apart = actions.add_parser("detached", help="check a pinned export, then rank all of it", allow_abbrev=False)
    apart.add_argument("--manifest", metavar="FILE", required=True, help="what the export must be, as JSON")
    for name in ("generation", *VERSIONS):
        apart.add_argument(f"--{name}", metavar="NAME", required=True, help=f"the {name}{' version' * (name in VERSIONS)} you expect")
    apart.add_argument("--out", metavar="FILE", help="the last good result: compared, and replaced only with --apply")
    apart.add_argument("--apply", action="store_true", help="write the result to --out")


def key_of(row, where):
    """The key, with None where the row has null. Such a key must be kept away from every set of keys."""
    return tuple(None if row[name] is None else (salvage.period if name == "period_end" else text)(row[name], f"{where} {name}")
                 for name in KEY)


def number(value, where, least=1):
    if type(value) is not int or value < least:
        bad(f"{where} must be a whole number from {least}")
    if value >= 10 ** 100:          # sums and products of these must still print
        bad(f"{where} is too long: 100 digits at most")
    return value


def unit_of(row, where):
    return None if row["unit"] is None else text(row["unit"], f"{where} unit")


def by_name(value, part, name, more):
    found = {}
    for row, where in rows(value, part):
        fields(row, where, (name, *more))
        if text(row[name], f"{where} {name}") in found:
            bad(f"{where} repeats a {name}")
        found[row[name]] = row
    return found


def load(extract, retained):
    """Check both files. Returns the salvage store they amount to, and what only this command needs."""
    fields(extract, "the extract", EXTRACT)
    fields(retained, "the retained file", ("candidates", "reviews"))
    text(extract["generation"], "generation")
    units, slots, nulls = {}, collections.defaultdict(lambda: [[], 0]), collections.Counter()
    gaps, live, known, candidates = [], [], {}, []
    for row, where in rows(extract["expected"], "expected"):
        fields(row, where, (*KEY, "unit"), ("reason",))
        key, unit = key_of(row, where), unit_of(row, where)
        if None in key:
            nulls["expected"] += 1
            slots[key[1]][1] += 1
            continue
        if units.setdefault(key, unit) != unit:
            bad(f"{where} repeats a figure with another unit")
        gaps.append({**dict(zip(KEY, key)), "reason": text(row.get("reason", "MISSING"), f"{where} reason")})
    for key in units:
        slots[key[1]][0].append(key)
    for row, where in rows(extract["live"], "live"):
        fields(row, where, KEY)
        if None in key_of(row, where):
            nulls["live"] += 1
        else:
            live.append(row)
    targets = by_name(extract["denominators"], "denominators", "target_id", ("expected", "weight"))
    subjects = by_name(extract["subjects"], "subjects", "subject_ref", ("weight",))
    sources = by_name(extract["sources"], "sources", "source_ref", ("approved", "ease", "subject_refs", "target_ids"))
    for part, found, name, least in (("denominators", targets, "expected", 0), ("denominators", targets, "weight", 1),
                                     ("subjects", subjects, "weight", 1), ("sources", sources, "ease", 1)):
        for ref, row in found.items():
            number(row[name], f"{part} {ref} {name}", least)
    for ref, row in sources.items():
        if type(row["approved"]) is not bool:
            bad(f"sources {ref} approved must be true or false")
        for name in ("subject_refs", "target_ids"):
            for value, where in rows(row[name], f"sources {ref} {name}"):
                text(value, where)
    for row, where in rows(retained["candidates"], "candidates"):
        fields(row, where, CANDIDATE)
        text(row["id"], f"{where} id")
        text(row["source_ref"], f"{where} source_ref")
        if row["generation"] is not None:
            text(row["generation"], f"{where} generation")
        if row["kind"] not in KINDS:
            bad(f"{where} kind must be salvage or new_source")
        if not isinstance(row["denominators"], dict) or not all(
                isinstance(v, str) and salvage.HASH.fullmatch(v) for v in row["denominators"].values()):
            bad(f"{where} denominators must map a target_id to 64 small hex letters")
        mine, blank, figures = {}, [], []
        for item, spot in rows(row["figures"], f"{where} figures"):
            fields(item, spot, (*KEY, "unit"))
            key, unit = key_of(item, spot), unit_of(item, spot)
            if None in key:
                blank.append(key)
                continue
            if mine.setdefault(key, unit) != unit:
                bad(f"{spot} repeats a figure with another unit")
            figures.append(dict(zip(KEY, key)))
        nulls["candidates"] += len(blank)
        known[row["id"]] = {**row, "units": mine, "blank": blank}
        candidates.append({"id": row["id"], "sha256": row["sha256"], "figures": figures})
    store = salvage.validate({"gaps": gaps, "refused": extract["refused"], "candidates": candidates,
                              "reviews": retained["reviews"], "claims": extract["claims"],
                              "live": {"release": extract["generation"], "ledger": [], "served": live}})
    store["reviews"] = sorted(store["reviews"], key=lambda row: row["ref"])     # so file order never picks the ref shown
    now = {}
    for target, row in targets.items():
        keys, blank = slots[target]
        now[target] = {"expected": row["expected"], "listed": len(keys) + blank, "null_keys": blank,
                       "sha256": digest([target, sorted(keys), blank])}
    return store, {"units": units, "nulls": nulls, "known": known, "targets": targets, "subjects": subjects,
                   "sources": {ref: {**row, "subject_refs": set(row["subject_refs"]), "target_ids": set(row["target_ids"])}
                               for ref, row in sources.items()}, "denominators": now}


def hold(key, row, facts, generation):
    """Why this figure, still missing and free, may not be offered through this candidate; or None."""
    source, target = facts["sources"].get(row["source_ref"]), facts["denominators"].get(key[1])
    if row["generation"] != generation:
        return "STALE_GENERATION"
    if source is None:
        return "SOURCE_UNKNOWN"
    if not source["approved"]:
        return "SOURCE_NOT_APPROVED"
    if key[0] not in source["subject_refs"] or key[1] not in source["target_ids"]:
        return "SOURCE_NOT_APPLICABLE"
    if target is None or target["expected"] != target["listed"]:
        return "DENOMINATOR_INCONSISTENT"
    if row["denominators"].get(key[1]) != target["sha256"]:
        return "DENOMINATOR_CHANGED"
    if facts["units"][key] is None or row["units"][key] != facts["units"][key]:
        return "UNIT_MISMATCH"
    return None if key[0] in facts["subjects"] else "WEIGHT_MISSING"


def plan(store, facts, limit):
    generation = store["live"]["release"]
    items, live, reasons, unknown = salvage.classify(store)
    held = []
    for item in items:
        row, why = facts["known"][item["id"]], collections.defaultdict(list)
        why["NULL_KEY"] += row["blank"]
        for place, reason in FROM_SALVAGE.items():
            why[reason] += item["found"][place]
        for key in item["left"]:
            reason = hold(key, row, facts, generation)
            if reason:
                why[reason].append(key)
        item["left"] -= {key for keys in why.values() for key in keys}
        item["kind"], item["held"] = row["kind"], sum(map(len, why.values()))
        item["ease"] = facts["sources"].get(row["source_ref"], {}).get("ease")
        held += [(item, reason, keys) for reason, keys in why.items() if keys]

    score = lambda item: item["worth"] * item["ease"]
    weigh = lambda key: facts["subjects"][key[0]]["weight"] * facts["targets"][key[1]]["weight"]
    # An item with nothing left never reaches the order, so its ease may be unknown.
    chosen = salvage.pick(items, lambda item: (KINDS.index(item["kind"]), -score(item), -len(item["left"]),
                                               item["stage"] != "reviewed", item["id"]), weigh)

    def show(item, state, reason, step, keys, **more):
        keys = sorted(keys, key=lambda key: [(part is not None, part or "") for part in key])
        return {"state": state, "reason": reason, "next_action": step, "id": item["id"], "sha256": item["sha256"],
                "kind": item["kind"], "stage": item["stage"], "review_ref": item["review_ref"], **more, "keys": [list(key) for key in keys]}

    offered = {key for item in chosen for key in item["left"]}
    total = sum(item["places"]["expected_new"] for item in chosen)
    figures = {"live": sum(item["places"]["served"] for item in items), "repeated": sum(item["places"]["repeated"] for item in items),
               "in_a_better_item": sum(item["places"]["in_a_better_item"] for item in items),
               "held": sum(item["held"] for item in items), "expected_new": total}
    if total != len(offered) or sum(figures.values()) != sum(len(row["figures"]) for row in facts["known"].values()):
        raise RuntimeError("a figure was lost or counted twice")
    missing = set(facts["units"]) - live["served"]
    waiting = {key for _, _, keys in held for key in keys} & missing - offered
    for name, keys in (("live", set(facts["units"]) & live["served"]), ("missing", missing), ("offered", offered)):
        per = collections.Counter(key[1] for key in keys)
        for target, row in facts["denominators"].items():
            row[name] = per[target]
    held.sort(key=lambda part: (-len(part[2]), list(HOLDS).index(part[1]), part[0]["id"]))
    by_reason = collections.Counter()
    for _, reason, keys in held:
        by_reason[reason] += len(keys)
    queue = [show(item, "claimable", "NEW_FIGURES", STEPS[item["kind"], item["stage"]], item["left"], rank=n,
                  expected_new=len(item["left"]), score=score(item), ease=item["ease"],
                  idempotency_key="coverage-" + digest([generation, item["id"], item["sha256"], sorted(item["left"])]))
             for n, item in enumerate(chosen[:limit], 1)]
    queue += [show(item, "held", reason, HOLDS[reason], keys, held=len(keys), idempotency_key=None)
              for item, reason, keys in held[:limit]]
    busy = {item["id"] for item in chosen} | {item["id"] for item, _, _ in held}
    return {"based_on": {"generation": generation},
            "counts": {"candidates": len(items), "claimable": len(chosen), "held": len(held),
                       "claimable_shown": min(limit, len(chosen)), "held_shown": min(limit, len(held)),
                       "expected_new": total, "figures": figures, "held_figures": dict(sorted(by_reason.items())),
                       "missing": {"all": len(missing), "offered": len(offered), "held": len(waiting),
                                   "no_candidate": len(missing) - len(offered) - len(waiting)},
                       "null_keys": {name: facts["nulls"][name] for name in ("expected", "live", "candidates")},
                       "live_not_expected": len(live["served"] - set(facts["units"]))},
            "denominators": facts["denominators"], "queue": queue,
            "nothing_new": sorted(item["id"] for item in items if item["id"] not in busy),
            "claims_on_unknown_candidates": unknown}


class Refused(Exception):
    """The export or the result file is not what it must be. Becomes a blocked receipt with one reason."""

    def __init__(self, code, step, **delta):
        super().__init__(code)
        self.code, self.step, self.delta = code, step, delta


def settled(value):
    """The same value for any order of its lists; no list in the files has an order that means something."""
    if isinstance(value, dict):
        return {name: settled(item) for name, item in value.items()}
    if isinstance(value, list):
        return sorted(map(settled, value), key=lambda item: json.dumps(item, sort_keys=True))
    return value


def settled_digest(value):
    """digest(settled(value)), one part at a time: copying the whole export at once would double the memory."""
    whole = hashlib.sha256()

    def add(value):
        if isinstance(value, dict):
            for n, name in enumerate(sorted(value)):
                whole.update(f"{',' if n else '{'}{json.dumps(name)}:".encode())
                add(value[name])
            whole.update(b"}" if value else b"{}")
        else:
            whole.update(json.dumps(settled(value), sort_keys=True, separators=(",", ":"), allow_nan=False).encode())

    add(value)
    return whole.hexdigest()


def matches(name, pinned, found):
    """One value of the manifest against what was read, or what the caller expects."""
    if pinned is None:
        raise Refused(f"{name}_MISSING", "Have the export written again with a complete manifest.", part=name.lower())
    if type(pinned) is not type(found):
        bad(f"manifest {name.lower()} has the wrong type")
    if pinned != found:
        raise Refused(f"{name}_MISMATCH", "Take a new export, or name what you really expect.", part=name.lower(),
                      manifest=pinned, found=found)


def open_input(path, what, code):
    try:
        if not path.is_file():
            raise Refused(code, f"Put {what} where it belongs, or have the export written again.")
        return path.read_bytes()
    except (OSError, ValueError):       # ValueError: a name this system cannot spell
        raise InputError("STORE_UNREADABLE", f"{what} could not be opened") from None


def parse(raw, what):
    """Read JSON, keeping one copy of each text: names and dates come back on almost every row."""
    same = {}

    def share(pairs):
        return {name: same.setdefault(value, value) if isinstance(value, str) else value
                for name, value in salvage._object(pairs).items()}

    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=share)
    except (ValueError, RecursionError):
        raise InputError("STORE_UNREADABLE", f"{what} is not readable JSON") from None


def section(manifest, name, parts):
    """An object of the manifest whose parts may be missing, so that each can be refused by name."""
    value = manifest.get(name)
    value = {} if value is None else value
    fields(value, f"manifest {name}", (), parts)
    return value


def check_export(args, seen):
    """Read each file once, and check those bytes. Returns the store, its facts, the paths and three digests."""
    path = Path(args.manifest)
    raw = open_input(path, "the manifest", "MANIFEST_MISSING")
    seen.append({"input": "manifest", "sha256": digest(raw)})
    manifest = parse(raw, "the manifest")
    fields(manifest, "the manifest", (), ("generation", "versions", "files", "counts", "keys_sha256"))
    matches("GENERATION", manifest.get("generation"), args.generation)
    versions = section(manifest, "versions", VERSIONS)
    for name in VERSIONS:
        matches(f"{name.upper()}_VERSION", versions.get(name), getattr(args, name))
    files, paths, bodies = section(manifest, "files", FILES), [path], {}
    for name in FILES:
        entry = section(files, name, ("name", "sha256", "bytes"))
        for part in ("name", "sha256", "bytes"):
            if entry.get(part) is None:
                matches(f"{name.upper()}_{part.upper()}", None, None)
        if text(entry["name"], f"manifest {name} name") in (".", "..") or set(entry["name"]) & set("/\\:\0"):
            bad(f"manifest {name} name must be a plain file name beside the manifest")
        number(entry["bytes"], f"manifest {name} bytes", 0)
        paths.append(path.parent / entry["name"])
        raw = open_input(paths[-1], f"the {name} file", f"{name.upper()}_FILE_MISSING")
        seen.append({"input": name, "sha256": digest(raw)})
        if len(raw) < entry["bytes"]:
            raise Refused(f"{name.upper()}_TRUNCATED", "Copy the whole file again.", part=name, manifest=entry["bytes"], found=len(raw))
        matches(f"{name.upper()}_SIZE", entry["bytes"], len(raw))
        matches(f"{name.upper()}_DIGEST", entry["sha256"], digest(raw))
        bodies[name] = parse(raw, f"the {name} file")
        del raw                     # megabytes, and not needed again
    extract, retained = bodies["extract"], bodies["retained"]
    store, facts = load(extract, retained)
    matches("EXTRACT_GENERATION", extract["generation"], args.generation)
    counts, there = section(manifest, "counts", COUNTS), {**extract, **retained}
    for name in COUNTS:
        found = sum(len(row["figures"]) for row in retained["candidates"]) if name == "candidate_figures" else len(there[name])
        if counts.get(name) is not None:
            number(counts[name], f"manifest counts {name}", 0)
        matches(f"{name.upper()}_COUNT", counts.get(name), found)
    plain = lambda listed: [tuple(row[name] for name in KEY) for row in listed]     # tuples: settled leaves their order alone
    keys = settled_digest({"expected": plain(extract["expected"]), "live": plain(extract["live"]),
                           "candidates": {row["id"]: plain(row["figures"]) for row in retained["candidates"]}})
    matches("KEY_SET", manifest.get("keys_sha256"), keys)
    head = {"format": FORMAT, "generation": args.generation, "versions": {name: versions[name] for name in VERSIONS},
            "input_sha256": settled_digest({**bodies, "versions": versions}), "keys_sha256": keys}
    return store, facts, paths, head


def unmatched(store, facts):
    """Live figures and open claims that fit no expected figure: often the same thing spelled another way."""
    shapes, lost = {}, []
    held = {row["id"]: row["keys"] for row in store["candidates"]}
    for row in store["claims"]:
        if row["state"] != "open" or "candidate" in row and row["candidate"] not in held:      # that one has its own reason
            continue
        if "candidate" in row:
            known = any(key in facts["units"] for key in held[row["candidate"]])
        else:
            where = tuple(n for n, name in enumerate(KEY) if name in row)
            if where not in shapes:
                shapes[where] = {tuple(key[n] for n in where) for key in facts["units"]}
            known = tuple(row[KEY[n]] for n in where) in shapes[where]
        if not known:
            lost.append({name: value for name, value in row.items() if name not in ("owner", "state")})
    live = {tuple(row[name] for name in KEY) for row in store["live"]["served"]} - set(facts["units"])
    return {"live": sorted(map(list, live)), "claims": settled(lost)}


def encode(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode()


def beside(out):
    """The two names next to the result that belong to this command: the unfinished file, and the lock."""
    return out.with_name(f".{out.name}.part"), out.with_name(f".{out.name}.lock")


def check_out(out, inputs):
    try:
        if not out.name or not out.parent.is_dir():
            raise InputError("OUT_INVALID", "--out must name a file in a folder that exists")
        for path in (out, *beside(out)):
            with contextlib.suppress(FileNotFoundError):
                path.lstat()                # fails where the checks below may only say "not there"
            if path.is_symlink() or path.is_file() and path.stat().st_nlink > 1:
                raise Refused("OUT_IS_A_LINK", "Name a file of its own for the result.")
            if path.exists() and not path.is_file():
                raise Refused("OUT_NOT_A_FILE", "Name a file of its own for the result.")
            if any(path.exists() and path.samefile(one) for one in inputs):
                raise Refused("OUT_IS_AN_INPUT", "Name a file of its own for the result.")
    except OSError:                     # the system's own message carries the whole path, so it is not passed on
        raise InputError("OUT_INVALID", "--out cannot be used: its name is too long, or its folder cannot be opened") from None


def last_good(out, head):
    """The bytes of the last good result, or None. It must be whole, and must not contradict this export."""
    if not out.exists():
        return None
    try:
        raw = out.read_bytes()
        value = json.loads(raw)
        whole = (isinstance(value, dict) and set(value) == set(RESULT) and value["format"] == FORMAT and encode(value) == raw
                 and value["result_sha256"] == digest({name: item for name, item in value.items() if name != "result_sha256"}))
    except OSError:
        raise InputError("OUT_UNREADABLE", "the last good result could not be opened") from None
    except (ValueError, RecursionError):
        whole = False
    if not whole:
        raise Refused("LAST_GOOD_DAMAGED", "Look at the file named by --out and move it away yourself; it was not changed.")
    if value["generation"] == head["generation"] and value["input_sha256"] != head["input_sha256"]:
        raise Refused("GENERATION_REUSED", "Have the changed export written under a new generation name.",
                      last_good=value["input_sha256"], found=head["input_sha256"])
    return raw


def lock(path):
    """One writer. The system lets go of the lock when the process ends, however it ends; the empty file stays."""
    handle = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(handle)
        raise Refused("OUT_BUSY", "Another run is writing this result. Run again when it has ended.") from None
    return handle


def put(out, raw):
    """Write beside the file, flush, then rename: out is the old file or the whole new one at every moment."""
    part, _ = beside(out)
    mode = stat.S_IMODE(out.stat().st_mode) if out.exists() else 0o666
    handle = None
    try:
        if part.exists():               # left by a run that was killed
            os.unlink(part)
        handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), mode)
        rest = memoryview(raw)
        while rest:
            rest = rest[os.write(handle, rest):]
        os.fsync(handle)
        done, handle = handle, None
        os.close(done)
        os.replace(part, out)
    except OSError:
        for tidy in (lambda: handle is None or os.close(handle), lambda: part.unlink(missing_ok=True)):
            with contextlib.suppress(OSError):
                tidy()
        raise InputError("WRITE_FAILED", "the result could not be written; the last good one is unchanged") from None
    confirm(out)


def confirm(out):
    """Flush the folder: the new name itself must reach the disk too."""
    if os.name != "nt":
        try:
            handle = os.open(out.parent, os.O_RDONLY)
            try:
                os.fsync(handle)
            finally:
                os.close(handle)
        except OSError:
            raise InputError("WRITE_UNCONFIRMED", "the new result is in place, but the disk did not confirm it; run again") from None


def keep(out, raw, head, inputs, apply):
    """Compare with the last good result and, with --apply, replace it. Says what happened."""
    if not apply:
        return "already_there" if last_good(out, head) == raw else "would_write"
    try:
        handle = lock(beside(out)[1])
    except OSError:
        raise InputError("WRITE_FAILED", "the folder of --out cannot be written; nothing was changed") from None
    try:
        check_out(out, inputs)          # again: only now can no other run change it
        if last_good(out, head) == raw:
            confirm(out)                # the run that wrote it may have ended before the disk did
            return "already_there"
        put(out, raw)
        return "written"
    finally:
        with contextlib.suppress(OSError):
            os.close(handle)


def detached(args):
    for name in ("generation", *VERSIONS):
        text(getattr(args, name), f"--{name}")
    if args.apply and not args.out:
        raise InputError("USAGE", "--apply needs --out")
    out, seen = Path(args.out) if args.out else None, []
    wanted = {name: getattr(args, name) for name in ("generation", *VERSIONS)}
    try:
        store, facts, inputs, head = check_export(args, seen)
        if out:
            check_out(out, inputs)
            last_good(out, head)
        lost = unmatched(store, facts)
        found = plan(store, facts, max(1, sum(len(row["figures"]) for row in facts["known"].values())))
        found["denominators"] = dict(sorted(found["denominators"].items()))
        result = {**head, "coverage": found, "unmatched": lost}
        result["result_sha256"] = digest(result)
        state = keep(out, encode(result), head, inputs, args.apply) if out else "not_asked"
    except Refused as problem:
        return receipt("coverage", digest([wanted, seen]), "blocked", reason_codes=[problem.code], next_action=problem.step,
                       evidence_refs=seen, delta={"expected": wanted, **problem.delta})
    codes, step = outcome(found)
    codes += [code for code, there in (
        ("LIVE_MATCHES_NOTHING_EXPECTED", lost["live"]), ("CLAIM_MATCHES_NOTHING_EXPECTED", lost["claims"])) if there]
    delta = {"out": state, "result_sha256": result["result_sha256"], "counts": found["counts"], "unmatched": lost}
    if not out:
        delta["result"] = result
    return receipt("coverage", digest([wanted, seen]), "usable", reason_codes=codes, next_action=step, delta=delta, evidence_refs=seen)


def outcome(delta):
    """Reason codes and next step of a finished queue."""
    counts = delta["counts"]
    codes = [*counts["held_figures"], *(f"NULL_KEY_IN_{name.upper()}" for name in ("expected", "live") if counts["null_keys"][name])]
    codes += [code for code, there in (("CLAIM_ON_UNKNOWN_CANDIDATE", delta["claims_on_unknown_candidates"]),
                                       ("NOTHING_TO_CLAIM", not counts["claimable"])) if there]
    first = delta["queue"][0] if delta["queue"] else None
    return codes, f"{first['id']}: {first['next_action']}" if first else "Nothing saved adds a missing figure."


def run(args):
    if args.action == "detached":
        return detached(args)
    if args.limit < 1:
        raise InputError("USAGE", "--limit must be 1 or more")
    extract, retained = salvage.read(args.extract, "the extract"), salvage.read(args.retained, "the retained")
    store, facts = load(extract, retained)
    inputs = digest([extract, retained, args.generation, args.limit])
    if extract["generation"] != args.generation:
        return receipt("coverage", inputs, "blocked", reason_codes=["STALE_EXTRACT"],
                       next_action="Take a new extract of the expected generation, or name the right one.",
                       delta={"based_on": {"generation": extract["generation"]}, "expected_generation": args.generation})
    delta = plan(store, facts, args.limit)
    codes, step = outcome(delta)
    lost = unmatched(store, facts)["claims"]
    if lost:
        codes.append("CLAIM_MATCHES_NOTHING_EXPECTED")
        delta["unmatched"] = {"claims": lost}
    return receipt("coverage", inputs, "usable", reason_codes=codes, next_action=step, delta=delta,
                   evidence_refs=[{"candidate": item["id"], "sha256": item["sha256"], "review_ref": item["review_ref"]}
                                  for item in delta["queue"] if item["state"] == "claimable" and item["review_ref"]])
