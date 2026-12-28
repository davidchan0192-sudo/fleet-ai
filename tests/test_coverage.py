import contextlib
import copy
import io
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from fleet_ai import cli, contract  # noqa: E402
from test_coverage_reference import denominator  # noqa: E402

EXAMPLE = ROOT / "examples" / "coverage"


def fig(subject="a", target="revenue", end="2030-06-30", unit="USD"):
    return {"subject_ref": subject, "target_id": target, "period_end": end, "unit": unit}


def key(**named):
    return {name: value for name, value in fig(**named).items() if name != "unit"}


def extract(*expected, **more):
    subjects, targets = ({f[n] for f in expected} - {None} for n in ("subject_ref", "target_id"))
    return {"generation": "g2", "expected": list(expected), "refused": ["ON_HOLD"], "live": [], "claims": [],
            "denominators": [{"target_id": t, "expected": denominator(t, expected)[0], "weight": 1} for t in sorted(targets)],
            "subjects": [{"subject_ref": s, "weight": 1} for s in sorted(subjects)],
            "sources": [{"source_ref": "s", "approved": True, "ease": 1, "subject_refs": sorted(subjects), "target_ids": sorted(targets)}], **more}


def cand(name, body, *figures, sha="1", **more):
    return {"id": name, "sha256": sha * 64, "kind": "salvage", "source_ref": "s", "generation": "g2", "figures": list(figures),
            "denominators": {d["target_id"]: denominator(d["target_id"], body["expected"])[1] for d in body["denominators"]}, **more}


class Coverage(unittest.TestCase):
    def call(self, body, candidates, *more, reviews=(), generation="g2"):
        with tempfile.TemporaryDirectory() as folder:
            names = {"extract": body, "retained": {"candidates": candidates, "reviews": list(reviews)}}
            for name, value in names.items():
                pathlib.Path(folder, name).write_text(value if isinstance(value, str) else json.dumps(value), "utf-8")
            before = {p.name: p.read_bytes() for p in pathlib.Path(folder).iterdir()}
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                code = cli.main(["coverage", "queue", "--extract", f"{folder}/extract", "--retained", f"{folder}/retained",
                                 "--generation", generation, "--json", *more])
            self.assertEqual({p.name: p.read_bytes() for p in pathlib.Path(folder).iterdir()}, before)
            self.assertNotIn(folder, printed.getvalue())
        return code, contract.check(json.loads(printed.getvalue()))

    def queue(self, *args, **more):
        """(claimable id: figures), (held id: reason, figures)"""
        code, receipt = self.call(*args, **more)
        self.assertEqual((code, receipt["live_receipt"]), (0, None), receipt)
        items = receipt["delta"]["queue"]
        for item in items:
            self.assertTrue(item["reason"] and item["next_action"])
            self.assertEqual(item["state"] == "claimable", bool(item["idempotency_key"]))
        self.assertEqual(sum(i.get("expected_new", 0) for i in items), receipt["delta"]["counts"]["expected_new"])
        return ([(i["id"], len(i["keys"])) for i in items if i["state"] == "claimable"],
                [(i["id"], i["reason"], len(i["keys"])) for i in items if i["state"] == "held"])

    def test_example(self):
        body, saved = (json.loads((EXAMPLE / f"{n}.json").read_text("utf-8")) for n in ("extract", "retained"))
        claimable, held = self.queue(body, saved["candidates"], reviews=saved["reviews"], generation="example-gen-2")
        self.assertEqual(claimable, [("batch-2", 2), ("batch-1", 1), ("source-1", 2)])
        self.assertEqual(held, [("batch-5", "NULL_KEY", 1), ("batch-4", "RESERVED", 1), ("batch-3", "STALE_GENERATION", 1),
                                ("batch-5", "DENOMINATOR_CHANGED", 1), ("batch-2", "UNIT_MISMATCH", 1)])

    def test_a_stale_extract_is_blocked(self):
        body = extract(fig())
        code, receipt = self.call(body, [cand("c", body, fig())], generation="g3")
        self.assertEqual((code, receipt["status"], receipt["reason_codes"]), (2, "blocked", ["STALE_EXTRACT"]))
        self.assertNotIn("queue", receipt["delta"])
        self.assertTrue(receipt["next_action"])

    def test_a_stale_candidate_is_held_without_a_rank(self):
        body = extract(fig())
        for old in ("g1", None):
            _, receipt = self.call(body, [cand("c", body, fig(), generation=old)])
            item, = receipt["delta"]["queue"]
            self.assertEqual((item["state"], item["reason"]), ("held", "STALE_GENERATION"))
            self.assertFalse({"rank", "score", "expected_new"} & set(item))
            self.assertIn("NOTHING_TO_CLAIM", receipt["reason_codes"])

    def test_denominators(self):
        old = extract(fig(), fig("b"), fig(target="cash"))
        both = cand("c", old, fig(), fig(target="cash"))
        grown = extract(fig(), fig("b"), fig("d"), fig(target="cash"))
        swapped = extract(fig(), fig("d"), fig(target="cash"))        # same count, other figures
        for now in (grown, swapped):
            self.assertEqual(self.queue(now, [both]), ([("c", 1)], [("c", "DENOMINATOR_CHANGED", 1)]))
        unknown = {**both, "denominators": {}}
        self.assertEqual(self.queue(old, [unknown]), ([], [("c", "DENOMINATOR_CHANGED", 2)]))
        short = copy.deepcopy(old)
        next(d for d in short["denominators"] if d["target_id"] == "revenue")["expected"] = 9
        self.assertEqual(self.queue(short, [both]), ([("c", 1)], [("c", "DENOMINATOR_INCONSISTENT", 1)]))
        live = {**old, "live": [key(subject="b")]}                    # progress does not change a denominator
        self.assertEqual(self.queue(live, [both]), ([("c", 2)], []))

    def test_thirty_figures_in_the_wrong_unit(self):
        """Made-up. All 30 are held; the same figures in the right unit are offered through another candidate."""
        good = [fig(f"s{n:02}", unit="hectare") for n in range(31)]
        body = extract(*good)
        wrong = cand("wrong", body, *({**f, "unit": "acre"} for f in good[:30]), good[30])
        self.assertEqual(self.queue(body, [wrong]), ([("wrong", 1)], [("wrong", "UNIT_MISMATCH", 30)]))
        right = cand("right", body, *good[:30], sha="2")
        self.assertEqual(self.queue(body, [wrong, right]), ([("right", 30), ("wrong", 1)], [("wrong", "UNIT_MISMATCH", 30)]))
        for a, b in ((None, "acre"), ("acre", None), (None, None)):   # an unknown unit is not a match either
            body = extract(fig(unit=a))
            self.assertEqual(self.queue(body, [cand("c", body, fig(unit=b))]), ([], [("c", "UNIT_MISMATCH", 1)]))

    def test_a_null_matches_nothing_and_is_counted(self):
        for name in ("subject", "target", "end"):
            blank = fig(**{name: None})
            body = extract(fig(), blank, live=[key(**{name: None})])
            code, receipt = self.call(body, [cand("c", body, fig(), blank, blank)])
            delta = receipt["delta"]
            self.assertEqual([(i["reason"], len(i["keys"])) for i in delta["queue"]], [("NEW_FIGURES", 1), ("NULL_KEY", 2)])
            self.assertEqual(delta["counts"]["null_keys"], {"expected": 1, "live": 1, "candidates": 2})
            self.assertLessEqual({"NULL_KEY", "NULL_KEY_IN_EXPECTED", "NULL_KEY_IN_LIVE"}, set(receipt["reason_codes"]))

    def test_live_and_overlaps(self):
        body = extract(fig(), fig("b"), fig("d"), live=[key(subject="d")])
        some = [cand("one", body, fig(), fig("d")), cand("two", body, fig(), fig("b"), fig("b"), sha="2")]
        self.assertEqual(self.queue(body, some), ([("two", 2)], []))
        counts = self.call(body, some)[1]["delta"]["counts"]
        self.assertEqual(counts["figures"], {"live": 1, "repeated": 1, "in_a_better_item": 1, "held": 0, "expected_new": 2})

    def test_reserved_work_is_not_offered(self):
        body = extract(fig(), fig("b"))
        some = [cand("one", body, fig()), cand("two", body, fig(), fig("b"), sha="2")]
        for claim in ({"candidate": "one"}, key(), {"subject_ref": "a"}):
            taken = {**body, "claims": [{"owner": "x", "state": "open", **claim}]}
            self.assertEqual(self.queue(taken, some), ([("two", 1)], [("one", "RESERVED", 1), ("two", "RESERVED", 1)]))
            taken["claims"][0]["state"] = "closed"
            self.assertEqual(self.queue(taken, some), ([("two", 2)], []))

    def test_a_review_counts_for_its_exact_digest(self):
        body = extract(fig())
        for sha, verdict, stage in (("1", "PASS", "reviewed"), ("2", "PASS", "candidate"), ("2", "FAIL", "candidate"), ("1", "FAIL", None)):
            _, receipt = self.call(body, [cand("c", body, fig())], reviews=[
                {"candidate": "c", "sha256": sha * 64, "verdict": verdict, "ref": "r"}])
            item, = receipt["delta"]["queue"]
            self.assertEqual(item["stage"] if item["state"] == "claimable" else None, stage)
            self.assertEqual(len(receipt["evidence_refs"]), stage == "reviewed")

    def test_sources_and_weights(self):
        body = extract(fig(), fig("b"))
        source = body["sources"][0]
        some = [cand("c", body, fig(), fig("b"))]
        for change, expected in (({"sources": []}, ([], [("c", "SOURCE_UNKNOWN", 2)])),
                                 ({"sources": [{**source, "approved": False}]}, ([], [("c", "SOURCE_NOT_APPROVED", 2)])),
                                 ({"sources": [{**source, "subject_refs": ["a"]}]}, ([("c", 1)], [("c", "SOURCE_NOT_APPLICABLE", 1)])),
                                 ({"subjects": body["subjects"][:1]}, ([("c", 1)], [("c", "WEIGHT_MISSING", 1)]))):
            self.assertEqual(self.queue({**body, **change}, some), expected)

    def test_order(self):
        names = "abdefgh"
        body = extract(*map(fig, names))
        body["subjects"] = [{"subject_ref": s, "weight": {"a": 5, "b": 2, "d": 2}.get(s, 1)} for s in names]
        body["sources"].append({**body["sources"][0], "source_ref": "easy", "ease": 3})
        some = [cand("new", body, fig("a"), kind="new_source"), cand("two", body, fig("b"), sha="2"),
                cand("easy", body, fig("e"), sha="3", source_ref="easy"), cand("more", body, fig("f"), fig("g"), sha="4"),
                cand("tie", body, fig("d"), sha="5"), cand("last", body, fig("h"), sha="6")]
        self.assertEqual([i for i, _ in self.queue(body, some)[0]], ["easy", "more", "tie", "two", "last", "new"])
        passed = [{"candidate": "two", "sha256": "2" * 64, "verdict": "PASS", "ref": "r"}]
        self.assertEqual([i for i, _ in self.queue(body, some[::-1], reviews=passed)[0]], ["easy", "more", "two", "tie", "last", "new"])

    def test_idempotency_key_names_exactly_this_work(self):
        body = extract(fig(), fig("b"))
        def one(body, *figures, **more):
            return self.call(body, [cand("c", body, *figures, **more)])[1]["delta"]["queue"][0]["idempotency_key"]
        first = one(body, fig(), fig("b"))
        self.assertEqual(first, one(body, fig("b"), fig()))
        self.assertEqual(len({first, one(body, fig()), one(body, fig(), fig("b"), sha="2"),
                              one({**body, "live": [key()]}, fig(), fig("b"))}), 4)
        later = self.call({**body, "generation": "g3"}, [cand("c", body, fig(), fig("b"), generation="g3")], generation="g3")[1]
        self.assertEqual((later["delta"]["queue"][0]["state"], later["delta"]["queue"][0]["keys"]), ("claimable", [["a", "revenue", "2030-06-30"], ["b", "revenue", "2030-06-30"]]))
        self.assertNotEqual(later["delta"]["queue"][0]["idempotency_key"], first)

    def test_absurdly_long_numbers_are_an_input_error(self):
        body = extract(fig())
        for part, name in (("subjects", "weight"), ("denominators", "weight"), ("denominators", "expected"), ("sources", "ease")):
            for size, code in ((10 ** 4000, "STORE_INVALID"), (10 ** 100, "STORE_INVALID"), (10 ** 100 - 1, None)):
                _, receipt = self.call({**body, part: [{**body[part][0], name: size}]}, [cand("c", body, fig())])
                self.assertEqual("STORE_INVALID" if receipt["status"] == "error" else None, code, receipt["reason_codes"])
                self.assertNotIn("INTERNAL_ERROR", receipt["reason_codes"])

    def test_a_claim_that_matches_nothing_expected_is_named(self):
        body = extract(fig(), fig("b"))
        some = [cand("one", body, fig()), cand("odd", body, fig("Z"), sha="2")]
        def ask(*claims, state="open"):
            _, receipt = self.call({**body, "claims": [{"owner": "x", "state": state, **claim} for claim in claims]}, some)
            return "CLAIM_MATCHES_NOTHING_EXPECTED" in receipt["reason_codes"], receipt["delta"].get("unmatched")
        lost = [{"candidate": "odd"}, {"subject_ref": "B"}, {"subject_ref": "a", "target_id": "cash"}]
        self.assertEqual(ask({"subject_ref": "b"}, {"candidate": "one"}, *lost[::-1]), (True, {"claims": lost}))
        self.assertEqual(ask(*lost, state="closed"), (False, None))
        self.assertEqual(ask({"subject_ref": "b"}, {"candidate": "one"}, {"candidate": "gone"}), (False, None))

    def test_limit_shows_less_and_counts_all(self):
        body = extract(*(fig(s) for s in "abd"))
        some = [cand(s, body, fig(s)) for s in "abd"] + [cand("old", body, fig(), generation="g1")]
        delta = self.call(body, some, "--limit", "1")[1]["delta"]
        self.assertEqual(([i["id"] for i in delta["queue"]], delta["counts"]["expected_new"], delta["counts"]["claimable_shown"]),
                         (["a", "old"], 3, 1))
        self.assertEqual(self.call(body, some, "--limit", "0")[0], 1)

    def test_unsafe_input_is_refused(self):
        body = extract(fig())
        good = cand("c", body, fig())
        broken = [({k: v for k, v in body.items() if k != part}, [good]) for part in body]
        broken += [({**body, **change}, [good]) for change in (
            {"expected": [fig(), fig(unit="MYR")]}, {"expected": [key()]}, {"live": [fig()]}, {"generation": ""},
            {"denominators": body["denominators"] * 2}, {"denominators": [{**body["denominators"][0], "weight": 1.5}]},
            {"denominators": [{**body["denominators"][0], "weight": True}]}, {"subjects": [{"subject_ref": "a", "weight": 0}]},
            {"subjects": [{"subject_ref": "a"}]}, {"sources": [{**body["sources"][0], "approved": "yes"}]},
            {"sources": [{**body["sources"][0], "subject_refs": "a"}]}, {"claims": [{"owner": "x", "state": "open"}]})]
        broken += [(body, [{**good, **change}]) for change in (
            {"sha256": "1"}, {"kind": "other"}, {"generation": 2}, {"denominators": []}, {"denominators": {"revenue": 1}},
            {"figures": [fig(), fig(unit="MYR")]}, {"figures": [key()]}, {"figures": [fig(end="20300630")]}, {"figures": [fig("a ")]})]
        broken += [(body, [good, good]), ("", [good]), ("[]", [good]), (body, "x")]
        for one, some in broken:
            code, receipt = self.call(one, some)
            self.assertEqual((code, receipt["status"]), (1, "error"), str((one, some))[:200])
            self.assertNotIn("INTERNAL_ERROR", receipt["reason_codes"], receipt["next_action"])


if __name__ == "__main__":
    unittest.main()
