import contextlib
import copy
import csv
import hashlib
import io
import json
import random
import sys
import tempfile
import unittest
from collections import Counter
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fleet_ai import cli

HEADER = ["Id", "Name", "End", "Members", "Benefits", "Unit"]
MAPPING = {
    "name": "made-up", "version": "1",
    "source": {"title": "Made-up table", "url": "https://statistics.example/t.csv",
               "licence": "CC BY 4.0", "attribution": "Example Office", "sha256": None},
    "identity": {"column": "Id", "pattern": "[0-9]{11}", "ignore": " "},
    "period": {"kind": "date", "column": "End", "format": "%d/%m/%Y"},
    "values": [
        {"measure": "members", "column": "Members", "numbers": "1,234.5", "not_published": ["*"],
         "unit": {"fixed": "count", "scale": 1, "stated_in": "Notes, line 3"}},
        {"measure": "benefits", "column": "Benefits", "numbers": "1,234.5",
         "unit": {"column": "Unit", "known": {"$'000": {"unit": "XYZ", "scale": 1000},
                                              "$m": {"unit": "XYZ", "scale": 1000000}}}}]}
GOOD = ["11 000 000 001", "Fund A", "30/06/2030", "1,250", "98765", "$'000"]


def text(rows, header=HEADER):
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows([header, *rows])
    return out.getvalue().encode()


def put(*path, value):
    """The good mapping with one thing changed, or taken out when value is None."""
    mapping = copy.deepcopy(MAPPING)
    target = mapping
    for key in path[:-1]:
        target = target[key]
    if value is None:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return mapping


class Adapter(unittest.TestCase):
    def ask(self, raw, mapping=MAPPING, code=0, sha=None):
        mapping = copy.deepcopy(mapping)
        if isinstance(mapping, dict) and mapping["source"].get("sha256") is None:
            mapping["source"]["sha256"] = sha or hashlib.sha256(raw).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            a, b, out = Path(folder) / "m.json", Path(folder) / "t.csv", io.StringIO()
            a.write_text(json.dumps(mapping), "utf-8")
            b.write_bytes(raw)
            with contextlib.redirect_stdout(out):
                got = cli.main(["adapter", "validate", "--mapping", str(a), "--input", str(b),
                                "--json"])
            self.assertEqual((b.read_bytes(), len(list(Path(folder).iterdir()))), (raw, 2))
        value = json.loads(out.getvalue())
        self.assertEqual(got, code, value)
        self.assertIsNone(value["live_receipt"])
        return value

    def one(self, place, new, mapping=MAPPING):
        """Change one cell of a good row: the reasons its benefits are refused, or the value."""
        row = list(GOOD)
        row[place] = new
        delta = self.ask(text([row, ["11 000 000 099", "Fund B", "30/06/2030", "5", "6", "$m"]]),
                         mapping)["delta"]
        cell = next(c for c in delta["values"] + delta["refused"]
                    if c["citation"]["row"] == 1 and c["measure"] == "benefits")
        return cell.get("reasons") or cell["value"]

    def test_every_one_of_2400_values_comes_through_or_is_refused_by_name(self):
        rng, rows, want = random.Random(7), [], {}
        both, first, second = ("members", "benefits"), ("members",), ("benefits",)
        faults = ((0, "", "IDENTITY_MISSING", both), (0, "123", "IDENTITY_UNCLEAR", both),
                  (2, " ", "PERIOD_MISSING", both), (2, "06/31/2030", "PERIOD_UNCLEAR", both),
                  (3, "*", "VALUE_NOT_PUBLISHED", first), (3, "", "VALUE_MISSING", first),
                  (4, "about 5", "VALUE_UNCLEAR", second), (5, "", "UNIT_MISSING", second),
                  (5, "$bn", "UNIT_UNCLEAR", second))
        for n in range(1, 1201):
            who, day, unit = str(10**10 + n), rng.randint(1, 28), rng.choice(["$'000", "$m"])
            row = [who, f"Fund, {n}\nsecond line" if n % 50 == 0 else f"Fund {n}",
                   f"{day:02}/06/2030", f"{rng.randint(0, 10**7):,}",
                   f"{rng.randint(-10**12, 10**30)}.{rng.randint(1, 999):03}", unit]
            why, touched = {name: set() for name in both}, set()
            for place, new, reason, hits in faults:
                if place not in touched and rng.random() < 0.03:
                    touched.add(place)
                    row[place] = new
                    for name in hits:
                        why[name].add(reason)
            rows.append(row)
            for name, cell in zip(both, row[3:5]):
                want[n, name] = (cell, why[name], who, f"2030-06-{day:02}", unit)
        raw = text(rows)
        delta = self.ask(raw)["delta"]
        cells = delta["values"] + delta["refused"]
        self.assertEqual(Counter((c["citation"]["row"], c["measure"]) for c in cells),
                         Counter(want.keys()))
        self.assertEqual((delta["cells"], delta["accepted"] + delta["refused_count"]), (2400, 2400))
        self.assertGreater(delta["accepted"], 1000)
        self.assertGreater(delta["refused_count"], 100)
        lines = raw.decode().split("\n")
        source = {**MAPPING["source"], "sha256": hashlib.sha256(raw).hexdigest()}
        for cell in cells:
            cite = cell["citation"]
            published, why, who, day, unit = want[cite["row"], cell["measure"]]
            self.assertEqual(cell["as_published"], published)
            self.assertEqual(set(cell.get("reasons", [])), why)
            self.assertEqual({key: cite[key] for key in source}, source)
            self.assertEqual(cite["column"], cell["measure"].capitalize())
            self.assertTrue(lines[cite["line"] - 1].startswith(rows[cite["row"] - 1][0] + ","))
            if why:
                self.assertNotIn("value", cell)
                self.assertEqual(cell["row_as_published"], rows[cite["row"] - 1])
                continue
            members = cell["measure"] == "members"
            scale = 1 if members else {"$'000": 1000, "$m": 10**6}[unit]
            self.assertEqual(Fraction(cell["value"]), Fraction(published.replace(",", "")) * scale)
            self.assertEqual((cell["identity"], cell["period"]), (who, {"kind": "date", "value": day}))
            self.assertEqual((cell["unit"], cell["scale"]), ("count" if members else "XYZ", scale))

    def test_a_number_is_read_only_when_it_is_plain(self):
        for good, value in (("0", "0"), ("-0", "0"), ("-12.50", "-12500"), ("0.0004", "0.4"),
                            (" 7 ", "7000"), ("1,234,567", "1234567000"), ("1.5", "1500")):
            self.assertEqual(self.one(4, good), value)
        for wrong in ("1,23", "1.234,56", "(5)", "5-", "+5", "1e3", "007", "Nil", "NaN", "\u0663",
                      "5%", "1 000", ".5", "5."):
            self.assertEqual(self.one(4, wrong), ["VALUE_UNCLEAR"], wrong)

    def test_a_decimal_comma_is_read_as_the_mapping_says(self):
        comma = put("values", 1, "numbers", value="1.234,5")
        for good, value in (("1,5", "1500"), ("1,250", "1250"), ("1.250", "1250000"),
                            ("-1.234.567,25", "-1234567250")):
            self.assertEqual(self.one(4, good, comma), value)
        for wrong in ("1.5", "1,234.5", "1.23"):
            self.assertEqual(self.one(4, wrong, comma), ["VALUE_UNCLEAR"], wrong)

    def test_a_column_has_one_role_but_measures_may_share_a_unit_column(self):
        for mapping in (put("values", 1, "column", value="Members"), put("values", 0, "column", value="Id"),
                        put("values", 0, "column", value="End"), put("values", 0, "column", value="Unit"),
                        put("identity", "column", value="End"), put("identity", "column", value="Unit"),
                        put("values", 1, "unit", "column", value="End")):
            got = self.ask(text([GOOD]), mapping, code=1)
            self.assertEqual(got["reason_codes"], ["MAPPING_INVALID"])
            self.assertIn("two roles", got["next_action"])
        shared = put("values", 0, "unit", value=MAPPING["values"][1]["unit"])
        self.assertEqual(self.ask(text([GOOD]), shared)["delta"]["accepted"], 2)

    def test_identity_and_period_are_never_guessed(self):
        for wrong in ("11000000001.0", "1.1E+10", "110000000012", "\u0661" * 11):
            self.assertEqual(self.one(0, wrong), ["IDENTITY_UNCLEAR"], wrong)
        for wrong in ("30/06/30", "31/06/2030", "2030-06-30", "June 2030", "49490"):
            self.assertEqual(self.one(2, wrong), ["PERIOD_UNCLEAR"], wrong)
        packed = put("period", "format", value="%d%m%Y")
        raw = text([[*GOOD[:2], "1122030", *GOOD[3:]], ["11000000002", "B", "01122030", "1", "2", "$m"]])
        delta = self.ask(raw, packed)["delta"]
        self.assertEqual({v["period"]["value"] for v in delta["values"]}, {"2030-12-01"})
        self.assertEqual(delta["refused_by_reason"], {"PERIOD_UNCLEAR": 2})

    def test_a_label_stays_a_label_and_a_fixed_period_reaches_every_value(self):
        labels = put("period", value={"kind": "label", "column": "End", "pattern": "20[0-9]{2}-[0-9]{2}"})
        row = [*GOOD[:2], "2029-30", *GOOD[3:]]
        delta = self.ask(text([row, ["11000000002", *GOOD[1:]]]), labels)["delta"]
        self.assertEqual([v["period"] for v in delta["values"]],
                         [{"kind": "label", "value": "2029-30"}] * 2)
        self.assertEqual(delta["refused_by_reason"], {"PERIOD_UNCLEAR": 2})
        fixed = put("period", value={"kind": "date", "fixed": "2030-06-30", "stated_in": "Cover"})
        self.assertEqual([v["period"]["value"] for v in self.ask(text([GOOD]), fixed)["delta"]["values"]],
                         ["2030-06-30"] * 2)

    def test_two_rows_for_one_key_are_both_refused(self):
        same = ["11000000001", "Other name", "30/6/2030", "", "5", "$m"]  # same id and day, other spelling
        delta = self.ask(text([GOOD, same]), code=2)["delta"]
        self.assertEqual([c["reasons"] for c in delta["refused"]],
                         [["KEY_REPEATED"], ["KEY_REPEATED"], ["KEY_REPEATED", "VALUE_MISSING"],
                          ["KEY_REPEATED"]])
        later = [*GOOD[:2], "30/09/2030", *GOOD[3:]]
        self.assertEqual(self.ask(text([GOOD, later]))["delta"]["accepted"], 4)

    def test_a_row_with_too_many_or_too_few_cells_is_refused_whole(self):
        delta = self.ask(text([GOOD, GOOD[:5], [*GOOD, "x"], ["Source: made up"], []]))["delta"]
        self.assertEqual((delta["cells"], delta["accepted"], delta["blank_lines"]), (8, 2, 1))
        self.assertEqual(delta["refused_by_reason"], {"ROW_SHAPE": 6})
        self.assertEqual(delta["refused"][-1]["row_as_published"], ["Source: made up"])

    def test_another_file_or_changed_columns_stop_everything(self):
        got = self.ask(text([GOOD]), code=2, sha="a" * 64)
        self.assertEqual((got["reason_codes"], "values" in got["delta"]), (["SOURCE_CHANGED"], False))
        for header, reason, name in (
                (["Id", "Name", "End", "Members ", "Benefits", "Unit"], "COLUMN_MISSING", "Members"),
                (["Id", "Unit", "End", "Members", "Benefits", "Unit"], "COLUMN_REPEATED", "Unit")):
            got = self.ask(text([GOOD], header), code=2)
            self.assertEqual((got["reason_codes"], got["delta"][reason.lower()]), ([reason], [name]))
        self.assertEqual(self.ask(text([]), code=2)["reason_codes"], ["NO_ROWS"])

    def test_columns_nobody_mapped_are_named(self):
        self.assertEqual(self.ask(text([GOOD]))["delta"]["columns_not_used"], ["Name"])

    def test_unreadable_input_is_an_error(self):
        for raw in (b"", b"\xff\xfe1", text([GOOD]) + b'"open quote'):
            self.assertEqual(self.ask(raw, code=1)["reason_codes"], ["INPUT_UNREADABLE"])

    def test_a_loose_mapping_is_refused(self):
        for mapping in (
                [], put("extra", value=1), put("version", value=" "),
                put("source", "licence", value=""), put("source", "url", value="t.csv"),
                put("source", "sha256", value="ABC"), put("source", "attribution", value=None),
                put("identity", "pattern", value="["), put("identity", "ignore", value="0"),
                put("period", "kind", value="quarter"), put("period", "format", value="%d/%m/%y"),
                put("period", "format", value="%m/%Y"), put("period", "format", value="%d1%m/%Y"),
                put("identity", "pattern", value="a{99999999999}"), put("values", 0, "numbers", value=None),
                put("values", 0, "numbers", value="1 234,5"), put("values", 0, "not_published", value=["1.234,5"]),
                put("period", value={"kind": "date", "fixed": "2030-6-30", "stated_in": "x"}),
                put("period", value={"kind": "date", "fixed": "2030-06-30"}),
                put("values", value=[]), put("values", 1, "measure", value="members"),
                put("values", 0, "unit", "stated_in", value=None),
                put("values", 0, "unit", "scale", value=0), put("values", 0, "unit", "scale", value=True),
                put("values", 0, "unit", "scale", value=1.5),
                put("values", 0, "not_published", value=["0"]),
                put("values", 1, "unit", "known", value={}), put("values", 1, "unit", value="XYZ")):
            self.assertEqual(self.ask(text([GOOD]), mapping, code=1, sha="a" * 64)["reason_codes"],
                             ["MAPPING_INVALID"], mapping)

    def test_the_same_files_give_the_same_receipt_and_a_new_mapping_another(self):
        first = self.ask(text([GOOD]))
        self.assertEqual(first, self.ask(text([GOOD])))
        self.assertNotEqual(first["operation_id"],
                            self.ask(text([GOOD]), put("version", value="2"))["operation_id"])

    def test_the_example_runs(self):
        folder, out = ROOT / "examples" / "adapter", io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["adapter", "validate", "--mapping", str(folder / "mapping.json"),
                             "--input", str(folder / "funds.csv"), "--json"])
        delta = json.loads(out.getvalue())["delta"]
        self.assertEqual((code, delta["cells"], delta["accepted"]), (0, 12, 5))


if __name__ == "__main__":
    unittest.main()
