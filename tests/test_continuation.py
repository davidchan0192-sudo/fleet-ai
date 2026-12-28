"""The handover itself, and everything that must not be lost, repeated or guessed on the way."""
import unittest

from unittest import mock

from support import R1, R2, R3, StoreCase, continuity


class Handover(StoreCase):
    profiles = "abc"

    def test_reviewed_work_continues_once_under_a_second_profile(self):
        self.passed()
        self.checkpoint()
        before = self.task()
        delta = self.yes("resume", profile="profile-b", authority="made-up:yes")
        after = self.task()
        for name in ("work_id", "revision", "reviewed", "next_action", "state", "engineer", "reviewer"):
            self.assertEqual(after[name], before[name], name)
        self.assertEqual((after["reviewed"], after["next_action"]), (R1, "engineer-1: release R1"))
        self.assertEqual((after["claim"], after["fence"]), ({"profile": "profile-b", "generation": 1}, 2))
        self.assertFalse(delta["replayed"])
        self.assertEqual([e["action"] for e in self.events()].count("passed"), 1)
        self.assertEqual(self.sql("SELECT count(*) FROM task"), [(1,)])
        # carries on without a second review
        self.yes("effect intend", profile="profile-b", operation="op-1", kind="release", target="module-1", digest=R1)

    def test_repeat_is_a_no_op_and_a_different_resume_is_refused(self):
        self.passed()
        self.checkpoint()
        where, named = self.act("resume", profile="profile-b", authority="made-up:yes")
        self.ok(*where, **named)
        before = self.rows()
        self.assertTrue(self.ok(*where, **named)["replayed"])  # same event
        self.assertTrue(self.yes("resume", profile="profile-b", authority="made-up:yes")["replayed"])  # new event, same request
        self.assertEqual(self.rows(), before)
        self.refuse("ALREADY_RESUMED", "resume", profile="profile-c", authority="made-up:yes")
        self.refuse("ALREADY_RESUMED", "resume", profile="profile-b", authority="made-up:other")

    def test_old_profile_is_fenced_out_of_every_write(self):
        self.passed()
        self.checkpoint()
        self.yes("resume", profile="profile-b", authority="made-up:yes")
        last = self.task()["last_event"]
        for action, values in (("submit", {"digest": R2}), ("checkpoint", {"artifact": R1, "reviewed": R1, "prior": last, "next": "x"}),
                               ("verdict", {"seat": "reviewer-1", "digest": R1, "result": "fail", "evidence": "x"}),
                               ("block", {"reason": "x"}), ("block", {"reason": "x", "seat": "coordinator"}),
                               ("effect intend", {"operation": "op-1", "kind": "release", "target": "m", "digest": R1})):
            self.refuse("FENCED", action, **values)

    def test_a_late_repeat_of_an_old_claim_does_not_look_usable(self):
        self.add()
        where, named = self.act("claim", seat="engineer-1")
        self.ok(*where, **named)
        self.checkpoint(digest=None, reviewed=None)
        self.yes("resume", profile="profile-b", authority="made-up:yes")
        self.no("FENCED", *where, **named)

    def test_a_late_repeat_of_an_old_send_or_release_does_not_look_usable(self):
        self.add()
        self.yes("claim", seat="engineer-1")
        sent = self.act("submit", digest=R1, send="op-1")
        self.ok(*sent[0], **sent[1])
        self.yes("effect record", operation="op-1", outcome="receipted", evidence="x")
        self.yes("verdict", seat="reviewer-1", digest=R1, result="pass", evidence="x")
        released = self.act("effect intend", operation="op-2", kind="release", target="m", digest=R1)
        self.ok(*released[0], **released[1])
        self.assertTrue(self.ok(*released[0], **released[1])["replayed"])  # still a no-op while it holds the task
        self.yes("effect reconcile", operation="op-2", outcome="not-done", evidence="x", next="engineer-1: release R1")
        self.checkpoint()
        self.yes("resume", profile="profile-b", authority="made-up:yes")
        for where, named in (sent, released):
            self.no("FENCED", *where, **named)

    def test_a_repeat_is_refused_once_its_profile_or_session_is_unfit(self):
        def off(value):
            value["profile"]["enabled"] = False

        def replaced(value):
            value["bindings"][1]["session"] = "made-up-new"

        def let_go(value):
            value["bindings"][1]["state"] = "retired"
        for change, code in ((off, "PROFILE_DISABLED"), (replaced, "BINDING_STALE"), (let_go, "BINDING_RETIRED")):
            with self.subTest(code):
                self.setUp()
                self.passed()
                self.checkpoint()
                where, named = self.act("resume", profile="profile-b", authority="made-up:yes")
                self.ok(*where, **named)
                release = self.act("effect intend", profile="profile-b", operation="op-1", kind="release", target="m", digest=R1)
                self.ok(*release[0], **release[1])
                self.ok("roster load", self.roster("b", change))
                self.no(code, *where, **named)
                self.refuse(code, "resume", profile="profile-b", authority="made-up:yes")  # same request, new event
                self.no(code, *release[0], **release[1])

    def test_old_events_keep_their_origin(self):
        self.passed()
        self.checkpoint()
        before = self.events()
        self.yes("resume", profile="profile-b", authority="made-up:yes")
        self.yes("submit", profile="profile-b", digest=R2)
        after = self.events()
        self.assertEqual(after[:len(before)], before)
        self.assertEqual({(e["profile_id"], e["generation"], e["session_id"].split("-")[2]) for e in before}, {("profile-a", 1, "a")})
        self.assertEqual([(e["profile_id"], e["session_id"], e["attempt_id"]) for e in after[len(before):]],
                         [("profile-b", "made-up-b-engineer-1", "W-1#2")] * 2)
        self.assertEqual([e["prior_event_id"] for e in after], [None] + [e["event_id"] for e in after[:-1]])

    def test_there_and_back_again(self):
        self.passed()
        for profile in ("profile-b", "profile-a"):
            holder = self.task()["claim"]["profile"]
            self.checkpoint(profile=holder)
            self.yes("resume", profile=profile, authority=f"made-up:to {profile}")
        self.assertEqual((self.task()["fence"], self.task()["reviewed"]), (3, R1))
        self.refuse("FENCED", "submit", profile="profile-b", digest=R2)

    def test_resume_needs_a_checkpoint_that_still_describes_the_task(self):
        self.passed()
        self.refuse("NOT_CHECKPOINTED", "resume", profile="profile-b", authority="made-up:yes")
        self.checkpoint()
        self.yes("submit", digest=R2)  # work went on, so the checkpoint is over
        self.refuse("NOT_CHECKPOINTED", "resume", profile="profile-b", authority="made-up:yes")

    def test_checkpoint_refuses_other_digests_and_an_old_event(self):
        self.passed()
        good = {"artifact": R1, "reviewed": R1, "prior": self.task()["last_event"], "next": "x"}
        self.refuse("DIGEST_MISMATCH", "checkpoint", **{**good, "artifact": R2})
        self.refuse("DIGEST_MISMATCH", "checkpoint", **{**good, "reviewed": R2})
        self.refuse("DIGEST_MISMATCH", "checkpoint", **{**good, "reviewed": None})
        self.refuse("STALE_EVENT", "checkpoint", **{**good, "prior": "ev-1"})

    def test_a_replaced_session_takes_over_in_the_same_profile(self):
        self.passed()
        self.ok("roster load", self.roster("a", lambda v: v["bindings"][1].update(session="made-up-new")))
        self.refuse("BINDING_STALE", "submit", digest=R2)
        self.refuse("CLAIM_IS_OLDER", "submit", generation=2, digest=R2)
        self.checkpoint(seat="coordinator")
        self.yes("resume", generation=2, authority="made-up:yes")
        self.assertEqual(self.task()["reviewed"], R1)

    def test_an_unused_profile_coordinator_can_free_a_finished_account(self):
        self.passed()
        self.ok("roster load", self.roster("a", lambda v: v["profile"].update(enabled=False)))
        self.refuse("PROFILE_DISABLED", "submit", digest=R2)
        self.checkpoint(profile="profile-b", seat="coordinator")
        self.yes("resume", profile="profile-b", authority="made-up:yes")


class Review(StoreCase):
    def test_new_revision_after_pass_needs_a_new_review(self):
        self.passed()
        self.yes("submit", digest=R2)
        self.assertEqual((self.task()["state"], self.task()["reviewed"]), ("in_review", None))
        self.refuse("NOT_REVIEWED", "effect intend", operation="op-1", kind="release", target="m", digest=R2)
        self.yes("submit", digest=R1)  # back to the unchanged revision that already has its PASS
        self.assertEqual((self.task()["state"], self.task()["reviewed"]), ("passed", R1))

    def test_verdict_only_from_the_paired_reviewer_on_the_current_digest(self):
        self.add()
        self.yes("claim", seat="engineer-1")
        self.yes("submit", digest=R1)
        self.yes("submit", digest=R2)
        good = {"seat": "reviewer-1", "digest": R2, "result": "pass", "evidence": "made-up:verdict"}
        self.refuse("STALE_DIGEST", "verdict", **{**good, "digest": R1})
        self.refuse("SELF_REVIEW", "verdict", **{**good, "seat": "engineer-1"})
        self.refuse("NOT_PAIRED_REVIEWER", "verdict", **{**good, "seat": "reviewer-2"})
        self.refuse("WRONG_PROFILE", "verdict", profile="profile-b", **good)
        self.yes("verdict", **{**good, "result": "fail"})
        self.refuse("NOT_IN_REVIEW", "verdict", **good)
        self.refuse("SAME_REVISION", "submit", digest=R2)
        self.yes("submit", digest=R3)
        self.refuse("REVISION_FAILED", "submit", digest=R2)

    def test_the_engineers_session_cannot_review_after_changing_seats(self):
        self.add()
        self.yes("claim", seat="engineer-1")
        self.yes("submit", digest=R1)

        def move(value):
            value["bindings"][1]["session"] = "made-up-new"
            value["bindings"][2]["session"] = "made-up-a-engineer-1"
        self.ok("roster load", self.roster("a", move))
        self.refuse("SELF_REVIEW", "verdict", generation=2, seat="reviewer-1", digest=R1, result="pass", evidence="x")

    def test_duplicate_conflicting_and_out_of_order_events(self):
        self.add()
        self.yes("claim", seat="engineer-1")
        where, named = self.act("submit", digest=R1)
        self.ok(*where, **named)
        before = self.rows()
        self.assertTrue(self.ok(*where, **named)["replayed"])
        self.assertEqual(self.rows(), before)
        self.no("EVENT_CONFLICT", *where, **{**named, "digest": R2})
        self.no("EVENT_CONFLICT", "claim", "W-1", seat="engineer-1", profile="profile-a", generation=1, event=named["event"])
        self.refuse("STALE_EVENT", "submit", digest=R2, prior="ev-2")
        self.refuse("STALE_EVENT", "submit", digest=R2, prior="ev-never")

    def test_a_clock_set_back_does_not_reorder_events(self):
        self.add()
        with mock.patch.object(continuity, "now", lambda: "2000-01-01T00:00:00.000000+00:00"):
            self.yes("claim", seat="engineer-1")
        one, two = self.events()
        self.assertEqual(one["at"], two["at"])

    def test_wrong_seat_unknown_work_and_second_claim(self):
        self.add()
        self.refuse("WRONG_SEAT", "claim", seat="engineer-2")
        self.refuse("UNKNOWN_WORK", "claim", "W-9", seat="engineer-1")
        self.refuse("WORK_EXISTS", "task add", module="m", goal="g", engineer="engineer-1")
        self.refuse("NOT_CLAIMED", "submit", digest=R1)
        self.yes("claim", seat="engineer-1")
        self.refuse("ALREADY_CLAIMED", "claim", seat="engineer-1")
        self.refuse("ALREADY_CLAIMED", "claim", profile="profile-b", seat="engineer-1")


class Uncertain(StoreCase):
    def uncertain(self, kind, recorded):
        """An effect left in doubt, either said to be unknown or simply never recorded again."""
        self.passed()
        target = "module-1" if kind == "release" else "reviewer-1"
        self.yes("effect intend", operation="op-1", kind=kind, target=target, digest=R1)
        if recorded:
            self.yes("effect record", operation="op-1", outcome="unknown")
        return {"operation": "op-2", "kind": kind, "target": target, "digest": R1}

    def test_uncertain_send_or_release_holds_the_handover_until_reconciled(self):
        for kind in ("send", "release"):
            for recorded in (True, False):
                with self.subTest(kind=kind, recorded=recorded):
                    self.setUp()
                    again = self.uncertain(kind, recorded)
                    self.assertEqual(self.task()["held"], ["EFFECT_UNRESOLVED"])
                    self.refuse("EFFECT_UNRESOLVED", "effect intend", **again)  # no retry by guesswork
                    self.checkpoint()
                    self.refuse("EFFECT_UNRESOLVED", "resume", profile="profile-b", authority="made-up:yes")
                    if recorded:
                        self.refuse("EFFECT_UNRESOLVED", "effect record", operation="op-1", outcome="receipted", evidence="x")
                    self.refuse("EFFECT_UNRESOLVED", "effect pickup", operation="op-1", evidence="x",
                                seat="reviewer-1" if kind == "send" else "engineer-1")
                    self.export_says_released(False)
                    self.yes("effect reconcile", operation="op-1", outcome="done", evidence="made-up:found", next="engineer-1: read back")
                    self.assertEqual(self.task()["effects"][0]["state"], "reconciled_done")
                    self.export_says_released(kind == "release")
                    self.refuse("EFFECT_ALREADY_DONE", "effect intend", **again)
                    self.checkpoint(next="engineer-1: read back")
                    self.yes("resume", profile="profile-b", authority="made-up:yes")

    def export_says_released(self, expected):
        out = self.folder / f"export-{self.event()}.json"
        self.ok("export-delivery", out=out)
        self.assertEqual('"released"' in out.read_text("utf-8"), expected)

    def test_a_release_is_never_held_dropped_or_picked_up_like_a_send(self):
        self.passed()
        self.yes("effect intend", operation="op-1", kind="release", target="m", digest=R1)
        self.refuse("EFFECT_STATE", "effect record", operation="op-1", outcome="held", evidence="x")
        self.yes("effect record", operation="op-1", outcome="receipted", evidence="x")
        self.refuse("EFFECT_STATE", "effect record", operation="op-1", outcome="held", evidence="x")
        self.refuse("EFFECT_STATE", "effect reconcile", operation="op-1", outcome="not-done", evidence="x", next="x")
        self.passed("W-2", 2)
        self.yes("effect intend", "W-2", operation="op-2", kind="release", target="m", digest=R1)
        self.yes("effect reconcile", "W-2", operation="op-2", outcome="done", evidence="x", next="x")
        self.refuse("EFFECT_STATE", "effect pickup", "W-2", operation="op-2", seat="engineer-2", evidence="x")

    def test_reconcile_keeps_the_checkpoint_and_not_done_allows_one_new_try(self):
        again = self.uncertain("release", True)
        self.checkpoint()
        self.yes("effect reconcile", operation="op-1", outcome="not-done", evidence="made-up:absent", next="engineer-1: release R1")
        self.yes("resume", profile="profile-b", authority="made-up:yes")
        self.refuse("OPERATION_EXISTS", "effect intend", profile="profile-b", **{**again, "operation": "op-1"})
        self.yes("effect intend", profile="profile-b", **again)

    def test_a_revision_sent_once_is_not_sent_again_by_submitting_it_again(self):
        for outcome, code in (("unknown", "EFFECT_UNRESOLVED"), ("receipted", "EFFECT_ALREADY_DONE")):
            with self.subTest(outcome):
                self.setUp()
                self.add()
                self.yes("claim", seat="engineer-1")
                self.yes("submit", digest=R1, send="op-1")
                self.yes("effect record", operation="op-1", outcome=outcome, evidence="made-up:answer")
                self.yes("submit", digest=R2)
                value = self.refuse(code, "submit", digest=R1, send="op-2")
                self.assertEqual(value["delta"]["effects"][0]["operation_id"], "op-1")
                if outcome == "unknown":
                    self.assertIn("op-1", value["next_action"])
                    self.yes("effect reconcile", operation="op-1", outcome="not-done", evidence="x", next="x")
                    self.yes("submit", digest=R1, send="op-2")  # known not to have happened, so once more is right
                else:
                    self.assertIn("without --send", value["next_action"])
                    self.yes("submit", digest=R1)

    def test_receipt_pickup_and_completion_are_separate(self):
        self.add()
        self.yes("claim", seat="engineer-1")
        self.yes("submit", digest=R1, send="op-1")  # revision and send intent commit together
        state = lambda: (self.task()["effects"][0]["state"], self.task()["state"])
        self.assertEqual(state(), ("intended", "in_review"))
        self.yes("effect record", operation="op-1", outcome="receipted", evidence="made-up:receipt")
        self.assertEqual(state(), ("receipted", "in_review"))
        self.refuse("WRONG_SEAT", "effect pickup", operation="op-1", seat="engineer-1", evidence="x")
        self.yes("effect pickup", operation="op-1", seat="reviewer-1", evidence="made-up:pickup")
        self.assertEqual(state(), ("picked_up", "in_review"))
        self.refuse("EFFECT_STATE", "effect reconcile", operation="op-1", outcome="not-done", evidence="x", next="x")

    def test_released_work_takes_no_new_revision_and_no_second_release(self):
        self.passed()
        self.yes("effect intend", operation="op-1", kind="release", target="module-1", digest=R1)
        self.refuse("EFFECT_UNRESOLVED", "submit", digest=R2)
        self.yes("effect record", operation="op-1", outcome="receipted", evidence="made-up:receipt")
        self.assertEqual(self.task()["next_action"], "engineer-1: read back module-1")
        self.refuse("ALREADY_RELEASED", "submit", digest=R2)
        self.refuse("EFFECT_ALREADY_DONE", "effect intend", operation="op-2", kind="release", target="module-1", digest=R1)


class Blocked(StoreCase):
    def test_one_blocked_task_does_not_hold_another_lane(self):
        self.add()
        self.yes("claim", seat="engineer-1")
        self.yes("block", reason="waiting for a made-up source")
        self.refuse("TASK_BLOCKED", "submit", digest=R1)
        self.passed("W-2", 2, R2)
        self.assertEqual([(t["work_id"], t["state"], t["held"]) for t in self.ok("status")["tasks"]],
                         [("W-1", "claimed", ["TASK_BLOCKED"]), ("W-2", "passed", [])])
        self.yes("unblock", evidence="made-up:source arrived")
        self.yes("submit", digest=R1)

    def test_a_block_travels_with_the_task(self):
        self.passed()
        self.checkpoint()
        self.yes("block", reason="usage limit")
        self.yes("resume", profile="profile-b", authority="made-up:yes")
        self.assertEqual((self.task()["blocked_reason"], self.task()["reviewed"]), ("usage limit", R1))
        self.refuse("TASK_BLOCKED", "effect intend", profile="profile-b", operation="op-1", kind="release", target="m", digest=R1)


if __name__ == "__main__":
    unittest.main()
