"""One set of seats, three made-up profiles, and every way a profile can be unfit."""
import unittest

from support import FIXTURES, R1, StoreCase, continuity


class Roster(StoreCase):
    profiles = "abc"

    def test_three_profiles_share_the_same_fourteen_seats(self):
        seen, sessions = [], set()
        for letter in "abc":
            seats = self.ok("roster check", profile=f"profile-{letter}")["seats"]
            seen.append([(s["seat_id"], s["kind"], s["pair"]) for s in seats])
            sessions |= {row[0] for row in self.sql("SELECT session_id FROM binding WHERE profile_id = ?", f"profile-{letter}")}
        self.assertEqual(seen[0], seen[1])
        self.assertEqual(seen[1], seen[2])
        kinds = [kind for _, kind, _ in seen[0]]
        self.assertEqual({k: kinds.count(k) for k in set(kinds)}, continuity.SHAPE)
        pairs = {(i, p) for i, k, p in seen[0] if k == "engineer"}
        self.assertEqual(pairs, {(f"engineer-{n}", f"reviewer-{n}") for n in range(1, 6)})
        self.assertEqual(len(sessions), 42)

    def drop(self, value, seat="engineer-2"):
        value["bindings"] = [row for row in value["bindings"] if row["seat"] != seat]

    def new_profile(self, change):
        def both(value):
            value["profile"]["id"] = "profile-d"
            for row in value["bindings"]:
                row["session"] += "-d"
            change(value)
        return self.roster("a", both)

    def test_missing_seat(self):
        self.ok("roster load", self.new_profile(self.drop))
        value = self.no("SEAT_MISSING", "roster check", profile="profile-d")
        self.assertEqual(value["delta"]["problems"], {"engineer-2": "SEAT_MISSING"})
        self.add(lane=2)
        self.refuse("SEAT_MISSING", "claim", profile="profile-d", seat="engineer-2")

    def test_incomplete_or_unfit_profile_cannot_take_over(self):
        self.passed()
        self.checkpoint()
        self.ok("roster load", self.new_profile(self.drop))
        self.refuse("SEAT_MISSING", "resume", profile="profile-d", authority="made-up:yes")
        self.refuse("UNKNOWN_PROFILE", "resume", profile="profile-z", authority="made-up:yes")
        for hour, state in ((10, "reference"), (11, "retired")):  # an active session steps down, then goes for good
            self.ok("roster load", self.roster("b", lambda value: value["bindings"][4].update(state=state), hour))
            self.refuse(f"BINDING_{state.upper()}", "resume", profile="profile-b", authority="made-up:yes")
        self.ok("roster load", self.roster("c", lambda value: value["profile"].update(enabled=False)))
        self.refuse("PROFILE_DISABLED", "resume", profile="profile-c", authority="made-up:yes")

    def test_doubled_seat_and_doubled_session(self):
        twice = self.roster("a", lambda v: v["bindings"].append({**v["bindings"][1], "session": "made-up-other"}))
        self.no("SEAT_DOUBLED", "roster load", twice)
        for state in ("active", "retired"):  # one session, listed twice for one seat
            again = self.roster("a", lambda v: v["bindings"].append({**v["bindings"][1], "state": state}))
            self.no("SEAT_DOUBLED", "roster load", again)
        shared = self.roster("a", lambda v: v["bindings"][1].update(session=v["bindings"][2]["session"]))
        self.no("SESSION_DOUBLED", "roster load", shared)
        across = self.roster("a", lambda v: v["bindings"][1].update(session="made-up-b-engineer-1"))
        self.no("SESSION_DOUBLED", "roster load", across)

    def test_unknown_seat_and_other_provider(self):
        self.no("UNKNOWN_SEAT", "roster load", self.roster("a", lambda v: v["bindings"][1].update(seat="engineer-9")))
        self.no("WRONG_PROFILE", "roster load", self.roster("a", lambda v: v["profile"].update(provider="codex")))

    def test_rebinding_retires_the_old_row_and_makes_its_generation_stale(self):
        self.add()
        self.ok("roster load", self.roster("a", lambda v: v["bindings"][1].update(session="made-up-new")))
        rows = self.sql("SELECT generation, session_id, state, verified_at FROM binding WHERE profile_id = 'profile-a' "
                        "AND seat_id = 'engineer-1' ORDER BY generation")
        self.assertEqual(rows, [(1, "made-up-a-engineer-1", "retired", "2030-01-01T09:00:00.000000+00:00"),
                                (2, "made-up-new", "active", "2030-01-01T10:00:00.000000+00:00")])
        self.refuse("BINDING_STALE", "claim", seat="engineer-1", generation=1)
        self.refuse("BINDING_STALE", "claim", seat="engineer-1", generation=3)
        self.no("ROSTER_STALE", "roster load", FIXTURES / "roster-a.json")  # the older file cannot undo it
        old_check = self.roster("a", lambda v: v["bindings"][1].update(verified_at="2030-01-01T09:00:00+00:00"))
        self.no("BINDING_STALE", "roster load", old_check)  # nor can an old check inside a newer file
        self.yes("claim", seat="engineer-1", generation=2)

    def checked(self, file_hour, seat_hour, **change):
        """Profile B's roster at one hour, with engineer-1 last checked at another."""
        return self.roster("b", lambda value: value["bindings"][1].update(
            verified_at=f"2030-01-01T{seat_hour}:00:00+00:00", **change), file_hour)

    def test_a_seat_let_go_by_a_later_check_is_not_brought_back_by_an_older_one(self):
        self.passed()
        self.checkpoint()
        for hour, state in ((12, "reference"), (14, "retired")):
            self.ok("roster load", self.checked(hour, hour, state=state))
            for older in (hour - 1, hour):  # an older check, or one as late, inside a newer file
                self.no("BINDING_STALE", "roster load", self.checked(hour + 1, older))
            self.refuse(f"BINDING_{state.upper()}", "resume", profile="profile-b", authority="made-up:yes")
        self.ok("roster load", self.checked(15, 15))  # a newer check can bring it back
        self.yes("resume", profile="profile-b", generation=2, authority="made-up:yes")

    def test_a_session_confirmed_by_a_later_check_is_not_replaced_by_an_older_one(self):
        self.assertEqual(self.ok("roster load", self.checked(12, 12))["new_bindings"], 0)
        for change in ({"session": "made-up-other"}, {"state": "retired"}, {"state": "reference"}):
            for older in (10, 12):
                self.no("BINDING_STALE", "roster load", self.checked(13, older, **change))
        self.ok("roster load", self.checked(13, 10))  # an older check that agrees changes nothing
        self.no("BINDING_STALE", "roster load", self.checked(14, 11, session="made-up-other"))  # and forgets nothing
        self.assertEqual(self.sql("SELECT generation, session_id, state, verified_at, checked_at FROM binding "
                                  "WHERE profile_id = 'profile-b' AND seat_id = 'engineer-1'"),
                         [(1, "made-up-b-engineer-1", "active", "2030-01-01T09:00:00.000000+00:00", "2030-01-01T12:00:00.000000+00:00")])
        self.ok("roster load", self.checked(14, 14, session="made-up-other"))

    def test_an_older_file_cannot_turn_a_disabled_profile_back_on(self):
        self.passed()
        self.checkpoint()
        self.ok("roster load", self.roster("b", lambda v: v["profile"].update(enabled=False)))
        self.no("ROSTER_STALE", "roster load", FIXTURES / "roster-b.json")
        self.no("ROSTER_STALE", "roster load", self.roster("b", lambda v: None))  # nor one as late as the check that did it
        self.no("PROFILE_DISABLED", "roster check", profile="profile-b")
        self.refuse("PROFILE_DISABLED", "resume", profile="profile-b", authority="made-up:yes")
        self.ok("roster load", self.roster("b", lambda v: v["profile"].update(verified_at="2030-01-01T11:00:00+00:00")))
        self.yes("resume", profile="profile-b", authority="made-up:yes")  # a newer check can

    def test_a_newer_file_may_not_silently_drop_a_seat(self):
        self.passed()
        self.checkpoint()
        value = self.no("SEAT_MISSING", "roster load", self.roster("b", self.drop))
        self.assertEqual(value["delta"]["seats"], ["engineer-2"])

        def only_another_session(value):  # the seat is named, but not the session it has now
            value["bindings"][3].update(session="made-up-other", state="reference")
        self.no("SEAT_MISSING", "roster load", self.roster("b", only_another_session))
        self.no("SEAT_MISSING", "roster load", self.roster("b", lambda v: v["bindings"].clear()))
        # letting go is said out loud, and then the profile is incomplete
        self.ok("roster load", self.roster("b", lambda v: v["bindings"][3].update(state="retired")))
        self.refuse("BINDING_RETIRED", "resume", profile="profile-b", authority="made-up:yes")

    def test_reloading_the_same_roster_changes_nothing(self):
        before = self.rows()
        self.assertEqual(self.ok("roster load", FIXTURES / "roster-a.json")["new_bindings"], 0)
        self.assertEqual(self.rows(), before)

    def test_two_seats_may_swap_sessions(self):
        def swap(value):
            one, two = value["bindings"][1], value["bindings"][3]
            one["session"], two["session"] = two["session"], one["session"]
        self.assertEqual(self.ok("roster load", self.roster("a", swap))["new_bindings"], 2)
        self.ok("roster check", profile="profile-a")

    def test_wrong_and_disabled_profile_reference_and_retired_binding(self):
        self.add()
        self.yes("claim", seat="engineer-1")
        self.refuse("WRONG_PROFILE", "submit", profile="profile-b", digest=R1)
        self.refuse("UNKNOWN_PROFILE", "claim", profile="profile-z", seat="engineer-1")
        for hour, state in ((10, "reference"), (11, "retired")):
            self.ok("roster load", self.roster("a", lambda value: value["bindings"][1].update(state=state), hour))
            self.refuse(f"BINDING_{state.upper()}", "submit", digest=R1)
        self.ok("roster load", self.roster("b", lambda value: value["profile"].update(enabled=False)))
        self.add("W-2", 2)
        self.refuse("PROFILE_DISABLED", "claim", "W-2", profile="profile-b", seat="engineer-2")

    def test_template_must_have_the_whole_shape(self):
        bad = self.folder / "seats.json"
        text = (FIXTURES / "seats.json").read_text("utf-8")
        self.store = self.folder / "other.db"
        for old, new, code in (('"filings"', '"engine"', continuity.contract.InputError),
                               ('"kind": "coordinator"', '"kind": "engineer"', continuity.contract.InputError)):
            bad.write_text(text.replace(old, new), "utf-8")
            with self.assertRaises(code):
                self.do("init", template=bad)
        crossed = text.replace('"kind": "engineer", "pair": "reviewer-1"', '"kind": "engineer", "pair": "reviewer-2"')
        bad.write_text(crossed, "utf-8")
        nobody = text.replace('"id": "filings", "kind": "specialist", "pair": null', '"id": "filings", "kind": "specialist", "pair": "x"')
        self.assertNotEqual(nobody, text)
        for wrong in (crossed, nobody):
            bad.write_text(wrong, "utf-8")
            with self.assertRaisesRegex(continuity.contract.InputError, "name each other"):
                self.do("init", template=bad)
        self.ok("init", template=FIXTURES / "seats.json")
        self.assertEqual(self.do("init", template=FIXTURES / "seats.json")["reason_codes"], ["STORE_EXISTS"])


if __name__ == "__main__":
    unittest.main()
