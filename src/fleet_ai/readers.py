"""A small local model of one publisher and several readers, each with its own version.

The store is a folder this tool makes for itself. Nothing in it is live. In it:
  releases/0002.json            a whole release, never changed after it is written
  batches/OPERATION.json        a batch that was already live when it came, so it made no release
  readers/reader-NAME/0002-*.json   what that reader built from a release, never changed either
  readers/reader-NAME/current.json  which of those files the reader shows now

One reader that cannot build keeps its last good file. The others still move.
A batch makes one release at most. Running it again only brings readers up to the newest release,
so an old batch can never put back a figure that a later one corrected.
"""
import json
import os
import re
from pathlib import Path

from fleet_ai.commands.publish import FIELDS, compare, key, read_batch, read_snapshot
from fleet_ai.contract import InputError, digest, receipt

MARK = "fleet-ai-store.json"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
SHA = re.compile(r"[0-9a-f]{64}")
POINTER_LIMIT = 65536       # bytes; the ones this tool writes stay under one thousand


def load_readers(path):
    try:
        body = json.loads(Path(path).read_text("utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        raise InputError("READERS_INVALID", "the readers file cannot be read") from None
    readers = body.get("readers") if isinstance(body, dict) else None
    if not isinstance(readers, list) or not readers:
        raise InputError("READERS_INVALID", "the readers file needs a list of readers")
    earlier = set()
    for reader in readers:
        name = reader.get("name") if isinstance(reader, dict) else None
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in earlier:
            raise InputError("READERS_INVALID", "each reader needs its own name: small letters, digits and hyphens")
        if set(reader) - {"name", "measures", "needs", "after"}:
            raise InputError("READERS_INVALID", f"reader {name}: unknown setting")
        for setting in set(reader) - {"name"}:
            if not isinstance(reader[setting], list) or not all(isinstance(x, str) for x in reader[setting]):
                raise InputError("READERS_INVALID", f"reader {name}: {setting} must be a list of names")
        if set(reader.get("needs", [])) - set(FIELDS):
            raise InputError("READERS_INVALID", f"reader {name}: needs names a field that rows do not have")
        if set(reader.get("after", [])) - earlier:
            raise InputError("READERS_INVALID", f"reader {name}: after may only name readers listed before it")
        earlier.add(name)
    return readers


def encode(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=1) + "\n").encode()


def put(path, raw):
    """All of the file or none of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.unlink(missing_ok=True)        # what a crash left, or a link: the name goes, not what it points to
    part.write_bytes(raw)
    os.replace(part, path)


class Store:
    mark = MARK

    def __init__(self, folder):
        self.folder = Path(folder)
        try:
            names = {p.name for p in self.folder.iterdir()} if self.folder.exists() else set()
        except OSError:
            raise InputError("STORE_UNREADABLE", "the store is not a folder that can be read") from None
        if names - {"writer.lock", self.mark + ".part"} and self.mark not in names:
            raise InputError("NOT_A_STORE", "the store folder already holds something else; name an empty one")

    def write(self, path, raw):
        put(path, raw)

    def releases(self):
        found = (self.folder / "releases").glob("*.json")
        return sorted((int(p.stem), p) for p in found if p.stem.isdecimal())

    def add_release(self, number, start_sha, operation_id, rows):
        path = self.folder / "releases" / f"{number:04d}.json"
        if path.exists():
            raise RuntimeError("a release file is never written twice")
        self.write(path, encode({"release": f"model-{number}", "made_from": start_sha, "operation_id": operation_id, "rows": rows}))

    def seen_in(self, operation_id, releases):
        """The release that holds this batch, or None when the store has never taken it."""
        note = self.folder / "batches" / f"{operation_id}.json"
        if note.exists():
            return json.loads(note.read_bytes())["release"]
        return next((n for n, p in releases if json.loads(p.read_bytes()).get("operation_id") == operation_id), None)

    def note_batch(self, operation_id, number):
        self.write(self.folder / "batches" / f"{operation_id}.json", encode({"release": number}))

    def folder_of(self, name):
        return self.folder / "readers" / f"reader-{name}"

    def pointer(self, name):
        """What current.json says, or None when there is none. OSError or ValueError when it cannot be used."""
        folder = self.folder_of(name)
        path = folder / "current.json"
        if folder.is_symlink() or folder.parent.is_symlink():
            raise OSError("a link stands in place of the reader's folder")
        if not path.exists():
            return None
        if path.is_symlink() or not path.is_file():
            raise OSError("the pointer is not a file of its own")
        with open(path, "rb") as file:
            raw = file.read(POINTER_LIMIT + 1)
        if len(raw) > POINTER_LIMIT:
            raise ValueError("the pointer is too large to be one of this tool's")
        try:
            now = json.loads(raw)
        except RecursionError:
            raise ValueError("the pointer is nested too deeply") from None
        if not isinstance(now, dict) or type(now.get("release")) is not int:
            raise ValueError("the pointer names no release")
        return now

    def shown(self, name):
        """What the reader shows, checked against its own file: None when it shows nothing yet.
        Only the name that show() gives such a file is opened. Any other name counts as damage."""
        now = self.pointer(name)
        if now is None:
            return None
        sha, now["intact"] = now.get("sha256"), False
        if isinstance(sha, str) and SHA.fullmatch(sha) and now.get("file") == self.file_name(now["release"], sha):
            file = self.folder_of(name) / now["file"]
            now["intact"] = not file.is_symlink() and file.is_file() and digest(file.read_bytes()) == sha
        return now

    @staticmethod
    def file_name(number, sha):
        return f"{number:04d}-{sha[:16]}.json"

    def show(self, name, number, rules, raw):
        file = self.file_name(number, digest(raw))
        self.write(self.folder_of(name) / file, raw)
        self.write(self.folder_of(name) / "current.json",
                   encode({"release": number, "file": file, "sha256": digest(raw), "rules": rules}))


class Lock:
    """One writer. A lock left by a crash stays until a person removes it, because this tool cannot know."""

    def __init__(self, folder):
        self.path = Path(folder) / "writer.lock"

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL))
        except FileExistsError:
            raise InputError("STORE_BUSY", "another run holds writer.lock in the store; if none is running, "
                             "remove that file and run again") from None

    def __exit__(self, *_):
        self.path.unlink()


def select(reader, rows):
    """Return (the rows this reader shows, reasons they must not be shown)."""
    mine = [r for r in rows if "measures" not in reader or r["measure"] in reader["measures"]]
    lacking = sorted({name for r in mine for name in reader.get("needs", []) if r[name] is None})
    return mine, [f"NEEDS_{name.upper()}" for name in lacking]


def build(reader, number, rows):
    """Return (file content, reasons it must not be shown)."""
    mine, why = select(reader, rows)
    return encode({"release": number, "rows": mine}), why


def export(rows):
    """A surface file for the release command. It names no release, so the same rows always give the same bytes."""
    return encode({"rows": rows})


def step(store, reader, number, rows, on_newest, apply):
    """Move one reader, or say why it stays where it is."""
    rules = digest(reader)
    line = {"reader": reader["name"], "before": None, "now": None, "state": "held", "reasons": []}
    try:
        before = store.shown(reader["name"])
        if before:
            line["before"] = line["now"] = before["release"]
            if before["release"] > number:          # an old run must never take a reader back
                line["reasons"] = ["SHOWS_A_NEWER_RELEASE"]
                return line
            if before["release"] == number and before["rules"] == rules and before["intact"]:
                line["state"] = "already_there"
                return line
        waiting = [name for name in reader.get("after", []) if name not in on_newest]
        raw, why = (None, ["WAITS_FOR_" + name.upper().replace("-", "_") for name in waiting])
        if not waiting:
            raw, why = build(reader, number, rows)
        if why:
            line["reasons"] = why + (["SHOWN_FILE_DAMAGED"] if before and not before["intact"] else [])
            return line
        if not apply:
            line["state"] = "would_move"
            return line
        store.show(reader["name"], number, rules, raw)
        after = store.shown(reader["name"])         # read back, not assumed
        if not after["intact"] or after["release"] != number:
            raise OSError
        line.update(now=number, state="moved")
    except (OSError, ValueError, KeyError, TypeError):
        line["reasons"] = ["READER_FILES_UNREADABLE"]
    return line


def rehearse(batch, live, readers_file, folder, apply):
    # Everything that can be wrong with the input is found before anything is made on disk.
    readers, read, store = load_readers(readers_file), read_batch(batch), Store(folder)
    if not read[2]:
        return receipt("publish", read[1], "blocked", reason_codes=["EMPTY_BATCH"], next_action="The batch has no rows.")
    if not apply:
        return play(read, live, readers, store, False)
    with Lock(store.folder):
        return play(read, live, readers, store, True)


def play(read, live, readers, store, apply):
    batch_sha, inputs, rows = read
    operation = receipt("publish", inputs, "usable")["operation_id"]        # the one preview gives this batch
    releases = store.releases()
    if releases:                    # from here on the store itself is what is live in the model
        number, path = releases[-1]
        if live and json.loads(releases[0][1].read_bytes()).get("made_from") != read_snapshot(live)[0]:
            raise InputError("STORE_HAS_ANOTHER_START", "the store was started from another snapshot")
    elif live:
        number, path = 1, live
    else:
        return receipt("publish", inputs, "blocked", reason_codes=["NO_LIVE_SNAPSHOT"],
                       next_action="Start the store with a snapshot of what is live (--live).")
    start_sha, _, held = read_snapshot(path)
    current = dict(held)
    everything = lambda: [r for group in current.values() for r in group]
    if apply and not releases:
        put(store.folder / MARK, encode({"store": 1}))
        store.add_release(number, start_sha, None, everything())
    delta = compare(rows, current)
    differ, before = delta["new"] + delta["changed"], number
    applied_in = store.seen_in(operation, releases)
    writes = differ if applied_in is None else []
    if writes:
        number += 1
        for item in writes:
            current[key(item["after"])] = [item["after"]]
        if apply:
            store.add_release(number, start_sha, operation, everything())
    elif apply and applied_in is None and delta["already_there"]:
        store.note_batch(operation, number)     # before any reader moves, so a later run knows it was taken
    lines, on_newest = [], set()
    for reader in readers:
        line = step(store, reader, number, everything(), on_newest, apply)
        lines.append(line)
        if line["state"] != "held":
            on_newest.add(reader["name"])
    stuck = [line["reader"] for line in lines if line["state"] == "held"]
    moving = any(line["state"] in ("moved", "would_move") for line in lines)
    reasons = [f"ROWS_{name.upper()}" for name in ("changed", "repeated", "refused")
               if delta[name] and (name != "changed" or writes)]
    reasons += ["READERS_HELD"] if stuck else []
    reasons += [] if writes else ["NO_NEW_RELEASE"]
    reasons += [] if applied_in is None else ["BATCH_ALREADY_APPLIED"]
    blocked = len(stuck) == len(lines) or (delta["refused"] and not writes and not moving)
    text = f"{len(on_newest)} of {len(lines)} readers {'show' if apply else 'would show'} release {number}."
    if applied_in is not None and differ:
        text += (f" The store took this batch at release {applied_in}; {len(differ)} of its rows differ from the newest release"
                 " and were left alone. A row that should change again belongs in a new batch.")
    if stuck:
        text += f" Correct what holds {', '.join(stuck)}, then run the same batch again: it adds no second release."
    elif not apply:
        text += " Add --apply to do this in the store."
    return receipt("publish", inputs, "blocked" if blocked else "usable", reason_codes=reasons, next_action=text,
                   delta={"model_only": True, "applied": apply, "batch_sha256": batch_sha,
                          "compared": {"input": len(rows), **{name: len(part) for name, part in delta.items()}},
                          "release": {"before": before, "now": number}, "applied_earlier_in": applied_in,
                          "all_readers_there": not stuck, "readers": lines,
                          "record_ids": sorted(item["record_id"] for item in writes),
                          "left_alone": [] if writes else [{"line": i["line"], "key": i["key"]} for i in differ],
                          "refused": delta["refused"]})
