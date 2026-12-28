"""List what already exists for a need, local solutions first, with what is still open about each.

inventory   check an owner manifest against the files below one folder, and rank

The owner writes the manifest: exactly the fields in docs/reuse.md, "unknown" where a fact is not known, and
source "synthetic". Nothing is guessed, no licence question is decided, nothing is fetched and no listed file is
run, imported or changed. The receipt repeats what the manifest says and adds digests, line numbers and counts; no text
from a listed file is in it.
"""
import ast
import json
import os
import re
import stat
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from fleet_ai.commands import context
from fleet_ai.contract import InputError, digest, receipt

VERSION, UNKNOWN = "1", "unknown"
TOP = {"schema_version", "source", "owner", "need", "solutions"}
NEED = {"capabilities", "language", "platform"}
SOLUTION = {"id", "capabilities", "languages", "platforms", "local", "upstream", "licence", "attribution", "use"}
LOCAL, UPSTREAM = {"file", "function", "sha256"}, {"url", "revision", "file", "sha256"}
LICENCE, EVIDENCE = {"spdx", "evidence"}, {"file", "sha256"}
USES = ("own", "as_is", "adapted", "reference", UNKNOWN)
MAX_BYTES, MAX_PYTHON, MAX_SOLUTIONS, SHOWN = 2 * 1024 * 1024, 512 * 1024, 500, 10
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
TEXT = re.compile(r"[^\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]{1,300}")
FUNCTION = re.compile(r"(?=.{1,300}\Z)[^\W\d]\w*(\.[^\W\d]\w*)*")
SHA, REVISION = re.compile(r"[0-9a-f]{64}"), re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
LICENCE_ID = re.compile(r"(DocumentRef-[A-Za-z0-9.-]+:)?LicenseRef-[A-Za-z0-9.-]+|(?!(DocumentRef|LicenseRef)-)[A-Za-z0-9][A-Za-z0-9.-]*\+?")
NOT_STATED = {"unknown", "noassertion", "none"}      # the last two are SPDX's own words
SPDX_LINE = re.compile(rb"SPDX-License-Identifier:[ \t]*([^\r\n]*)")

# What can be open about a solution. "stop": settle it before any use. "ask": a fact is missing. In the order to settle them.
FLAGS = {
    "SCOPE_UNSUPPORTED": ("stop", "choose another solution or change the need; this one does not cover the language or platform"),
    "FILE_MISSING": ("stop", "correct the path in the manifest, or restore the file"),
    "FILE_REFUSED": ("stop", "name an ordinary file of at most 2 MiB inside the folder, with no link on the way"),
    "FUNCTION_MISSING": ("stop", "correct the function name in the manifest"),
    "HASH_STALE": ("stop", "the file changed since it was recorded: review it, then record its new sha256"),
    "HASH_BAD": ("stop", "record a full sha256: 64 digits in small hex"),
    "PIN_NOT_EXACT": ("stop", "record the full revision id, not a branch, tag or short id"),
    "PIN_CONFLICT": ("stop", "the same upstream is pinned at different revisions: choose one"),
    "HASH_CONFLICT": ("stop", "the same upstream file and revision has different hashes: check which is right"),
    "NOT_AS_IS": ("stop", "the local file differs from the upstream hash: record it as adapted, or restore it"),
    "LICENCE_DIFFERS": ("stop", "the SPDX line in a file differs from the manifest: a person must look"),
    "DUPLICATE": ("ask", "keep one of the solutions named in same_as"),
    "LICENCE_UNKNOWN": ("ask", "ask the owner which licence applies"),
    "SPDX_NOT_VALID": ("ask", "record the licence as an SPDX expression, or as unknown"),
    "SPDX_UNCLEAR": ("ask", "an SPDX line in a file is not a licence expression: a person must look"),
    "SPDX_UNPROVEN": ("ask", "name a file with an SPDX line as evidence"),
    "UPSTREAM_UNKNOWN": ("ask", "record the upstream, or the use as own"),
    "FILE_UNKNOWN": ("ask", "record which file"),
    "PIN_UNKNOWN": ("ask", "record the exact upstream revision"),
    "HASH_UNKNOWN": ("ask", "record the sha256"),
    "SCOPE_UNKNOWN": ("ask", "record the languages and platforms"),
    "FUNCTION_UNKNOWN": ("ask", "record which function to use"),
    "FUNCTION_UNCHECKED": ("ask", "check the function by eye; only Python files of at most 512 KiB that can be read are checked"),
    "ATTRIBUTION_UNKNOWN": ("ask", "record who to credit"),
    "USE_UNKNOWN": ("ask", "record how it is used: own, as_is, adapted or reference"),
}
ORDER = list(FLAGS)


def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="action")
    command = actions.add_parser("inventory", help="rank the solutions in an owner manifest", allow_abbrev=False)
    command.add_argument("--manifest", metavar="FILE", required=True, help="the owner manifest, as JSON")
    command.add_argument("--root", metavar="DIR", required=True, help="the folder that local files in it start from")


# ---- the manifest

def bad(message):
    raise InputError("MANIFEST_INVALID", message)


def pairs(items):
    if len(dict(items)) != len(items):
        raise ValueError("a field appears twice")
    return dict(items)


def fields(value, names, where):
    if not isinstance(value, dict) or set(value) != names:
        bad(f"{where} needs exactly: {', '.join(sorted(names))}")


def text(value, where, pattern=TEXT):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        bad(f"{where} is not usable text")
    if value.casefold() == UNKNOWN != value:
        bad(f'{where}: write "unknown" in small letters')


def name(value, where):
    text(value, where, WORD)
    if value == UNKNOWN:
        bad(f'{where} cannot have "unknown" as a name')


def words(value, where, needed=False):
    if value == UNKNOWN and not needed:
        return
    if not isinstance(value, list) or not value:
        bad(f"{where} must be a list with at least one name" + ("" if needed else ', or "unknown"'))
    for word in value:
        name(word, where)
    if len(set(value)) != len(value):
        bad(f"{where} names something twice")


def inner(value, where):
    """A path below the folder, written with / and without detours."""
    text(value, where)
    if "\\" in value or context.inside("", value) != value or value == "":
        bad(f"{where} must be a plain path below the folder")


def load(path):
    raw, problem = read(Path(path))
    if raw is None:
        raise InputError("MANIFEST_UNREADABLE", "the manifest is missing or is not an ordinary file of at most 2 MiB")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (ValueError, RecursionError):
        raise InputError("MANIFEST_UNREADABLE", "the manifest is not readable JSON") from None
    fields(value, TOP, "the manifest")
    if value["schema_version"] != VERSION:
        bad(f'schema_version must be "{VERSION}"')
    if value["source"] != "synthetic":
        raise InputError("SOURCE_NOT_SYNTHETIC", "this command takes invented fixtures only")
    text(value["owner"], "owner")
    fields(value["need"], NEED, "need")
    words(value["need"]["capabilities"], "need capabilities", True)
    for key in ("language", "platform"):
        name(value["need"][key], f"need {key}")
    if not isinstance(value["solutions"], list) or len(value["solutions"]) > MAX_SOLUTIONS:
        bad(f"solutions must be a list of at most {MAX_SOLUTIONS}")
    for n, row in enumerate(value["solutions"], 1):
        solution(row, f"solution {n}")
    ids = [row["id"] for row in value["solutions"]]
    if len(set(ids)) != len(ids):
        bad("two solutions have the same id")
    return value


def solution(row, where):
    fields(row, SOLUTION, where)
    text(row["id"], f"{where} id", WORD)
    words(row["capabilities"], f"{where} capabilities", True)
    words(row["languages"], f"{where} languages")
    words(row["platforms"], f"{where} platforms")
    text(row["attribution"], f"{where} attribution")
    if row["use"] not in USES:
        bad(f"{where} use must be one of: {', '.join(USES)}")
    local, upstream, licence = row["local"], row["upstream"], row["licence"]
    if local is None and upstream in (None, UNKNOWN):
        bad(f"{where} needs a local file or an upstream")
    if local is not None:
        fields(local, LOCAL, f"{where} local")
        inner(local["file"], f"{where} local file")
        text(local["function"], f"{where} local function", FUNCTION)
        text(local["sha256"], f"{where} local sha256")
    if upstream is not None and upstream != UNKNOWN:
        fields(upstream, UPSTREAM, f"{where} upstream")
        address(upstream["url"], f"{where} upstream url")
        for key in ("revision", "sha256"):
            text(upstream[key], f"{where} upstream {key}")
        inner(upstream["file"], f"{where} upstream file")
    if row["use"] == "own" and upstream is not None or row["use"] != "own" and upstream is None:
        bad(f'{where}: use "own" goes with upstream null, any other use with an upstream or "unknown"')
    fields(licence, LICENCE, f"{where} licence")
    text(licence["spdx"], f"{where} licence spdx")
    if licence["evidence"] != UNKNOWN:
        fields(licence["evidence"], EVIDENCE, f"{where} licence evidence")
        inner(licence["evidence"]["file"], f"{where} licence evidence file")
        text(licence["evidence"]["sha256"], f"{where} licence evidence sha256")


def address(value, where):
    """A plain https address. A name, password, query or fragment could carry a secret, so it is refused and not repeated."""
    text(value, where)
    try:
        parts = urlsplit(value)
        good = parts.scheme == "https" and parts.hostname and parts.port is None and parts.path.strip("/")
    except ValueError:
        good = False
    if not good or any(mark in value for mark in "@?#\\ %"):
        bad(f"{where} must be a plain https address of a repository, without a sign-in, port, query or fragment")


def same_place(url):
    parts = urlsplit(url)
    return parts.hostname + "/" + parts.path.strip("/").removesuffix(".git").rstrip("/")


def same_pin(revision):
    """A full id in capitals is the same id; a branch or tag in capitals can be another one."""
    return revision.lower() if REVISION.fullmatch(revision.lower()) else revision


# ---- licence expressions: their form only

def expression(value):
    """One comparable form of an SPDX expression, or None. Order, capitals and needless brackets make no difference."""
    if len(value) > 300 or value.count("(") > 20:      # each bracket is a few calls deep
        return None
    parts = re.findall(r"[()]|[^()\s]+", value)[::-1]

    def one():
        part = parts.pop() if parts else ""
        if part == "(":
            inside = either()
            return inside if inside and parts and parts.pop() == ")" else None
        if not licence_id(part):
            return None
        if parts and parts[-1] == "WITH":
            parts.pop()
            extra = parts.pop() if parts else ""
            return ("WITH", part.casefold(), extra.casefold()) if licence_id(extra) and "+" not in extra else None
        return ("ID", part.casefold())

    def joined(word, piece):
        found = {piece()}
        while parts and parts[-1] == word:
            parts.pop()
            found.add(piece())
        if None in found:
            return None
        flat = set()
        for item in found:
            flat |= set(item[1:]) if item[0] == word else {item}
        return (word, *sorted(flat, key=repr)) if len(flat) > 1 else flat.pop()

    def either():
        return joined("OR", lambda: joined("AND", one))
    found = either()
    return None if parts else found


def licence_id(part):
    return bool(LICENCE_ID.fullmatch(part)) and part.casefold() not in NOT_STATED | {"and", "or", "with"}


def spdx_lines(raw):
    """How often a file states each licence expression; None counts the lines that state something else."""
    found = Counter()
    for line in SPDX_LINE.findall(raw):
        said = line.strip().decode("ascii", "replace")
        for end in (",", ";", "*/", "-->", "?>", "#}", "*)", '"""', "'''", '"', "'"):
            said = said.removesuffix(end).rstrip()
        if said:        # nothing after the colon states nothing
            found[expression(said)] += 1
    return found


# ---- reading below the folder: ordinary files only, never through a link, never run

def way(path, root):
    """What stands at root/path, or None when a step to it is a link or not a folder, or the end is no ordinary file."""
    for n in range(1, len(path.parts) + 1):
        found = os.lstat(root.joinpath(*path.parts[:n]))
        right = stat.S_ISREG if n == len(path.parts) else stat.S_ISDIR
        if not right(found.st_mode) or getattr(found, "st_reparse_tag", 0):
            return None
    return found


def read(path, root=None):
    """(bytes, None), or (None, why). Below root the way is checked before opening and again before reading."""
    whole = root / path if root else path
    try:
        before = way(path, root) if root else os.stat(whole)
        if before is None or not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
            return None, "FILE_REFUSED"
        how = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | (getattr(os, "O_NOFOLLOW", 0) if root else 0)
        with open(os.open(whole, how), "rb") as file:
            after = way(path, root) if root else before
            if after is None or not os.path.samestat(before, os.fstat(file.fileno())) or not os.path.samestat(before, after):
                return None, "FILE_REFUSED"
            raw = file.read(MAX_BYTES + 1)
        return (raw, None) if len(raw) <= MAX_BYTES else (None, "FILE_REFUSED")
    except FileNotFoundError:
        return None, "FILE_MISSING"
    except (OSError, ValueError):
        return None, "FILE_REFUSED"


def functions(raw):
    """{name: (first line, last line, digest of the text)} of functions, classes and methods, or None. The last of a name counts."""
    # A method belongs to its class as last defined, so each name is kept with its node and the class it stands in.
    tree = context.parse(raw) if len(raw) <= MAX_PYTHON else None
    if tree is None:
        return None
    lines, found, todo = raw.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n").split(b"\n"), {}, [("", None, node) for node in reversed(tree.body)]
    while todo:
        prefix, owner, node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            key = prefix + node.name
            if len(key) > 300:      # longer than a manifest can ask for
                continue
            found[key] = node, prefix[:-1], owner
            if isinstance(node, ast.ClassDef):
                todo += [(f"{key}.", node, part) for part in reversed(node.body)]
        else:       # a function can also stand in an if, try, with, loop or match
            blocks = [node, *getattr(node, "handlers", ()), *getattr(node, "cases", ())]
            below = [one for part in blocks for name_ in ("body", "orelse", "finalbody") for one in getattr(part, name_, None) or ()]
            todo += [(prefix, owner, one) for one in sorted(below, key=lambda one: (one.lineno, one.col_offset), reverse=True)]
    kept = {}
    for key, (node, above, owner) in found.items():     # a class comes before what stands in it
        if owner is None or above in kept and found[above][0] is owner:
            first = min([node.lineno, *(mark.lineno for mark in node.decorator_list)])
            kept[key] = first, node.end_lineno, digest(b"\n".join(lines[first - 1:node.end_lineno]))
    return kept


class Files:
    """Each file is read once, so one answer never mixes two versions of a file."""

    def __init__(self, root):
        self.root, self.seen = root, {}

    def __call__(self, path):
        if path not in self.seen:
            raw, why = read(Path(path), self.root)
            lines = spdx_lines(raw or b"")
            self.seen[path] = {"why": why, "sha256": None if why else digest(raw), "spdx": lines, "spdx_total": sum(lines.values()),
                               "functions": functions(raw) if not why and path.endswith(".py") else None}
        return self.seen[path]


# ---- judging one solution

def scope(row, need):
    for names, wanted in ((row["languages"], need["language"]), (row["platforms"], need["platform"])):
        if names == UNKNOWN:
            yield "SCOPE_UNKNOWN"
        elif wanted not in names and "any" not in names:
            yield "SCOPE_UNSUPPORTED"


def recorded(sha, now=None):
    """Flags for a recorded hash, against the file's hash now where there is one."""
    if sha == UNKNOWN:
        return ["HASH_UNKNOWN"]
    if not SHA.fullmatch(sha):
        return ["HASH_BAD"]
    return ["HASH_STALE"] if now and sha != now else []


def judge(row, need, files):
    """(flags as {code: places}, what was seen)"""
    flags, seen = {}, {"sha256": None}

    def flag(codes, place):
        for code in codes:
            flags.setdefault(code, set()).add(place)

    def look(part, place):
        """The file a part of the manifest names, with its flags, or None when it is not known or cannot be used."""
        file = files(part["file"]) if part["file"] != UNKNOWN else None
        flag(["FILE_UNKNOWN"] if file is None else [file["why"]] if file["why"] else [], place)
        flag(recorded(part["sha256"], file and file["sha256"]), place)
        return file if file and not file["why"] else None

    flag(scope(row, need), "scope")
    local, upstream, licence = row["local"], row["upstream"], row["licence"]
    here = look(local, "local") if local else None
    if here:
        seen["sha256"] = here["sha256"]
        if local["function"] != UNKNOWN and here["functions"] is None:
            flag(["FUNCTION_UNCHECKED"], "local")
        elif local["function"] != UNKNOWN and local["function"] not in here["functions"]:
            flag(["FUNCTION_MISSING"], "local")
        elif local["function"] != UNKNOWN:
            seen["at"] = here["functions"][local["function"]]
    flag(["FUNCTION_UNKNOWN"] if local and local["function"] == UNKNOWN else [], "local")
    if upstream == UNKNOWN:
        flag(["UPSTREAM_UNKNOWN"], "upstream")
    elif upstream:
        flag(["PIN_UNKNOWN"] if upstream["revision"] == UNKNOWN else [] if REVISION.fullmatch(upstream["revision"]) else ["PIN_NOT_EXACT"], "upstream")
        flag(["FILE_UNKNOWN"] if upstream["file"] == UNKNOWN else [], "upstream")
        flag(recorded(upstream["sha256"]), "upstream")
        if here and SHA.fullmatch(upstream["sha256"]):
            seen["same_as_upstream"] = seen["sha256"] == upstream["sha256"]
            flag(["NOT_AS_IS"] if row["use"] == "as_is" and not seen["same_as_upstream"] else [], "local")
    proof = here if licence["evidence"] == UNKNOWN else look(licence["evidence"], "licence")
    wanted, both = expression(licence["spdx"]), [file for file in ([here] if proof is here else [here, proof]) if file]
    same = sum(file["spdx"][wanted] for file in both) if wanted else 0
    unclear = sum(file["spdx"][None] for file in both)
    other = sum(file["spdx_total"] for file in both) - same - unclear
    if licence["spdx"].casefold() in NOT_STATED:
        flag(["LICENCE_UNKNOWN"], "licence")
    elif wanted is None:
        flag(["SPDX_NOT_VALID"], "licence")
    elif other:
        flag(["LICENCE_DIFFERS"], "licence")
    flag(["SPDX_UNCLEAR"] if unclear else [], "licence")
    flag([] if proof and proof["spdx_total"] > proof["spdx"][None] else ["SPDX_UNPROVEN"], "licence")
    seen["lines"] = {"same": same, "other": other, "unclear": unclear}
    flag(["ATTRIBUTION_UNKNOWN"] if row["attribution"] == UNKNOWN else [], "attribution")
    flag(["USE_UNKNOWN"] if row["use"] == UNKNOWN else [], "use")
    return flags, seen


def groups(rows, key):
    """{key: ids} for every key that more than one solution has."""
    found = {}
    for row in rows:
        for one in key(row):
            found.setdefault(one, []).append(row["id"])
    return {one: sorted(set(ids)) for one, ids in found.items() if len(set(ids)) > 1}


def compare(rows, judged):
    """What only shows between solutions: duplicates, and pins or hashes that disagree."""
    by_id = {row["id"]: row for row in rows}

    def known(row, *names):
        return isinstance(row["upstream"], dict) and UNKNOWN not in [row["upstream"][key] for key in names]

    def code(row):      # the same place, the same file bytes, or the same function text in another file
        local, seen = row["local"], judged[row["id"]][1]
        if not local or UNKNOWN in (local["file"], local["function"]):
            return []
        return [("place", local["file"], local["function"])] + ([("bytes", seen["sha256"], local["function"])] if seen["sha256"] else []) \
            + ([("function", seen["at"][2])] if "at" in seen else [])

    def origin(row):    # the same upstream file, by its address or by its bytes
        shas = {judged[row["id"]][1]["sha256"], row["upstream"]["sha256"] if known(row) else None}
        return [("bytes", sha) for sha in shas if sha and SHA.fullmatch(sha)] \
            + ([("place", same_place(row["upstream"]["url"]), row["upstream"]["file"])] if known(row, "file") else [])

    same = {}
    for ids in groups(rows, code).values():
        for one in ids:
            same.setdefault(one, set()).update(set(ids) - {one})
    for ids in groups(rows, origin).values():       # two local functions from one upstream file are not duplicates
        for one in ids:
            for other in ids:
                if one != other and None in (by_id[one]["local"], by_id[other]["local"]):
                    same.setdefault(one, set()).add(other)
    for one, others in same.items():
        judged[one][0].setdefault("DUPLICATE", set()).add("solution")
        judged[one][1]["same_as"] = sorted(others)
    conflicts = []
    for name_, needs, key, value in (
            ("PIN_CONFLICT", ("revision",), lambda up: (same_place(up["url"]),), "revision"),
            ("HASH_CONFLICT", ("revision", "file", "sha256"), lambda up: (same_place(up["url"]), same_pin(up["revision"]), up["file"]), "sha256")):
        able = [row for row in rows if known(row, *needs) and (value == "revision" or SHA.fullmatch(row["upstream"]["sha256"]))]
        for ids in groups(able, lambda row: [key(row["upstream"])]).values():
            if len({same_pin(by_id[one]["upstream"][value]) for one in ids}) > 1:
                conflicts.append({"code": name_, "ids": ids})
                for one in ids:
                    judged[one][0].setdefault(name_, set()).add("upstream")
    return sorted(conflicts, key=lambda row: (row["code"], row["ids"]))


# ---- the answer

def entry(row, need, flags, seen):
    here = bool(row["local"]) and seen["sha256"] is not None
    codes = sorted(flags, key=ORDER.index)
    state = "stop" if any(FLAGS[code][0] == "stop" for code in codes) else "ask" if codes else "clear"
    covers = sorted(set(row["capabilities"]) & set(need["capabilities"]))
    reasons = ["local file found" if here else "local file not usable" if row["local"] else "upstream only",
               f"covers {len(covers)} of {len(need['capabilities'])}",
               {"stop": "something must be settled before use", "ask": "facts are missing", "clear": "nothing open was found"}[state]]
    value = {"id": row["id"], "state": state, "reasons": reasons, "covers": covers, "use": row["use"], "attribution": row["attribution"],
             "local": row["local"] and {"file": row["local"]["file"], "function": row["local"]["function"], "recorded_sha256": row["local"]["sha256"],
                                        "sha256": seen["sha256"], "lines": list(seen["at"][:2]) if "at" in seen else None},
             "upstream": row["upstream"],
             "licence": {"spdx": row["licence"]["spdx"], "evidence": row["licence"]["evidence"], "spdx_lines": seen["lines"]},
             "flags": [f"{code}:{place}" for code in codes for place in sorted(flags[code])],
             "next_action": FLAGS[codes[0]][1] if codes else "a person reviews the file, then decides"}
    if "same_as_upstream" in seen:
        value["same_as_upstream"] = seen["same_as_upstream"]
    if "same_as" in seen:
        value.update(same_as=seen["same_as"][:SHOWN], same_as_count=len(seen["same_as"]))
    # a solution whose file is here comes before any that is not; then what is least open, covers most, and has fewest flags
    return (not here, ("clear", "ask", "stop").index(state), -len(covers), len(codes), row["id"]), value


def run(args):
    value, root = load(args.manifest), Path(args.root)
    try:
        there = root.is_dir()
    except (OSError, ValueError):
        there = False
    if not there:
        raise InputError("ROOT_INVALID", "--root is not a folder that can be read")
    need, files = value["need"], Files(root)
    rows = sorted(value["solutions"], key=lambda row: row["id"])
    judged = {row["id"]: judge(row, need, files) for row in rows}
    conflicts = compare(rows, judged)
    wanted = set(need["capabilities"])
    every = [one for _, one in sorted((entry(row, need, *judged[row["id"]]) for row in rows), key=lambda pair: pair[0])]
    ranked, other = [one for one in every if one["covers"]], [{"id": one["id"], "flags": one["flags"]} for one in every if not one["covers"]]
    ranked = [{"rank": number, **one} for number, one in enumerate(ranked, 1)]
    gaps = []
    for name in sorted(wanted):
        having = [one for one in ranked if name in one["covers"]]
        if not any(one["state"] != "stop" for one in having):
            gaps.append({"capability": name, "why": "every solution must be settled first" if having else "no solution is listed"})
    first = next((one for one in ranked if one["state"] != "stop"), None)
    plain = {**value, "need": {**need, "capabilities": sorted(wanted)}, "solutions": [
        {**row, **{name: sorted(row[name]) if isinstance(row[name], list) else row[name] for name in ("capabilities", "languages", "platforms")}} for row in rows]}
    inputs = digest([plain, {name: [seen["sha256"], seen["why"]] for name, seen in sorted(files.seen.items())}])
    delta = {"source": value["source"], "need": plain["need"], "legal_decision": None, "solutions_count": len(rows), "ranked_count": len(ranked),
             "gaps_count": len(gaps), "ranked": ranked, "gaps": gaps, "conflicts": conflicts,
             "not_matching": other, "upstream_contacted": False}
    reasons = {code.split(":")[0] for one in ranked + other for code in one["flags"]} | ({"CAPABILITY_GAP"} if gaps else set())
    step = f"{first['id']}: {first['next_action']}" if first else f"{ranked[0]['id']}: {ranked[0]['next_action']}" if ranked else \
        "list a solution for the need, or record that none exists"
    return receipt("reuse.inventory", inputs, "usable" if first else "blocked", reason_codes=reasons, next_action=step, delta=delta,
                   evidence_refs=sorted({seen["sha256"] for seen in files.seen.values() if seen["sha256"]}))
