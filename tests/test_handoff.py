"""Handoff events through the real continuity store: what is applied, refused, repeated and bundled."""
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import MODULE, PARSER, R1, R2, StoreCase, cli
from fleet_ai import contract
from fleet_ai.commands import handoff

spec = importlib.util.spec_from_file_location("handoff_demo", MODULE / "examples/handoff/demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)

WATCH = {"on": False, "seen": []}
OUTSIDE = ("socket.", "subprocess.", "os.system", "os.exec", "os.posix_spawn", "os.fork", "urllib.", "http.", "ftplib.", "smtplib.")
sys.addaudithook(lambda name, args: WATCH["seen"].append(name) if WATCH["on"] and name.startswith(OUTSIDE) else None)


def quick(case):
    """The shell reads every command file again on each call; here the list of commands is read once per test."""
    change = mock.patch.object(cli, "commands", return_value=cli.commands())
    change.start()
    case.addCleanup(change.stop)


class Handoff(StoreCase):
    def setUp(self):
        super().setUp()
        quick(self)
        for lane in (1, 2):
            self.add(f"W-{lane}", lane)
            self.yes("claim", f"W-{lane}", seat=f"engineer-{lane}")

    def make(self, kind, **changes):
        """One event that fits lane 1 of the fixture team, unless changed."""
        back, same = kind == "review_returned", kind in ("checkpointed", "resumed")
        event = {**dict.fromkeys(handoff.EVENT, "unknown"), "event_id": self.event(), "type": kind, "work": "W-1", "provider": "claude",
                 "profile": "profile-a", "seat": "reviewer-1" if kind in ("picked_up", "review_returned") else "engineer-1",
                 "generation": 1, "sender": "reviewer-1" if back else "engineer-1",
                 "recipient": "engineer-1" if back or same else "reviewer-1", "revision": R1, "evidence": "made-up:evidence"}
        if kind in handoff.SENDS:
            event["operation"] = "op-1"
        if back or kind == "checkpointed":
            event["outcome"] = "pass"
        return {**event, **changes}

    def file(self, *events, **changes):
        path = self.folder / f"events-{self.event()}.json"
        path.write_text(json.dumps({"schema_version": "1", "source": "synthetic", "events": list(events), **changes}), "utf-8")
        return path

    def call(self, action, *events, path=None):
        return cli.run(["handoff", action, str(path or self.file(*events)), "--store", str(self.store)])

    def play(self, *events):
        """Each event in a file of its own; one that must name its prior event follows the task's last, unless it names another."""
        results = []
        for event in events:
            if event["type"] in handoff.FOLLOWS and event["prior_event"] == "unknown":
                event["prior_event"] = self.task(event["work"])["last_event"] if event["work"] != "W-9" else "ev-0"
            results += [(row["result"], row["code"]) for row in self.call("replay", event)["delta"]["results"]]
        return results

    def fine(self, *events):
        self.assertEqual(self.play(*events), [("applied", None)] * len(events))

    def unchanged(self, code, event):
        before = self.rows()
        self.assertEqual(self.play(event), [("refused", code)])
        self.assertEqual(self.rows(), before)

    def effect(self, work="W-1"):
        return self.task(work)["effects"][-1]["state"]

    def test_send_steps_stay_apart_in_the_store(self):
        self.fine(self.make("review_requested"))
        self.assertEqual(self.effect(), "intended")
        self.fine(self.make("transport_receipt"))
        self.assertEqual(self.effect(), "receipted")
        self.fine(self.make("picked_up"))
        self.assertEqual((self.effect(), self.task()["state"]), ("picked_up", "in_review"))
        self.fine(self.make("review_returned"))
        self.assertEqual(self.task()["reviewed"], R1)

    def test_no_pickup_before_a_receipt_or_after_an_expiry(self):
        self.fine(self.make("review_requested"))
        self.unchanged("EFFECT_UNRESOLVED", self.make("picked_up"))
        self.fine(self.make("send_unknown"))
        self.unchanged("EFFECT_UNRESOLVED", self.make("picked_up"))
        self.unchanged("EFFECT_UNRESOLVED", self.make("send_intended", operation="op-2"))
        self.fine(self.make("expired"))
        self.unchanged("EFFECT_STATE", self.make("picked_up"))
        self.fine(self.make("send_intended", operation="op-2"))

    def test_a_receipted_send_can_still_be_held_and_expire(self):
        for steps in ((), ("held",), ("held", "held")):
            with self.subTest(steps=steps):
                lane = {"work": "W-1", "operation": f"op-{len(steps)}"}
                self.fine(self.make("send_intended" if steps else "review_requested", **lane), self.make("transport_receipt", **lane))
                self.fine(*(self.make(step, **lane) for step in steps))
                self.assertEqual(self.effect(), "sent_unknown" if steps else "receipted")
                self.fine(self.make("expired", **lane))
                self.assertEqual(self.effect(), "reconciled_not_done")

    def test_a_held_send_that_arrived_can_be_picked_up(self):
        self.fine(self.make("review_requested"), self.make("held"), self.make("delivery_settled"), self.make("picked_up"))
        self.assertEqual(self.effect(), "picked_up")

    def test_stale_generation_is_refused_everywhere(self):
        self.ok("roster load", self.roster("a", lambda v: [row.update(session=f"made-up-new-{row['seat']}") for row in v["bindings"]
                                                           if row["seat"] == "reviewer-1"]))
        self.fine(self.make("review_requested"), self.make("transport_receipt"))
        self.unchanged("BINDING_STALE", self.make("picked_up"))
        self.fine(self.make("picked_up", generation=2))
        self.unchanged("BINDING_STALE", self.make("review_returned"))
        self.fine(self.make("review_returned", generation=2))

    def test_the_old_profile_is_fenced_after_a_resume(self):
        self.fine(self.make("review_requested"), self.make("transport_receipt"), self.make("review_returned"))
        self.fine(self.make("checkpointed", prior_event=self.task()["last_event"]))
        self.fine(self.make("resumed", profile="profile-b"))
        self.assertEqual((self.task()["claim"]["profile"], self.task()["reviewed"]), ("profile-b", R1))
        self.unchanged("FENCED", self.make("review_requested", revision=R2, operation="op-2"))
        self.unchanged("STALE_EVENT", self.make("checkpointed", profile="profile-b", prior_event="ev-1"))

    def test_wrong_people_and_revisions(self):
        self.unchanged("WRONG_RECIPIENT", self.make("review_requested", recipient="reviewer-2"))
        self.unchanged("WRONG_SENDER", self.make("review_requested", sender="engineer-2"))
        self.unchanged("WRONG_SEAT", self.make("review_requested", seat="coordinator"))
        self.unchanged("UNKNOWN_WORK", self.make("review_requested", work="W-9"))
        self.fine(self.make("review_requested"))
        self.unchanged("STALE_DIGEST", self.make("transport_receipt", revision=R2))
        self.unchanged("EVIDENCE_MISSING", self.make("transport_receipt", evidence="unknown"))
        self.fine(self.make("transport_receipt"))
        self.unchanged("WRONG_RECIPIENT", self.make("picked_up", recipient="reviewer-2", seat="reviewer-2"))
        self.unchanged("WRONG_SEAT", self.make("picked_up", seat="reviewer-2"))
        self.unchanged("STALE_DIGEST", self.make("review_returned", revision=R2))
        self.unchanged("SELF_REVIEW", self.make("review_returned", seat="engineer-1"))

    def test_a_pass_is_reused_for_its_own_digest_only(self):
        self.fine(self.make("review_requested"), self.make("review_returned"))
        self.assertEqual(self.play(self.make("review_requested", operation="op-2")), [("pass_reused", "SAME_REVISION")])
        self.fine(self.make("review_requested", revision=R2, operation="op-3"))
        self.assertEqual((self.task()["state"], self.task()["reviewed"]), ("in_review", None))
        self.fine(self.make("transport_receipt", revision=R2, operation="op-3"))
        back = self.make("review_requested", operation="op-4")
        self.assertEqual(self.play(back, back), [("pass_reused", None), ("duplicate", None)])
        self.assertEqual((self.task()["state"], self.task()["reviewed"], len(self.task()["effects"])), ("passed", R1, 2))  # nothing sent
        self.assertEqual([event["action"] for event in self.events()].count("passed"), 1)

    def test_a_refused_or_reused_event_is_not_accepted_by_a_later_replay(self):
        self.fine(self.make("review_requested"))
        early = self.make("review_returned", revision=R2)
        self.unchanged("STALE_DIGEST", early)
        self.fine(self.make("review_returned"))
        reuse = self.make("review_requested", operation="op-2")
        self.assertEqual(self.play(reuse), [("pass_reused", "SAME_REVISION")])
        self.fine(self.make("review_requested", revision=R2, operation="op-3"))
        self.unchanged("STALE_EVENT", early)  # the second revision is in review now; the old verdict must not pass it
        before = self.rows()
        self.assertEqual(self.play(reuse), [("pass_reused", "SAME_REVISION")])  # still true of its moment, and still changes nothing
        self.unchanged("STALE_EVENT", {**reuse, "event_id": "other", "generation": 2})
        self.assertEqual(self.rows(), before)

    def test_a_failed_revision_is_not_a_pass(self):
        self.fine(self.make("review_requested"), self.make("review_returned", outcome="fail"))
        self.assertEqual(self.play(self.make("review_requested", operation="op-2")), [("refused", "SAME_REVISION")])
        self.fine(self.make("review_requested", revision=R2, operation="op-3"))
        self.unchanged("REVISION_FAILED", self.make("review_requested", operation="op-4"))

    def test_duplicates_change_nothing_and_any_other_content_is_refused(self):
        events = [self.make("review_requested"), self.make("transport_receipt"), self.make("picked_up"), self.make("review_returned")]
        self.fine(*events)
        before = self.rows()
        self.assertEqual(self.play(*events, *events), [("duplicate", None)] * 8)
        for name in set(handoff.EVENT) - {"event_id", "type", "work"}:
            with self.subTest(field=name):
                other = {"generation": 2, "observed_at": "2030-01-01T10:00:00+00:00", "revision": R2, "session_ref": R2}.get(name, "other")
                self.assertEqual(self.play({**events[1], name: other} if name != "outcome" else {**events[3], name: "fail"}),
                                 [("refused", "EVENT_CONFLICT")])
        self.assertEqual(self.rows(), before)

    def test_receipts_match_the_store_and_say_unknown(self):
        events = [self.make("review_requested", observed_at="2030-01-01T10:00:00+00:00", matter="made-up-matter"),
                  self.make("transport_receipt", observed_at="2030-01-01T18:00:02+08:00"),
                  self.make("picked_up", observed_at="2030-01-01T10:00:30+00:00")]
        self.fine(*events)
        never = self.make("review_returned", prior_event="ev-0")
        value = self.call("bundle", *events, events[0], never, {**events[1], "reason": "changed"})
        made = value["delta"]
        self.assertEqual((made["receipts_count"], made["not_recorded"], made["conflicting"]), (3, [never["event_id"]], []))
        for row in made["receipts"]:
            body = {key: item for key, item in row.items() if key != "receipt_digest"}
            self.assertEqual(row["receipt_digest"], contract.digest(body))
            self.assertEqual(set(body), {*handoff.EVENT, "schema_version", "source"})
            self.assertEqual((row["task"], row["artifact"], row["source"]), ("unknown", "unknown", "synthetic"))
        self.assertEqual([row["prior_event"] for row in made["receipts"][1:]], [event["event_id"] for event in events[:2]])
        self.assertEqual((made["operations"][0]["receipt_seconds"], made["operations"][0]["pickup_seconds"]), (2.0, 30.0))
        work = made["works"][0]
        self.assertEqual((work["review"], work["installed"], work["served_live"], work["store_events_not_listed"]),
                         ("unknown", "unknown", "unknown", 2))
        self.assertIsNone(value["live_receipt"])
        self.assertNotIn("made-up-a-", json.dumps(value))  # the store's native session names
        self.assertEqual(made["bundle_digest"], contract.digest({k: v for k, v in made.items() if k != "bundle_digest"}))

    def test_a_bundle_shows_changed_content_and_a_wrong_session(self):
        event = self.make("review_requested")
        wrong = self.make("transport_receipt", session_ref=handoff.opaque("claude", "session", "someone-else"))
        right = self.make("picked_up", session_ref=handoff.opaque("claude", "session", "made-up-a-reviewer-1"))
        self.fine(event)
        self.unchanged("WRONG_SESSION", wrong)
        self.unchanged("WRONG_SESSION", {**wrong, "provider": "codex"})  # the same id under another provider is another reference
        me = {"profile": "profile-a", "generation": 1, "operation": "op-1", "event": wrong["event_id"]}
        self.yes("effect record", **{**me, "event": wrong["event_id"]}, outcome="receipted", evidence=handoff.mark(wrong))  # past replay
        self.fine(right)
        value = self.call("bundle", {**event, "reason": "changed"}, wrong, right)
        self.assertEqual(value["delta"]["conflicting"], sorted([event["event_id"], wrong["event_id"]]))
        self.assertEqual((value["reason_codes"], value["delta"]["receipts_count"]), (["EVENT_CONFLICT"], 1))

    def test_time_that_is_missing_or_backwards_gives_no_latency(self):
        for start, end in (("unknown", "2030-01-01T10:00:00+00:00"), ("2030-01-01T10:00:01+00:00", "2030-01-01T10:00:00+00:00")):
            self.assertEqual(handoff.seconds(start, end), "unknown")
        self.assertEqual(handoff.seconds("2030-01-01T10:00:00+00:00", "2030-01-01T10:00:00Z"), 0)

    def test_files_that_cannot_be_used(self):
        good = self.make("review_requested", prior_event="ev-0")
        for change in ({"type": "live"}, {"revision": "abc"}, {"revision": "unknown"}, {"generation": True}, {"generation": 0},
                       {"observed_at": "10:00"}, {"session_ref": "a-raw-session"}, {"outcome": "pass"}, {"operation": "unknown"},
                       {"reason": "a sentence of text"}, {"artifact": "/srv/someone/file"}, {"evidence": "a@b.example"}, {"extra": "x"},
                       {"matter": None}, {"observed_at": "0001-01-01T00:00:00+23:00"}):
            with self.subTest(change=change), self.assertRaises(contract.InputError) as caught:
                self.call("replay", {**good, **change})
            self.assertEqual(caught.exception.code, "EVENTS_INVALID")
        for path in (self.file(good, source="live"), self.file(good, schema_version="2"), self.folder / "none.json"):
            with self.assertRaises(contract.InputError):
                self.call("replay", path=path)
        for kind in handoff.FOLLOWS:
            with self.assertRaises(contract.InputError):
                self.call("replay", self.make(kind))  # needs its prior event
        self.assertEqual(self.call("replay")["reason_codes"], ["NO_EVENTS"])
        good["prior_event"] = "ev-0"
        self.assertEqual(self.call("bundle", good)["reason_codes"], ["EVENT_NOT_RECORDED"])

    def test_an_intent_without_evidence_is_the_same_request_as_before(self):
        words = ["effect", "intend", "W-1", "--profile", "p", "--generation", "1", "--event", "e", "--operation", "o", "--kind", "send",
                 "--target", "reviewer-1", "--digest", R1]
        self.assertNotIn("evidence", vars(PARSER.parse_args(words)))


class Example(StoreCase):
    def setUp(self):
        super(StoreCase, self).setUp()
        quick(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = str(self.folder / "store.db")
        demo.setup(self.store)
        whole = json.loads(demo.EVENTS.read_text("utf-8"))
        self.corrected = self.folder / "corrected.json"
        self.corrected.write_text(json.dumps({**whole, "events": [row for row in whole["events"] if row["event_id"] != demo.MISTAKE]}))

    def run_it(self, action, path=demo.EVENTS):
        return cli.run(["handoff", action, str(path), "--store", self.store])

    def test_the_example_and_no_call_leaves_the_process(self):
        WATCH.update(on=True, seen=[])
        self.addCleanup(WATCH.update, on=False)
        first = self.run_it("replay")
        fixed, made = self.run_it("replay", self.corrected), self.run_it("bundle", self.corrected)
        WATCH["on"] = False
        self.assertEqual(WATCH["seen"], [])
        self.assertEqual((first["status"], first["reason_codes"]), ("usable", ["EFFECT_UNRESOLVED"]))
        self.assertEqual([(stop["work"], stop["event_id"]) for stop in first["delta"]["halted"]], [("W-1", demo.MISTAKE)])
        self.assertEqual((fixed["reason_codes"], fixed["delta"]["halted"]), ([], []))
        rows = self.rows()
        self.assertEqual(self.run_it("replay", self.corrected)["delta"]["applied_count"], 0)
        self.assertEqual((self.rows(), self.run_it("bundle", self.corrected)), (rows, made))
        self.assertEqual([(row["operation"], row["pickup_seconds"]) for row in made["delta"]["operations"]],
                         [("send-1", "unknown"), ("send-2", 45.0), ("send-5", "unknown"), ("send-6", 185.0)])
        self.assertEqual(made["delta"]["operations"][1]["review_seconds"], 900.0)

    def test_the_demo_holds(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(demo.main(), 0, out)

    def test_the_watch_would_see_a_call(self):
        import socket
        WATCH.update(on=True, seen=[])
        self.addCleanup(WATCH.update, on=False)
        socket.socket().close()
        self.assertIn("socket.__new__", WATCH["seen"])


if __name__ == "__main__":
    unittest.main()
