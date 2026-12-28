"""The queue against a plain version that shares no code with it, on seeded made-up data."""
import copy
import hashlib
import json
import pathlib
import random
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from fleet_ai import contract  # noqa: E402
from fleet_ai.commands import coverage  # noqa: E402

NAMES = ("subject_ref", "target_id", "period_end")


def denominator(target, expected):
    """What the command prints for a target, worked out again from the listed figures."""
    keys = sorted({tuple(r[n] for n in NAMES) for r in expected if r["target_id"] == target and None not in (r["subject_ref"], r["period_end"])})
    blank = sum(r["target_id"] == target and None in (r["subject_ref"], r["period_end"]) for r in expected)
    return len(keys) + blank, hashlib.sha256(json.dumps([target, [list(k) for k in keys], blank], separators=(",", ":")).encode()).hexdigest()


def fixture(seed, subjects, targets, years, candidates, size):
    """An extract and retained work with overlaps, stale rows, nulls, changed denominators and every other hold."""
    rng = random.Random(seed)
    subject, target = [f"example-{n}" for n in range(subjects)], [f"measure-{n}" for n in range(targets)]
    period = [f"{2030 + n}-06-30" for n in range(years)]
    unit = {(s, t): rng.choice(["USD", "MYR", "percent"]) for s in subject for t in target}
    full = [(s, t, p) for s in subject for t in target for p in period]
    row = lambda key: dict(zip(NAMES, key))
    blanked = lambda key: {**row(key), rng.choice(NAMES): None}
    expected = [{**row(k), "unit": None if rng.random() < .01 else unit[k[:2]]} for k in full if rng.random() < .95]
    for r in expected:
        if rng.random() < .1:
            r["reason"] = rng.choice(["MISSING", "ON_HOLD"])
    expected += [dict(r) for r in rng.sample(expected, len(expected) // 50)]
    expected += [{**blanked(rng.choice(full)), "unit": "USD"} for _ in range(3)]
    live = [row(k) for k in rng.sample(full, len(full) // 3)] + [blanked(rng.choice(full)) for _ in range(3)]
    now = {t: denominator(t, expected) for t in target}
    extract = {
        "generation": "made-up-2", "expected": expected, "refused": ["ON_HOLD"], "live": live,
        "denominators": [{"target_id": t, "expected": now[t][0] + (n % 9 == 8), "weight": rng.randint(1, 5)} for n, t in enumerate(target)],
        "subjects": [{"subject_ref": s, "weight": rng.randint(1, 9)} for s in subject if rng.random() < .95],
        "sources": [{"source_ref": f"source-{n}", "approved": n != 0, "ease": rng.randint(1, 4), "subject_refs": rng.sample(subject, max(1, subjects * 4 // 5)),
                     "target_ids": rng.sample(target, max(1, targets * 4 // 5))} for n in range(8)],
        "claims": [{"owner": "made-up", "state": rng.choice(["open", "closed"]), "candidate": f"c-{rng.randrange(candidates)}"} for _ in range(candidates // 20 + 1)]
        + [{"owner": "made-up", "state": rng.choice(["open", "closed"]), **row(k)} for k in rng.sample(full, len(full) // 50 + 1)]
        + [{"owner": "made-up", "state": "open", "subject_ref": subject[-1], "target_id": target[0]}]}
    found, reviews = [], []
    for n in range(candidates):
        s = rng.sample(subject, min(subjects, 3))       # a candidate sits in a few subjects, so candidates overlap
        near = [k for k in full if k[0] in s] if len(full) < 500 else [(a, t, p) for a in s for t in target for p in period]
        keys = rng.sample(near, min(len(near), rng.randint(1, size)))
        if n % 7 == 0:
            keys += rng.sample(full, 1) + keys[:1]
        wrong = rng.random() < .1
        sha = hashlib.sha256(str(n).encode()).hexdigest()
        found.append({"id": f"c-{n}", "sha256": sha, "kind": rng.choice(["salvage", "salvage", "new_source"]),
                      "source_ref": f"source-{rng.choice([0, 1, 1, 2, 3, 4, 5, 6, 7, 7, 8]) if rng.random() < .3 else rng.randint(1, 7)}",
                      "generation": rng.choice(["made-up-1", None]) if rng.random() < .1 else "made-up-2",
                      "denominators": {t: "0" * 64 if rng.random() < .05 else now[t][1] for t in target if rng.random() < .97},
                      "figures": [{**row(k), "unit": "thousand" if wrong else unit[k[:2]]} for k in keys]
                      + [{**blanked(rng.choice(full)), "unit": "USD"} for _ in range(rng.random() < .1)]})
        for _ in range(rng.choice([0, 0, 1, 2])):
            reviews.append({"candidate": f"c-{n}", "sha256": rng.choice([sha, sha, "f" * 64]),
                            "verdict": rng.choice(["PASS", "PASS", "PASS", "FAIL"]), "ref": f"review-{len(reviews)}"})
    return extract, {"candidates": found, "reviews": reviews}


def plain(extract, retained, indexed=False):
    """The same answer the slow way: lists scanned from the start, and everything counted again for each pick.

    indexed=True looks figures up in dicts and sets instead, so larger cases can be compared too."""
    group = set if indexed else list
    get = lambda r: tuple(r[n] for n in NAMES)
    same = lambda a, b: None not in a and None not in b and a == b
    find = lambda part, key: [r for r in extract[part] if same(get(r), key)]
    if indexed:
        index = {"expected": {}, "live": {}}
        for part in index:
            for r in extract[part]:
                index[part].setdefault(get(r), []).append(r)
        find = lambda part, key: [] if None in key else index[part].get(key, [])
    weight = {r["subject_ref"]: r["weight"] for r in extract["subjects"]}
    scope = {r["target_id"]: (r, denominator(r["target_id"], extract["expected"])) for r in extract["denominators"]}
    source = {r["source_ref"]: r for r in extract["sources"]}
    claims = [r for r in extract["claims"] if r["state"] == "open"]
    reserved = [get(f) for r in claims for c in retained["candidates"] if c["id"] == r.get("candidate") for f in c["figures"]]
    parts = [{n: r[n] for n in NAMES if n in r} for r in claims if "candidate" not in r]
    reserved = group(reserved + [get(p) for p in parts if len(p) == 3])
    parts = [p for p in parts if len(p) < 3]
    held, left = {}, {}
    for c in retained["candidates"]:
        said = {r["verdict"] for r in retained["reviews"] if (r["candidate"], r["sha256"]) == (c["id"], c["sha256"])}
        used, src, seen, left[c["id"]] = c["denominators"], source.get(c["source_ref"]), [], ([], "PASS" in said, c)
        for f in c["figures"]:
            key = get(f)
            if None not in key and (key in seen or find("live", key)):
                seen.append(key)
                continue
            seen.append(key)
            rows = find("expected", key)
            if None in key: why = "NULL_KEY"
            elif said == {"PASS", "FAIL"}: why = "REVIEWS_DISAGREE"
            elif "FAIL" in said: why = "REVIEW_FAILED"
            elif key in reserved or any(all(f[n] == v for n, v in p.items()) for p in parts): why = "RESERVED"
            elif any(r.get("reason") in extract["refused"] for r in rows): why = "GAP_REFUSED"
            elif not rows: why = "NOT_IN_DENOMINATOR"
            elif c["generation"] != extract["generation"]: why = "STALE_GENERATION"
            elif not src: why = "SOURCE_UNKNOWN"
            elif not src["approved"]: why = "SOURCE_NOT_APPROVED"
            elif not (key[0] in src["subject_refs"] and key[1] in src["target_ids"]): why = "SOURCE_NOT_APPLICABLE"
            elif key[1] not in scope or scope[key[1]][0]["expected"] != scope[key[1]][1][0]: why = "DENOMINATOR_INCONSISTENT"
            elif used.get(key[1]) != scope[key[1]][1][1]: why = "DENOMINATOR_CHANGED"
            elif rows[0]["unit"] is None or rows[0]["unit"] != f["unit"]: why = "UNIT_MISMATCH"
            elif key[0] not in weight: why = "WEIGHT_MISSING"
            else:
                left[c["id"]][0].append(key)
                continue
            held.setdefault((c["id"], why), []).append(key)
    queue, gone = [], group()
    while True:
        best = None
        for name, (keys, passed, c) in left.items():
            keys = [k for k in keys if k not in gone]
            if keys:
                score = sum(weight[k[0]] * scope[k[1]][0]["weight"] for k in keys) * source[c["source_ref"]]["ease"]
                rank = (c["kind"] == "new_source", -score, -len(keys), not passed, name)
                if best is None or rank < best[0]:
                    best = rank, sorted(keys)
        if best is None:
            return queue, {k: sorted(v, key=str) for k, v in held.items()}
        queue.append((best[0][4], -best[0][1], best[1]))
        gone = gone | set(best[1]) if indexed else gone + best[1]
        del left[best[0][4]]


def answer(extract, retained):
    delta = coverage.plan(*coverage.load(extract, retained), 10 ** 9)
    part = lambda state: [i for i in delta["queue"] if i["state"] == state]
    return delta, ([(i["id"], i["score"], [tuple(k) for k in i["keys"]]) for i in part("claimable")],
                   {(i["id"], i["reason"]): sorted((tuple(k) for k in i["keys"]), key=str) for i in part("held")})


class Reference(unittest.TestCase):
    def same(self, extract, retained, indexed=False):
        delta, got = answer(copy.deepcopy(extract), copy.deepcopy(retained))
        self.assertEqual(got, plain(extract, retained, indexed))
        keys = [k for _, _, some in got[0] for k in some]
        self.assertEqual((len(keys), len(set(keys))), (delta["counts"]["expected_new"],) * 2)
        self.assertEqual(sum(row["offered"] for row in delta["denominators"].values()), len(keys))
        return delta

    def test_many_small_cases_in_any_order(self):
        reasons, rng = set(), random.Random(11)
        for seed in range(250):
            extract, retained = fixture(seed, 4, 3, 3, 8, 7)
            delta = self.same(extract, retained)
            self.assertEqual(plain(extract, retained), plain(extract, retained, True))
            reasons |= set(delta["counts"]["held_figures"])
            for body in (extract, retained):
                for rows in body.values():
                    if isinstance(rows, list):
                        rng.shuffle(rows)
            self.assertEqual(answer(extract, retained)[0], delta)
        self.assertEqual(reasons | {"DENOMINATOR_INCONSISTENT"}, set(coverage.HOLDS))

    def test_one_larger_case_has_every_hold(self):
        delta = self.same(*fixture(3, 30, 10, 5, 150, 30), indexed=True)
        self.assertEqual(set(delta["counts"]["held_figures"]), set(coverage.HOLDS))
        self.assertTrue(all(delta["counts"]["figures"].values()), delta["counts"])
        self.assertTrue(all(delta["counts"]["null_keys"].values()))

    def take_the_sign(self, out, extract, retained):
        """Remove what the queue has said since about claims that match nothing expected, after working it out here."""
        whole = lambda rows: {tuple(r[n] for n in NAMES) for r in rows if None not in [r[n] for n in NAMES]}
        expected, saved = whole(extract["expected"]), {c["id"]: whole(c["figures"]) for c in retained["candidates"]}
        lost = [{n: v for n, v in c.items() if n not in ("owner", "state")} for c in extract["claims"] if c["state"] == "open" and (
            c["candidate"] in saved and not saved[c["candidate"]] & expected if "candidate" in c
            else not any(all(c.get(n, v) == v for n, v in zip(NAMES, key)) for key in expected))]
        self.assertEqual("CLAIM_MATCHES_NOTHING_EXPECTED" in out["reason_codes"], bool(lost))
        self.assertEqual(out["delta"].pop("unmatched", {"claims": []}), {"claims": sorted(lost, key=lambda c: json.dumps(c, sort_keys=True))})
        out["reason_codes"] = [code for code in out["reason_codes"] if code != "CLAIM_MATCHES_NOTHING_EXPECTED"]
        return bool(lost)

    def test_queue_receipts_are_those_of_the_reviewed_version(self):
        """The digest was made with candidate c7d09c22, before detached was added: 60 stores, some stale, some broken."""
        seen, signs = hashlib.sha256(), set()
        with tempfile.TemporaryDirectory() as folder:
            names = [str(pathlib.Path(folder, name)) for name in ("extract", "retained")]
            for seed in range(60):
                rng = random.Random(seed)
                bodies = fixture(seed, 5, 4, 3, 12, 8)
                if seed % 5 == 4:
                    part = rng.choice(sorted(bodies[0]))
                    bodies[0].pop(part) if seed % 2 else bodies[0].update({part: [{"x": 1}]})
                for name, body in zip(names, bodies):
                    pathlib.Path(name).write_text(json.dumps(body), "utf-8")
                args = types.SimpleNamespace(action="queue", extract=names[0], retained=names[1],
                                             generation="made-up-2" if seed % 7 else "other", limit=rng.choice([1, 5, 999]))
                try:
                    out = coverage.run(args)
                    if out["status"] == "usable":
                        signs.add(self.take_the_sign(out, *bodies))
                except contract.InputError as problem:
                    out = [problem.code, str(problem)]
                seen.update(json.dumps(out).encode())
        self.assertEqual(signs, {True, False})
        self.assertEqual(seen.hexdigest(), "01a998821613450155de80264988285da6ed4cdeed8bf682cbfbbd68b2001a48")


if __name__ == "__main__":
    unittest.main()
