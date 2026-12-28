"""Plan, rehearse and read back one module release in a local folder. Nothing it does is live.

A release profile names the module, its target and route, the intended change, the approved revision,
the content hash before and after, the surfaces it affects and what an ordinary reader should then see.
"plan" writes nothing. "start" makes the rehearsal folder, "rehearse" releases into it, "readback" asks the
surfaces what they serve, and "inverse" puts the one previous release back. Each writes only with --apply.
Every run looks at what the folder really holds first, so running again after a crash finishes what is missing.
"""
import collections
import json
import os
import re
import sqlite3
from pathlib import Path

from fleet_ai import readers as model
from fleet_ai.commands import publish
from fleet_ai.contract import InputError, digest, receipt

ROUTES = ("local-rehearsal",)       # the only route this tool can carry out
PROFILE = {"module", "target", "route", "change", "batch", "readers", "base", "approval", "pre", "post",
           "affected", "readback"}
SURFACE_FILE = re.compile(r"\d{4,}-[0-9a-f]{16}\.json")       # what Store.show names them
NOTE = "Rehearsal in a local folder. Nothing is live."
SCHEMA = digest([publish.FIELDS, sorted(publish.OPTIONAL)])
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)     # InputError is a ValueError


class Stop(Exception):
    """The one reason a release goes no further."""

    def __init__(self, reason, step, **details):
        super().__init__(reason)
        self.reason, self.step, self.details = reason, step, details


class ReleaseStore(model.Store):
    """The readers' store, with its own mark, flushed writes and a note of what was read back from each surface."""
    mark = "fleet-ai-release.json"

    def __init__(self, folder):
        super().__init__(folder)
        self.files_written = self.bytes_written = 0

    def without_links(self, path):
        """The path itself, once nothing between it and the store folder is a link to somewhere else."""
        steps = [path, *path.parents]
        if any(step.is_symlink() for step in steps[:steps.index(self.folder)]):
            raise OSError("a link stands in the store")
        return path

    def linked(self, names):
        """Links among the store's own files, and in place of a surface's folder. No surface is opened for this."""
        own = [self.folder / name for name in ("releases", "intents", "verified", "readers", "writer.lock", self.mark)]
        inside = [path for folder in own[:3] if folder.is_dir() and not folder.is_symlink() for path in folder.iterdir()]
        return sorted(path.relative_to(self.folder).as_posix() for path in own + inside + [self.folder_of(n) for n in names]
                      if path.is_symlink())

    def write(self, path, raw):
        """Flushed before and after the rename, so the rename is the moment it counts. Never through a link."""
        self.without_links(path.parent).mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        part.unlink(missing_ok=True)        # what a crash left, or a link: the name goes, not what it points to
        with open(part, "xb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        os.replace(part, path)
        if os.name == "posix":
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        self.files_written += 1
        self.bytes_written += len(raw)

    def read(self, *where):
        path = self.folder.joinpath(*where)
        return json.loads(path.read_bytes()) if path.exists() else None

    def served(self, name):
        """The bytes an ordinary reader of this surface gets, and the key they were built under."""
        now = json.loads(self.without_links(self.folder_of(name) / "current.json").read_bytes())
        if not SURFACE_FILE.fullmatch(now["file"]):
            raise ValueError("the pointer names something other than a file of this surface")
        return self.without_links(self.folder_of(name) / now["file"]).read_bytes(), now["rules"]


class Lock:
    """One writer. The system drops this lock when the process dies, so a crash never blocks the next run."""

    def __init__(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        self.held = sqlite3.connect(folder / "writer.lock", timeout=0, isolation_level=None)

    def __enter__(self):
        try:
            self.held.execute("PRAGMA journal_mode=MEMORY")     # nothing is stored in it, so no journal file either
            self.held.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            self.held.close()
            raise InputError("STORE_BUSY", "another run is writing to this store; run again when it has ended") from None

    def __exit__(self, *_):
        self.held.close()


# ---- the profile and the module guide

def load_json(path, what, code):
    _, text = publish.read_text(path, what)
    try:
        body = publish.parse(text)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise InputError(code, f"the {what} file is not one readable JSON object")
    return body


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def is_sha(value):
    return isinstance(value, str) and len(value) == 64 and not set(value) - set("0123456789abcdef")


def load_profile(path):
    body = load_json(path, "profile", "PROFILE_INVALID")
    wrong = sorted((set(body) - {"example"}) ^ PROFILE)         # "example" may say that the profile is made up
    wrong += [n for n in ("module", "target", "route", "change", "batch", "readers", "base") if n in body and not is_text(body[n])]
    wrong += [n for n in ("pre", "post") if n in body and not is_sha(body[n])]
    approval = body.get("approval")
    if not isinstance(approval, dict) or set(approval) != {"revision", "verdict", "ref"} \
            or not is_sha(approval["revision"]) or not is_text(approval["verdict"]) or not is_text(approval["ref"]):
        wrong.append("approval")
    names = body.get("affected")
    if not isinstance(names, list) or not names or not all(map(is_text, names)) or len(set(names)) != len(names):
        wrong.append("affected")
        names = []
    asked = body.get("readback")
    if not isinstance(asked, list) or not all(
            isinstance(q, dict) and set(q) == {"surface", "where", "value"} and is_text(q["surface"])
            and is_text(q["value"]) and isinstance(q["where"], dict) and q["where"]
            and not set(q["where"]) - set(publish.KEY) for q in asked):
        wrong.append("readback")
    elif {q["surface"] for q in asked} != set(names):       # each affected surface is asked, and no other is read
        wrong.append("readback")
    if wrong:
        raise InputError("PROFILE_INVALID", f"the profile needs correcting at: {', '.join(sorted(set(wrong)))}")
    return body


class Job:
    """The profile with its files read. Every figure in it is still only a claim until check() has passed."""

    def __init__(self, profile, guide):
        self.profile, folder = load_profile(profile), Path(profile).resolve().parent
        self.guide = load_json(guide, "guide", "GUIDE_INVALID").get("modules")
        if not isinstance(self.guide, list) or not all(isinstance(m, dict) for m in self.guide):
            raise InputError("GUIDE_INVALID", "the guide needs a list of modules")
        named = self.profile
        self.inputs = digest([named[n] for n in ("module", "target", "route", "pre", "post")]
                             + [named["approval"]["revision"]])
        self.batch_sha, _, self.batch = publish.read_batch(folder / named["batch"])
        self.readers_sha, _ = publish.read_text(folder / named["readers"], "readers")
        self.readers = model.load_readers(folder / named["readers"])
        self.base = folder / named["base"]
        self.revision = digest({"batch": self.batch_sha, "readers": self.readers_sha})
        self.forward, self.back = (receipt(name, self.inputs, "usable")["operation_id"]
                                   for name in ("release", "release-inverse"))

    def check(self):
        """Everything that can be settled without looking at the target."""
        named = self.profile
        if named["route"] not in ROUTES:
            raise Stop("ROUTE_UNKNOWN", f"This tool can carry out only: {', '.join(ROUTES)}. Name the module's route from "
                       "its published guide, or ask the module's owner to supply one.", named=named["route"])
        found = [m for m in self.guide if m.get("module") == named["module"]]
        if len(found) != 1:
            raise Stop("MODULE_NOT_IN_GUIDE", "The guide must list this module once. Ask the guide's owner for its entry.",
                       named=named["module"], entries=len(found))
        entry = found[0]
        if entry.get("route") is None:
            raise Stop("ROUTE_UNSUPPORTED", "The guide lists no supported route for this module. Ask the module's owner "
                       "for one; nothing is assumed.", named=named["route"])
        for name in ("route", "target"):
            if entry.get(name) != named[name]:
                raise Stop(f"{name.upper()}_MISMATCH", f"The profile and the guide name a different {name} for this module.",
                           named=named[name], found=entry.get(name))
        if entry.get("surfaces") != [r["name"] for r in self.readers]:
            raise Stop("SURFACES_DIFFER_FROM_GUIDE", "The readers file must list the guide's surfaces, in its order.",
                       named=[r["name"] for r in self.readers], found=entry.get("surfaces"))
        strange = sorted(set(named["affected"]) - set(entry["surfaces"]))
        if strange:
            raise Stop("SURFACE_UNKNOWN", "The profile may name only surfaces of this module.", named=strange,
                       found=entry["surfaces"])
        if named["approval"]["revision"] != self.revision:
            raise Stop("REVISION_NOT_APPROVED", "The approval is for other files. Restore the approved files, or have this "
                       "revision reviewed once.", named=named["approval"]["revision"], found=self.revision)
        if named["approval"]["verdict"] != "PASS":
            raise Stop("REVISION_NOT_APPROVED", "The review of this revision did not pass.", named=named["approval"]["verdict"])


# ---- rows, keys and what a release would do

def in_order(rows):
    return sorted(rows, key=lambda r: ([part or "" for part in publish.key(r)], digest(r)))


def rows_in(path):
    return in_order(r for group in publish.read_snapshot(path)[2].values() for r in group)


def exporter():
    """The code that turns rows into a surface file. Any edit to these files counts, so reuse errs towards rebuilding."""
    return digest([digest(Path(m.__file__).read_bytes()) for m in (model, publish)])


def surfaces(readers, rows):
    """For each surface the rows it shows and its key. A surface may be reused only when all four parts match."""
    code, prints = exporter(), {id(r): digest(r) for r in rows}
    found = {}
    for reader in readers:
        mine, why = model.select(reader, rows)
        if why:
            raise Stop("SURFACE_CANNOT_BE_BUILT", "Correct the rows or the readers file in a new revision.",
                       surface=reader["name"], needs=why)
        found[reader["name"]] = mine, {"input": digest([prints[id(r)] for r in mine]), "exporter": code,
                                       "schema": SCHEMA, "config": digest(reader)}
    return found


def differing(wanted, recorded):
    """Which parts of the key differ, for each surface that may not be reused."""
    parts = {name: [p for p in key if key[p] != recorded[name].get(p)] if recorded[name] else ["not_read_back"]
             for name, (_, key) in wanted.items()}
    return {name: found for name, found in parts.items() if found}


def after_change(job, rows):
    live = collections.defaultdict(list)
    for row in rows:
        live[publish.key(row)].append(row)
    delta = publish.compare(job.batch, live)
    if delta["refused"]:
        raise Stop("REVISION_HAS_REFUSED_ROWS", "A release is all or nothing. Correct these rows in a new revision.",
                   refused=delta["refused"])
    if not delta["new"] and not delta["changed"]:
        raise Stop("NOTHING_TO_RELEASE", "Every row of this revision is already there.")
    for item in delta["new"] + delta["changed"]:
        live[publish.key(item["after"])] = [item["after"]]
    return in_order(r for group in live.values() for r in group)


def answers(job, name, rows):
    """What a reader who looks up the profile's questions on this surface finds there."""
    found = []
    for question in job.profile["readback"]:
        if question["surface"] == name:
            hits = [r["value"] for r in rows if all(r[k] == v for k, v in question["where"].items())]
            found.append({**question, "served": hits[0] if len(hits) == 1 else None, "matching_rows": len(hits)})
    return found


def expect(job, rows, recorded, resuming):
    """Check the profile's claims about the result against the rows, before anything is written.
    Once the release is committed, a surface that an interrupted --full left without a key is repaired, not refused."""
    if digest(rows) != job.profile["post"]:
        raise Stop("POSTIMAGE_MISMATCH", "This revision does not lead to the content hash the profile names.",
                   named=job.profile["post"], found=digest(rows))
    wanted = surfaces(job.readers, rows)
    differ, named = differing(wanted, recorded), set(job.profile["affected"])
    unnamed = set(differ) - named
    if any(differ[name] != ["not_read_back"] for name in unnamed) if resuming else set(differ) != named:
        raise Stop("AFFECTED_SURFACES_DIFFER", "Name exactly the surfaces whose input, exporter, schema or config changed.",
                   named=sorted(named), found=differ)
    for name in job.profile["affected"]:
        wrong = [a for a in answers(job, name, wanted[name][0]) if a["served"] != a["value"]]
        if wrong:
            raise Stop("READBACK_CONTRADICTS_CHANGE", "The profile expects an answer this revision would not give.", found=wrong)
    return wanted, differ, unnamed


# ---- the store

def open_store(job, folder):
    store = ReleaseStore(folder)
    links = store.linked(r["name"] for r in job.readers)
    if links:
        raise Stop("STORE_HAS_LINKS", "The store must hold its own files. Remove these links, or name an empty folder.", found=links)
    try:
        mark = store.read(store.mark)
    except UNREADABLE:
        raise Stop("TARGET_UNREADABLE", "The store's own mark cannot be read. Look at the folder.") from None
    mine = {"store": 1, "module": job.profile["module"], "target": job.profile["target"]}
    if mark is not None and mark != mine:
        raise Stop("TARGET_MISMATCH", "The store belongs to another module or target. Name the right folder.",
                   named=mine, found=mark)
    return store, mine, mark is not None


def recorded_keys(job, store):
    """The key each surface had when it was last read back, or None when it was moved and not read back since.
    The surfaces themselves are not opened for this."""
    try:
        keys = {r["name"]: store.read("verified", r["name"] + ".json")["key"] for r in job.readers}
        if all(key is None or isinstance(key, dict) for key in keys.values()):
            return keys
    except UNREADABLE:
        pass
    raise Stop("START_NOT_FINISHED", 'Run "release start" with --apply on this folder first.')


def reconcile(job, store, operation, before, after):
    """Find out from the release files, never from memory, whether this operation has happened: (done, number, rows)."""
    tried = (store.folder / "intents" / f"{operation}.json").exists()
    unknown = "An earlier attempt ended without a clear result. It is not tried again: a person must look at the newest release file."
    try:
        releases = store.releases()
        number, path = releases[-1]
        rows, newest = rows_in(path), json.loads(path.read_bytes())["operation_id"]
        mine = store.seen_in(operation, releases)
    except IndexError:
        raise Stop("START_NOT_FINISHED", 'Run "release start" with --apply on this folder first.') from None
    except UNREADABLE:
        if tried:
            raise Stop("OUTCOME_UNKNOWN", unknown) from None
        raise Stop("TARGET_UNREADABLE", "A release file in the store cannot be read. Nothing was changed.") from None
    now = digest(rows)
    if mine == number and now == after:
        return True, number, rows
    if mine is not None and mine != number:
        if newest == job.back:
            raise Stop("ALREADY_REVERSED", "This release was made and then reversed. A new attempt needs a new revision.",
                       release=mine, newest=number)
        raise Stop("SUPERSEDED", "A later release stands on this one, so it is left alone.", release=mine, newest=number)
    if mine is None and now == before:
        return False, number, rows
    if tried or mine is not None:
        raise Stop("OUTCOME_UNKNOWN", unknown, expected=[before, after], found=now)
    raise Stop("PREIMAGE_MISMATCH", "The target does not hold the content this release was approved against. Plan again from "
               "what is there now.", named=before, found=now, newest=number)


def commit(job, store, operation, number, rows, before, after, affected):
    """The one mutation: a release file appears under its name, or it does not."""
    try:
        store.write(store.folder / "intents" / f"{operation}.json", model.encode(
            {"operation_id": operation, "release": number, "before": before, "after": after,
             "affected": sorted(affected), "approval": job.profile["approval"]}))
        store.add_release(number, None, operation, rows)
    except OSError:
        raise Stop("COMMIT_NOT_CONFIRMED", "The write reported a fault, so its result is not known. Run the same command again: "
                   "it reads the store first and commits only if this did not.") from None


def bring(job, store, number, wanted, names, ask, rebuild=False):
    """Make each named surface serve its rows, and believe only what it then serves."""
    lines, held = [], set()
    for reader in job.readers:
        name = reader["name"]
        if name not in names:
            continue
        mine, key = wanted[name]
        raw, path = model.export(mine), store.folder / "verified" / f"{name}.json"
        line = {"surface": name, "state": "held", "built": False, "reasons": [], "served_sha256": None, "answers": []}
        lines.append(line)

        def right():
            line["served_sha256"], line["answers"] = None, []
            got, built_under = store.served(name)
            line["served_sha256"] = digest(got)
            line["answers"] = answers(job, name, json.loads(got)["rows"]) if ask else []
            return got == raw and built_under == key and all(a["served"] == a["value"] for a in line["answers"])

        def already():
            try:
                return right()
            except UNREADABLE:
                return False

        line["reasons"] = ["WAITS_FOR_" + n.upper().replace("-", "_") for n in reader.get("after", []) if n in held]
        try:
            if not line["reasons"]:
                line["state"] = "already_served"
                if rebuild or not already():
                    line["state"] = "held"
                    if path.exists():       # from here until the readback, no key vouches for this surface
                        store.write(path, model.encode({"key": None}))
                    store.show(name, number, key, raw)
                    line["built"] = True
                    if not right():
                        line["reasons"] = ["SERVES_SOMETHING_ELSE"]
                    else:
                        line["state"] = "moved"
                note = model.encode({"key": key, "sha256": digest(raw)})
                if line["state"] != "held" and not (path.exists() and path.read_bytes() == note):
                    store.write(path, note)
        except UNREADABLE:
            line.update(state="held", reasons=["SURFACE_FILES_UNUSABLE"])
            already()           # say what it still serves
        if line["state"] == "held":
            held.add(name)
    return lines


# ---- the actions

def result(job, status, step, reasons=(), operation="release", **delta):
    approval = job.profile["approval"]
    return receipt(operation, job.inputs, status, reason_codes=reasons, next_action=step,
                   evidence_refs=[{"review_ref": approval["ref"], "revision_sha256": approval["revision"]}],
                   delta={"model_only": True, "live": False, "note": NOTE, "module": job.profile["module"],
                          "target": job.profile["target"], "route": job.profile["route"],
                          "change": job.profile["change"], **delta})


def finish(job, store, operation, number, committed, lines, untouched, inverse=None, repair=()):
    held = [line["surface"] for line in lines if line["state"] == "held"]
    step = f"Release {number} is served by {len(lines) - len(held)} of {len(lines)} surfaces in the rehearsal folder. {NOTE}"
    if held:
        step += f" Correct what holds {', '.join(held)}, then run the same command again: it makes no second release."
    return result(job, "blocked" if held else "usable", step, ["SURFACES_HELD"] if held else [], operation,
                  state="incomplete" if held else "complete", applied=True, release=number, mutations=int(committed),
                  review_requested=False, surfaces=[line for line in lines if line["surface"] not in repair],
                  repaired=[line for line in lines if line["surface"] in repair], untouched=untouched, inverse=inverse,
                  work={"surfaces_built": sum(line["built"] for line in lines), "files_written": store.files_written,
                        "bytes_written": store.bytes_written})


def start(job, folder, apply):
    store, mark, _ = open_store(job, folder)
    rows, before = rows_in(job.base), job.profile["pre"]
    if digest(rows) != before:
        raise Stop("PREIMAGE_MISMATCH", "The base snapshot is not the content the profile starts from.",
                   named=before, found=digest(rows))
    wanted, names = surfaces(job.readers, rows), [r["name"] for r in job.readers]
    if not apply:
        return result(job, "usable", "Add --apply to make the rehearsal folder.", operation="release-start",
                      state="planned", applied=False, surfaces=names)
    with Lock(store.folder):
        store, mark, marked = open_store(job, folder)       # again, now that nobody else can write
        if not marked:
            store.write(store.folder / store.mark, model.encode(mark))
        releases = store.releases()
        if not releases:
            store.add_release(1, None, None, rows)
        elif len(releases) > 1 or rows_in(releases[0][1]) != rows:
            raise Stop("ALREADY_STARTED", "This folder already holds other releases. Name an empty one.")
        return finish(job, store, "release-start", 1, not releases, bring(job, store, 1, wanted, names, False), [])


def look_ahead(job, store):
    """(done, release number, wanted surfaces, differing surfaces, those to repair though not named, rows) for the release this profile names."""
    named = job.profile
    if store is None:
        done, number, rows = False, 0, rows_in(job.base)
        if digest(rows) != named["pre"]:
            raise Stop("PREIMAGE_MISMATCH", "The base snapshot is not the content the profile starts from.",
                       named=named["pre"], found=digest(rows))
        recorded = {name: key for name, (_, key) in surfaces(job.readers, rows).items()}
    else:
        done, number, rows = reconcile(job, store, job.forward, named["pre"], named["post"])
        if done:
            try:
                agreed = store.read("intents", f"{job.forward}.json")["affected"]
            except UNREADABLE:
                raise Stop("COMMIT_NOTE_UNREADABLE", "The note of which surfaces this release was committed for cannot be read, so it "
                           "is not resumed. Nothing was changed. \"release inverse\" does not need the note.") from None
            if agreed != sorted(named["affected"]):
                raise Stop("AFFECTED_SURFACES_DIFFER", "This release was committed for other surfaces. Name those again.",
                           named=sorted(named["affected"]), found=agreed)
        recorded = recorded_keys(job, store)
    if not done:
        rows = after_change(job, rows)
    return done, number, *expect(job, rows, recorded, done), rows


def started(job, folder):
    store, _, marked = open_store(job, folder)
    if not marked:
        raise Stop("START_NOT_FINISHED", 'Run "release start" with --apply on this folder first.')
    return store


def rehearse(job, folder, apply, full=False):
    names = [r["name"] for r in job.readers]
    affected = job.profile["affected"]
    if not apply:
        store = started(job, folder) if folder else None
        done, number, _, differ, repair, _ = look_ahead(job, store)
        step = f"Already committed as release {number}; {len(differ)} surfaces are left to bring up." if done else \
            f"One release would be made and {len(affected)} of {len(names)} surfaces brought up."
        return result(job, "usable", f"{step} {NOTE}", state="planned", applied=False, committed=done,
                      differing=differ, repair=sorted(repair),
                      untouched=[n for n in names if n not in affected and n not in repair], review_requested=False)
    with Lock(started(job, folder).folder):
        store = started(job, folder)
        done, number, wanted, _, repair, rows = look_ahead(job, store)
        if not done:
            number += 1
            commit(job, store, job.forward, number, rows, job.profile["pre"], job.profile["post"], affected)
        chosen = names if full else {*affected, *repair}
        return finish(job, store, "release", number, not done, bring(job, store, number, wanted, chosen, True, full),
                      [n for n in names if n not in chosen],
                      {"to_release": number - 1, "content": job.profile["pre"], "command": "release inverse"}, repair)


def inverse(job, folder, apply):
    """Put the previous release's rows back as one new release. It is the only way back; no other copies are kept.
    Which surfaces that takes is worked out from the two releases and the readback notes, not from the profile."""
    pre, post = job.profile["pre"], job.profile["post"]

    def look(store):
        try:
            mine = store.seen_in(job.forward, store.releases())
        except UNREADABLE:
            raise Stop("TARGET_UNREADABLE", "A release file in the store cannot be read. Nothing was changed.") from None
        if mine is None:
            raise Stop("NOTHING_TO_REVERSE", "The store does not hold this release.")
        found = []
        for number in (mine - 1, mine):
            try:
                found.append(rows_in(dict(store.releases())[number]))
            except UNREADABLE:
                found.append(None)
        if [rows and digest(rows) for rows in found] != [pre, post]:
            raise Stop("INVERSE_NOT_VERIFIED", "The two releases do not hold the content the profile names. Nothing was changed.",
                       named=[pre, post], found=[rows and digest(rows) for rows in found])
        done, number, _ = reconcile(job, store, job.back, post, pre)
        wanted, changed = (surfaces(job.readers, rows) for rows in found)
        moved = set(differing(wanted, {name: key for name, (_, key) in changed.items()}))
        moved |= set(differing(wanted, recorded_keys(job, store)))
        return done, number, found[0], wanted, moved

    if not apply:
        done, number, _, _, chosen = look(started(job, folder))
        return result(job, "usable", "Already reversed." if done else "Add --apply to put the previous release back.",
                      operation="release-inverse", state="planned", applied=False, committed=done, release=number,
                      affected=sorted(chosen))
    with Lock(started(job, folder).folder):
        store = started(job, folder)
        done, number, rows, wanted, chosen = look(store)
        if not done:
            number += 1
            commit(job, store, job.back, number, rows, post, pre, chosen)
        return finish(job, store, "release-inverse", number, not done, bring(job, store, number, wanted, chosen, False),
                      [r["name"] for r in job.readers if r["name"] not in chosen])


def readback(job, folder):
    """Ask only the surfaces the profile names, as a reader would. The release files are not consulted."""
    store, lines = started(job, folder), []
    for name in job.profile["affected"]:
        line = {"surface": name, "served_sha256": None, "answers": []}
        try:
            got, _ = store.served(name)
            line.update(served_sha256=digest(got), answers=answers(job, name, json.loads(got)["rows"]))
        except UNREADABLE:
            pass
        line["as_expected"] = bool(line["answers"]) and all(a["served"] == a["value"] for a in line["answers"])
        lines.append(line)
    good = all(line["as_expected"] for line in lines)
    return result(job, "usable" if good else "blocked",
                  f"The surfaces the profile names {'give' if good else 'do not all give'} the answers it expects. {NOTE}",
                  [] if good else ["READBACK_DIFFERS"], state="read", surfaces=lines)


def add_arguments(parser):
    parser.add_argument("action", choices=["plan", "start", "rehearse", "readback", "inverse"],
                        help="plan: check a release; start: make the rehearsal folder; rehearse: release into it; "
                             "readback: ask what it serves; inverse: put the previous release back")
    parser.add_argument("--profile", metavar="FILE", help="the release profile")
    parser.add_argument("--guide", metavar="FILE", help="the module guide: each module's route, target and surfaces")
    parser.add_argument("--store", metavar="FOLDER", help="a folder of this tool's own; plan works without it")
    parser.add_argument("--apply", action="store_true", help="write to that folder; nothing outside it is ever written")
    parser.add_argument("--full", action="store_true", help="rehearse: rebuild every surface, for comparison")


def run(args):
    profile, guide, store = (publish.setting(args, name, "release") for name in ("profile", "guide", "store"))
    if not profile or not guide or not store and args.action != "plan":
        raise InputError("USAGE", "release needs --profile and --guide, and --store for anything but plan")
    if args.apply and args.action in ("plan", "readback"):
        raise InputError("USAGE", f"{args.action} writes nothing, so it takes no --apply")
    if args.full and not (args.action == "rehearse" and args.apply):
        raise InputError("USAGE", "--full belongs to rehearse --apply")
    job = Job(profile, guide)
    try:
        job.check()
        if args.action == "start":
            return start(job, store, args.apply)
        if args.action == "readback":
            return readback(job, store)
        if args.action == "inverse":
            return inverse(job, store, args.apply)
        return rehearse(job, store, args.apply, args.full)
    except Stop as stop:
        return result(job, "blocked", stop.step, [stop.reason], state="stopped",
                      applied=None if stop.reason == "COMMIT_NOT_CONFIRMED" else False, details=stop.details)
