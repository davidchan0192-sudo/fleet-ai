"""`reuse inventory`, on invented files only."""
import contextlib
import copy
import hashlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import cli  # noqa: E402
from fleet_ai.commands import reuse  # noqa: E402

COMMANDS = cli.commands()
EXAMPLE = ROOT / "examples" / "reuse"
CODE = b"# SPDX-License-Identifier: MIT\ndef work(x):\n    return x + 1\n\n\ndef other(x):\n    return x + 2\n"
TRAP = "import pathlib\npathlib.Path(%r).write_text('ran')\n# SPDX-License-Identifier: MIT\ndef work():\n    pass\n"
R1, R2 = "a" * 40, "b" * 40
URL = "https://code.example.invalid/made-up/tool"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class Case(unittest.TestCase):
    def setUp(self):
        listed = mock.patch.object(cli, "commands", return_value=COMMANDS)     # read once; test_example uses the real list
        listed.start()
        self.addCleanup(listed.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.root = self.folder / "files"
        self.root.mkdir()
        self.file("a.py")

    def file(self, name, raw=CODE):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return sha(raw)

    def row(self, name="one", file="a.py", **more):
        raw = (self.root / file).read_bytes() if file and (self.root / file).is_file() else CODE
        value = {"id": name, "capabilities": ["do-it"], "languages": ["python"], "platforms": ["any"],
                 "local": {"file": file, "function": "work", "sha256": sha(raw)} if file else None,
                 "upstream": {"url": URL, "revision": R1, "file": "src/a.py", "sha256": sha(raw)},
                 "licence": {"spdx": "MIT", "evidence": {"file": file, "sha256": sha(raw)} if file else "unknown"},
                 "attribution": "Made-up authors", "use": "as_is"}
        for key, new in more.items():
            value[key] = {**value[key], **new} if isinstance(new, dict) and isinstance(value[key], dict) else new
        return value

    def ask(self, *rows, need=("do-it",), whole=None, **scope):
        value = whole or {"schema_version": "1", "source": "synthetic", "owner": "Made-up Owner",
                          "need": {"capabilities": list(need), "language": "python", "platform": "linux", **scope}, "solutions": list(rows)}
        path = self.folder / "manifest.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value), "utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["reuse", "inventory", "--manifest", str(path), "--root", str(self.root), "--json"])
        said = json.loads(out.getvalue())
        self.assertEqual(code, {"usable": 0, "blocked": 2, "error": 1}[said["status"]])
        self.assertNotIn(str(self.folder), out.getvalue())
        self.assertIsNone(said["live_receipt"])
        return said

    def flags(self, *rows, **more):
        said = self.ask(*rows, **more)
        self.assertNotEqual(said["status"], "error", said["next_action"])
        return {one["id"]: one["flags"] for one in said["delta"]["ranked"]}

    def refused(self, code, *rows, **more):
        said = self.ask(*rows, **more)
        self.assertEqual((said["status"], said["reason_codes"]), ("error", [code]), said["next_action"])
        return said


class Answers(Case):
    def test_clear(self):
        said = self.ask(self.row())
        one = said["delta"]["ranked"][0]
        self.assertEqual((said["status"], said["reason_codes"], one["state"], one["flags"]), ("usable", [], "clear", []))
        self.assertEqual(one["local"], {"file": "a.py", "function": "work", "recorded_sha256": sha(CODE), "sha256": sha(CODE), "lines": [2, 3]})
        self.assertEqual(one["upstream"], {"url": URL, "revision": R1, "file": "src/a.py", "sha256": sha(CODE)})
        self.assertEqual(one["licence"], {"spdx": "MIT", "evidence": {"file": "a.py", "sha256": sha(CODE)}, "spdx_lines": {"same": 1, "other": 0, "unclear": 0}})
        self.assertEqual((one["attribution"], one["use"], one["same_as_upstream"]), ("Made-up authors", "as_is", True))
        self.assertEqual((said["delta"]["legal_decision"], said["delta"]["upstream_contacted"], said["delta"]["gaps"]), (None, False, []))
        self.assertIn("a person reviews", said["next_action"])

    def test_local_first_with_reasons(self):
        self.file("b.py", CODE.replace(b"x + 1", b"x + 3"))
        self.file("c.py", CODE.replace(b"x + 1", b"x + 4"))
        far = self.row("a-far", None, upstream={"url": URL + "-far"}, capabilities=["do-it", "more"], use="reference")
        both = self.row("z-both", "b.py", capabilities=["do-it", "more"], upstream={"url": URL + "-both"})
        stale = self.row("b-stale", "c.py", capabilities=["do-it", "more"], local={"sha256": "0" * 64}, upstream={"url": URL + "-stale"})
        missing = self.row("c-gone", "gone.py", capabilities=["do-it", "more"], upstream={"url": URL + "-gone"})
        said = self.ask(far, missing, stale, self.row("y-one"), both, need=("do-it", "more"))["delta"]["ranked"]
        self.assertEqual([one["id"] for one in said], ["z-both", "y-one", "b-stale", "a-far", "c-gone"])
        self.assertEqual([one["rank"] for one in said], [1, 2, 3, 4, 5])
        self.assertEqual([one["reasons"][0] for one in said], ["local file found"] * 3 + ["upstream only", "local file not usable"])
        self.assertEqual([one["reasons"][1] for one in said[:2]], ["covers 2 of 2", "covers 1 of 2"])

    def test_licences(self):
        self.file("none.py", b"def work():\n    pass\n")
        self.file("two.py", b"# SPDX-License-Identifier: MIT\n# /* SPDX-License-Identifier: Apache-2.0 */\ndef work(): pass\n")
        self.file("LICENSE", b"SPDX-License-Identifier: MIT OR Apache-2.0\n")
        self.file("odd.py", b"# SPDX-License-Identifier: see my secret note\ndef work(): pass\n")
        unknown = {"spdx": "unknown", "evidence": "unknown"}
        for row, want in ((self.row(licence=unknown), ["LICENCE_UNKNOWN:licence"]),
                          (self.row(file="none.py", licence=unknown), ["LICENCE_UNKNOWN:licence", "SPDX_UNPROVEN:licence"]),
                          (self.row(file="none.py"), ["SPDX_UNPROVEN:licence"]),
                          (self.row(licence={"spdx": "Apache-2.0"}), ["LICENCE_DIFFERS:licence"]),
                          (self.row(file="two.py"), ["LICENCE_DIFFERS:licence"]),
                          (self.row(file="odd.py"), ["SPDX_UNCLEAR:licence", "SPDX_UNPROVEN:licence"]),
                          (self.row(licence={"spdx": "free to use, I think"}), ["SPDX_NOT_VALID:licence"]),
                          (self.row(licence={"spdx": "mit"}), []),
                          (self.row(file="none.py", licence={"spdx": "MIT OR Apache-2.0", "evidence": {"file": "LICENSE", "sha256": self.file("LICENSE", b"SPDX-License-Identifier: MIT OR Apache-2.0\n")}}), []),
                          (self.row(licence={"evidence": {"file": "a.py", "sha256": "0" * 64}}), ["HASH_STALE:licence"]),
                          (self.row(licence={"evidence": {"file": "no.txt", "sha256": "0" * 64}}), ["FILE_MISSING:licence", "SPDX_UNPROVEN:licence"])):
            self.assertEqual(self.flags(row), {"one": want}, row["licence"])
        said = self.ask(self.row(file="odd.py", licence=unknown))
        self.assertEqual(said["delta"]["ranked"][0]["licence"]["spdx_lines"], {"same": 0, "other": 0, "unclear": 1})
        self.assertNotIn("secret", json.dumps(said))
        self.assertIsNone(said["delta"]["legal_decision"])

    def test_expressions(self):
        same = reuse.expression
        for text in ("MIT", "GPL-2.0+", "GPL-2.0-only WITH Classpath-exception-2.0", "(MIT)", "MIT OR (Apache-2.0 AND BSD-3-Clause)", "LicenseRef-made-up", "DocumentRef-a:LicenseRef-b"):
            self.assertIsNotNone(same(text), text)
            self.file("a.py", b"# SPDX-License-Identifier: " + text.encode() + b"\ndef work(): pass\n")
            self.assertEqual(self.flags(self.row(licence={"spdx": text})), {"one": []}, text)
        for text in ("(MIT", "MIT)", "((MIT) OR X", "OR", "MIT OR OR", "MIT OR", "MIT WITH (A OR B)", "MIT WITH A WITH B", "MIT WITH A+", "LicenseRef-", "MIT Apache-2.0", "()", "MIT/X11", "MIT OR NONE", "with", "(" * 300, "(" * 21 + "MIT" + ")" * 21):
            self.file("a.py", b"# SPDX-License-Identifier: " + text.encode() + b"\ndef work(): pass\n")
            self.assertEqual(self.flags(self.row(licence={"spdx": text})), {"one": ["SPDX_NOT_VALID:licence", "SPDX_UNCLEAR:licence", "SPDX_UNPROVEN:licence"]}, text)
        for text in ("NOASSERTION", "NONE", "none"):
            self.file("a.py", b"# SPDX-License-Identifier: " + text.encode() + b"\ndef work(): pass\n")
            self.assertEqual(self.flags(self.row(licence={"spdx": text})), {"one": ["LICENCE_UNKNOWN:licence", "SPDX_UNCLEAR:licence", "SPDX_UNPROVEN:licence"]}, text)
        self.assertEqual(same("a OR b AND c"), same("(C AND B) OR A"))
        self.assertNotEqual(same("a OR b AND c"), same("(a OR b) AND c"))
        self.assertNotEqual(same("a OR b"), same("a AND b"))
        self.assertEqual(same("A WITH B"), same("a WITH b"))
        self.assertIsNotNone(same("(" * 20 + "MIT" + ")" * 20))
        self.assertIsNone(same("MIT OR " * 60 + "MIT"))
        self.file("a.py", CODE + b"# SPDX-License-Identifier: " + b"(" * 300 + b"\n")
        self.assertEqual(self.flags(self.row()), {"one": ["SPDX_UNCLEAR:licence"]})

    def test_licence_line_ends(self):
        for line in (b"# SPDX-License-Identifier: MIT", b"# /* SPDX-License-Identifier: MIT */", b"# <!-- SPDX-License-Identifier: MIT -->", b'"""SPDX-License-Identifier: MIT"""', b"# SPDX-License-Identifier: (MIT)", b"# {# SPDX-License-Identifier: MIT #}", b"# (* SPDX-License-Identifier: MIT *)", b"# SPDX-License-Identifier: MIT ?>", b'X = "SPDX-License-Identifier: MIT",', b"# SPDX-License-Identifier: MIT;",
                     b'# SPDX-License-Identifier: MIT\nX = "SPDX-License-Identifier: "'):
            self.file("a.py", line + b"\ndef work(): pass\n")
            self.assertEqual(self.flags(self.row()), {"one": []}, line)

    def test_licence_in_another_file(self):
        self.file("none.py", b"def work(): pass\n")
        other = self.file("NOTICE", b"SPDX-License-Identifier: Apache-2.0\n")
        evidence = {"evidence": {"file": "NOTICE", "sha256": other}}
        self.assertEqual(self.flags(self.row(file="none.py", licence=evidence)), {"one": ["LICENCE_DIFFERS:licence"]})
        self.assertEqual(self.flags(self.row(file="none.py", licence={**evidence, "spdx": "Apache-2.0"})), {"one": []})
        self.assertEqual(self.flags(self.row(licence=evidence)), {"one": ["LICENCE_DIFFERS:licence"]})

    def test_unknown_files(self):
        self.assertEqual(self.flags(self.row(upstream={"file": "unknown"})), {"one": ["FILE_UNKNOWN:upstream"]})
        self.assertEqual(self.flags(self.row(local={"file": "unknown"})), {"one": ["FILE_UNKNOWN:local"]})
        self.assertEqual(self.flags(self.row(licence={"evidence": {"file": "unknown", "sha256": "unknown"}})), {"one": ["SPDX_UNPROVEN:licence", "FILE_UNKNOWN:licence", "HASH_UNKNOWN:licence"]})
        rows = [self.row(name, None, use="reference", upstream={"file": "unknown", "sha256": digit * 64}) for name, digit in (("one", "1"), ("two", "2"))]
        said = self.ask(*rows)
        self.assertEqual((said["delta"]["conflicts"], [one.get("same_as") for one in said["delta"]["ranked"]]), ([], [None, None]))

    def test_where_functions_stand(self):
        head = b"# SPDX-License-Identifier: MIT\n"
        for code, lines in ((b"work = None\ndef work(x):\n    return x\n", [3, 4]), (b"try:\n    from fast import work\nexcept ImportError:\n    def work(x):\n        return x\n", [5, 6]),
                            (b"def work(): pass\n@staticmethod\ndef work(): pass\n", [3, 4]), (b"if 1:\n    pass\nelse:\n    async def work(): pass\n", [5, 5]),
                            (b"match 1:\n    case 1:\n        def work(): pass\n", [4, 4]), (b"class work: pass", [2, 2]), (b"try:\n    pass\nfinally:\n    def work(): pass\n", [5, 5])):
            self.file("a.py", head + code)
            one = self.ask(self.row())["delta"]["ranked"][0]
            self.assertEqual((one["flags"], one["local"]["lines"]), ([], lines), code)
        self.file("a.py", head + b"class A:\n    try:\n        def work(self): pass\n    finally:\n        pass\n")
        self.assertEqual(self.flags(self.row(local={"function": "A.work"})), {"one": []})
        both = b"try:\n    import fast\nexcept ImportError:\n    class A:\n        def %s(self): pass\n    def work(): return 1\n%s:\n    class A:\n        def %s(self): pass\n    def work(): return 2\n"
        for last in (b"else", b"finally"):
            for names, flags in (((b"gone", last, b"work"), []), ((b"work", last, b"gone"), ["FUNCTION_MISSING:local"])):
                self.file("a.py", head + both % names)
                self.assertEqual(self.flags(self.row(local={"function": "A.work"})), {"one": flags})
                self.assertEqual(self.ask(self.row())["delta"]["ranked"][0]["local"]["lines"], [11, 11])
        old = b"class A:\n    def work(self): pass\n    class B:\n        def deep(self): pass\n"
        for more, names in ((b"", ("A.work", "A.B.deep")), (b"class A: pass\n", ()), (b"def A(): pass\n", ())):
            self.file("a.py", head + old + more)
            for name in ("A.work", "A.B.deep"):
                self.assertEqual(self.flags(self.row(local={"function": name})), {"one": [] if name in names else ["FUNCTION_MISSING:local"]})
        for code in (b"work = 1\n", b"def f():\n    def work(): pass\n", b"from fast import work\n"):
            self.file("a.py", head + code)
            self.assertEqual(self.flags(self.row()), {"one": ["FUNCTION_MISSING:local"]}, code)

    def test_duplicates_by_bytes(self):
        here = self.row(upstream=None, use="own")
        far = {"url": "https://other.example.invalid/x/y", "file": "z.py"}
        for local in (here, self.row(upstream="unknown", use="unknown")):
            said = self.ask(local, self.row("two", None, use="reference", upstream=far))["delta"]["ranked"]
            self.assertEqual([one.get("same_as") for one in said], [["two"], ["one"]])
        self.file("end.py", b"def work(x):\n    return x + 1")
        self.file("windows.py", b"import os\r\ndef work(x):\r\n    return x + 1\r\n")
        self.file("mark.py", b"\xef\xbb\xbfdef work(x):\n    return x + 1\n")
        far_only = [self.row(name, None, use="reference", upstream={"url": URL + name, "sha256": "abc"}) for name in ("three", "four")]
        self.assertEqual([one.get("same_as") for one in self.ask(*far_only)["delta"]["ranked"]], [None, None])
        for name in ("end.py", "windows.py", "mark.py"):
            self.assertIn("DUPLICATE:solution", self.flags(here, self.row("two", name, upstream=far))["one"], name)
        unknown = {"function": "unknown"}
        self.assertEqual(self.flags(self.row(local=unknown), self.row("two", local=unknown)), {"one": ["FUNCTION_UNKNOWN:local"], "two": ["FUNCTION_UNKNOWN:local"]})

    def test_what_is_no_conflict(self):
        def far(name, **up):
            return self.row(name, None, use="reference", upstream={"file": name, "sha256": "1" * 64, **up})
        for rows in ((far("a"), far("b", sha256="2" * 64)), (far("a"), far("b", revision="unknown")), (far("a"), far("b", file="a", sha256="unknown")), (far("a", sha256="a" * 64), far("b", file="a", sha256="A" * 64)),
                     (far("a"), far("b", revision=R1.upper())), (far("a"), far("b", file="a", sha256="abc")), (far("a", revision="unknown"), far("b", file="a", revision="unknown", sha256="2" * 64))):
            self.assertEqual(self.ask(*rows)["delta"]["conflicts"], [])
        two = self.ask(far("a"), far("b", file="a", revision=R2, sha256="2" * 64))["delta"]["conflicts"]
        self.assertEqual([one["code"] for one in two], ["PIN_CONFLICT"])
        capitals = self.ask(far("a"), far("b", file="a", revision=R1.upper(), sha256="2" * 64))["delta"]["conflicts"]
        self.assertEqual([one["code"] for one in capitals], ["HASH_CONFLICT"])
        branches = self.ask(far("a", revision="main"), far("b", revision="Main"))["delta"]["conflicts"]
        self.assertEqual([one["code"] for one in branches], ["PIN_CONFLICT"])
        self.assertEqual(self.flags(self.row(upstream={"revision": "c" * 64})), {"one": []})

    def test_fewest_flags_and_first_action(self):
        rows = [self.row("a", attribution="unknown", use="unknown", local={"function": "other"}), self.row("b", attribution="unknown")]
        said = self.ask(*rows)
        self.assertEqual([one["id"] for one in said["delta"]["ranked"]], ["b", "a"])
        self.assertEqual(self.ask(rows[0])["next_action"], "a: record who to credit")

    def test_large_input_stays_small_and_quick(self):
        self.file("space.py", b"# SPDX-License-Identifier: MIT" + b" " * 100_000 + b"x\ndef work(): pass\n")
        self.file("many.py", b"0;" * 200_000 + b"\n")
        self.file("names.py", b"def work(): pass\n" + b"".join(b"# SPDX-License-Identifier: L%d\n" % n for n in range(20_000)))
        self.file("long.py", b"class " + b"A" * 200_000 + b":\n" + b"".join(b" def f%d(s):0\n" % n for n in range(15_000)))
        self.assertIn("FUNCTION_MISSING:local", self.flags(self.row(file="long.py"))["one"])
        self.file("wide.py", b"def work(): pass\n" + b"#" * reuse.MAX_PYTHON)
        start = time.monotonic()
        self.assertEqual(self.flags(self.row(file="space.py")), {"one": ["SPDX_UNCLEAR:licence", "SPDX_UNPROVEN:licence"]})
        self.assertIn("FUNCTION_MISSING:local", self.flags(self.row(file="many.py"))["one"])
        self.assertIn("FUNCTION_UNCHECKED:local", self.flags(self.row(file="wide.py"))["one"])
        rows = [self.row(f"{n:03}" + "x" * 77, "names.py") for n in range(500)]
        said = self.ask(*rows)
        self.assertLess(time.monotonic() - start, 30)
        self.assertLess(len(json.dumps(said)), 2_000_000)
        one = said["delta"]["ranked"][0]
        self.assertEqual((len(one["same_as"]), one["same_as_count"], one["licence"]["spdx_lines"]["other"]), (10, 499, 20_000))
        self.refused("MANIFEST_INVALID", *rows, self.row())

    def test_refusal_is_in_the_digest(self):
        row = self.row(licence={"evidence": "unknown"})
        (self.root / "a.py").unlink()
        gone = self.ask(row)["input_digest"]
        (self.root / "a.py").mkdir()
        self.assertNotEqual(self.ask(row)["input_digest"], gone)

    def test_duplicates(self):
        self.file("copy.py", CODE)
        self.file("moved.py", b"# SPDX-License-Identifier: MIT\nimport os\n\n\ndef renamed():\n    pass\n\n\ndef work(x):\n    return x + 1\n")
        here = self.row()
        for other, dup in ((self.row("two"), True), (self.row("two", "copy.py"), True), (self.row("two", "moved.py", use="adapted"), True),
                           (self.row("two", None, use="reference", upstream={"url": "https://CODE.example.invalid/made-up/tool.git/"}), True),
                           (self.row("two", local={"function": "other"}), False)):
            said = self.ask(here, other)["delta"]["ranked"]
            self.assertEqual([one.get("same_as") for one in said], [["two"], ["one"]] if dup else [None, None], other)
            self.assertEqual(all("DUPLICATE:solution" in one["flags"] for one in said), dup)

    def test_conflicting_pins_and_hashes(self):
        self.file("b.py", CODE.replace(b"x + 1", b"x + 3"))
        pins = self.ask(self.row(), self.row("two", "b.py", upstream={"revision": R2, "file": "src/b.py", "url": URL + ".git"}), self.row("free", "b.py", upstream={"url": URL + "2"}))
        self.assertEqual(pins["delta"]["conflicts"], [{"code": "PIN_CONFLICT", "ids": ["one", "two"]}])
        self.assertIn("PIN_CONFLICT", pins["reason_codes"])
        hashes = self.ask(self.row(), self.row("two", "b.py"))
        self.assertEqual(hashes["delta"]["conflicts"], [{"code": "HASH_CONFLICT", "ids": ["one", "two"]}])
        self.assertEqual((hashes["status"], hashes["delta"]["gaps"]), ("blocked", [{"capability": "do-it", "why": "every solution must be settled first"}]))
        unrelated = self.ask(self.row(), self.row("two", None, capabilities=["else"], use="reference", upstream={"revision": R2}))
        self.assertEqual(unrelated["delta"]["not_matching"][0]["id"], "two")
        self.assertIn("PIN_CONFLICT:upstream", unrelated["delta"]["not_matching"][0]["flags"])

    def test_pins_and_hashes_of_one(self):
        for change, want in (({"local": {"sha256": "0" * 64}}, ["HASH_STALE:local"]), ({"local": {"sha256": "abc"}}, ["HASH_BAD:local"]), ({"local": {"sha256": sha(CODE).upper()}}, ["HASH_BAD:local"]),
                             ({"local": {"sha256": "unknown"}}, ["HASH_UNKNOWN:local"]), ({"upstream": {"sha256": "abc"}}, ["HASH_BAD:upstream"]),
                             ({"upstream": {"sha256": "unknown"}}, ["HASH_UNKNOWN:upstream"]), ({"upstream": {"sha256": "0" * 64}}, ["NOT_AS_IS:local"]), ({"upstream": {"sha256": "0" * 64}, "use": "adapted"}, []),
                             ({"upstream": {"revision": "main"}}, ["PIN_NOT_EXACT:upstream"]), ({"upstream": {"revision": "a" * 7}}, ["PIN_NOT_EXACT:upstream"]),
                             ({"upstream": {"revision": "unknown"}}, ["PIN_UNKNOWN:upstream"]), ({"upstream": "unknown"}, ["UPSTREAM_UNKNOWN:upstream"]),
                             ({"attribution": "unknown"}, ["ATTRIBUTION_UNKNOWN:attribution"]), ({"use": "unknown"}, ["USE_UNKNOWN:use"]),
                             ({"local": {"function": "unknown"}}, ["FUNCTION_UNKNOWN:local"]), ({"local": {"function": "nope"}}, ["FUNCTION_MISSING:local"])):
            self.assertEqual(self.flags(self.row(**change)), {"one": want}, change)

    def test_scope(self):
        for change, want in (({"languages": ["rust"]}, ["SCOPE_UNSUPPORTED:scope"]), ({"platforms": ["windows"]}, ["SCOPE_UNSUPPORTED:scope"]),
                             ({"platforms": "unknown"}, ["SCOPE_UNKNOWN:scope"]), ({"platforms": ["windows", "linux"]}, []), ({"languages": ["any"]}, [])):
            self.assertEqual(self.flags(self.row(**change)), {"one": want})

    def test_gaps(self):
        said = self.ask(self.row(), need=("do-it", "nobody-does"))
        self.assertEqual((said["status"], said["delta"]["gaps"]), ("usable", [{"capability": "nobody-does", "why": "no solution is listed"}]))
        self.assertIn("CAPABILITY_GAP", said["reason_codes"])
        none = self.ask()
        self.assertEqual((none["status"], none["reason_codes"]), ("blocked", ["CAPABILITY_GAP"]))
        self.assertIn("list a solution", none["next_action"])

    def test_same_answer_every_time(self):
        rows = json.loads((EXAMPLE / "manifest.json").read_text("utf-8"))["solutions"]
        for path in (EXAMPLE / "files").iterdir():
            self.file(path.name, path.read_bytes())
        need = ["parse-dates", "read-tables", "draw-charts"]
        first, dice = self.ask(*rows, need=need), random.Random(7)
        for _ in range(8):
            mixed = [dict(dice.sample(list({**row, "capabilities": dice.sample(row["capabilities"], len(row["capabilities"]))}.items()), len(row))) for row in dice.sample(rows, len(rows))]
            self.assertEqual(self.ask(*mixed, need=dice.sample(need, 3)), first)
        self.file("tables.py", b"changed\n")
        self.assertNotEqual(self.ask(*rows, need=need)["input_digest"], first["input_digest"])


class Refusals(Case):
    def test_only_the_schema(self):
        good = {"schema_version": "1", "source": "synthetic", "owner": "Made-up Owner", "need": {"capabilities": ["do-it"], "language": "python", "platform": "linux"}, "solutions": [self.row()]}
        self.assertEqual(self.ask(whole=good)["status"], "usable")
        self.refused("SOURCE_NOT_SYNTHETIC", whole={**good, "source": "observed"})
        for change in ({"schema_version": 1}, {"more": 1}, {"owner": ""}, {"need": {}}, {"need": {**good["need"], "capabilities": []}}, {"solutions": {}}, {"solutions": [1]}, {"solutions": [self.row(), self.row()]}):
            self.refused("MANIFEST_INVALID", whole={**good, **change})
        for text in ("", "[", '{"a":1,"a":2}', "[" * 5000):
            self.refused("MANIFEST_UNREADABLE", whole=text or " ")
        for change in ({"more": 1}, {"use": "steal"}, {"use": []}, {"use": "own"}, {"upstream": None}, {"local": None, "upstream": "unknown"}, {"local": 1}, {"languages": []}, {"languages": [1]}, {"capabilities": "unknown"},
                       {"capabilities": ["do-it", "do-it"]}, {"attribution": "a\nb"}, {"attribution": None}, {"attribution": "Unknown"}, {"licence": {"more": 1}}, {"licence": {"spdx": None}}, {"local": {"function": "a b"}}, {"local": {"function": "a" * 301}}, {"languages": ["unknown"]}, {"id": "../x"}):
            self.refused("MANIFEST_INVALID", self.row(**change))

    def test_paths_stay_inside(self):
        (self.folder / "secret.py").write_bytes(CODE)
        for name in ("../secret.py", "/etc/hostname", "x/../../secret.py", "./a.py", "C:/a.py", "a\\b.py", "", str(self.folder / "secret.py")):
            self.refused("MANIFEST_INVALID", self.row(local={"file": name}))

    def test_links_and_odd_files(self):
        (self.folder / "outside").mkdir()
        (self.folder / "outside" / "a.py").write_bytes(CODE)
        try:
            os.symlink(self.folder / "outside", self.root / "way")
            os.symlink(self.folder / "outside" / "a.py", self.root / "link.py")
            os.mkfifo(self.root / "pipe.py")
        except (OSError, AttributeError, NotImplementedError):
            self.skipTest("links or pipes cannot be made here")
        (self.root / "folder.py").mkdir()
        with open(self.root / "big.py", "wb") as file:
            file.truncate(reuse.MAX_BYTES + 1)
        for name in ("way/a.py", "link.py", "pipe.py", "folder.py", "big.py", "a.py/b.py"):
            row = self.row(licence={"evidence": "unknown"})
            row["local"]["file"] = name
            self.assertIn(self.flags(row)["one"][0], ("FILE_REFUSED:local",), name)

    def test_a_file_swapped_while_reading(self):
        outside = self.folder / "outside.py"
        outside.write_bytes(CODE)
        real, target = os.open, self.root / "a.py"

        def swap(path, *rest, **more):
            if Path(path) == target:
                target.unlink()
                outside.rename(target)
            return real(path, *rest, **more)
        row = self.row()
        with mock.patch.object(reuse.os, "open", swap):
            self.assertIn("FILE_REFUSED:local", self.flags(row)["one"])

    def test_root(self):
        self.ask(self.row())
        for root in (self.folder / "none", self.root / "a.py", Path("x" * 5000)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(["reuse", "inventory", "--manifest", str(self.folder / "manifest.json"), "--root", str(root), "--json"])
            self.assertEqual(json.loads(out.getvalue())["reason_codes"], ["ROOT_INVALID"])
            self.assertNotIn("xxxx", out.getvalue())

    def test_addresses(self):
        for url in ("http://code.example.invalid/x", "https://user:made-up-password@code.example.invalid/x", "https://code.example.invalid/x?token=made-up", "https://code.example.invalid/x#y",
                    "https://code.example.invalid", "file:///etc/passwd", "git@code.example.invalid:x", "https://code.example.invalid:99/x", "https://[bad/x", "https:// /x", "https://code.example.invalid/a%20b"):
            said = self.refused("MANIFEST_INVALID", self.row(upstream={"url": url}))
            self.assertNotIn("made-up", json.dumps(said))

    def test_unreadable_python(self):
        for raw in (b"def work(:\n", b"\x00", b"\xff\xfe", b"(" * 50000):
            self.file("bad.py", raw)
            self.assertIn("FUNCTION_UNCHECKED:local", self.flags(self.row(file="bad.py"))["one"])
        self.file("tool.sh", b"# SPDX-License-Identifier: MIT\nwork() { :; }\n")
        self.assertEqual(self.flags(self.row(file="tool.sh", languages=["any"]))["one"], ["FUNCTION_UNCHECKED:local"])


class NothingHappens(Case):
    def snapshot(self):
        return {str(p.relative_to(self.folder)): (p.stat().st_mtime_ns, p.stat().st_mode, p.read_bytes() if p.is_file() else None) for p in sorted(self.folder.rglob("*"))}

    def test_no_run_no_write_no_network(self):
        mark = str(self.folder / "ran.txt")
        self.file("trap.py", (TRAP % mark).encode())
        rows = [self.row(file="trap.py"), self.row("two")]
        self.ask(*rows)
        before = self.snapshot()
        watch = """
import os, sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
from fleet_ai import cli
from fleet_ai.commands import reuse
root, seen = sys.argv[2], []
line = ["reuse", "inventory", "--manifest", root + "/manifest.json", "--root", root + "/files", "--json"]
cli.main(line)      # once before the hook, so that it does not see Python's own imports
def hook(name, args):
    if name == "open" and ((isinstance(args[1], str) and set(args[1]) & set("wax+")) or (isinstance(args[2], int) and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))):
        seen.append((name, str(args[0])))
    elif name.split(".")[0] in ("subprocess", "socket", "shutil", "urllib", "http", "ctypes", "sqlite3", "tempfile") or name in (
            "os.system", "os.exec", "os.posix_spawn", "os.fork", "os.forkpty", "os.spawn", "os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.link", "os.symlink", "os.chmod", "os.chown", "os.utime", "os.truncate"):
        seen.append((name, ""))
    elif name == "exec" and "fleet_ai" not in args[0].co_filename and not args[0].co_filename.startswith("<frozen"):
        seen.append((name, args[0].co_filename))
    elif name == "import" and args[0] in ("trap", "a"):
        seen.append((name, args[0]))
sys.addaudithook(hook)
if sys.argv[3] == "prove":      # the hook does see a write and a run
    exec(compile(open(root + "/files/trap.py").read(), "trap.py", "exec"), {})
else:
    cli.main(line)
print("SEEN", sorted({name for name, _ in seen}))
"""
        def go(how):
            return subprocess.run([sys.executable, "-B", "-I", "-S", "-c", watch, str(ROOT / "src"), str(self.folder), how], capture_output=True, text=True, timeout=60)
        done = go("real")
        self.assertEqual((done.returncode, done.stderr, done.stdout.splitlines()[-1]), (0, "", "SEEN []"))
        self.assertFalse(os.path.exists(mark))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(go("prove").stdout.splitlines()[-1], "SEEN ['exec', 'open']")

    def test_no_source_text(self):
        self.file("secret.py", b'# SPDX-License-Identifier: MIT\n# SPDX-License-Identifier: sk-very-made-up-secret\ndef work():\n    return "very-made-up-secret"\n')
        said = json.dumps(self.ask(self.row(file="secret.py")))
        self.assertNotIn("very-made-up-secret", said)
        self.assertNotIn("return", said)

    def test_example(self):
        done = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "fleet_ai", "reuse", "inventory", "--manifest", "../examples/reuse/manifest.json", "--root", "../examples/reuse/files", "--json"],
                              cwd=ROOT / "src", capture_output=True, text=True, timeout=60)
        said = json.loads(done.stdout)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual([one["id"] for one in said["delta"]["ranked"]], ["tables-local", "dates-local", "dates-old", "dates-upstream", "tables-shell"])
        self.assertEqual({row["capability"] for row in said["delta"]["gaps"]}, {"draw-charts", "parse-dates"})

    def test_every_flag_is_tested_and_documented(self):
        tests, docs = Path(__file__).read_text("utf-8"), (ROOT / "docs" / "reuse.md").read_text("utf-8")
        for code in reuse.FLAGS:
            self.assertIn(code, tests)
            self.assertIn(f"`{code}`", docs)


if __name__ == "__main__":
    unittest.main()
