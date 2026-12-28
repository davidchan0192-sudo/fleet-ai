import contextlib
import io
import json
import pathlib
import random
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import cli  # noqa: E402

EXAMPLE = ROOT / "examples" / "delivery" / "store.json"
A, B = "a" * 64, "b" * 40
WHO = {"claimed": "eng-1", "submitted": "eng-1", "passed": "rev-1", "failed": "rev-1"}


def item(name="one", *pages):
    return {"id": name, "engineer": "eng-1", "reviewer": "rev-1", "pages": list(pages or ("home",))}


def log(*steps, name="one"):
    """Each step is an action, or (action, revision), or ("served", revision, page)."""
    out = []
    for n, step in enumerate(steps, 1):
        action, revision, page = ((step,) if isinstance(step, str) else step) + (A, "home")[(0 if isinstance(step, str) else len(step) - 1):]
        event = {"id": f"{name}-{n}", "item": name, "seq": n, "at": "2030-06-30T09:00:00+00:00",
                 "by": WHO.get(action, "pub-1"), "action": action, "ref": f"note {n}"}
        if action != "claimed":
            event["revision"] = revision
        if action == "served":
            event["page"] = page
        out.append(event)
    return out


DONE = ("claimed", "submitted", "passed", "released")


class Delivery(unittest.TestCase):
    def call(self, body):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "store.json")
            path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
            before, printed = path.read_bytes(), io.StringIO()
            with contextlib.redirect_stdout(printed):
                code = cli.main(["delivery", "status", "--store", str(path), "--json"])
            self.assertEqual((path.read_bytes(), len(list(pathlib.Path(folder).iterdir()))), (before, 1))
        value = json.loads(printed.getvalue())
        self.assertIsNone(value["live_receipt"])
        self.assertEqual(code, {"usable": 0, "blocked": 2, "error": 1}[value["status"]])
        return value

    def one(self, *steps, pages=(), events=None):
        value = self.call({"items": [item("one", *pages)], "events": log(*steps) if events is None else events})
        return value["delta"]["items"][0]

    def test_each_step_moves_the_item_and_names_who_acts(self):
        wanted = [("assigned", "eng-1"), ("building", "eng-1"), ("in_review", "rev-1"), ("passed", "eng-1"),
                  ("released", "eng-1"), ("live", None)]
        steps = DONE + ("served",)
        for n, (state, who) in enumerate(wanted):
            row = self.one(*steps[:n])
            self.assertEqual((row["state"], row["next_who"], row["live"]), (state, who, int(state == "live")))
            self.assertEqual(row["revision"], A if n > 1 else None)

    def test_live_needs_the_exact_revision_on_every_page(self):
        pages = ("home", "list")
        self.assertEqual(self.one(*DONE, ("served", A, "home"), pages=pages)["live"], 0)
        self.assertEqual(self.one(*DONE, ("served", A, "home"), ("served", B, "list"), pages=pages)["pages"]["list"], "other_revision")
        self.assertEqual(self.one(*DONE, ("served", A, "home"), ("served", A, "list"), pages=pages)["live"], 1)

    def test_a_later_readback_of_something_else_ends_live(self):
        self.assertEqual(self.one(*DONE, "served", ("served", B))["state"], "released")
        self.assertEqual(self.one(*DONE, ("served", B), "served")["state"], "live")

    def test_a_readback_before_release_or_of_another_page_does_not_count(self):
        row = self.one("claimed", "submitted", "passed", "served", "released")
        self.assertEqual((row["state"], row["readbacks_not_counted"]), ("released", ["one-4"]))
        self.assertEqual(self.one(*DONE, ("served", A, "elsewhere"))["live"], 0)

    def test_withdrawing_ends_live_and_a_second_release_needs_a_new_readback(self):
        row = self.one(*DONE, "served", "withdrawn")
        self.assertEqual((row["state"], row["live"], row["pages"]), ("withdrawn", 0, {"home": "not_read"}))
        self.assertEqual(self.one(*DONE, "served", "withdrawn", "submitted")["state"], "passed")
        self.assertEqual(self.one(*DONE, "served", "withdrawn", "submitted", "released")["state"], "released")

    def test_a_new_revision_needs_its_own_review_and_a_judged_one_is_not_reviewed_again(self):
        start = ("claimed", "submitted", "passed", ("submitted", B))
        row = self.one(*start)
        self.assertEqual((row["state"], row["revision"]), ("in_review", B))
        self.assertEqual(self.one(*start, ("submitted", A))["state"], "passed")
        self.assertEqual(self.one("claimed", "submitted", ("submitted", B), ("passed", A))["state"], "in_review")
        self.assertEqual(self.one("claimed", "submitted", "failed", "submitted")["state"], "changes_needed")

    def test_events_that_do_not_fit_make_the_item_unclear_and_never_live(self):
        cases = {"NOT_CLAIMED": ("submitted",),
                 "REVISION_NOT_SUBMITTED": ("claimed", "submitted", ("passed", B)),
                 "RELEASED_WITHOUT_PASS": ("claimed", "submitted", "released", "served"),
                 "OTHER_REVISION": ("claimed", "submitted", "passed", ("released", B), "served"),
                 "PASSED_AFTER_FAILED": ("claimed", "submitted", "failed", "passed", "released", "served"),
                 "FAILED_AFTER_RELEASE": (*DONE, "served", "failed"),
                 "CHANGED_AFTER_RELEASE": (*DONE, "served", ("submitted", B))}
        for reason, steps in cases.items():
            row = self.one(*steps)
            self.assertEqual((row["state"], row["reason"], row["live"]), ("unclear", reason, 0), steps)

    def test_only_the_named_reviewer_can_pass_it(self):
        events = log(*DONE, "served")
        events[2]["by"] = "eng-1"
        row = self.one(events=events)
        self.assertEqual((row["reason"], row["event"], row["live"]), ("WRONG_PERSON", "one-3", 0))

    def test_repeats_and_file_order_change_nothing(self):
        events = log(*DONE, "served")
        plain = self.one(events=events)
        again = self.one(events=events + events)
        self.assertEqual((again["repeats_ignored"], {**again, "repeats_ignored": 0}), (5, plain))
        for seed in range(20):
            mixed = random.Random(seed).sample(events, len(events))
            self.assertEqual(self.one(events=mixed), plain)
        twice = self.one("claimed", "claimed", "submitted", "submitted", "passed", "passed", "released", "released", "served")
        self.assertEqual((twice["live"], twice["repeats_ignored"]), (1, 4))

    def test_a_reused_event_id_or_place_is_unclear_whatever_the_order(self):
        events = log(*DONE, "served")
        other = {**events[4], "revision": B}
        for order in ([*events, other], [other, *events]):
            self.assertEqual(self.one(events=order)["reason"], "EVENT_ID_REUSED")
        self.assertEqual(self.one(events=[*events, {**events[4], "id": "new"}])["reason"], "SAME_PLACE_TWICE")

    def timed(self, *times):
        events = log(*DONE, *["served"] * (len(times) - 4))
        for event, at in zip(events, times):
            event["at"] = f"2030-06-30T{at}"
        return events

    def test_times_that_go_backwards_are_unclear(self):
        nine = ["09:00:00+00:00"] * 4
        newest_is_wrong = self.timed(*nine, "12:00:00+00:00", "10:00:00+00:00")
        newest_is_wrong[4]["revision"] = B
        late_pass = self.timed(*nine, "09:00:00+00:00")
        late_pass[2]["at"] = "2030-12-30T09:00:00+00:00"
        for events, at in ((newest_is_wrong, "one-6"), (self.timed(*nine, "08:00:00+00:00"), "one-5"), (late_pass, "one-4"),
                           (self.timed(*nine, "10:00:00+02:00"), "one-5")):     # reads later, but is 08:00 UTC
            row = self.one(events=events)
            self.assertEqual((row["state"], row["live"], row["reason"], row["event"]), ("unclear", 0, "TIME_GOES_BACKWARDS", at))

    def test_mixed_offsets_in_order_stay_live(self):
        row = self.one(events=self.timed("09:00:00+00:00", "19:30:00+10:00", "05:45:00-04:00", "10:00:00+00:00", "12:00:00+02:00"))
        self.assertEqual((row["state"], row["live"]), ("live", 1))

    def test_one_unclear_item_does_not_hide_the_others(self):
        value = self.call({"items": [item("one"), item("two")], "events": log(*DONE, "served") + log("released", name="two")})
        self.assertEqual((value["status"], value["reason_codes"], value["delta"]["live_count"]), ("usable", ["ITEM_UNCLEAR"], 1))
        self.assertEqual([ref["item"] for ref in value["evidence_refs"]], ["one"])
        self.assertEqual(self.call({"items": [item("two")], "events": log("released", name="two")})["status"], "blocked")

    def test_events_on_unknown_items_are_listed(self):
        value = self.call({"items": [item()], "events": log("claimed", name="lost")})
        self.assertEqual((value["reason_codes"], value["delta"]["events_on_unknown_items"]), (["EVENT_ON_UNKNOWN_ITEM"], ["lost-1"]))
        value = self.call({"items": [item()], "events": log(*DONE, "served") + log("claimed", name="lost")})
        self.assertIn("missing items", value["next_action"])
        self.assertEqual(self.call({"items": [], "events": []})["reason_codes"], ["NO_ITEMS"])

    def test_a_store_that_cannot_be_trusted_is_refused(self):
        good = log("claimed", "submitted")
        for body in ("{", "[]", '{"items": [], "items": [], "events": []}', {"items": []},
                     {"items": [item(), item()], "events": []}, {"items": [{**item(), "reviewer": "eng-1"}], "events": []},
                     {"items": [{**item(), "pages": []}], "events": []}, {"items": [item()], "events": [{**good[0], "action": "done"}]},
                     {"items": [item()], "events": [{**good[0], "seq": True}]}, {"items": [item()], "events": [{**good[0], "at": "2030-06-30T09:00:00"}]},
                     {"items": [item()], "events": [{**good[1], "revision": "abc123"}]}, {"items": [item()], "events": [{**good[0], "extra": "x"}]}):
            value = self.call(body)
            self.assertEqual((value["status"], value["delta"]), ("error", {}), body)

    def test_example(self):
        value = self.call(EXAMPLE.read_text("utf-8"))
        self.assertEqual({row["id"]: (row["state"], row["live"]) for row in value["delta"]["items"]},
                         {"search-box": ("live", 1), "price-list": ("released", 0), "sign-in-page": ("in_review", 0),
                          "old-banner": ("withdrawn", 0), "help-text": ("unclear", 0)})


if __name__ == "__main__":
    unittest.main()
