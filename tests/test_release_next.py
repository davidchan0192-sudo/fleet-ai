"""Kill a real process at every write, then make a DIFFERENT release and compare every surface with a full refresh."""
import json
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_release import contract, release  # noqa: E402
from test_release_crash import CrashCase  # noqa: E402


class NextCase(CrashCase):
    def setUp(self):
        super().setUp()
        self.first = json.loads((self.files / "batch.jsonl").read_text("utf-8").splitlines()[0])     # example-b's share is 21

    def revision(self, before, **values):
        """A new approved revision on this content: example-b's values by measure. Its author names what the plan asks for."""
        batch = [{**self.first, "measure": f"example_{m}", "unit": "percent" if m == "share" else "count", "value": v}
                 for m, v in values.items()]
        (self.files / "batch.jsonl").write_text("".join(json.dumps(r) + "\n" for r in batch), "utf-8")
        ask = [{"surface": s, "where": {"entity": "example-b", "measure": f"example_{m}"}, "value": values[m]}
               for s, m in (("pages", "share"), ("shares", "share"), ("counts", "count")) if m in values]
        job = release.Job(self.files / "profile.json", self.files / "guide.json")
        self.approve(pre=contract.digest(before), post=contract.digest(release.after_change(job, before)),
                     affected=[a["surface"] for a in ask], readback=ask)
        out = self.go("plan") if self.store.exists() else {"reason_codes": []}
        if out["reason_codes"] == ["AFFECTED_SURFACES_DIFFER"]:
            named = [a for a in ask if a["surface"] in out["delta"]["details"]["found"]]
            self.approve(affected=[a["surface"] for a in named], readback=named)

    def newest(self):
        return release.rows_in(self.store / "releases" / self.releases()[-1])

    def every_kill(self, action, full=False):
        base = release.rows_in(self.files / "base.json")
        self.revision(base, share="21")
        first = {n: (self.files / n).read_bytes() for n in ("batch.jsonl", "profile.json")}
        ready = self.store = self.folder / "ready"
        self.ok("start")
        if action == "inverse":
            self.ok("rehearse")
        nth, dead = 0, True
        while dead:
            nth += 1
            for when in ("before", "after"):
                for name, raw in first.items():
                    (self.files / name).write_bytes(raw)
                killed = self.store = self.folder / f"{nth}-{when}"
                shutil.copytree(ready, killed)
                dead = self.run_child(action, nth, when, full=full).returncode != 0
                if not dead:
                    break
                for share in ("20", "21"):          # one of them takes shares back to what an old key describes
                    with self.subTest(action=action, full=full, write=nth, when=when, share=share):
                        self.store = self.folder / f"{nth}-{when}-{share}"
                        shutil.copytree(killed, self.store)
                        self.revision(self.newest(), share=share, count="99")
                        self.assertEqual(self.ok("rehearse")["mutations"], 1)
                        shown = self.shown()
                        self.ok("rehearse", full=True)
                        self.assertEqual(shown, self.shown(), "affected-only differs from a full refresh")
                        rows = json.loads(shown["shares"])["rows"]
                        self.assertEqual([r["value"] for r in rows if r["entity"] == "example-b"], [share])
        self.assertGreater(nth, 8)


class Next(NextCase):
    def test_after_a_killed_release(self):
        self.every_kill("rehearse")

    def test_after_a_killed_full_refresh(self):
        self.every_kill("rehearse", full=True)


if __name__ == "__main__":
    unittest.main()
