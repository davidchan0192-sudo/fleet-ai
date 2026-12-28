"""Replaying any file again, or after an interruption, gives the same store and the same outcome for every event."""
import argparse
import collections
import itertools
import random
import sqlite3
import unittest
from unittest import mock

from support import R1, R2, continuity
from fleet_ai.commands import handoff
import test_handoff as shared
from test_handoff import StoreCase, contract, demo, quick

CONNECT = handoff.continuity.connect
WORKS = ("W-1", "W-2")


class Kept(sqlite3.Connection):
    """A store in memory that stays open: the same schema and statements as a file, without opening it for every event."""
    def close(self):
        pass


class Replay(StoreCase):
    make, file, call = shared.Handoff.make, shared.Handoff.file, shared.Handoff.call

    def setUp(self):
        super().setUp()
        quick(self)
        for lane in (1, 2):
            self.yes("task add", f"W-{lane}", module="m", goal="g", engineer=f"engineer-{lane}")
            self.yes("claim", f"W-{lane}", seat=f"engineer-{lane}")
        self.claimed = {work: self.task(work)["last_event"] for work in WORKS}
        self.clean, self.db = self.store.read_bytes(), None
        for module in (continuity, handoff.continuity):  # the tests load the file by itself as well as from the package
            change = mock.patch.object(module, "connect", lambda path, create=False: self.db)
            change.start()
            self.addCleanup(change.stop)
        words = mock.patch("argparse._", str)  # it looks for a translation on disk at every parse
        words.start()
        self.addCleanup(words.stop)
        self.addCleanup(lambda: sqlite3.Connection.close(self.db))
        self.fresh()

    def fresh(self):
        if self.db:
            sqlite3.Connection.close(self.db)
        self.db = sqlite3.connect(":memory:", isolation_level=None, factory=Kept)
        self.db.deserialize(self.clean)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")

    def sql(self, statement, *values):
        return [tuple(row) for row in self.db.execute(statement, values)]

    def outcomes(self, events):
        value = handoff.replay(argparse.Namespace(events=self.file(*events)), "in memory")  # past the shell, which other tests use
        return [(row["result"], row["code"]) for row in value["delta"]["results"]]

    def kept(self):
        """The whole store, without the clock's own times."""
        rows = {}
        for name in ("task", "event", "effect", "binding"):
            columns = [row[1] for row in self.sql(f"PRAGMA table_info({name})") if row[1] != "at"]
            rows[name] = self.sql(f"SELECT {', '.join(columns)} FROM {name} ORDER BY rowid")
        return rows

    def invariant(self, events, cuts):
        """Once, then again, then stopped after each cut and started again. Returns the outcomes of the first replay."""
        self.fresh()
        once, store = self.outcomes(events), self.kept()
        recorded = {row[0] for row in self.sql("SELECT event_id FROM event")}
        later = [("duplicate", None) if event["event_id"] in recorded and result in ("applied", "pass_reused") else (result, code)
                 for event, (result, code) in zip(events, once)]
        for cut in (len(events), *cuts):
            self.fresh()
            self.outcomes(events[:cut])
            self.assertEqual(self.outcomes(events), later[:cut] + once[cut:], (cut, events))
            self.assertEqual(self.kept(), store, (cut, events))
        return once

    def chain(self, *events):
        last = dict(self.claimed)
        for event in events:
            if event["type"] in handoff.FOLLOWS and event["prior_event"] == "unknown":
                event["prior_event"] = last[event["work"]]
            if event["reason"] != "already_passed":  # such a request is not recorded, so nothing can follow it
                last[event["work"]] = event["event_id"]
        return list(events)

    def story(self, rng, work):
        """Handoffs of one task that mostly make sense, on one or two revisions, perhaps with another profile taking over."""
        lane, events = work[-1], []
        def add(kind, revision, **more):
            back, same = kind == "review_returned", kind in ("checkpointed", "resumed")
            seat = "reviewer" if kind in ("picked_up", "review_returned") else "engineer"
            events.append(self.make(kind, work=work, revision=revision, seat=f"{seat}-{lane}", sender=f"{'reviewer' if back else 'engineer'}-{lane}",
                                    recipient=f"{'engineer' if back or same else 'reviewer'}-{lane}", **{"profile": profile, **more}))
        profile, send, reviewed = "profile-a", itertools.count(1), set()
        for revision in rng.choice(((R1,), (R1, R2), (R1, R1), (R1, R1, R2), (R1, R2, R1))):
            op = f"{work}-op-{next(send)}"
            known = reviewed and revision == events[-1]["revision"]
            add("review_requested", revision, operation=op, reason="already_passed" if known else "unknown")
            if revision in reviewed and rng.random() < 0.9:
                continue  # it had its verdict, so nothing was sent
            sound = (("transport_receipt", "picked_up"), ("transport_receipt", "held", "delivery_settled", "picked_up"), ("send_unknown", "held", "expired"),
                     ("transport_receipt", "expired"), ("held", "delivery_settled"), ())
            wrong = (("transport_receipt", "delivery_settled", "held"), ("picked_up", "transport_receipt"), ("held", "picked_up", "delivery_settled"))
            for kind in rng.choice(sound if rng.random() < 0.85 else wrong):
                add(kind, revision, operation=op)
            if rng.random() < 0.1:
                add("send_intended", revision, operation=f"{work}-op-{next(send)}")
            if revision not in reviewed and rng.random() < 0.9:
                reviewed.add(revision)
                add("review_returned", revision, outcome=rng.choice(("pass", "pass", "pass", "fail")))
            if rng.random() < 0.3 and profile == "profile-a":
                add("checkpointed", revision, outcome=rng.choice(("pass", "unknown")))
                profile = "profile-b"
                add("resumed", revision)
        return events

    def damage(self, rng, events):
        """What a log can suffer: lost, repeated, moved, changed and misdirected events, and a wrong prior."""
        for _ in range(rng.choice((0, 0, 1, 1, 2, 4))):
            n = rng.randrange(len(events))
            kind = rng.choice(("drop", "repeat", "swap", "move", "content", "id", "person", "generation", "prior", "revision", "shuffle"))
            if kind == "drop" and len(events) > 1:
                del events[n]
            elif kind == "repeat":
                events.insert(rng.randint(n, len(events)), dict(events[n]))
            elif kind == "swap" and n:
                events[n - 1], events[n] = events[n], events[n - 1]
            elif kind == "move":
                events.insert(rng.randrange(len(events)), events.pop(n))
            elif kind == "content":
                events.insert(rng.randint(0, len(events)), {**events[n], "reason": "changed"})
            elif kind == "id":
                events[n] = {**events[n], "event_id": rng.choice(events)["event_id"]}
            elif kind == "person":
                events[n] = {**events[n], "recipient": "reviewer-3"}
            elif kind == "generation":
                events[n] = {**events[n], "generation": 2}
            elif kind == "prior":
                events[n] = {**events[n], "prior_event": rng.choice(events)["event_id"]}
            elif kind == "revision":
                events[n] = {**events[n], "revision": rng.choice((R1, R2))}
            elif kind == "shuffle" and rng.random() < 0.3:
                rng.shuffle(events)
        return events

    def random_files(self, seed, count):
        rng, seen = random.Random(seed), collections.Counter()
        for _ in range(count):
            events = self.random_file(rng)
            once = self.invariant(events, rng.sample(range(1, len(events) + 1), min(3, len(events))))
            seen.update(result for result, _ in once)
            seen.update(code for _, code in once if code)
            seen["files with a refusal and later events"] += any(result == "skipped" for result, _ in once)
        return seen

    def random_file(self, rng):
        stories = [self.chain(*self.story(rng, work)) for work in WORKS[:rng.choice((1, 1, 2))]]
        events = []
        while any(stories):  # the tasks' events mixed, each task's own order kept
            events.append(rng.choice([story for story in stories if story]).pop(0))
        return self.damage(rng, events)

    def test_random_files_first_half(self):
        seen = self.random_files(1, 150)
        for name in ("applied", "duplicate", "pass_reused", "refused", "skipped", "EFFECT_UNRESOLVED", "EFFECT_STATE", "STALE_EVENT", "EVENT_CONFLICT"):
            self.assertGreater(seen[name], 2, seen)  # the files do reach these
        self.assertGreater(seen["files with a refusal and later events"], 20)

    def test_random_files_second_half(self):
        self.assertGreater(self.random_files(2, 150)["applied"], 200)

    def test_every_order_and_every_interruption_of_one_send(self):
        make = self.make
        events = self.chain(make("review_requested"), make("transport_receipt"), make("picked_up"), make("review_returned"))
        for order in itertools.permutations(events):
            self.invariant(list(order), range(1, 4))

    def test_every_interruption_of_the_example(self):
        """Its team differs from this one, so it gets its own clean store."""
        path = self.folder / "example.db"
        with mock.patch.object(handoff.continuity, "connect", CONNECT):
            demo.setup(str(path))
        self.clean = path.read_bytes()
        events = handoff.load(demo.EVENTS)["events"]
        self.invariant(events, range(1, len(events)))
        self.invariant([event for event in events if event["event_id"] != demo.MISTAKE], range(1, len(events) - 1))

    # ---- the operator's steps in docs/handoff.md

    def correct(self, events, after=lambda event, last: True):
        """Follow the documented steps until no task is stopped. Returns the last file. `after` is what only the operator can know."""
        events = [dict(event) for event in events]
        for _ in range(2 * len(events) + 1):  # each event is linked again at most once and removed at most once
            stops = handoff.replay(argparse.Namespace(events=self.file(*events)), "in memory")["delta"]["halted"]
            if not stops:
                return events
            stop = stops[0]
            self.assertEqual(stop["last_event"], self.task(stop["work"])["last_event"])
            bad = self.stopped_event(events, stop)
            if stop["code"] == "STALE_EVENT" and after(bad, stop["last_event"]):
                self.assertNotEqual(bad["prior_event"], stop["last_event"])
                events = [{**event, "prior_event": stop["last_event"]} if event == bad else event for event in events]
            else:
                events = [event for event in events if event != bad]
        self.fail("the documented steps did not reach an end")

    def stopped_event(self, events, stop):
        rows = handoff.replay(argparse.Namespace(events=self.file(*events)), "in memory")["delta"]["results"]
        return next(event for event, row in zip(events, rows) if row["result"] == "refused" and event["work"] == stop["work"])

    def test_the_documented_steps_always_reach_an_end(self):
        rng, corrected = random.Random(3), 0
        for _ in range(100):
            events = self.random_file(rng)
            self.fresh()
            fixed = self.correct(events, after=lambda event, last: rng.random() < 0.7)
            corrected += fixed != events
            unlinked = [{**event, "prior_event": None} for event in events]
            for event in fixed:  # nothing but the link was changed
                self.assertIn({**event, "prior_event": None}, unlinked)
            store = self.kept()
            self.assertEqual({result for result, _ in self.outcomes(fixed)} - {"duplicate", "pass_reused"}, set())
            self.assertEqual(self.kept(), store)
        self.assertGreater(corrected, 40)

    def test_the_documented_steps_after_a_late_hold(self):
        make = self.make
        events = self.chain(make("review_requested"), make("transport_receipt"), make("picked_up"), make("held"), make("review_returned"))
        self.fresh()
        fixed = self.correct(events)
        self.assertEqual([event["type"] for event in fixed], ["review_requested", "transport_receipt", "picked_up", "review_returned"])
        self.assertEqual((fixed[-1]["prior_event"], self.task()["state"]), (events[2]["event_id"], "passed"))

    def test_the_documented_steps_after_two_holds_in_the_wrong_order(self):
        make = self.make
        asked, one, two, dropped = self.chain(make("review_requested"), make("held"), make("held"), make("expired"))
        self.fresh()
        self.assertEqual(self.correct([asked, two, one, dropped])[-1], {**dropped, "prior_event": one["event_id"]})
        self.assertEqual(self.task()["effects"][0]["state"], "reconciled_not_done")

    # ---- the sequences the reviewer found

    def test_an_early_settlement_never_clears_a_later_hold(self):
        make = self.make
        events = self.chain(make("review_requested"), make("transport_receipt"), make("delivery_settled"), make("held"))
        self.assertEqual(self.invariant(events, (1, 2, 3))[2:], [("refused", "EFFECT_STATE"), ("skipped", "AFTER_REFUSAL")])
        asked, receipt, settled, held = events
        # the hold is put first, by an operator or a second file: the settlement still names an earlier event
        self.assertEqual(self.invariant([asked, receipt, held, settled], (3,))[2:], [("applied", None), ("refused", "STALE_EVENT")])
        self.assertEqual(self.task()["effects"][0]["state"], "sent_unknown")

    def test_an_older_time_never_clears_a_hold_even_with_the_right_prior(self):
        make, at = self.make, "2030-01-01T10:{}:00+00:00".format
        for kind in handoff.CLEARS:
            events = self.chain(make("review_requested"), make("held", observed_at=at("05")), make(kind, observed_at=at("03")))
            self.assertEqual(self.invariant(events, (1, 2))[2], ("refused", "OLDER_EVIDENCE"))
            self.assertEqual(self.outcomes([{**events[2], "observed_at": at("06")}]), [("applied", None)])

    def test_a_pickup_before_its_receipt(self):
        make = self.make
        events = self.chain(make("review_requested"), make("picked_up"), make("transport_receipt"))
        self.assertEqual(self.invariant(events, (1, 2))[1:], [("refused", "EFFECT_UNRESOLVED"), ("skipped", "AFTER_REFUSAL")])
        asked, pickup, receipt = events
        self.assertEqual(self.outcomes([asked, receipt, pickup]), [("duplicate", None), ("applied", None), ("applied", None)])  # corrected

    def test_a_verdict_before_the_event_it_follows(self):
        make = self.make
        asked, receipt, verdict = self.chain(make("review_requested"), make("transport_receipt"), make("review_returned"))
        self.assertEqual(self.invariant([asked, verdict, receipt], (1, 2))[1:], [("refused", "STALE_EVENT"), ("skipped", "AFTER_REFUSAL")])
        self.assertEqual(self.task()["state"], "in_review")

    def next_after(self, *events):
        self.fresh()
        self.assertEqual({result for result, _ in self.outcomes(self.chain(*events))}, {"applied"})
        return self.task()["next_action"]

    def test_a_late_report_on_a_send_leaves_the_next_action_of_a_task_that_moved_on(self):
        make = self.make
        passed = "engineer-1: release this exact revision"
        self.assertEqual(self.next_after(make("review_requested"), make("send_unknown"), make("review_returned"), make("delivery_settled")), passed)
        self.assertEqual(self.next_after(make("review_requested"), make("transport_receipt"), make("review_returned"), make("checkpointed"),
                                         make("expired"), make("resumed", profile="profile-b")), passed)
        self.assertEqual(self.events()[-1]["note"], passed)
        newer = {"revision": R2, "operation": "op-2"}
        self.assertEqual(self.next_after(make("review_requested"), make("transport_receipt"), make("review_requested", **newer),
                                         make("transport_receipt", **newer), make("expired")), "reviewer-1: review this exact revision")
        # in review and checkpointed: the handover's own step stays
        self.assertEqual(self.next_after(make("review_requested"), make("transport_receipt"), make("checkpointed", outcome="unknown"),
                                         make("expired")), "engineer-1: continue from this exact revision")

    def test_a_report_on_the_current_send_sets_the_next_action(self):
        make = self.make
        self.assertEqual(self.next_after(make("review_requested"), make("expired")), "engineer-1: send this exact revision again")
        self.assertEqual(self.next_after(make("review_requested"), make("expired"), make("send_intended", operation="op-2"), make("send_unknown", operation="op-2"),
                                         make("delivery_settled", operation="op-2")), "reviewer-1: review this exact revision")

    def test_the_next_action_follows_the_latest_send_at_every_step(self):
        make, two = self.make, {"operation": "op-2"}
        review, again = "reviewer-1: review this exact revision", "engineer-1: send this exact revision again"
        self.fresh()
        for event, step in zip(self.chain(
                make("review_requested"), make("transport_receipt"), make("held"), make("expired"), make("send_intended", **two),
                make("transport_receipt", **two), make("held", **two), make("delivery_settled", **two), make("picked_up", **two)),
                (review, review, review, again, review, review, review, review, review)):
            self.assertEqual((self.outcomes([event]), self.task()["next_action"]), ([("applied", None)], step), event["type"])
        self.assertEqual(self.task()["next"], review)

    def test_a_send_to_another_seat_does_not_hide_the_send_to_the_reviewer(self):
        """The other send is recorded directly through continuity; no event can say it."""
        make, review, again = self.make, "reviewer-1: review this exact revision", "engineer-1: send this exact revision again"
        for kind, step in (("expired", again), ("delivery_settled", review)):
            for late in (False, True):  # the review send ends while the other one is there, or the other one ends after it
                with self.subTest(kind=kind, late=late):
                    self.fresh()
                    self.outcomes(self.chain(make("review_requested"), make("transport_receipt")))
                    self.yes("effect intend", operation="other", kind="send", target="reviewer-2", digest=R1)
                    self.yes("effect record", operation="other", outcome="receipted", evidence="x")
                    if kind == "delivery_settled":
                        self.outcomes([make("held")])
                    self.assertEqual(self.outcomes([make(kind, prior_event=self.task()["last_event"])]), [("applied", None)])
                    self.assertEqual(self.task()["next_action"], step)
                    if late:
                        self.assertEqual(self.outcomes([make("expired", operation="other", prior_event=self.task()["last_event"])]), [("applied", None)])
                        self.assertEqual(self.task()["next_action"], step)  # what became of the other send changes nothing

    def test_free_text_evidence_that_looks_like_a_mark(self):
        lane = {"work": "W-2", "seat": "engineer-2", "sender": "engineer-2", "recipient": "reviewer-2", "operation": "op-2"}
        sha, at = "0" * 64, "2030-01-01T10:00:00+00:00"
        for text in ("handoff:note", "handoff:", "handoff:held", f"handoff:held:{sha}", f"handoff:held:{sha}:soon", f"handoff:held:{sha}:",
                     f"handoff:held:{sha}:0001-01-01T00:00:00+23:00", f"handoff:note:{sha}:2031-01-01T10:00:00+00:00",
                     "handoff:held:short:2031-01-01T10:00:00+00:00", "note:handoff:held:x"):
            with self.subTest(text=text):
                self.fresh()
                self.outcomes(self.chain(self.make("review_requested")))
                self.yes("effect record", operation="op-1", outcome="unknown", evidence=text)
                other = self.make("review_requested", **lane, prior_event=self.claimed["W-2"])
                late = self.make("expired", observed_at=at, prior_event=self.task()["last_event"])
                self.assertEqual(self.outcomes([late, other]), [("applied", None)] * 2)

    def test_a_busy_store_is_no_refusal(self):
        events = self.chain(self.make("review_requested"), self.make("transport_receipt"))
        for busy_at in range(1, 5):
            self.fresh()
            real, calls = handoff.continuity.run, itertools.count(1)

            def run(args):
                if next(calls) == busy_at:
                    return contract.receipt("x", "", "blocked", reason_codes=["STORE_BUSY"])
                return real(args)
            with mock.patch.object(handoff.continuity, "run", run):
                value = self.call("replay", *events)
            self.assertEqual((value["status"], value["reason_codes"], value["delta"]["halted"]), ("blocked", ["STORE_BUSY"], []))
            self.assertNotIn("refused", {result for result, _ in self.outcomes(events)})
            self.assertEqual(self.task()["effects"][0]["state"], "receipted")

    def test_an_id_refused_in_one_task_is_not_free_for_another(self):
        lane = {"work": "W-2", "seat": "engineer-2", "sender": "engineer-2", "recipient": "reviewer-2", "operation": "op-2"}
        first = self.make("review_requested", prior_event="nothing")
        events = self.chain(first, self.make("review_requested", event_id=first["event_id"], **lane))
        self.assertEqual(self.invariant(events, (1,)), [("refused", "STALE_EVENT"), ("refused", "EVENT_CONFLICT")])

    def test_one_operation_belongs_to_one_task(self):
        other = self.make("review_requested", work="W-2", seat="engineer-2", sender="engineer-2", recipient="reviewer-2")
        with self.assertRaises(contract.InputError):
            self.outcomes(self.chain(self.make("review_requested"), other))


if __name__ == "__main__":
    unittest.main()
