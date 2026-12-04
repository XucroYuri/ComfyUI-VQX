import json
from pathlib import Path
import tempfile
import unittest

from observations import read_observations


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "vqx-observations.jsonl"
OK = {
    "schema": "Observation/v1",
    "asset": "sha256:" + "ab" * 32,
    "detector": "dimensions",
    "dimension": "image.size",
    "status": "ok",
    "value": {"width": 17, "height": 9},
}
ERROR = dict(OK, status="error", value=None, error="无法解码。")


class ReadObservationsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "results.jsonl"

    def read(self, content: bytes):
        self.path.write_bytes(content)
        return read_observations(self.path)

    def test_fixture_reports_both_outcomes(self):
        report, raw = read_observations(FIXTURE)
        self.assertIn("Observation/v1 | image.size | ok=1 | error=1", report)
        self.assertIn("ok  tile.png  32 × 18", report)
        self.assertIn("error  truncated.png  image data is invalid, incomplete or unsupported", report)
        self.assertEqual(json.loads(raw.splitlines()[1])["sources"], ["tile.png", "versions/tile-copy.png"])
        self.assertEqual(raw.encode("utf-8"), FIXTURE.read_bytes())

    def test_preserves_line_endings_order_extra_fields_and_error_text(self):
        error = dict(ERROR, error="  无法解码。\u2028路径未知。  ")
        ok = dict(OK, sources=["同图.png", "duplicate.png"])
        content = f"{json.dumps(error, ensure_ascii=False)}\r\n\r\n{json.dumps(ok, ensure_ascii=False)}"
        report, raw = self.read(content.encode("utf-8"))
        self.assertEqual(raw, content)
        self.assertIn(error["error"], report)
        self.assertLess(report.index(error["error"]), report.index("17 × 9"))

    def test_prefers_the_used_source_then_first_source_then_asset_id(self):
        ok = dict(OK, source="backup/tile.png", sources=["old/tile.png", "backup/tile.png"])
        error = dict(ERROR, sources=[None, "bad/tile.png"])
        content = "\n".join(json.dumps(row) for row in (ok, error, OK))
        report, _ = self.read(content.encode("utf-8"))
        self.assertIn("ok  backup/tile.png  17 × 9", report)
        self.assertIn("error  bad/tile.png  无法解码。", report)
        self.assertIn(f"ok  {OK['asset']}  17 × 9", report)

    def test_empty_and_whitespace_only_files(self):
        for content in (b"", b"\r\n \t\n"):
            with self.subTest(content=content):
                report, raw = self.read(content)
                self.assertIn("ok=0 | error=0", report)
                self.assertIn("No Observation/v1 rows found.", report)
                self.assertEqual(raw.encode("utf-8"), content)

    def test_rejects_unknown_schema_with_actual_line_number(self):
        content = f"{json.dumps(OK)}\n\n{json.dumps(dict(ERROR, schema='Observation/v2'))}\n"
        regex = r"results\.jsonl, line 3: expected schema 'Observation/v1', received 'Observation/v2'"
        with self.assertRaisesRegex(ValueError, regex):
            self.read(content.encode("utf-8"))

    def test_rejects_malformed_json_and_invalid_utf8(self):
        first_line = json.dumps(OK).encode("utf-8") + b"\n"
        for bad_line, message in ((b"{", "invalid JSON"), (b"NaN", "invalid JSON"), (b"\xff", "invalid UTF-8")):
            with self.subTest(bad_line=bad_line), self.assertRaisesRegex(ValueError, f"line 2: {message}"):
                self.read(first_line + bad_line)

    def test_rejects_invalid_shared_fields(self):
        cases = (
            ([], "expected a JSON object"),
            (dict(OK, asset="sha256:abc"), "expected asset"),
            (dict(OK, detector="another"), "expected detector"),
            (dict(OK, dimension="image.aspect"), "expected detector"),
            (dict(OK, status="skipped"), "expected status"),
        )
        for row, message in cases:
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, f"line 1: {message}"):
                self.read(json.dumps(row).encode("utf-8"))

    def test_rejects_non_integer_or_missing_dimensions_and_bad_error_values(self):
        cases = (
            (dict(OK, value={"width": True, "height": 9}), "expected integer width and height"),
            (dict(OK, value={"width": 17, "height": 9.0}), "expected integer width and height"),
            (dict(OK, value={"width": 17}), "expected integer width and height"),
            ({key: value for key, value in ERROR.items() if key != "value"}, "expected value null"),
            (dict(ERROR, value=0), "expected value null"),
            (dict(ERROR, error="   "), "expected value null"),
        )
        for row, message in cases:
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, f"line 1: {message}"):
                self.read(json.dumps(row).encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
