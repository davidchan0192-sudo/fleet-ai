"""coverage detached: a pinned export, all of it ranked, and a last good result that survives. Made-up data only."""
import copy
import hashlib
import json
import os
import pathlib
import random
import signal
import stat
import sys
import tempfile
import tracemalloc
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from fleet_ai import cli, contract  # noqa: E402
from fleet_ai.commands import coverage  # noqa: E402
from test_coverage import cand, extract, fig, key  # noqa: E402
from test_coverage_reference import NAMES, fixture, plain  # noqa: E402

PINS = {"ledger": "made-up-ledger-1", "index": "made-up-index-1", "schema": "made-up-schema-1", "mapping": "made-up-mapping-1"}
PARSER = cli.Parser(prog="coverage", allow_abbrev=False)
coverage.add_arguments(PARSER)
STEPS = ("open", "write", "fsync", "close", "replace")
POSIX = unittest.skipUnless(os.name == "posix", "links, and a folder that can be flushed")
FORKS = unittest.skipUnless(hasattr(os, "fork"), "needs fork and SIGKILL")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def manifest(body, saved, raw):
    """What an exporter writes, worked out here without the command's own code."""
    keys = lambda rows: sorted(([r[n] for n in NAMES] for r in rows), key=json.dumps)
    full = {"expected": keys(body["expected"]), "live": keys(body["live"]), "candidates": {c["id"]: keys(c["figures"]) for c in saved["candidates"]}}
    return {"generation": body["generation"], "versions": dict(PINS),
            "files": {name: {"name": f"{name}.json", "sha256": sha(raw[name]), "bytes": len(raw[name])} for name in raw},
            "counts": {**{part: len(rows) for part, rows in {**body, **saved}.items() if part != "generation"},
                       "candidate_figures": sum(len(c["figures"]) for c in saved["candidates"])},
            "keys_sha256": sha(json.dumps(full, sort_keys=True, separators=(",", ":")).encode())}


class Detached(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.out = self.folder / "result" / "last-good.json"
        self.out.parent.mkdir()
        self.body = extract(fig(), fig("b"), fig(target="cash"))
        self.saved = {"candidates": [cand("one", self.body, fig(), fig("b")), cand("two", self.body, fig(), fig(target="cash"), sha="2")], "reviews": []}

    def export(self, body=None, saved=None, change=None, name="manifest.json"):
        body, saved = body or self.body, saved or self.saved
        raw = {"extract": json.dumps(body).encode(), "retained": json.dumps(saved).encode()}
        for part, content in raw.items():
            (self.folder / f"{part}.json").write_bytes(content)
        value = manifest(body, saved, raw)
        if change:
            change(value)
        (self.folder / name).write_text(json.dumps(value), "utf-8")

    def do(self, *more, generation="g2", **pins):
        line = ["detached", "--manifest", str(self.folder / "manifest.json"), "--generation", generation]
        for name, value in {**PINS, **pins}.items():
            line += [f"--{name}", value]
        args = PARSER.parse_args([*line, *more])
        args.settings, args.settings_dir = {}, self.folder
        value = contract.check(coverage.run(args))
        self.assertNotIn(str(self.folder), json.dumps(value))
        return value

    def write(self):
        return self.do("--out", str(self.out), "--apply")

    def refused(self, reason, *more, **pins):
        """One reason, a next step, nothing ranked."""
        with mock.patch.object(coverage, "plan", side_effect=AssertionError("ranked before it was refused")):
            value = self.do(*more, **pins)
        self.assertEqual((value["status"], value["reason_codes"]), ("blocked", [reason]), value)
        self.assertTrue(value["next_action"])
        self.assertFalse({"result", "counts"} & set(value["delta"]))

    def invalid(self, *more):
        with self.assertRaises(contract.InputError) as problem:
            self.do(*more)
        return problem.exception.code

    def test_example(self):
        self.folder = ROOT / "examples" / "coverage"
        value = self.do(generation="example-gen-2")
        self.assertEqual([(i["id"], i["state"]) for i in value["delta"]["result"]["coverage"]["queue"]][:4],
                         [("batch-2", "claimable"), ("batch-1", "claimable"), ("source-1", "claimable"), ("batch-5", "held")])

    def test_every_missing_or_different_pin_has_its_own_reason(self):
        def at(*path, value):
            def change(pins):
                for name in path[:-1]:
                    pins = pins[name]
                if value is None:
                    del pins[path[-1]]
                else:
                    pins[path[-1]] = value
            return change
        cases = [(("generation",), "GENERATION", "g1"), (("keys_sha256",), "KEY_SET", "0" * 64)]
        cases += [(("versions", name), f"{name.upper()}_VERSION", "old") for name in PINS]
        cases += [(("counts", name), f"{name.upper()}_COUNT", 99) for name in coverage.COUNTS]
        seen = set()
        for path, reason, other in cases:
            for value, kind in ((None, "MISSING"), (other, "MISMATCH")):
                self.export(change=at(*path, value=value))
                self.refused(f"{reason}_{kind}", "--out", str(self.out), "--apply")
                seen.add(f"{reason}_{kind}")
        for name in ("extract", "retained"):
            size = (self.folder / f"{name}.json").stat().st_size
            for part, value, reason in (("name", None, "NAME_MISSING"), ("sha256", None, "SHA256_MISSING"), ("bytes", None, "BYTES_MISSING"),
                                        ("sha256", "0" * 64, "DIGEST_MISMATCH"), ("bytes", size - 1, "SIZE_MISMATCH"),
                                        ("bytes", size + 1, "TRUNCATED"), ("name", "gone.json", "FILE_MISSING")):
                self.export(change=at("files", name, part, value=value))
                self.refused(f"{name.upper()}_{reason}", "--out", str(self.out), "--apply")
                seen.add(f"{name}{reason}")
        self.assertEqual(len(seen), 2 * len(cases) + 14)
        for part, reason in (("versions", "LEDGER_VERSION_MISSING"), ("counts", "EXPECTED_COUNT_MISSING"), ("files", "EXTRACT_NAME_MISSING")):
            self.export(change=at(part, value=None))
            self.refused(reason)
        self.assertEqual(list(self.out.parent.iterdir()), [])

    def test_the_caller_decides_what_is_current(self):
        self.export()
        self.refused("GENERATION_MISMATCH", generation="g3")
        for name in PINS:
            self.refused(f"{name.upper()}_VERSION_MISMATCH", **{name: "newer"})
        self.export({**self.body, "generation": "g1"}, change=lambda pins: pins.update(generation="g2"))
        self.refused("EXTRACT_GENERATION_MISMATCH")
        (self.folder / "manifest.json").unlink()
        self.refused("MANIFEST_MISSING")

    def test_changed_files(self):
        self.export()
        path = self.folder / "extract.json"
        whole = path.read_bytes()
        for raw, reason in ((whole[:-9], "EXTRACT_TRUNCATED"), (b"", "EXTRACT_TRUNCATED"), (whole + b"\n", "EXTRACT_SIZE_MISMATCH"),
                            (whole.replace(b"revenue", b"revenuE", 1), "EXTRACT_DIGEST_MISMATCH")):
            path.write_bytes(raw)
            self.refused(reason)
        path.write_bytes(whole)
        with mock.patch.object(pathlib.Path, "read_bytes", autospec=True, side_effect=pathlib.Path.read_bytes) as read:
            self.do()
        self.assertEqual(sorted(call.args[0].name for call in read.call_args_list), ["extract.json", "manifest.json", "retained.json"])

    def test_a_key_changed_with_equal_counts(self):
        good = manifest(self.body, self.saved, {})["keys_sha256"]
        for change in (lambda b, s: b["expected"][0].update(subject_ref="z"), lambda b, s: b["expected"][0].update(period_end=None),
                       lambda b, s: s["candidates"][0]["figures"][0].update(target_id="Revenue")):
            body, saved = copy.deepcopy((self.body, self.saved))
            change(body, saved)
            self.export(body, saved, lambda pins: pins.update(keys_sha256=good))
            self.refused("KEY_SET_MISMATCH")

    def test_a_broken_manifest_is_an_input_error(self):
        path = self.folder / "manifest.json"
        for change in (lambda p: p.update(extra=1), lambda p: p.update(generation=2), lambda p: p.update(versions=[]),
                       lambda p: p["versions"].update(ledger=1.5), lambda p: p["counts"].update(live=True), lambda p: p["counts"].update(live=10 ** 4000),
                       *(lambda p, n=n: p["files"]["extract"].update(name=n) for n in ("../extract.json", "/etc/hostname", "a\\b", "..", "a\0"))):
            self.export(change=change)
            self.assertEqual(self.invalid(), "STORE_INVALID")
        self.export()
        whole = path.read_text("utf-8")
        for raw in (whole[:-5], "", '{"generation":"g2",' + whole[1:]):
            path.write_text(raw, "utf-8")
            self.assertEqual(self.invalid(), "STORE_UNREADABLE")

    def test_any_input_order_gives_the_same_bytes_and_every_rank(self):
        rng = random.Random(5)
        def shuffle(value):
            if isinstance(value, dict):
                return dict(rng.sample([(k, shuffle(v)) for k, v in value.items()], len(value)))
            return rng.sample([shuffle(v) for v in value], len(value)) if isinstance(value, list) else value
        for seed in range(25):
            body, saved = fixture(seed, 6, 4, 3, 30, 9)
            self.export(body, saved)
            self.out.unlink(missing_ok=True)
            self.assertEqual(self.do("--out", str(self.out), "--apply", generation="made-up-2")["delta"]["out"], "written")
            first = self.out.read_bytes()
            result = json.loads(first)
            queue = [i for i in result["coverage"]["queue"] if i["state"] == "claimable"]
            self.assertEqual([(i["id"], i["score"], [tuple(k) for k in i["keys"]]) for i in queue], plain(body, saved, True)[0])
            self.assertEqual([i["rank"] for i in queue], list(range(1, result["coverage"]["counts"]["claimable"] + 1)))
            self.assertEqual(len(result["coverage"]["queue"]) - len(queue), result["coverage"]["counts"]["held"])
            for _ in range(2):
                self.export(shuffle(body), shuffle(saved))
                again = self.do("--out", str(self.out), "--apply", generation="made-up-2")
                self.assertEqual((again["delta"]["out"], self.out.read_bytes()), ("already_there", first))
                printed = self.do(generation="made-up-2")["delta"]["result"]
                self.assertEqual((json.dumps(printed["coverage"]), coverage.encode(printed)), (json.dumps(self.do(generation="made-up-2")["delta"]["result"]["coverage"]), first))

    def test_out_is_written_only_with_apply(self):
        self.export()
        self.assertEqual(self.do("--out", str(self.out))["delta"]["out"], "would_write")
        self.assertEqual(list(self.out.parent.iterdir()), [])
        self.assertEqual(self.invalid("--apply"), "USAGE")
        self.assertEqual(self.write()["delta"]["out"], "written")
        self.assertEqual(self.do("--out", str(self.out))["delta"]["out"], "already_there")
        self.assertEqual(self.invalid("--out", str(self.folder / "gone" / "x.json")), "OUT_INVALID")

    def test_a_generation_never_changes(self):
        self.export()
        self.write()
        before = self.out.read_bytes()
        self.export({**self.body, "live": [key()]})
        for more in ((), ("--apply",)):
            self.refused("GENERATION_REUSED", "--out", str(self.out), *more)
        self.export(change=lambda pins: pins["versions"].update(mapping="made-up-mapping-2"))
        self.refused("GENERATION_REUSED", "--out", str(self.out), "--apply", mapping="made-up-mapping-2")
        self.assertEqual(self.out.read_bytes(), before)
        self.export({**self.body, "generation": "g3"})
        self.assertEqual(self.do("--out", str(self.out), "--apply", generation="g3")["delta"]["out"], "written")
        self.assertEqual(json.loads(self.out.read_bytes())["generation"], "g3")

    def test_damaged_or_foreign_files_are_left_alone(self):
        self.export()
        self.write()
        good = self.out.read_bytes()
        for raw in (b"", good[:-1], good + b" ", good.replace(b'"rank": 1', b'"rank": 2'), b"[]", b"{}", b"my notes", b"[" * 100000):
            self.out.write_bytes(raw)
            self.refused("LAST_GOOD_DAMAGED", "--out", str(self.out), "--apply")
            self.assertEqual(self.out.read_bytes(), raw)

    @POSIX
    def test_links_inputs_and_folders_are_refused(self):
        self.export()
        inputs = {p: p.read_bytes() for p in self.folder.glob("*.json")}
        for path in inputs:
            self.refused("OUT_IS_AN_INPUT", "--out", str(path), "--apply")
        target = self.out.with_name("target")
        for make in (os.symlink, os.link):
            for name in (self.out.name, f".{self.out.name}.part", f".{self.out.name}.lock"):
                target.write_bytes(b"keep")
                make(target, self.out.with_name(name))
                self.refused("OUT_IS_A_LINK", "--out", str(self.out), "--apply")
                self.assertEqual(target.read_bytes(), b"keep")
                self.out.with_name(name).unlink()
        os.symlink(self.out.with_name("nowhere"), self.out)
        self.refused("OUT_IS_A_LINK", "--out", str(self.out), "--apply")
        self.refused("OUT_NOT_A_FILE", "--out", str(self.out.parent), "--apply")
        self.assertEqual({p: p.read_bytes() for p in inputs}, inputs)

    def broken_os(self, at, act):
        """os as coverage.py sees it, where call number `at` that touches a file acts up. count[0] tells how many there were."""
        count = [0]
        def wrap(name, real):
            def step(*args, **more):
                count[0] += 1
                if count[0] == at:
                    if name == "write":                 # half of it gets there first
                        real(args[0], bytes(args[1])[:len(args[1]) // 2])
                    if name == "close":                 # a close that fails has still let go of the file
                        real(*args)
                    act(name)
                return real(*args, **more)
            return step
        fake = types.SimpleNamespace(**vars(os))
        for name in (*STEPS, "unlink"):
            setattr(fake, name, wrap(name, getattr(os, name)))
        return mock.patch.object(coverage, "os", fake), count

    def two_generations(self):
        """The bytes for g2, now in the file, and for g3, now in the export."""
        self.export({**self.body, "generation": "g3"})
        self.do("--out", str(self.out), "--apply", generation="g3")
        new = self.out.read_bytes()
        self.out.unlink()
        self.export()
        self.write()
        self.export({**self.body, "generation": "g3"})
        return self.out.read_bytes(), new

    @POSIX
    def test_a_write_error_at_every_step(self):
        old, new = self.two_generations()
        patch, count = self.broken_os(0, None)
        with patch:
            self.do("--out", str(self.out), "--apply", generation="g3")
        self.assertGreaterEqual(count[0], 8)
        def fail(name):
            raise OSError(28, "made-up: disk full")
        seen = set()
        for at in range(1, count[0] + 1):
            self.out.write_bytes(old)
            patch, _ = self.broken_os(at, fail)
            with patch:
                try:
                    self.do("--out", str(self.out), "--apply", generation="g3")
                except contract.InputError as problem:
                    seen.add(problem.code)
                    self.assertEqual(self.out.read_bytes(), {"WRITE_FAILED": old, "WRITE_UNCONFIRMED": new}[problem.code])
            self.assertIn(self.out.read_bytes(), (old, new))
            self.assertFalse(self.out.with_name(f".{self.out.name}.part").exists())
        self.assertEqual(seen, {"WRITE_FAILED", "WRITE_UNCONFIRMED"})
        self.out.write_bytes(old)
        self.assertEqual(self.do("--out", str(self.out), "--apply", generation="g3")["delta"]["out"], "written")

    @POSIX
    def test_a_rerun_confirms_what_was_not_confirmed(self):
        self.export()
        real, state = os.fsync, {"broken": True, "folders": 0}
        def fsync(handle):
            if stat.S_ISDIR(os.fstat(handle).st_mode):
                state["folders"] += 1
                if state["broken"]:
                    raise OSError(5, "made-up: not confirmed")
            return real(handle)
        with mock.patch.object(os, "fsync", fsync):
            for _ in range(3):
                self.assertEqual(self.invalid("--out", str(self.out), "--apply"), "WRITE_UNCONFIRMED")
            state.update(broken=False, folders=0)
            self.assertEqual((self.do("--out", str(self.out))["delta"]["out"], state["folders"]), ("already_there", 0))
            self.assertEqual((self.write()["delta"]["out"], state["folders"]), ("already_there", 1))

    @POSIX
    def test_an_out_that_cannot_be_used_gives_no_path(self):
        self.export()
        shut = self.folder / "shut"
        shut.mkdir()
        shut.chmod(0o600)
        self.addCleanup(shut.chmod, 0o700)
        names = [self.out.with_name("n" * 250), self.out.with_name("n" * 300), self.folder / ("p" * 300) / "x.json"]
        if os.geteuid():                # root may search every folder
            names += [shut / "x.json", shut / "deeper" / "x.json"]
        for out in names:
            for more in ((), ("--apply",)):
                with self.assertRaises(contract.InputError) as problem:
                    self.do("--out", str(out), *more)
                self.assertEqual(problem.exception.code, "OUT_INVALID")
                self.assertNotIn(str(self.folder), str(problem.exception))
        self.assertEqual(list(self.out.parent.iterdir()), [])

    def test_the_digest_is_the_same_in_less_memory(self):
        for value in ({}, [], None, {"b": [], "a": {}, "\u00e9\"": ["\u2028", None, 1, True]}, [{"b": 1, "a": [3, 1, 2]}, {"a": []}], {"k": [("b", None), ("a", "x")]}):
            self.assertEqual(coverage.settled_digest(value), contract.digest(coverage.settled(value)))
        body, saved = fixture(3, 30, 8, 6, 200, 40)
        value = {"extract": body, "retained": saved}
        self.assertEqual(coverage.settled_digest(value), contract.digest(coverage.settled(value)))
        def peak(work):
            tracemalloc.start()
            try:
                work()
                return tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        raw = json.dumps(value).encode()
        self.assertLess(peak(lambda: coverage.settled_digest(value)), 0.9 * peak(lambda: contract.digest(coverage.settled(value))))
        self.assertLess(peak(lambda: coverage.parse(raw, "it")), 0.8 * peak(lambda: json.loads(raw)))

    def child(self, work):
        """Run work in a forked process that never returns into the test runner."""
        pid = os.fork()
        if not pid:
            try:
                os._exit(work())
            finally:
                os._exit(99)
        return pid

    @FORKS
    def test_a_kill_at_every_step(self):
        old, new = self.two_generations()
        patch, count = self.broken_os(0, None)
        with patch:
            self.do("--out", str(self.out), "--apply", generation="g3")
        found = set()
        for at in range(1, count[0] + 1):
            self.out.write_bytes(old)
            def work():
                with self.broken_os(at, lambda name: os.kill(os.getpid(), signal.SIGKILL))[0]:
                    self.do("--out", str(self.out), "--apply", generation="g3")
                return 0
            _, status = os.waitpid(self.child(work), 0)
            self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
            now = self.out.read_bytes()
            self.assertIn(now, (old, new), at)
            found.add(now)
            self.assertIn(self.do("--out", str(self.out), "--apply", generation="g3")["delta"]["out"], ("written", "already_there"))
            self.assertEqual(self.out.read_bytes(), new)
            self.assertEqual({p.name for p in self.out.parent.iterdir()}, {self.out.name, f".{self.out.name}.lock"})
        self.assertEqual(found, {old, new})

    @FORKS
    def test_two_writers(self):
        self.export()
        self.write()
        before = self.out.read_bytes()
        lock = coverage.lock(coverage.beside(self.out)[1])
        self.export({**self.body, "generation": "g3"})
        self.assertEqual(self.do("--out", str(self.out), "--apply", generation="g3")["reason_codes"], ["OUT_BUSY"])
        self.assertEqual(self.out.read_bytes(), before)
        os.close(lock)

        # Both have passed every check, with nothing there yet, before either may write. Only one content may win.
        for turn in range(12):
            self.out.unlink(missing_ok=True)
            pids, (ready, tell), (gate, opened) = [], os.pipe(), os.pipe()
            for n in range(2):
                self.export({**self.body, "live": [key()] if n else []})
                real = coverage.keep
                def work():
                    def keep(*args):
                        os.write(tell, b"x")
                        os.read(gate, 1)
                        return real(*args)
                    with mock.patch.object(coverage, "keep", keep):
                        value = self.do("--out", str(self.out), "--apply")
                    return {"written": 0}.get(value["delta"].get("out"), {"GENERATION_REUSED": 1, "OUT_BUSY": 2}.get(*value["reason_codes"][:1], 9) if value["status"] == "blocked" else 8)
                pids.append(self.child(work))
                os.read(ready, 1)               # this one has read its export, so the next may replace the files
            os.write(opened, b"xx")
            codes = sorted(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) for pid in pids)
            for end in (ready, tell, gate, opened):
                os.close(end)
            self.assertEqual(codes[0], 0)
            self.assertIn(codes[1], (1, 2))
            value = json.loads(self.out.read_bytes())
            self.assertEqual(coverage.last_good(self.out, value), self.out.read_bytes())

    def test_what_matches_nothing_expected_is_named(self):
        body = {**self.body, "live": [key(), key(subject="A"), key(subject=None)], "claims": [
            {"owner": "x", "state": "open", **claim} for claim in ({"subject_ref": "b"}, {"subject_ref": "B"}, {"candidate": "odd"}, {"candidate": "one"}, {"candidate": "gone"})]
            + [{"owner": "x", "state": "closed", "target_id": "Cash"}]}
        self.export(body, {**self.saved, "candidates": [*self.saved["candidates"], cand("odd", self.body, fig("Z"), sha="3")]})
        value = self.do()
        self.assertEqual(value["delta"]["unmatched"], {"live": [["A", "revenue", "2030-06-30"]], "claims": [{"candidate": "odd"}, {"subject_ref": "B"}]})
        self.assertLessEqual({"LIVE_MATCHES_NOTHING_EXPECTED", "CLAIM_MATCHES_NOTHING_EXPECTED", "CLAIM_ON_UNKNOWN_CANDIDATE"}, set(value["reason_codes"]))
        self.export()
        self.assertEqual(self.do()["delta"]["unmatched"], {"live": [], "claims": []})


if __name__ == "__main__":
    unittest.main()
