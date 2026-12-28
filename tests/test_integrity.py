"""Failures at every write, killed processes, real races, and the database's own refusals."""
import json
import sqlite3
import subprocess
import sys
import unittest

from support import ENV, FIXTURES, R1, R2, ROOT, TABLES, StoreCase, continuity


class Failing(sqlite3.Connection):
    """Fails at the chosen write statement, before it runs or just after."""
    at, after, seen = 0, False, 0

    def execute(self, statement, *values):
        if not statement.lstrip().startswith(("INSERT", "UPDATE", "CREATE", "COMMIT", "PRAGMA application_id =")):
            return super().execute(statement, *values)
        Failing.seen += 1
        # a COMMIT that ran is done, so it can only fail before
        if Failing.seen == Failing.at and (not Failing.after or statement == "COMMIT"):
            raise sqlite3.OperationalError("made-up disk failure")
        value = super().execute(statement, *values)
        if Failing.seen == Failing.at:
            raise sqlite3.OperationalError("made-up disk failure")
        return value


class Failures(StoreCase):
    def steps(self):
        """Every kind of write once, in an order that works."""
        me = {"profile": "profile-a", "generation": 1}
        you = {"profile": "profile-b", "generation": 1}
        W = "W-1"
        yield "roster load", (self.roster("a", lambda v: v["bindings"][5].update(session="made-up-new")),), {}
        yield "task add", (W,), {**me, "module": "m", "goal": "g", "engineer": "engineer-1"}
        yield "claim", (W,), {**me, "seat": "engineer-1"}
        yield "submit", (W,), {**me, "digest": R1, "send": "op-1"}
        yield "effect record", (W,), {**me, "operation": "op-1", "outcome": "receipted", "evidence": "x"}
        yield "effect pickup", (W,), {**me, "operation": "op-1", "seat": "reviewer-1", "evidence": "x"}
        yield "verdict", (W,), {**me, "seat": "reviewer-1", "digest": R1, "result": "pass", "evidence": "x"}
        yield "block", (W,), {**me, "reason": "x"}
        yield "unblock", (W,), {**me, "evidence": "x"}
        yield "effect intend", (W,), {**me, "operation": "op-2", "kind": "release", "target": "m", "digest": R1}
        yield "effect record", (W,), {**me, "operation": "op-2", "outcome": "unknown"}
        yield "effect reconcile", (W,), {**me, "operation": "op-2", "outcome": "not-done", "evidence": "x", "next": "x"}
        yield "checkpoint", (W,), {**me, "artifact": R1, "reviewed": R1, "prior": None, "next": "x"}
        yield "resume", (W,), {**you, "authority": "x"}

    def fail_everywhere(self, action, where, named):
        """Fail at write 1, 2, 3... until it gets through. Returns how many failures were tried."""
        tried = 0
        for after in (False, True):
            for at in range(1, 200):
                Failing.at, Failing.after, Failing.seen = at, after, 0
                before = self.rows() if action != "init" else None
                continuity.CONNECTION = Failing
                try:
                    if after and at > last:
                        break
                    self.do(action, *where, **named)
                    self.fail("no failure happened") if after else None
                except sqlite3.OperationalError as problem:
                    self.assertIn("made-up", str(problem))
                    tried += 1
                    if action == "init":
                        self.assertEqual(self.sql("SELECT count(*) FROM sqlite_master"), [(0,)])
                    else:
                        self.assertEqual(self.rows(), before, (action, at, after))
                    continue
                finally:
                    continuity.CONNECTION = sqlite3.Connection
                last = Failing.seen
                if action == "init":
                    self.store.unlink()
                    break
                self.rewind(before)
                break
        return tried

    def rewind(self, before):
        """Put back the copy taken before the write that got through, so it can fail the other way too."""
        self.store.write_bytes(self.saved)
        self.assertEqual(self.rows(), before)

    def test_every_write_step_of_every_operation(self):
        total = 0
        for action, where, named in self.steps():
            with self.subTest(action=action):
                if action != "roster load":
                    named["event"] = self.event()
                if "prior" in named:
                    named["prior"] = self.task()["last_event"]
                self.saved = self.store.read_bytes()
                tried = self.fail_everywhere(action, where, named)
                self.assertGreaterEqual(tried, 4)
                total += tried
                self.ok(action, *where, **named)  # the store is still usable, and the same request now works
        self.assertEqual(self.task()["claim"]["profile"], "profile-b")
        self.assertGreater(total, 70)

    def test_init_is_whole_or_nothing(self):
        self.store = self.folder / "new.db"
        self.assertGreater(self.fail_everywhere("init", (), {"template": FIXTURES / "seats.json"}), 60)
        self.ok("init", template=FIXTURES / "seats.json")


CHILD = """
import sqlite3, sys, time
sys.path.insert(0, sys.argv[1])
import continuity
stop = int(sys.argv[2])
class Stopping(sqlite3.Connection):
    seen = 0
    def execute(self, statement, *values):
        if statement.startswith("BEGIN"):
            super().execute("PRAGMA cache_size = 1")   # so unfinished pages really reach the file
        write = statement.lstrip().startswith(("INSERT", "UPDATE", "COMMIT"))
        Stopping.seen += write
        if statement != "COMMIT":
            value = super().execute(statement, *values)
        if write and (Stopping.seen == stop or statement == "COMMIT"):
            print("stopped at " + statement.split()[0], flush=True)
            time.sleep(60)
        return value
continuity.CONNECTION = Stopping
continuity.main(sys.argv[3:])
"""

RACER = """
import sys
sys.path.insert(0, sys.argv[1])
import continuity
print("ready", flush=True)
sys.stdin.readline()
sys.exit(continuity.main(sys.argv[2:]))
"""


class Processes(StoreCase):
    profiles = "abc"

    def child(self, code, *words):
        return subprocess.Popen([sys.executable, "-B", "-c", code, str(ROOT), *words], env=ENV, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def test_a_process_killed_inside_the_transaction_leaves_nothing_behind(self):
        self.add()
        self.yes("claim", seat="engineer-1")
        where, named = self.act("submit", digest=R1, send="op-1")
        before, disturbed = self.rows(), 0
        for stop in (1, 2, 3, 4):  # after the event, the task, the effect, and just before COMMIT
            saved = self.store.read_bytes()
            child = self.child(CHILD, str(stop), *self.words(*where, **named))
            said = child.stdout.readline()
            self.assertTrue(said.startswith("stopped at"), said)
            child.kill()
            child.communicate()
            disturbed += self.store.read_bytes() != saved
            self.assertEqual(self.rows(), before, said)
        self.assertGreater(disturbed, 0, "no kill left half-written pages, so recovery was not exercised")
        self.assertEqual(self.sql("PRAGMA integrity_check"), [("ok",)])
        self.assertFalse(self.ok(*where, **named)["replayed"])

    def race(self, requests):
        children = [self.child(RACER, *self.words(*where, **named), "--json") for where, named in requests]
        for child in children:
            self.assertEqual(child.stdout.readline().strip(), "ready")
        for child in children:
            child.stdin.write("go\n")
            child.stdin.flush()
        out = [json.loads(child.communicate(timeout=60)[0]) for child in children]
        return [v for v in out if v["status"] == "usable"], [v for v in out if v["status"] != "usable"]

    def test_competing_claims_have_one_winner(self):
        for n in range(1, 4):
            work = f"W-{n}"
            self.add(work, n)
            won, lost = self.race([self.act("claim", work, profile=f"profile-{x}", seat=f"engineer-{n}") for x in "abcabc"])
            self.assertEqual((len(won), len(lost)), (1, 5))
            self.assertEqual({tuple(v["reason_codes"]) for v in lost}, {("ALREADY_CLAIMED",)})
            self.assertEqual([e["action"] for e in self.events(work)], ["added", "claimed"])
            self.assertEqual(self.task(work)["claim"], won[0]["delta"]["claim"])

    def test_competing_resumes_have_one_winner(self):
        for n in range(1, 4):
            work = f"W-{n}"
            self.passed(work, n)
            self.checkpoint(work)
            won, lost = self.race([self.act("resume", work, profile=f"profile-{x}", authority=f"made-up:yes {i}")
                                   for i, x in enumerate("bcbcbc")])
            self.assertEqual((len(won), len(lost)), (1, 5))
            self.assertEqual({tuple(v["reason_codes"]) for v in lost}, {("ALREADY_RESUMED",)})
            task = self.task(work)
            self.assertEqual((task["fence"], task["reviewed"], task["claim"]), (2, R1, won[0]["delta"]["claim"]))

    def test_the_same_event_sent_six_times_at_once_is_recorded_once(self):
        self.add()
        won, lost = self.race([self.act("claim", seat="engineer-1")] * 6)
        self.assertEqual((len(won), len(lost)), (6, 0))
        self.assertEqual(sum(not v["delta"]["replayed"] for v in won), 1)
        self.assertEqual(len(self.events()), 2)


class DatabaseRules(StoreCase):
    """Written straight to the database, past every check in the command."""

    def test_the_database_itself_refuses(self):
        self.passed()
        self.yes("effect intend", operation="op-1", kind="release", target="m", digest=R1)
        event = ("INSERT INTO event(event_id, prior_event_id, work_id, attempt_id, fence, actor_seat, profile_id, session_id, "
                 "generation, action, digest, evidence_ref, at, content_digest) VALUES('x', {prior}, 'W-1', 'a', {fence}, "
                 "'{seat}', 'profile-{p}', 'made-up-{s}', 1, '{action}', '{digest}', 'x', 'x', 'x')")
        usual = {"prior": f"'{self.task()['last_event']}'", "fence": 1, "seat": "engineer-1", "p": "a", "s": "a-engineer-1",
                 "action": "submitted", "digest": R1}
        binding = "INSERT INTO binding VALUES('profile-a', '{}', {}, '{}', 'active', 'x', 'x', 'x')"
        cases = {
            "engineer whose reviewer names another": ("FOREIGN KEY", "INSERT INTO seat(seat_id, kind, pair, template_digest) VALUES('engineer-9','engineer','reviewer-1','x')"),
            "turn a profile off without a newer check": ("ROSTER_STALE", "UPDATE profile SET enabled = 0"),
            "edit an event": ("HISTORY_FIXED", "UPDATE event SET note = 'x'"),
            "delete an event": ("HISTORY_FIXED", "DELETE FROM event"),
            "delete a binding": ("HISTORY_FIXED", "DELETE FROM binding"),
            "edit a binding's session": ("HISTORY_FIXED", "UPDATE binding SET session_id = 'x' WHERE seat_id = 'engine'"),
            "forget a later check": ("BINDING_STALE", "UPDATE binding SET checked_at = '2000' WHERE seat_id = 'engine'"),
            "change a binding's state without a newer check": ("BINDING_STALE", "UPDATE binding SET state = 'retired'"),
            "second active binding": ("HISTORY_FIXED", binding.format("engine", 2, "x")),
            "session in two seats": ("HISTORY_FIXED", binding.format("engine", 2, "made-up-a-filings")),
            "skip a generation": ("BINDING_STALE", binding.format("engine", 5, "x")),
            "fork after an old event": ("STALE_EVENT", event.format(**{**usual, "prior": "'ev-1'"})),
            "no prior event": ("STALE_EVENT", event.format(**{**usual, "prior": "NULL"})),
            "old fence": ("FENCED", event.format(**{**usual, "fence": 0})),
            "other profile": ("FENCED", event.format(**{**usual, "p": "b", "s": "b-engineer-1"})),
            "session of another seat": ("FOREIGN KEY", event.format(**{**usual, "s": "a-filings"})),
            "verdict by another reviewer": ("NOT_PAIRED_REVIEWER", event.format(**{**usual, "seat": "reviewer-2", "s": "a-reviewer-2", "action": "passed"})),
            "verdict on another digest": ("STALE_DIGEST", event.format(**{**usual, "seat": "reviewer-1", "s": "a-reviewer-1", "action": "passed", "digest": R2})),
            "PASS without a verdict": ("NOT_REVIEWED", f"UPDATE task SET revision = '{R2}', reviewed = '{R2}'"),
            "PASS on another digest": ("NOT_REVIEWED", f"UPDATE task SET reviewed = '{R2}'"),
            "move the claim with no checkpoint": ("NOT_CHECKPOINTED", "UPDATE task SET claim_profile = 'profile-b', fence = 2"),
            "move the claim without the fence": ("FENCED", "UPDATE task SET claim_profile = 'profile-b'"),
            "lower the fence": ("FENCED", "UPDATE task SET fence = 0"),
            "change the reviewer": ("HISTORY_FIXED", "UPDATE task SET reviewer = 'reviewer-2', reviewed = NULL, state = 'in_review'"),
            "delete the task": ("HISTORY_FIXED", "DELETE FROM task"),
            "receipt without evidence": ("CHECK", "UPDATE effect SET state = 'receipted'"),
            "pickup before a receipt": ("EFFECT_STATE", "UPDATE effect SET state = 'picked_up', evidence_ref = 'x'"),
            "delete an effect": ("HISTORY_FIXED", "DELETE FROM effect"),
            "second release": ("HISTORY_FIXED", f"INSERT INTO effect(operation_id, work_id, kind, target, digest, fence, state) VALUES('op-2','W-1','release','m','{R1}',1,'intended')"),
            "send to no seat": ("FOREIGN KEY", f"INSERT INTO effect(operation_id, work_id, kind, target, digest, fence, state) VALUES('op-2','W-1','send','nobody','{R1}',1,'intended')"),
        }
        for table in TABLES:  # REPLACE would delete the old row without the delete triggers seeing it
            names = [row[1] for row in self.sql(f"PRAGMA table_info({table})")]  # leaves out generated columns
            cases[f"replace a row of {table}"] = ("HISTORY_FIXED|BINDING_STALE",
                f"REPLACE INTO {table}({', '.join(names)}) SELECT {', '.join(names)} FROM {table} LIMIT 1")
        cases["replace an event, with a new number and the right prior"] = ("HISTORY_FIXED", event.format(**usual).replace(
            "INSERT", "REPLACE").replace("VALUES('x'", "VALUES('ev-2'"))
        cases["replace a release under a new operation"] = ("HISTORY_FIXED", cases["second release"][1].replace("INSERT", "REPLACE"))
        cases["replace the binding that has a session"] = ("HISTORY_FIXED", cases["session in two seats"][1].replace("INSERT", "REPLACE"))
        before = self.rows()
        for name, (rule, statement) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(sqlite3.IntegrityError, f"^({rule})"):
                self.sql(statement)
        self.assertEqual(self.rows(), before)
        self.checkpoint()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "^EFFECT_UNRESOLVED"):
            self.sql("UPDATE task SET claim_profile = 'profile-b', fence = 2")

    def test_the_database_lets_only_a_send_be_held_dropped_or_found(self):
        move = "UPDATE effect SET state = '{}', evidence_ref = 'x'"
        steps = {"receipted": ("sent_unknown", "reconciled_not_done"), "sent_unknown": ("sent_unknown",), "reconciled_done": ("picked_up",)}
        work = 0
        for kind in ("release", "send"):
            for before, afters in steps.items():
                for after in afters:
                    work += 1
                    name, lane = f"W-{work}", (work - 1) % 5 + 1
                    self.passed(name, lane)
                    self.yes("effect intend", name, operation=f"op-{work}", kind=kind, target="m" if kind == "release" else f"reviewer-{lane}", digest=R1)
                    where = f" WHERE operation_id = 'op-{work}'"
                    self.sql(move.format(before) + where)
                    with self.subTest(kind=kind, before=before, after=after):
                        if kind == "send":
                            self.sql(move.format(after) + where)
                        else:
                            with self.assertRaisesRegex(sqlite3.IntegrityError, "^EFFECT_STATE"):
                                self.sql(move.format(after) + where)

    def test_files_that_are_not_a_store(self):
        for name, content in (("text.db", b"not a database, only some words" * 40), ("empty.db", b"")):
            self.store = self.folder / name
            self.store.write_bytes(content)
            with self.assertRaises(continuity.contract.InputError):
                self.do("status")
            self.assertEqual(self.store.read_bytes(), content)
        self.store = self.folder / "absent.db"
        with self.assertRaises(continuity.contract.InputError):
            self.do("status")
        self.assertFalse(self.store.exists())


if __name__ == "__main__":
    unittest.main()
