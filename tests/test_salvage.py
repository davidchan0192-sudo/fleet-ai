import contextlib
import copy
import io
import json
import pathlib
import random
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import cli, contract  # noqa: E402
from fleet_ai.commands import salvage  # noqa: E402

EXAMPLE = ROOT / "examples" / "salvage" / "store.json"


def fig(subject="example-a", target="revenue", end="2030-06-30"):
    return {"subject_ref": subject, "target_id": target, "period_end": end}


def cand(name, *figures, sha="1"):
    return {"id": name, "sha256": sha * 64, "figures": list(figures)}


def store(candidates, gaps=None, **more):
    listed = gaps if gaps is not None else [f for c in candidates for f in c["figures"]]
    return {"gaps": [{"reason": "MISSING", **g} for g in listed], "refused": ["ON_HOLD"], "candidates": candidates,
            "reviews": [], "claims": [], "live": {"release": "r1", "ledger": [], "served": []}, **more}


class Salvage(unittest.TestCase):
    def call(self, body, *more):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "store.json")
            path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(["salvage", "next", "--store", str(path), "--json", *more])
            self.assertEqual([p.name for p in pathlib.Path(folder).iterdir()], ["store.json"])
        receipt = contract.check(json.loads(printed.getvalue()))
        self.assertNotIn(folder, printed.getvalue())
        self.assertIsNone(receipt["live_receipt"])
        return code, receipt

    def ids(self, body, part="next"):
        code, receipt = self.call(body)
        self.assertEqual(code, 0, receipt)
        return [item["id"] for item in receipt["delta"][part]]

    def test_example(self):
        code, receipt = self.call(EXAMPLE.read_text(encoding="utf-8"))
        delta = receipt["delta"]
        self.assertEqual((code, [(i["id"], i["stage"], i["expected_new"]) for i in delta["next"]]),
                         (0, [("batch-1", "reviewed", 3), ("batch-2", "candidate", 1)]))
        self.assertEqual([(i["id"], i["stage"]) for i in delta["waiting_for_pages"]], [("batch-3", "ledger")])
        self.assertEqual([i["id"] for i in delta["left_out"]], ["batch-4", "batch-5", "batch-6", "batch-7"])

    def test_live_is_never_offered(self):
        for where, part in (("ledger", "waiting_for_pages"), ("served", "left_out")):
            body = store([cand("a", fig())])
            body["live"][where] = [fig()]
            self.assertEqual((self.ids(body), self.ids(body, part)), ([], ["a"]))

    def test_claims(self):
        one = store([cand("a", fig()), cand("b", fig(), fig(target="cash"), sha="2")])
        for claim in ({"candidate": "a"}, {"target_id": "revenue"}, fig()):
            body = {**one, "claims": [{"owner": "x", "state": "open", **claim}]}
            _, receipt = self.call(body)
            self.assertEqual([(i["id"], i["expected_new"]) for i in receipt["delta"]["next"]], [("b", 1)], claim)
            body["claims"][0]["state"] = "closed"
            self.assertEqual(self.ids(body), ["b"])
        self.assertEqual(self.ids({**one, "claims": [{"owner": "x", "state": "open", "subject_ref": "example-a"}]}), [])
        _, receipt = self.call({**one, "claims": [{"owner": "x", "state": "open", "candidate": "gone"}]})
        self.assertIn("CLAIM_ON_UNKNOWN_CANDIDATE", receipt["reason_codes"])

    def test_reviews_speak_for_one_revision(self):
        def seen(*verdicts):
            _, receipt = self.call(store([cand("a", fig())], reviews=[
                {"candidate": "a", "sha256": sha * 64, "verdict": v, "ref": f"r{n}"} for n, (sha, v) in enumerate(verdicts)]))
            return [i["stage"] for i in receipt["delta"]["next"]]
        self.assertEqual(seen(("1", "PASS")), ["reviewed"])
        self.assertEqual(seen(("9", "PASS")), ["candidate"])
        self.assertEqual(seen(("9", "FAIL")), ["candidate"])
        self.assertEqual(seen(("1", "FAIL")), [])
        self.assertEqual(seen(("1", "PASS"), ("1", "FAIL")), [])

    def test_only_a_listed_open_gap_counts(self):
        one = [cand("a", fig())]
        for gaps in ([], [fig(end=None)], [fig(end="2031-06-30")], [{**fig(), "reason": "ON_HOLD"}],
                     [fig(), {**fig(), "reason": "ON_HOLD"}]):
            self.assertEqual(self.ids(store(one, gaps)), [], gaps)

    def test_limit_and_empty(self):
        body = store([cand("a", fig()), cand("b", fig(target="cash"), fig(target="staff"), sha="2")])
        code, receipt = self.call(body, "--limit", "1")
        self.assertEqual(([i["id"] for i in receipt["delta"]["next"]], receipt["delta"]["counts"]["offered"]), (["b"], 2))
        self.assertEqual(self.call(body, "--limit", "0")[0], 1)
        code, receipt = self.call(store([]))
        self.assertEqual((code, receipt["reason_codes"]), (0, ["NOTHING_TO_OFFER"]))

    def test_unsafe_stores_are_refused(self):
        good = store([cand("a", fig())])
        broken = [{k: v for k, v in good.items() if k != part} for part in good]
        for change in ({"live": {"release": "r1", "served": []}}, {"live": {"release": "r1", "ledger": [], "served": [{"subject_ref": "a"}]}},
                       {"claims": [{"owner": "x", "state": "open"}]}, {"claims": [{"owner": "x", "state": "Open", "candidate": "a"}]},
                       {"claims": [{"owner": "x", "state": "open", "period_end": None}]},
                       {"candidates": [cand("a", fig()), cand("a", fig(), sha="2")]}, {"candidates": [cand("a", fig(end=None))]},
                       {"candidates": [cand("a", fig(subject="example-a "))]}, {"candidates": [cand("a", fig(end="20300630"))]},
                       {"reviews": [{"candidate": "a", "sha256": "1" * 64, "verdict": "pass", "ref": "r"}]}):
            broken.append({**good, **change})
        for body in [*broken, "", "[]", "[" * 100000, '{"gaps":[],"gaps":[]}']:
            code, receipt = self.call(body)
            self.assertEqual((code, receipt["status"]), (1, "error"), str(body)[:90])

    def test_random_stores_against_a_plain_version(self):
        rng = random.Random(7)
        key = lambda f: tuple(f[k] for k in salvage.KEY)
        for _ in range(400):
            pool = [fig(s, t, e) for s in ("a", "b") for t in ("x", "y", "z") for e in ("2030-06-30", "2031-06-30")]
            some = lambda top: rng.sample(pool, rng.randint(0, top))
            body = store([cand(f"c{n}", *some(6), sha=str(n)) for n in range(5)], gaps=some(12),
                         reviews=[{"candidate": f"c{rng.randrange(5)}", "sha256": str(rng.randrange(5)) * 64,
                                   "verdict": rng.choice(["PASS", "FAIL"]), "ref": "r"} for _ in range(4)],
                         claims=[{"owner": "o", "state": rng.choice(["open", "closed"]), "candidate": f"c{rng.randrange(5)}"},
                                 {"owner": "o", "state": rng.choice(["open", "closed"]), **rng.choice(pool)}],
                         live={"release": "r1", "ledger": some(3), "served": some(3)})
            for gap in body["gaps"]:
                gap["reason"] = rng.choice(["MISSING", "MISSING", "ON_HOLD"])
            blocked = {key(f) for part in ("ledger", "served") for f in body["live"][part]}
            for claim in body["claims"]:
                if claim["state"] == "open":
                    blocked |= {key(f) for c in body["candidates"] if c["id"] == claim.get("candidate") for f in c["figures"]}
                    blocked |= {key(claim)} if "subject_ref" in claim else set()
            wanted = {key(g) for g in body["gaps"] if g["reason"] == "MISSING"} - blocked
            failed = {(r["candidate"], r["sha256"]) for r in body["reviews"] if r["verdict"] == "FAIL"}
            passed = {(r["candidate"], r["sha256"]) for r in body["reviews"] if r["verdict"] == "PASS"}
            pool_of = {c["id"]: ({key(f) for f in c["figures"]}, (c["id"], c["sha256"]) in passed)
                       for c in body["candidates"] if (c["id"], c["sha256"]) not in failed}
            expected = []
            while True:
                ranked = sorted((-len(keys & wanted), not ok, name) for name, (keys, ok) in pool_of.items() if keys & wanted)
                if not ranked:
                    break
                gain, not_ok, name = ranked[0]
                expected.append((name, -gain, "candidate" if not_ok else "reviewed"))
                wanted -= pool_of.pop(name)[0]
            _, receipt = self.call(body)
            self.assertEqual([(i["id"], i["expected_new"], i["stage"]) for i in receipt["delta"]["next"]], expected)
            shuffled = copy.deepcopy(body)
            for part in ("gaps", "candidates", "reviews", "claims"):
                rng.shuffle(shuffled[part])
            self.assertEqual(self.call(shuffled)[1]["delta"]["next"], receipt["delta"]["next"])


if __name__ == "__main__":
    unittest.main()
