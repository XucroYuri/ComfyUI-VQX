import json
from itertools import permutations
from math import nextafter
from pathlib import Path
import tempfile
import unittest

from observations import read_observations


ASSET = "sha256:" + "ab" * 32
SIGNALS = {"watermark": 0.75, "bad_anatomy": 0.5, "bad_hands": 0.25}
WD = {
    "schema": "Observation/v1",
    "asset": ASSET,
    "detector": "wd-tags",
    "dimension": "image.tag_signals",
    "status": "ok",
    "value": SIGNALS,
}
WD_ERROR = dict(WD, status="error", value=None, error="模型不可用。")
SIZE = dict(WD, detector="dimensions", dimension="image.size", value={"width": 17, "height": 9})


def json_line(row):
    return json.dumps(row, ensure_ascii=False)


class ReadWDObservationsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "tags.jsonl"

    def read_text(self, content):
        self.path.write_bytes(content.encode("utf-8"))
        return read_observations(self.path)

    def assert_invalid_line(self, line):
        with self.assertRaisesRegex(ValueError, r"tags\.jsonl, line 4:"):
            self.read_text(f"{json_line(WD)}\r\n \t\n\n{line}")

    def assert_wd_success(self, line, label, expected):
        fields = line.split("  ")
        self.assertEqual(fields[:2], ["ok", label])
        pairs = [field.split("=") for field in fields[2:]]
        self.assertEqual(
            [(key, float(number)) for key, number in pairs],
            [(key, expected[key]) for key in ("bad_hands", "bad_anatomy", "watermark")],
        )

    def test_wd_only_report_labels_and_raw_utf8(self):
        selected = "已选/猫.png"
        fallback = "备选/猫.png"
        error = "  无法推理。\u2028请检查模型。  "
        rows = (
            dict(
                WD,
                source=selected,
                sources=[fallback, selected],
                provenance={"model": "标注器", "revision": "v2"},
                extra=[17, None],
                value=dict(SIGNALS, other_tag={"描述": "忽略", "count": 12}),
            ),
            dict(WD, source=" \t", sources=[None, "  ", fallback, "later.png"]),
            WD,
            dict(WD_ERROR, source="失败.png", error=error),
        )
        content = " \t" + "\r\n \t\r\n".join(json_line(row) for row in rows)
        report, raw = self.read_text(content)
        self.assertEqual(raw.encode("utf-8"), content.encode("utf-8"))
        summary, body = report.split("\n\n", 1)
        self.assertEqual(summary, "Observation/v1 | image.tag_signals | ok=3 | error=1")
        lines = body.split("\n")
        self.assertEqual(len(lines), 4)
        for line, label in zip(lines[:3], (selected, fallback, ASSET)):
            self.assert_wd_success(line, label, SIGNALS)
        self.assertEqual(lines[3], f"error  失败.png  {error}")

    def test_accepts_integer_and_float_probability_endpoints(self):
        rows = [dict(WD, value=dict.fromkeys(SIGNALS, endpoint)) for endpoint in (0, 1, 0.0, 1.0)]
        report, _ = self.read_text("\n".join(json_line(row) for row in rows))
        summary, body = report.split("\n\n", 1)
        self.assertEqual(summary, "Observation/v1 | image.tag_signals | ok=4 | error=0")
        lines = body.split("\n")
        self.assertEqual(len(lines), len(rows))
        for line, row in zip(lines, rows):
            self.assert_wd_success(line, ASSET, row["value"])

    def test_mixed_dimensions_and_rows_follow_file_order(self):
        wd = dict(WD, source="tags.png")
        size = dict(SIZE, source="size.png")
        wd_error = dict(WD_ERROR, source="tags-error.png")
        size_error = dict(size, status="error", value=None, error="bad image", source="size-error.png")
        for rows, dimensions in (
            ((wd_error, size, wd, size), "image.tag_signals, image.size"),
            ((size_error, wd, size, wd), "image.size, image.tag_signals"),
        ):
            with self.subTest(dimensions=dimensions):
                content = "\n".join(json_line(row) for row in rows) + "\n"
                report, raw = self.read_text(content)
                self.assertEqual(raw, content)
                summary, body = report.split("\n\n", 1)
                self.assertEqual(summary, f"Observation/v1 | {dimensions} | ok=3 | error=1")
                self.assertEqual(
                    [line.split("  ", 2)[:2] for line in body.split("\n")],
                    [[row["status"], row["source"]] for row in rows],
                )

    def test_dimension_only_and_empty_reports_stay_exact(self):
        size_report = f"Observation/v1 | image.size | ok=1 | error=0\n\nok  {ASSET}  17 × 9"
        empty_report = "Observation/v1 | image.size | ok=0 | error=0\n\nNo Observation/v1 rows found."
        for content, expected in ((json_line(SIZE), size_report), ("", empty_report), (" \r\n\t", empty_report)):
            with self.subTest(content=content):
                self.assertEqual(self.read_text(content), (expected, content))

    def test_display_preserves_number_text_in_signal_order(self):
        names = ("bad_hands", "bad_anatomy", "watermark")
        for values in ((-0.0, 0, 1.0), (nextafter(0.0, 1.0), nextafter(1.0, 0.0), 1),
                       (0.0, 1e-15, 0.125)):
            scores = dict(zip(names, values, strict=True))
            expected = "  ".join(f"{name}={scores[name]}" for name in names)
            for order in permutations(names):
                with self.subTest(values=values, order=order):
                    content = json_line(dict(WD, value={name: scores[name] for name in order}))
                    report, raw = self.read_text(content)
                    self.assertEqual(report.splitlines()[-1], f"ok  {ASSET}  {expected}")
                    self.assertEqual(raw, content)

    def test_wd_rows_keep_schema_asset_and_status_validation(self):
        for changes in ({"schema": "Observation/v2"}, {"asset": "sha256:abc"}, {"status": "skipped"}):
            with self.subTest(changes=changes):
                self.assert_invalid_line(json_line(dict(WD, **changes)))

    def test_rejects_nonobject_values_and_each_missing_signal(self):
        self.assert_invalid_line(json_line({key: value for key, value in WD.items() if key != "value"}))
        values = [None, 0, "0.5", [0, 0.5, 1], {}]
        for missing in SIGNALS:
            values.append({key: score for key, score in SIGNALS.items() if key != missing})
        for value in values:
            with self.subTest(value=value):
                self.assert_invalid_line(json_line(dict(WD, value=value)))

    def test_rejects_invalid_probabilities_on_each_signal(self):
        invalid = (True, False, None, "0.5", [], {}, -1, 2, -0.001, 1.001, 10**400, -(10**400))
        for key in SIGNALS:
            for score in invalid:
                with self.subTest(key=key, score=score):
                    self.assert_invalid_line(json_line(dict(WD, value={**SIGNALS, key: score})))

    def test_rejects_nonfinite_tokens_and_overflowing_exponents(self):
        line = json_line(dict(WD, value=dict(SIGNALS, watermark="NUMBER")))
        for token in ("NaN", "Infinity", "-Infinity", "1e400", "-1e400"):
            with self.subTest(token=token):
                self.assert_invalid_line(line.replace('"NUMBER"', token))

    def test_wd_errors_require_null_value_and_nonempty_error(self):
        report, _ = self.read_text(json_line(WD_ERROR))
        self.assertEqual(report, f"Observation/v1 | image.tag_signals | ok=0 | error=1\n\nerror  {ASSET}  模型不可用。")
        rows = [
            dict(WD_ERROR, value=SIGNALS),
            dict(WD_ERROR, value=0),
            dict(WD_ERROR, error=None),
            dict(WD_ERROR, error=7),
            dict(WD_ERROR, error=""),
            dict(WD_ERROR, error=" \t"),
        ]
        for missing in ("value", "error"):
            rows.append({key: value for key, value in WD_ERROR.items() if key != missing})
        for row in rows:
            with self.subTest(row=row):
                self.assert_invalid_line(json_line(row))

    def test_value_mapping_subclass_prints_the_same_signal_order(self):
        class Scores(dict):
            pass

        expected = self.read_text(json_line(WD))[0].splitlines()[-1]
        for value in (Scores(SIGNALS), dict(reversed(tuple(SIGNALS.items())))):
            with self.subTest(value=type(value).__name__):
                self.assertEqual(self.read_text(json_line(dict(WD, value=value)))[0].splitlines()[-1], expected)

    def test_rejects_crossed_unknown_unhashable_and_missing_pairs(self):
        rows = [
            dict(WD_ERROR, detector="dimensions"),
            dict(WD_ERROR, dimension="image.size"),
            dict(WD_ERROR, detector="unknown"),
            dict(WD_ERROR, dimension="unknown"),
            dict(WD_ERROR, detector=["wd-tags"]),
            dict(WD_ERROR, dimension={"name": "image.tag_signals"}),
        ]
        for missing in ("detector", "dimension"):
            rows.append({key: value for key, value in WD_ERROR.items() if key != missing})
        for row in rows:
            with self.subTest(row=row):
                self.assert_invalid_line(json_line(row))


if __name__ == "__main__":
    unittest.main()
