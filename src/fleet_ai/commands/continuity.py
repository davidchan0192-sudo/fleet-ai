"""Keep a task's exact place when its work moves from one Claude profile to another.

A small SQLite store holds the seats, each profile's session for each seat, every task's reviewed
revision and next action, an append-only event list, and sends or releases still in doubt. It holds
no transcripts, account names or credentials, sends nothing and releases nothing: it records.

  init            a new store from a seat template      status           who has what, and what is held
  roster load     one profile's sessions for the seats  export-delivery  items and events for `delivery status`
  roster check    is a profile complete                 task add         a new task for an engineer seat
  claim, submit, verdict                                the ordinary path
  checkpoint, resume                                    the handover to another profile, or a new session
  block, unblock                                        hold one task without holding any other
  effect intend, record, pickup, reconcile              a send or release, before and after it happens

Every write names a new --event id. The same id with the same content changes nothing; the same id
with other content is refused. A refusal is a "blocked" receipt with a reason code and a next action,
and leaves the store as it was. Callers state their seat, profile and generation; the store checks
those against the roster, but cannot check who is typing.
"""
import argparse
import collections
import datetime
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

try:
    from fleet_ai import contract
except ImportError:  # run from this folder: use the packaged receipt contract where it already is
    sys.dont_write_bytecode = True  # and leave no cache files in that package
    sys.path.insert(0, os.environ.get("FLEET_AI_SRC") or str(
        Path(__file__).resolve().parent.parent / "fleet-ai-package-20261227/portable/src"))
    from fleet_ai import contract

SHAPE = {"coordinator": 1, "engineer": 5, "reviewer": 5, "specialist": 3}
OPEN = ("intended", "sent_unknown")  # not known to have happened, not known not to have
APPLICATION_ID = 0x466C3437
WAIT_MS = 20000

# One statement per blank-line block. Triggers raise a reason code, which becomes the refusal.
# The insert triggers refuse a key that is already there, because INSERT OR REPLACE skips the delete triggers.
SCHEMA = """
CREATE TABLE seat(
  seat_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('coordinator','engineer','reviewer','specialist')),
  pair TEXT REFERENCES seat(seat_id) DEFERRABLE INITIALLY DEFERRED, template_digest TEXT NOT NULL,
  mutual TEXT GENERATED ALWAYS AS (CASE WHEN kind IN ('engineer','reviewer') THEN pair END) STORED,
  mutual_kind TEXT GENERATED ALWAYS AS (CASE kind WHEN 'engineer' THEN 'reviewer' WHEN 'reviewer' THEN 'engineer' END) STORED,
  CHECK(kind NOT IN ('engineer','reviewer') OR pair IS NOT NULL),
  UNIQUE(seat_id, kind), UNIQUE(seat_id, pair),
  FOREIGN KEY(mutual, seat_id) REFERENCES seat(seat_id, pair) DEFERRABLE INITIALLY DEFERRED,
  FOREIGN KEY(mutual, mutual_kind) REFERENCES seat(seat_id, kind) DEFERRABLE INITIALLY DEFERRED) STRICT

CREATE UNIQUE INDEX one_coordinator ON seat(kind) WHERE kind = 'coordinator'

CREATE TABLE profile(
  profile_id TEXT PRIMARY KEY, provider TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
  verified_at TEXT NOT NULL) STRICT

CREATE TABLE binding(
  profile_id TEXT NOT NULL REFERENCES profile, seat_id TEXT NOT NULL REFERENCES seat,
  generation INTEGER NOT NULL CHECK(generation > 0), session_id TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('active','reference','retired')),
  verified_at TEXT NOT NULL, evidence_ref TEXT NOT NULL,
  checked_at TEXT NOT NULL CHECK(checked_at >= verified_at),
  PRIMARY KEY(profile_id, seat_id, generation), UNIQUE(profile_id, seat_id, generation, session_id)) STRICT

CREATE UNIQUE INDEX one_active_per_seat ON binding(profile_id, seat_id) WHERE state = 'active'

CREATE UNIQUE INDEX one_active_per_session ON binding(session_id) WHERE state = 'active'

CREATE TABLE task(
  work_id TEXT PRIMARY KEY, module TEXT NOT NULL, goal TEXT NOT NULL,
  engineer TEXT NOT NULL, reviewer TEXT NOT NULL,
  engineer_kind TEXT GENERATED ALWAYS AS ('engineer') STORED,
  state TEXT NOT NULL CHECK(state IN ('ready','claimed','in_review','changes_needed','passed')),
  revision TEXT CHECK(length(revision) IN (40, 64) AND revision NOT GLOB '*[^0-9a-f]*'),
  reviewed TEXT, next_action TEXT NOT NULL CHECK(next_action <> ''), blocked_reason TEXT CHECK(blocked_reason <> ''),
  claim_profile TEXT, claim_generation INTEGER, fence INTEGER NOT NULL DEFAULT 0 CHECK(fence >= 0),
  checkpoint_event TEXT, last_event TEXT,
  CHECK((state = 'ready') = (claim_profile IS NULL)), CHECK((claim_profile IS NULL) = (claim_generation IS NULL)),
  CHECK(state IN ('ready','claimed') OR revision IS NOT NULL),
  CHECK((state = 'passed') = (reviewed IS NOT NULL)), CHECK(reviewed IS NULL OR reviewed = revision),
  FOREIGN KEY(engineer, reviewer) REFERENCES seat(seat_id, pair),
  FOREIGN KEY(engineer, engineer_kind) REFERENCES seat(seat_id, kind),
  FOREIGN KEY(claim_profile, engineer, claim_generation) REFERENCES binding(profile_id, seat_id, generation),
  FOREIGN KEY(work_id, checkpoint_event) REFERENCES event(work_id, event_id),
  FOREIGN KEY(work_id, last_event) REFERENCES event(work_id, event_id)) STRICT

CREATE TABLE event(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE, prior_event_id TEXT,
  work_id TEXT NOT NULL REFERENCES task, attempt_id TEXT NOT NULL, fence INTEGER NOT NULL,
  actor_seat TEXT NOT NULL, profile_id TEXT NOT NULL, session_id TEXT NOT NULL, generation INTEGER NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('added','claimed','submitted','passed','failed','checkpointed','resumed','blocked',
    'unblocked','effect_intended','effect_receipted','effect_sent_unknown','effect_picked_up',
    'effect_reconciled_done','effect_reconciled_not_done')),
  digest TEXT, operation_id TEXT REFERENCES effect DEFERRABLE INITIALLY DEFERRED, evidence_ref TEXT, note TEXT,
  at TEXT NOT NULL, content_digest TEXT NOT NULL,
  UNIQUE(work_id, event_id), UNIQUE(work_id, prior_event_id),
  CHECK(action NOT IN ('passed','failed','resumed') OR evidence_ref IS NOT NULL),
  FOREIGN KEY(work_id, prior_event_id) REFERENCES event(work_id, event_id),
  FOREIGN KEY(profile_id, actor_seat, generation, session_id)
    REFERENCES binding(profile_id, seat_id, generation, session_id)) STRICT

CREATE TABLE effect(
  operation_id TEXT PRIMARY KEY, work_id TEXT NOT NULL REFERENCES task, kind TEXT NOT NULL CHECK(kind IN ('send','release')),
  target TEXT NOT NULL, digest TEXT NOT NULL, fence INTEGER NOT NULL, evidence_ref TEXT,
  state TEXT NOT NULL CHECK(state IN ('intended','sent_unknown','receipted','picked_up','reconciled_done','reconciled_not_done')),
  seat_target TEXT GENERATED ALWAYS AS (CASE kind WHEN 'send' THEN target END) STORED REFERENCES seat(seat_id),
  CHECK(state IN ('intended','sent_unknown') OR evidence_ref IS NOT NULL)) STRICT

CREATE UNIQUE INDEX one_release ON effect(work_id, target, digest) WHERE kind = 'release' AND state <> 'reconciled_not_done'

CREATE UNIQUE INDEX one_send_per_attempt ON effect(work_id, target, digest, fence)
  WHERE kind = 'send' AND state <> 'reconciled_not_done'

CREATE TRIGGER seat_once BEFORE INSERT ON seat
  WHEN EXISTS(SELECT 1 FROM seat WHERE seat_id = NEW.seat_id OR (kind = 'coordinator' AND NEW.kind = 'coordinator'))
  BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER seat_fixed BEFORE UPDATE ON seat BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER seat_kept BEFORE DELETE ON seat BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER profile_once BEFORE INSERT ON profile
  WHEN EXISTS(SELECT 1 FROM profile WHERE profile_id = NEW.profile_id)
  BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER profile_newer BEFORE UPDATE ON profile BEGIN
  SELECT RAISE(ABORT, 'HISTORY_FIXED') WHERE (NEW.profile_id, NEW.provider) IS NOT (OLD.profile_id, OLD.provider);
  SELECT RAISE(ABORT, 'ROSTER_STALE') WHERE NEW.verified_at < OLD.verified_at
    OR (NEW.verified_at = OLD.verified_at AND NEW.enabled <> OLD.enabled);
END

CREATE TRIGGER binding_fixed BEFORE UPDATE ON binding BEGIN
  SELECT RAISE(ABORT, 'HISTORY_FIXED')
    WHERE (NEW.profile_id, NEW.seat_id, NEW.generation, NEW.session_id, NEW.verified_at, NEW.evidence_ref)
      IS NOT (OLD.profile_id, OLD.seat_id, OLD.generation, OLD.session_id, OLD.verified_at, OLD.evidence_ref)
    OR NOT (NEW.state = OLD.state OR OLD.state = 'active' OR (OLD.state = 'reference' AND NEW.state = 'retired'));
  SELECT RAISE(ABORT, 'BINDING_STALE') WHERE NEW.checked_at < OLD.checked_at
    OR (NEW.checked_at = OLD.checked_at AND NEW.state <> OLD.state);
END

CREATE TRIGGER binding_rises BEFORE INSERT ON binding BEGIN
  SELECT RAISE(ABORT, 'BINDING_STALE') WHERE NEW.generation <> 1 + (SELECT coalesce(max(generation), 0) FROM binding
    WHERE profile_id = NEW.profile_id AND seat_id = NEW.seat_id);
  SELECT RAISE(ABORT, 'HISTORY_FIXED') FROM binding WHERE NEW.state = 'active' AND state = 'active'
    AND (session_id = NEW.session_id OR (profile_id, seat_id) = (NEW.profile_id, NEW.seat_id));
END

CREATE TRIGGER binding_kept BEFORE DELETE ON binding BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER event_fixed BEFORE UPDATE ON event BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER event_kept BEFORE DELETE ON event BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER event_fits BEFORE INSERT ON event BEGIN
  SELECT RAISE(ABORT, 'HISTORY_FIXED') FROM event WHERE event_id = NEW.event_id OR seq = NEW.seq;
  SELECT RAISE(ABORT, 'STALE_EVENT') FROM task WHERE work_id = NEW.work_id AND last_event IS NOT NEW.prior_event_id;
  SELECT RAISE(ABORT, 'FENCED') FROM task WHERE work_id = NEW.work_id
    AND (NEW.fence <> fence + (NEW.action IN ('claimed','resumed'))
      OR (NEW.action NOT IN ('added','claimed','resumed') AND NEW.profile_id IS NOT claim_profile
          AND (SELECT kind FROM seat WHERE seat_id = NEW.actor_seat) <> 'coordinator'));
  SELECT RAISE(ABORT, 'NOT_PAIRED_REVIEWER') FROM task WHERE work_id = NEW.work_id
    AND NEW.action IN ('passed','failed') AND NEW.actor_seat <> reviewer;
  SELECT RAISE(ABORT, 'STALE_DIGEST') FROM task WHERE work_id = NEW.work_id
    AND NEW.action IN ('passed','failed') AND NEW.digest IS NOT revision;
  SELECT RAISE(ABORT, 'SELF_REVIEW') FROM event WHERE NEW.action IN ('passed','failed')
    AND work_id = NEW.work_id AND session_id = NEW.session_id
    AND actor_seat = (SELECT engineer FROM task WHERE work_id = NEW.work_id);
END

CREATE TRIGGER event_advances AFTER INSERT ON event
  BEGIN UPDATE task SET last_event = NEW.event_id WHERE work_id = NEW.work_id; END

CREATE TRIGGER task_once BEFORE INSERT ON task WHEN EXISTS(SELECT 1 FROM task WHERE work_id = NEW.work_id)
  BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER task_kept BEFORE DELETE ON task BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER task_same BEFORE UPDATE ON task
  WHEN (NEW.work_id, NEW.module, NEW.goal, NEW.engineer, NEW.reviewer)
    IS NOT (OLD.work_id, OLD.module, OLD.goal, OLD.engineer, OLD.reviewer)
  BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END

CREATE TRIGGER pass_needs_verdict BEFORE UPDATE ON task
  WHEN NEW.reviewed IS NOT NULL AND NOT EXISTS(SELECT 1 FROM event WHERE work_id = NEW.work_id
    AND action = 'passed' AND digest = NEW.reviewed AND actor_seat = NEW.reviewer)
  BEGIN SELECT RAISE(ABORT, 'NOT_REVIEWED'); END

CREATE TRIGGER claim_moves BEFORE UPDATE ON task
  WHEN (NEW.claim_profile, NEW.claim_generation, NEW.fence) IS NOT (OLD.claim_profile, OLD.claim_generation, OLD.fence)
BEGIN
  SELECT RAISE(ABORT, 'FENCED') WHERE NEW.fence <> OLD.fence + 1;
  SELECT RAISE(ABORT, 'NOT_CHECKPOINTED') WHERE OLD.claim_profile IS NOT NULL AND OLD.checkpoint_event IS NULL;
  SELECT RAISE(ABORT, 'EFFECT_UNRESOLVED') FROM effect WHERE work_id = OLD.work_id AND state IN ('intended','sent_unknown');
  SELECT RAISE(ABORT, 'BINDING_STALE') WHERE NOT EXISTS(SELECT 1 FROM binding JOIN profile USING(profile_id)
    WHERE profile_id = NEW.claim_profile AND seat_id = NEW.engineer AND generation = NEW.claim_generation
      AND state = 'active' AND enabled = 1);
END

CREATE TRIGGER effect_starts BEFORE INSERT ON effect BEGIN
  SELECT RAISE(ABORT, 'HISTORY_FIXED') FROM effect WHERE operation_id = NEW.operation_id
    OR ((work_id, kind, target, digest) = (NEW.work_id, NEW.kind, NEW.target, NEW.digest)
        AND state <> 'reconciled_not_done' AND (kind = 'release' OR fence = NEW.fence));
  SELECT RAISE(ABORT, 'EFFECT_STATE') WHERE NEW.state <> 'intended';
  SELECT RAISE(ABORT, 'STALE_DIGEST') FROM task WHERE work_id = NEW.work_id AND revision IS NOT NEW.digest;
  SELECT RAISE(ABORT, 'NOT_REVIEWED') FROM task WHERE work_id = NEW.work_id
    AND NEW.kind = 'release' AND reviewed IS NOT NEW.digest;
END

CREATE TRIGGER effect_moves BEFORE UPDATE ON effect
  WHEN (NEW.operation_id, NEW.work_id, NEW.kind, NEW.target, NEW.digest, NEW.fence)
    IS NOT (OLD.operation_id, OLD.work_id, OLD.kind, OLD.target, OLD.digest, OLD.fence)
    OR NOT ((OLD.state = 'intended' AND NEW.state IN ('sent_unknown','receipted','reconciled_done','reconciled_not_done'))
      OR (OLD.state = 'sent_unknown' AND NEW.state IN ('reconciled_done','reconciled_not_done'))
      OR (OLD.state = 'receipted' AND NEW.state = 'picked_up')
      OR (OLD.kind = 'send' AND (OLD.state, NEW.state) IN (VALUES ('receipted', 'sent_unknown'), ('sent_unknown', 'sent_unknown'),
        ('receipted', 'reconciled_not_done'), ('reconciled_done', 'picked_up'))))
  BEGIN SELECT RAISE(ABORT, 'EFFECT_STATE'); END

CREATE TRIGGER effect_kept BEFORE DELETE ON effect BEGIN SELECT RAISE(ABORT, 'HISTORY_FIXED'); END
"""

# What to do next when a database rule, not an earlier check, is what refused.
RULES = {
    "HISTORY_FIXED": "leave recorded history as it is; add a new record instead",
    "STALE_EVENT": "read status, then act on the task's last event",
    "FENCED": "stop: this profile no longer holds the task",
    "STALE_DIGEST": "read status and use the task's current revision",
    "NOT_REVIEWED": "get the paired reviewer's PASS on this exact revision first",
    "SELF_REVIEW": "have the paired reviewer's own session, which never engineered this task, give the verdict",
    "NOT_PAIRED_REVIEWER": "have the task's paired reviewer give the verdict",
    "NOT_CHECKPOINTED": "checkpoint the task's exact revision and next action first",
    "EFFECT_UNRESOLVED": "find out what the operation really did, then reconcile it with evidence; do not repeat it",
    "ROSTER_STALE": "load a newer roster of this profile; a later check of it is already recorded",
    "BINDING_STALE": "read roster check and use the seat's active binding",
    "EFFECT_STATE": "read status; this operation is already past that step",
}


class Refused(Exception):
    """The request is readable but not allowed now. Nothing was changed."""

    def __init__(self, code, step, **facts):
        super().__init__(step)
        self.code, self.step, self.facts = code, step, facts


def bad(code, message):
    raise contract.InputError(code, message)


def text(value):
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 500:
        raise ValueError("needs 1 to 500 characters without spaces around them")
    return value


def revision(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        raise ValueError("needs a full sha256 or git id, in small letters")
    return value


def moment(value):
    at = datetime.datetime.fromisoformat(text(value).replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("needs a time with its offset")
    return at.astimezone(datetime.timezone.utc).isoformat(timespec="microseconds")


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")


# ---- the store

CONNECTION = sqlite3.Connection  # tests put a failing one here


def connect(path, create=False):
    path = Path(path)
    if not create and not path.is_file():
        bad("STORE_UNREADABLE", "there is no store at that path; make one with init")
    try:
        db = sqlite3.connect(path, timeout=WAIT_MS / 1000, isolation_level=None, factory=CONNECTION)
    except sqlite3.OperationalError:
        bad("STORE_UNREADABLE", "the store could not be opened")
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        if not create and db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            bad("STORE_UNREADABLE", "that file is not a continuity store")
    except sqlite3.DatabaseError as problem:
        db.close()
        if "locked" in str(problem):
            raise Refused("STORE_BUSY", "try the same command again; nothing was changed") from None
        bad("STORE_UNREADABLE", "that file is not a continuity store")
    except contract.InputError:
        db.close()
        raise
    return db


def transaction(path, work, create=False, begin="BEGIN IMMEDIATE"):
    """Run work(db) completely or not at all. Readers pass "BEGIN" and see one moment of the store."""
    db = connect(path, create)
    try:
        db.execute(begin)
        value = work(db)
        db.execute("COMMIT")
        return value
    except sqlite3.IntegrityError as problem:
        code = str(problem)
        if code in RULES:
            raise Refused(code, RULES[code]) from None
        raise Refused("STORE_RULE", f"correct the request; the store does not allow it ({code})") from None
    except sqlite3.DatabaseError as problem:
        if "locked" in str(problem):
            raise Refused("STORE_BUSY", "try the same command again; nothing was changed") from None
        if "not a database" in str(problem) or "malformed" in str(problem):
            bad("STORE_UNREADABLE", "that file is not a usable continuity store")
        raise
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")
        db.close()


def one(db, sql, *values):
    return db.execute(sql, values).fetchone()


def every(db, sql, *values):
    return [dict(row) for row in db.execute(sql, values)]


# ---- seats, profiles and sessions

def load_json(path):
    try:
        return json.loads(Path(path).read_text("utf-8-sig"))
    except (OSError, ValueError):
        bad("FILE_UNREADABLE", f"{Path(path).name} is missing or is not readable JSON")


def fields(value, needed, where):
    if not isinstance(value, dict) or set(value) != set(needed):
        bad("FILE_INVALID", f"{where} needs exactly: {', '.join(needed)}")


def init(args):
    template = load_json(args.template)
    fields(template, ("seats",), "the template")
    if not isinstance(template["seats"], list):
        bad("FILE_INVALID", "seats must be a list")
    for seat in template["seats"]:
        fields(seat, ("id", "kind", "pair"), "a seat")
    seats = template["seats"]
    try:
        kinds = collections.Counter(seat["kind"] for seat in seats)
        ids = {text(seat["id"]) for seat in seats}
        pairs = {(seat["id"], seat["pair"]) for seat in seats if seat["kind"] in ("engineer", "reviewer")}
        reviewers = {seat["id"] for seat in seats if seat["kind"] == "reviewer"}
        lost = {seat["pair"] for seat in seats} - ids - {None}
    except (TypeError, ValueError):
        bad("TEMPLATE_INVALID", "seat ids and kinds must be text")
    if kinds != SHAPE or len(ids) != len(seats):
        bad("TEMPLATE_INVALID", "needs 1 coordinator, 5 engineers, 5 reviewers and 3 specialists, each id once")
    if lost or any((pair, seat) not in pairs or (seat in reviewers) == (pair in reviewers) for seat, pair in pairs):
        bad("TEMPLATE_INVALID", "each engineer and one reviewer must name each other, and any other pair must be a seat here")
    mark = contract.digest(sorted(seats, key=lambda seat: seat["id"]))

    def work(db):
        if one(db, "SELECT count(*) FROM sqlite_master")[0]:
            raise Refused("STORE_EXISTS", "use that store, or name a new file")
        for statement in SCHEMA.strip().split("\n\n"):
            db.execute(statement)
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        for seat in seats:
            db.execute("INSERT INTO seat(seat_id, kind, pair, template_digest) VALUES(?,?,?,?)",
                       (seat["id"], seat["kind"], seat["pair"], mark))
        return {"seats": len(seats), "template_digest": mark}
    return transaction(args.store, work, create=True), "load a profile's roster"


def read_roster(path):
    roster = load_json(path)
    fields(roster, ("profile", "bindings"), "the roster")
    fields(roster["profile"], ("id", "provider", "enabled", "verified_at"), "the profile")
    if type(roster["profile"]["enabled"]) is not bool or not isinstance(roster["bindings"], list):
        bad("FILE_INVALID", "enabled must be true or false, and bindings a list")
    try:
        text(roster["profile"]["id"]), text(roster["profile"]["provider"])
        roster["profile"]["verified_at"] = moment(roster["profile"]["verified_at"])
        for row in roster["bindings"]:
            fields(row, ("seat", "session", "state", "verified_at", "evidence_ref"), "a binding")
            text(row["seat"]), text(row["session"]), text(row["evidence_ref"])
            row["verified_at"] = moment(row["verified_at"])
            if row["state"] not in ("active", "reference", "retired"):
                raise ValueError("state must be active, reference or retired")
    except ValueError as problem:
        if isinstance(problem, contract.InputError):
            raise
        bad("FILE_INVALID", f"a roster value {problem}")
    return roster


def doubles(rows):
    """Two active sessions for one seat, one session in two active seats, or one session listed twice
    for the same seat. Never pick one."""
    listed = collections.Counter((row["seat"], row["session"]) for row in rows)
    twice = sorted({seat for (seat, _), n in listed.items() if n > 1})
    if twice:
        raise Refused("SEAT_DOUBLED", "correct the roster file so it lists each session once for a seat", seats=twice)
    live = [row for row in rows if row["state"] == "active"]
    for name, code in (("seat", "SEAT_DOUBLED"), ("session", "SESSION_DOUBLED")):
        twice = sorted(k for k, n in collections.Counter(row[name] for row in live).items() if n > 1)
        if twice:
            raise Refused(code, "correct the roster file so each active seat has one session of its own",
                          **{name + "s": twice})


def roster_load(args):
    """Take a newer roster file whole: afterwards the profile's active seats are exactly the file's."""
    roster = read_roster(args.file)
    me, rows = roster["profile"], roster["bindings"]
    doubles(rows)

    def work(db):
        known = one(db, "SELECT * FROM profile WHERE profile_id = ?", me["id"])
        if known and known["provider"] != me["provider"]:
            raise Refused("WRONG_PROFILE", "this profile id belongs to another provider; use its own id")
        if known:  # the database refuses an older file here, so it cannot turn the profile back on
            db.execute("UPDATE profile SET enabled = ?, verified_at = ? WHERE profile_id = ?",
                       (int(me["enabled"]), me["verified_at"], me["id"]))
        else:
            db.execute("INSERT INTO profile VALUES(?,?,?,?)", (me["id"], me["provider"], int(me["enabled"]), me["verified_at"]))
        # each seat's latest check before this file, whatever that check found
        latest = {row["seat_id"]: row["at"] for row in every(
            db, "SELECT seat_id, max(checked_at) AS at FROM binding WHERE profile_id = ? GROUP BY seat_id", me["id"])}
        fresh = []
        for row in sorted(rows, key=lambda row: row["state"] == "active"):  # let go of a seat before filling it
            if not one(db, "SELECT 1 FROM seat WHERE seat_id = ?", row["seat"]):
                raise Refused("UNKNOWN_SEAT", "use a seat id from the template", seat=row["seat"])
            past = every(db, "SELECT * FROM binding WHERE profile_id = ? AND seat_id = ? ORDER BY generation DESC",
                         me["id"], row["seat"])
            same = next((old for old in past if old["session_id"] == row["session"]), None)
            if same and same["state"] == row["state"]:  # confirmed: only the time of the check moves on
                db.execute("UPDATE binding SET checked_at = max(checked_at, ?) WHERE profile_id = ? AND seat_id = ? AND generation = ?",
                           (row["verified_at"], me["id"], row["seat"], same["generation"]))
                continue
            if row["seat"] in latest and row["verified_at"] <= latest[row["seat"]]:
                raise Refused("BINDING_STALE", "check the seat again; a check as late or later is already recorded", seat=row["seat"])
            old = same if same and same["state"] == "active" or same and row["state"] == "retired" else None
            if row["state"] != "active" and old:
                db.execute("UPDATE binding SET state = ?, checked_at = ? WHERE profile_id = ? AND seat_id = ? AND generation = ?",
                           (row["state"], row["verified_at"], me["id"], row["seat"], old["generation"]))
                continue
            if row["state"] == "active":  # retire first, so two seats may also swap sessions
                db.execute("UPDATE binding SET state = 'retired', checked_at = ? WHERE profile_id = ? AND seat_id = ? "
                           "AND state = 'active'", (row["verified_at"], me["id"], row["seat"]))
            fresh.append(row)
        for row in fresh:
            holder = one(db, "SELECT * FROM binding WHERE session_id = ? AND state = 'active'", row["session"])
            if holder and row["state"] == "active":
                raise Refused("SESSION_DOUBLED", "retire that session's other seat first, or use its own session",
                              seat=row["seat"], held=[holder["profile_id"], holder["seat_id"]])
            generation = 1 + one(db, "SELECT coalesce(max(generation), 0) FROM binding WHERE profile_id = ? AND seat_id = ?",
                                 me["id"], row["seat"])[0]
            db.execute("INSERT INTO binding VALUES(?,?,?,?,?,?,?,?)", (me["id"], row["seat"], generation, row["session"], row["state"],
                                                                       row["verified_at"], row["evidence_ref"], row["verified_at"]))
        named = {row["seat"] for row in rows if row["state"] == "active"}
        left = [row["seat_id"] for row in every(db, "SELECT seat_id FROM binding WHERE profile_id = ? AND state = 'active' "
                                                    "ORDER BY seat_id", me["id"]) if row["seat_id"] not in named]
        if left:
            raise Refused("SEAT_MISSING", "name every seat this profile holds; to let one go, list its session as "
                          "reference or retired", seats=left)
        return {"profile": me["id"], "new_bindings": len(fresh), "problems": gaps(db, me["id"])}
    delta = transaction(args.store, work)
    return delta, f"run roster check --profile {me['id']}"


def gaps(db, profile):
    """Seats without an active session in this profile, with the reason."""
    found = {}
    for row in every(db, """SELECT seat_id, (SELECT state FROM binding b WHERE b.seat_id = s.seat_id AND profile_id = ?
                            ORDER BY state = 'active' DESC, generation DESC LIMIT 1) AS state FROM seat s ORDER BY seat_id""", profile):
        if row["state"] != "active":
            found[row["seat_id"]] = f"BINDING_{row['state'].upper()}" if row["state"] else "SEAT_MISSING"
    return found


def usable_profile(db, profile):
    row = one(db, "SELECT * FROM profile WHERE profile_id = ?", profile)
    if not row:
        raise Refused("UNKNOWN_PROFILE", "load that profile's roster first", profile=profile)
    if not row["enabled"]:
        raise Refused("PROFILE_DISABLED", "use an enabled profile, or have its owner enable it", profile=profile)


def complete_roster(db, profile):
    usable_profile(db, profile)
    found = gaps(db, profile)
    if found:
        raise Refused(sorted(set(found.values())), "bind an active session to each seat named in problems", problems=found)


def roster_check(args):
    def work(db):
        complete_roster(db, args.profile)
        return {"profile": args.profile, "problems": {}, "seats": every(
            db, """SELECT seat_id, kind, pair, generation, verified_at, checked_at FROM seat JOIN binding USING(seat_id)
                   WHERE profile_id = ? AND state = 'active' ORDER BY seat_id""", args.profile)}
    return transaction(args.store, work, begin="BEGIN"), "the roster is complete"


def bound(db, profile, seat, generation):
    """The active binding the caller says it is, or a refusal that says what is wrong with it."""
    usable_profile(db, profile)
    if not one(db, "SELECT 1 FROM seat WHERE seat_id = ?", seat):
        raise Refused("UNKNOWN_SEAT", "use a seat id from the template", seat=seat)
    rows = every(db, "SELECT * FROM binding WHERE profile_id = ? AND seat_id = ? ORDER BY generation DESC", profile, seat)
    if not rows:
        raise Refused("SEAT_MISSING", "bind an active session to this seat first", seat=seat)
    live = next((row for row in rows if row["state"] == "active"), None)
    if not live:
        raise Refused(f"BINDING_{rows[0]['state'].upper()}", "bind an active session to this seat first", seat=seat)
    if live["generation"] != generation:
        raise Refused("BINDING_STALE", f"the active binding of {seat} is generation {live['generation']}; "
                      "only that session may act", seat=seat)
    return live


def session_of(store, profile, seat, generation):
    """The session bound to a seat, or None. For checking a claim about it; the caller must not pass it on."""
    row = transaction(store, lambda db: one(db, "SELECT session_id FROM binding WHERE profile_id = ? AND seat_id = ? AND generation = ?",
                                            profile, seat, generation), begin="BEGIN")
    return row and row["session_id"]


# ---- events and tasks

def write(args, work):
    """One request, one event, one transaction. work(db, task) -> what record() needs."""
    request = {k: v for k, v in vars(args).items() if k not in ("store", "settings", "settings_dir")}
    content = contract.digest(request)

    def act(db):
        seen = one(db, "SELECT * FROM event WHERE event_id = ?", args.event)
        if seen:
            if seen["content_digest"] != content:
                raise Refused("EVENT_CONFLICT", "that event id already records something else; use a new id",
                              event_id=args.event)
            return replay(db, seen)
        task = one(db, "SELECT * FROM task WHERE work_id = ?", args.work)
        if not task and args.action != "task":
            raise Refused("UNKNOWN_WORK", "add the task first, or correct the work id", work_id=args.work)
        prior = getattr(args, "prior", None)
        if task and prior and prior != task["last_event"]:
            raise Refused("STALE_EVENT", f"read status; the last event is {task['last_event']}",
                          expected=prior, last_event=task["last_event"])
        result = work(db, task)
        if isinstance(result, sqlite3.Row):  # an earlier event already did exactly this
            return replay(db, result)
        record(db, args, content, task, **result)
        return {**view(db, args.work), "event_id": args.event, "replayed": False}
    delta = transaction(args.store, act)
    return delta, delta["next"]


def replay(db, seen):
    now_at = view(db, seen["work_id"])
    permits = seen["action"] in ("claimed", "resumed", "effect_intended") or seen["action"] == "submitted" and seen["operation_id"]
    if permits:  # do not let a late repeat read as leave to act
        if seen["fence"] != now_at["fence"]:
            raise Refused("FENCED", "stop: that was recorded, but the task has since moved on", claim=now_at["claim"])
        bound(db, seen["profile_id"], seen["actor_seat"], seen["generation"])
    return {**now_at, "event_id": seen["event_id"], "replayed": True}


def record(db, args, content, task, *, actor, action, change=None, digest=None, evidence=None, note=None,
           operation=None, effect=None, keep_checkpoint=False):
    """The only writer of events and task changes. Ends any checkpoint unless told to keep it."""
    fence = task["fence"] if task else 0
    fence += action in ("claimed", "resumed")
    before = task and one(db, "SELECT at FROM event WHERE event_id = ?", task["last_event"])
    at = max(now(), before["at"]) if before else now()  # a clock set back must not reorder a task's events
    db.execute("""INSERT INTO event(event_id, prior_event_id, work_id, attempt_id, fence, actor_seat, profile_id, session_id,
                  generation, action, digest, operation_id, evidence_ref, note, at, content_digest)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (args.event, task and task["last_event"], args.work, f"{args.work}#{fence}", fence, actor["seat_id"],
                actor["profile_id"], actor["session_id"], actor["generation"], action, digest, operation, evidence, note,
                at, content))
    change = {**({} if keep_checkpoint else {"checkpoint_event": None}), **(change or {})}
    if task and change:
        db.execute(f"UPDATE task SET {', '.join(f'{name} = ?' for name in change)} WHERE work_id = ?",
                   (*change.values(), args.work))
    if effect:  # last, because it is checked against the task's new revision
        db.execute("INSERT INTO effect(operation_id, work_id, kind, target, digest, fence, state) VALUES(?,?,?,?,?,?,'intended')",
                   (operation, args.work, *effect, fence))


def holder(db, args, task, seat, *, coordinator=False):
    """The caller's binding, when its profile holds the claim. The coordinator may also act from a
    profile that never held the task, so a finished account cannot leave it stuck."""
    if task["claim_profile"] != args.profile:
        if one(db, "SELECT 1 FROM event WHERE work_id = ? AND profile_id = ? AND action IN ('claimed','resumed')",
               task["work_id"], args.profile):
            raise Refused("FENCED", f"stop: {task['claim_profile']} holds this task now", held_by=task["claim_profile"])
        if not coordinator and not task["claim_profile"]:
            raise Refused("NOT_CLAIMED", "claim the task first")
        if not coordinator:
            raise Refused("WRONG_PROFILE", f"only {task['claim_profile']} may act; it holds the claim",
                          held_by=task["claim_profile"])
    actor = bound(db, args.profile, seat, args.generation)
    if seat == task["engineer"] and actor["generation"] != task["claim_generation"]:
        raise Refused("CLAIM_IS_OLDER", "the claim belongs to this seat's earlier session; the coordinator checkpoints, "
                      f"then resume with generation {actor['generation']}")
    return actor


def lead(db, args, task):
    """The claiming engineer, or the coordinator."""
    seat = args.seat or task["engineer"]
    kind = one(db, "SELECT kind FROM seat WHERE seat_id = ?", seat)
    if seat != task["engineer"] and (not kind or kind["kind"] != "coordinator"):
        raise Refused("WRONG_SEAT", f"only {task['engineer']} or the coordinator may do this", seat=seat)
    return holder(db, args, task, seat, coordinator=seat != task["engineer"])


def not_blocked(task):
    if task["blocked_reason"]:
        raise Refused("TASK_BLOCKED", "clear the block with evidence, then unblock; other tasks are not held",
                      blocked_reason=task["blocked_reason"])


def unresolved(db, work, kind=None):
    return every(db, "SELECT operation_id, kind, target, state FROM effect WHERE work_id = ? AND state IN (?,?) "
                     "AND kind = coalesce(?, kind) ORDER BY operation_id", work, *OPEN, kind)


def no_unresolved(db, work, kind=None):
    waiting = unresolved(db, work, kind)
    if waiting:
        raise Refused("EFFECT_UNRESOLVED", f"find out what {waiting[0]['operation_id']} really did, then reconcile it; "
                      "do not repeat it", effects=waiting)


def not_yet_done(db, task, kind, target, digest, step):
    """One release per target and revision, and one send per attempt, unless the last one is known not to have happened."""
    same = one(db, """SELECT operation_id, kind, target, state FROM effect WHERE work_id = ? AND kind = ? AND target = ?
                      AND digest = ? AND state <> 'reconciled_not_done' AND (kind = 'release' OR fence = ?)""",
               task["work_id"], kind, target, digest, task["fence"])
    if same and same["state"] in OPEN:
        raise Refused("EFFECT_UNRESOLVED", f"find out what {same['operation_id']} really did, then reconcile it; "
                      "do not repeat it", effects=[dict(same)])
    if same:
        raise Refused("EFFECT_ALREADY_DONE", step, effects=[dict(same)])


def new_operation(db, operation):
    if operation and one(db, "SELECT 1 FROM effect WHERE operation_id = ?", operation):
        raise Refused("OPERATION_EXISTS", "read status; use a new operation id only for a new send or release")


def task_add(args):
    def work(db, task):
        if task:
            raise Refused("WORK_EXISTS", "use the existing task, or a new work id", work_id=args.work)
        seat = one(db, "SELECT * FROM seat WHERE seat_id = ?", args.engineer)
        if not seat or seat["kind"] != "engineer":
            raise Refused("WRONG_SEAT", "name an engineer seat from the template", seat=args.engineer)
        boss = one(db, "SELECT seat_id FROM seat WHERE kind = 'coordinator'")
        actor = bound(db, args.profile, boss["seat_id"], args.generation)
        db.execute("INSERT INTO task(work_id, module, goal, engineer, reviewer, state, next_action) VALUES(?,?,?,?,?,'ready',?)",
                   (args.work, args.module, args.goal, args.engineer, seat["pair"], f"{args.engineer}: claim it"))
        return {"actor": actor, "action": "added"}
    return write(args, work)


def claim(args):
    def work(db, task):
        if args.seat != task["engineer"]:
            raise Refused("WRONG_SEAT", f"only {task['engineer']} may claim this task", seat=args.seat)
        actor = bound(db, args.profile, args.seat, args.generation)
        if task["claim_profile"]:
            raise Refused("ALREADY_CLAIMED", "leave it with its holder; a handover needs a checkpoint and resume",
                          held_by=task["claim_profile"], fence=task["fence"])
        not_blocked(task)
        return {"actor": actor, "action": "claimed", "change": {
            "state": "claimed", "claim_profile": args.profile, "claim_generation": args.generation,
            "fence": task["fence"] + 1, "next_action": f"{args.seat}: submit an exact revision"}}
    return write(args, work)


def submit(args):
    def work(db, task):
        actor = holder(db, args, task, task["engineer"])
        not_blocked(task)
        no_unresolved(db, args.work, "release")
        if one(db, "SELECT 1 FROM effect WHERE work_id = ? AND kind = 'release' AND state <> 'reconciled_not_done'", args.work):
            raise Refused("ALREADY_RELEASED", "open a new task for a change to released work")
        verdict = one(db, "SELECT action FROM event WHERE work_id = ? AND digest = ? AND action IN ('passed','failed')",
                      args.work, args.digest)
        if args.digest == task["revision"]:
            raise Refused("SAME_REVISION", task["next_action"])
        if verdict and verdict["action"] == "failed":
            raise Refused("REVISION_FAILED", "fix it and submit a new revision; this one already failed review")
        new_operation(db, args.send)
        if args.send:
            not_yet_done(db, task, "send", task["reviewer"], args.digest,
                         "submit it without --send; this revision was already sent to the reviewer in this attempt")
        passed = bool(verdict)  # an unchanged revision keeps the PASS it already has
        step = f"{task['engineer']}: release this exact revision" if passed else f"{task['reviewer']}: review this exact revision"
        return {"actor": actor, "action": "submitted", "digest": args.digest, "evidence": args.evidence,
                "operation": args.send, "effect": args.send and ("send", task["reviewer"], args.digest), "change": {
                    "state": "passed" if passed else "in_review", "revision": args.digest,
                    "reviewed": args.digest if passed else None, "next_action": step}}
    return write(args, work)


def verdict(args):
    def work(db, task):
        if args.seat == task["engineer"]:
            raise Refused("SELF_REVIEW", f"{task['reviewer']} reviews this task, never its engineer")
        if args.seat != task["reviewer"]:
            raise Refused("NOT_PAIRED_REVIEWER", f"{task['reviewer']} is the paired reviewer", seat=args.seat)
        actor = holder(db, args, task, args.seat)
        not_blocked(task)
        if args.digest != task["revision"]:
            raise Refused("STALE_DIGEST", "review the task's current revision", revision=task["revision"])
        if task["state"] != "in_review":
            raise Refused("NOT_IN_REVIEW", f"this revision already has its verdict; {task['next_action']}")
        good = args.result == "pass"
        return {"actor": actor, "action": "passed" if good else "failed", "digest": args.digest, "evidence": args.evidence,
                "change": {"state": "passed" if good else "changes_needed", "reviewed": args.digest if good else None,
                           "next_action": f"{task['engineer']}: " + ("release this exact revision" if good else
                                                                     "fix it and submit a new revision")}}
    return write(args, work)


def checkpoint(args):
    def work(db, task):
        actor = lead(db, args, task)
        if not task["claim_profile"]:
            raise Refused("NOT_CLAIMED", "claim the task first; there is nothing to hand over")
        if args.artifact != task["revision"] or args.reviewed != task["reviewed"]:
            raise Refused("DIGEST_MISMATCH", "read status and checkpoint its exact revision and reviewed digest",
                          revision=task["revision"], reviewed=task["reviewed"])
        return {"actor": actor, "action": "checkpointed", "digest": args.artifact, "evidence": args.evidence,
                "note": args.next, "change": {"checkpoint_event": args.event, "next_action": args.next}}
    return write(args, work)


def resume(args):
    def work(db, task):
        done = one(db, "SELECT * FROM event WHERE work_id = ? AND action = 'resumed' AND fence = ?", args.work, task["fence"])
        if done and (done["profile_id"], done["generation"], done["evidence_ref"]) == (args.profile, args.generation, args.authority):
            return done
        if done and not task["checkpoint_event"]:
            raise Refused("ALREADY_RESUMED", f"leave it with {task['claim_profile']}; another handover needs a new checkpoint",
                          held_by=task["claim_profile"], fence=task["fence"])
        complete_roster(db, args.profile)
        actor = bound(db, args.profile, task["engineer"], args.generation)
        if not task["claim_profile"]:
            raise Refused("NOT_CLAIMED", "claim it; nothing has been handed over")
        if (task["claim_profile"], task["claim_generation"]) == (args.profile, args.generation):
            raise Refused("ALREADY_CLAIMED", "carry on: this session already holds the task")
        if not task["checkpoint_event"]:
            raise Refused("NOT_CHECKPOINTED", "checkpoint the task's exact revision and next action first")
        no_unresolved(db, args.work)
        return {"actor": actor, "action": "resumed", "digest": task["revision"], "evidence": args.authority,
                "note": task["next_action"], "change": {"claim_profile": args.profile, "claim_generation": args.generation,
                                                        "fence": task["fence"] + 1}}
    return write(args, work)


def block(args):
    def work(db, task):
        actor = lead(db, args, task)
        if task["blocked_reason"]:
            raise Refused("TASK_BLOCKED", "it is already blocked; unblock it before recording another reason",
                          blocked_reason=task["blocked_reason"])
        return {"actor": actor, "action": "blocked", "note": args.reason, "evidence": args.evidence, "keep_checkpoint": True,
                "change": {"blocked_reason": args.reason}}
    return write(args, work)


def unblock(args):
    def work(db, task):
        actor = lead(db, args, task)
        if not task["blocked_reason"]:
            raise Refused("NOT_BLOCKED", task["next_action"])
        return {"actor": actor, "action": "unblocked", "evidence": args.evidence, "keep_checkpoint": True,
                "change": {"blocked_reason": None}}
    return write(args, work)


# ---- sends and releases

def awaits(task, effects, operation):
    """Whether the task's next action follows this operation: the latest send to the reviewer of the revision in review.
    A send to another seat, or of another revision, never counts. effects are the task's own, oldest first."""
    sends = [effect["operation_id"] for effect in effects
             if (effect["kind"], effect["target"], effect["digest"]) == ("send", task["reviewer"], task["revision"])]
    return task["state"] == "in_review" and not task["checkpoint_event"] and sends[-1:] == [operation]


def in_review(db, task, operation=None):
    """The next action while the latest send of the revision in review stands, or None when the task has moved on.
    The send is the one named, or one about to be recorded."""
    effects = every(db, "SELECT operation_id, kind, target, digest FROM effect WHERE work_id = ? ORDER BY rowid", task["work_id"])
    if awaits(task, effects, operation) or operation is None and task["state"] == "in_review":
        return f"{task['reviewer']}: review this exact revision"


def effect_intend(args):
    def work(db, task):
        actor = holder(db, args, task, task["engineer"])
        not_blocked(task)
        if args.digest != task["revision"]:
            raise Refused("STALE_DIGEST", "use the task's current revision", revision=task["revision"])
        if args.kind == "release" and args.digest != task["reviewed"]:
            raise Refused("NOT_REVIEWED", RULES["NOT_REVIEWED"])
        if args.kind == "send" and not one(db, "SELECT 1 FROM seat WHERE seat_id = ?", args.target):
            raise Refused("UNKNOWN_SEAT", "send to a seat id from the template", seat=args.target)
        new_operation(db, args.operation)
        no_unresolved(db, args.work)
        not_yet_done(db, task, args.kind, args.target, args.digest, "do not repeat it; it is recorded as done")
        step = in_review(db, task) if args.kind == "send" and args.target == task["reviewer"] else None
        return {"actor": actor, "action": "effect_intended", "digest": args.digest, "operation": args.operation,
                "change": {"next_action": step} if step else {},
                "effect": (args.kind, args.target, args.digest), "evidence": getattr(args, "evidence", None)}
    return write(args, work)


def move_effect(args, states, who, state, step=None):
    """Move one recorded effect on. The task keeps any checkpoint: its revision has not changed."""
    def work(db, task):
        effect = one(db, "SELECT * FROM effect WHERE operation_id = ? AND work_id = ?", args.operation, args.work)
        if not effect:
            raise Refused("UNKNOWN_OPERATION", "read status and use an operation id of this task", operation_id=args.operation)
        actor = who(db, task, effect)
        if effect["state"] not in states:
            if effect["state"] in OPEN:
                raise Refused("EFFECT_UNRESOLVED", "find out what it really did, then reconcile it with evidence; do not repeat it",
                              effect_state=effect["state"])
            raise Refused("EFFECT_STATE", RULES["EFFECT_STATE"], effect_state=effect["state"])
        db.execute("UPDATE effect SET state = ?, evidence_ref = coalesce(?, evidence_ref) WHERE operation_id = ?",
                   (state, args.evidence, args.operation))
        said = step and step(effect, task)
        after = said or in_review(db, task, args.operation)
        return {"actor": actor, "action": f"effect_{state}", "digest": effect["digest"], "operation": args.operation,
                "evidence": args.evidence, "keep_checkpoint": True, "note": said, "change": {"next_action": after} if after else {}}
    return write(args, work)


def effect_record(args):
    if args.outcome != "unknown" and not args.evidence:
        bad("USAGE", f"{args.outcome} needs --evidence; without one, record the outcome as unknown")
    held = args.outcome == "held"  # set aside at the recipient, so in doubt again even after a transport receipt

    def who(db, task, effect):
        if held and effect["kind"] != "send":
            raise Refused("EFFECT_STATE", "only a send can be held by its recipient", effect_state=effect["state"])
        return holder(db, args, task, task["engineer"])

    def step(effect, task):
        if args.outcome == "receipted" and effect["kind"] == "release":  # it must not be released again
            return f"{task['engineer']}: read back {effect['target']}"
    return move_effect(args, ("intended", "sent_unknown", "receipted") if held else ("intended",), who,
                       "receipted" if args.outcome == "receipted" else "sent_unknown", step)


def effect_pickup(args):
    def who(db, task, effect):
        seat = effect["target"] if effect["kind"] == "send" else task["engineer"]
        if args.seat != seat:
            raise Refused("WRONG_SEAT", f"only {seat} may record this pickup", seat=args.seat)
        send_only(effect, "reconciled_done")
        return holder(db, args, task, seat)
    return move_effect(args, ("receipted", "reconciled_done"), who, "picked_up")


def send_only(effect, state):
    """A send may take this step from this state; a release may not."""
    if effect["kind"] != "send" and effect["state"] == state:
        raise Refused("EFFECT_STATE", RULES["EFFECT_STATE"], effect_state=state)


def effect_reconcile(args):
    def who(db, task, effect):
        send_only(effect, "receipted")
        return lead(db, args, task)
    # a transport receipt is not delivery: the recipient's side may still drop the message
    return move_effect(args, OPEN + (("receipted",) if args.outcome == "not-done" else ()), who,
                       f"reconciled_{args.outcome.replace('-', '_')}", lambda effect, task: args.next)


# ---- reading

def view(db, work):
    task = dict(one(db, "SELECT * FROM task WHERE work_id = ?", work))
    effects = every(db, "SELECT operation_id, kind, target, digest, state, evidence_ref, fence FROM effect "
                        "WHERE work_id = ? ORDER BY rowid", work)
    waiting = [effect["operation_id"] for effect in effects if effect["state"] in OPEN]
    held = (["TASK_BLOCKED"] if task["blocked_reason"] else []) + (["EFFECT_UNRESOLVED"] if waiting else [])
    return {"work_id": work, "module": task["module"], "goal": task["goal"], "state": task["state"],
            "engineer": task["engineer"], "reviewer": task["reviewer"], "revision": task["revision"], "reviewed": task["reviewed"],
            "claim": task["claim_profile"] and {"profile": task["claim_profile"], "generation": task["claim_generation"]},
            "fence": task["fence"], "checkpoint_event": task["checkpoint_event"], "last_event": task["last_event"],
            "blocked_reason": task["blocked_reason"], "effects": effects, "held": held, "next_action": task["next_action"],
            "next": f"clear the block: {task['blocked_reason']}" if task["blocked_reason"] else
                    f"record what {waiting[0]} did, or reconcile it with evidence; do not repeat it" if waiting else task["next_action"]}


def status(args):
    def work(db):
        if args.work and not one(db, "SELECT 1 FROM task WHERE work_id = ?", args.work):
            raise Refused("UNKNOWN_WORK", "correct the work id", work_id=args.work)
        names = [args.work] if args.work else [row["work_id"] for row in every(db, "SELECT work_id FROM task ORDER BY work_id")]
        delta = {"tasks": [view(db, name) for name in names]}
        if args.work:
            delta["events"] = every(db, "SELECT * FROM event WHERE work_id = ? ORDER BY seq", args.work)
        return delta
    delta = transaction(args.store, work, begin="BEGIN")
    ready = sorted(delta["tasks"], key=lambda row: bool(row["held"]))
    return delta, f"{ready[0]['next']} ({ready[0]['work_id']})" if ready else "add a task"


EXPORTED = {"claimed": "claimed", "submitted": "submitted", "passed": "passed", "failed": "failed",
            "effect_receipted": "released", "effect_reconciled_done": "released"}


def export_delivery(args):
    """Items and events as `delivery status` reads them. It has no word for "uncertain", so held says it.
    A module stands for its page, and nothing here is ever exported as served: no page was read."""
    def work(db):
        rows = every(db, "SELECT e.*, f.kind AS effect_kind FROM event e LEFT JOIN effect f USING(operation_id) ORDER BY seq")
        events = []
        for row in rows:
            action = EXPORTED.get(row["action"])
            if not action or (action == "released" and row["effect_kind"] != "release"):
                continue
            event = {"id": row["event_id"], "item": row["work_id"], "seq": row["seq"], "at": row["at"],
                     "by": row["actor_seat"], "action": action, "ref": row["evidence_ref"] or row["event_id"]}
            events.append(event if action == "claimed" else {**event, "revision": row["digest"]})
        tasks = [view(db, row["work_id"]) for row in every(db, "SELECT work_id FROM task ORDER BY work_id")]
        return {"items": [{"id": task["work_id"], "engineer": task["engineer"], "reviewer": task["reviewer"],
                           "pages": [task["module"]]} for task in tasks], "events": events}, \
            {task["work_id"]: task["held"] for task in tasks if task["held"]}
    store, held = transaction(args.store, work, begin="BEGIN")
    try:
        with open(args.out, "x", encoding="utf-8", newline="\n") as out:
            json.dump(store, out, indent=1)
    except FileExistsError:
        raise Refused("OUT_EXISTS", "name a new file; nothing older is overwritten") from None
    except OSError:
        bad("FILE_UNREADABLE", "the export file could not be written")
    return {"items": len(store["items"]), "events": len(store["events"]), "export_digest": contract.digest(store), "held": held}, (
        "do not act on delivery status for the held tasks; read status here" if held else "run delivery status on the export")


# ---- the command

def add_arguments(parser):
    actions = parser.add_subparsers(dest="action", required=True, metavar="action")

    def command(under, name, run_it, *options, **fixed):
        one_command = under.add_parser(name, allow_abbrev=False)
        one_command.add_argument("--store", metavar="FILE", help='the store; or "store" in the settings')
        for option in options:
            needed = not option.endswith("?")
            option = option.rstrip("?")
            if option in ("work", "file"):
                one_command.add_argument(option, type=text, nargs=None if needed else "?")
            else:
                kind = {"generation": int, "digest": revision, "artifact": revision, "reviewed": revision}.get(option, text)
                one_command.add_argument(f"--{option}", required=needed, type=kind, choices=fixed.get(option))
        one_command.set_defaults(handler=run_it.__name__)
        return one_command

    def group(name):
        return actions.add_parser(name, allow_abbrev=False).add_subparsers(dest="step", required=True, metavar="step")

    me = ("work", "profile", "generation", "event", "prior?")
    command(actions, "init", init, "template")
    roster = group("roster")
    command(roster, "load", roster_load, "file")
    command(roster, "check", roster_check, "profile")
    command(group("task"), "add", task_add, "work", "module", "goal", "engineer", "profile", "generation", "event")
    command(actions, "claim", claim, *me, "seat")
    command(actions, "submit", submit, *me, "digest", "evidence?", "send?")
    command(actions, "verdict", verdict, *me, "seat", "digest", "result", "evidence", result=("pass", "fail"))
    command(actions, "checkpoint", checkpoint, "work", "profile", "generation", "event", "prior", "artifact?", "reviewed?",
            "next", "seat?", "evidence?")
    command(actions, "resume", resume, *me, "authority")
    command(actions, "block", block, *me, "reason", "seat?", "evidence?")
    command(actions, "unblock", unblock, *me, "evidence", "seat?")
    effect = group("effect")
    intend = command(effect, "intend", effect_intend, *me, "operation", "kind", "target", "digest", kind=("send", "release"))
    # left out of the request when not given, so an intent recorded before this option existed still repeats as itself
    intend.add_argument("--evidence", type=text, default=argparse.SUPPRESS)
    command(effect, "record", effect_record, *me, "operation", "outcome", "evidence?", outcome=("receipted", "unknown", "held"))
    command(effect, "pickup", effect_pickup, *me, "operation", "seat", "evidence")
    command(effect, "reconcile", effect_reconcile, *me, "operation", "outcome", "evidence", "next", "seat?",
            outcome=("done", "not-done"))
    command(actions, "status", status, "work?")
    command(actions, "export-delivery", export_delivery, "out")


def run(args):
    if not args.store:
        if not isinstance(args.settings.get("store"), str):
            bad("NO_STORE", 'name a store with --store, or "store" in the settings')
        args.store = str(args.settings_dir / args.settings["store"])
    asked = {k: v for k, v in vars(args).items() if k not in ("store", "settings", "settings_dir", "handler")}
    name = ".".join(filter(None, ("continuity", args.action, getattr(args, "step", None))))
    try:
        delta, step = globals()[args.handler](args)
    except Refused as no:
        return contract.receipt(name, contract.digest(asked), "blocked", next_action=no.step, delta=no.facts,
                                reason_codes=[no.code] if isinstance(no.code, str) else no.code)
    return contract.receipt(name, contract.digest(asked), "usable", next_action=step, delta=delta,
                            evidence_refs=[ref for ref in (getattr(args, "evidence", None), getattr(args, "authority", None)) if ref])


def main(argv=None):
    from fleet_ai import cli
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = cli.Parser(prog="continuity", description=__doc__, allow_abbrev=False,
                        formatter_class=cli.argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    try:
        args = parser.parse_args([word for word in argv if word != "--json"])
        args.settings, args.settings_dir = {}, Path.cwd()
        value = run(args)
    except contract.InputError as problem:
        value = cli.failed(argv, problem.code, str(problem))
    except Exception as problem:
        value = cli.failed(argv, "INTERNAL_ERROR", f"{type(problem).__name__}: {problem}")
    cli.show(value, "--json" in argv)
    return contract.EXIT_CODES[value["status"]]


if __name__ == "__main__":
    sys.exit(main())
