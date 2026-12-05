import json
from pathlib import Path
import sys
import tempfile
import tracemalloc
import unittest
from unittest.mock import patch
from weakref import ref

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

    def test_next_decode_does_not_retain_the_previous_record(self):
        class Observed(dict):
            pass

        raw_decode = json.JSONDecoder.raw_decode
        previous = []

        def observe(decoder, text, idx=0):
            self.assertTrue(all(reference() is None for reference in previous))
            row, end = raw_decode(decoder, text, idx)
            tracked = Observed(row)
            previous.append(ref(tracked))
            return tracked, end

        rows = (dict(OK, source="原图.png", unused=list(range(4096))),
                dict(ERROR, error="错误\n原因", unused=list(range(8192))), OK)
        content = "\r\n\u3000\r\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
        with patch.object(json.JSONDecoder, "raw_decode", observe):
            report, raw = self.read(content.encode("utf-8"))
        self.assertEqual(raw, content)
        self.assertIn("ok=2 | error=1", report)
        self.assertEqual(len(previous), 3)
        self.assertTrue(all(reference() is None for reference in previous))

    def test_native_binary_line_is_released_before_the_next_read(self):
        content = (json.dumps(dict(OK, ignored="a" * (512 * 1024))) + "\n").encode("utf-8")
        self.path.write_bytes(content * 2)
        original = json.JSONDecoder.raw_decode
        observed = []

        def decode(decoder, text, idx=0):
            observed.append(tracemalloc.get_traced_memory()[0])
            return original(decoder, text, idx)

        tracemalloc.start()
        try:
            with patch.object(json.JSONDecoder, "raw_decode", decode):
                report, raw = read_observations(self.path)
        finally:
            tracemalloc.stop()
        self.assertEqual(raw.encode("utf-8"), content * 2)
        self.assertIn("ok=2 | error=0", report)
        self.assertEqual(len(observed), 2)
        # The next physical bytes are read only after the prior record is gone.
        self.assertLess(max(observed), len(content) * 2.4)

    def test_non_native_binary_line_stays_alive_through_its_decode(self):
        from contextlib import contextmanager
        from types import SimpleNamespace

        events = []
        payload = (json.dumps(OK) + "\n").encode("utf-8")
        original = json.JSONDecoder.raw_decode

        class Observed(bytes):
            def __del__(self):
                events.append("released")

        def lines():
            yield Observed(payload)
            self.assertEqual(events, ["decode"])
            yield payload

        @contextmanager
        def open_stream(mode):
            self.assertEqual(mode, "rb")
            yield lines()

        def observe(decoder, text, idx=0):
            events.append("decode")
            return original(decoder, text, idx)

        with patch.object(json.JSONDecoder, "raw_decode", observe):
            report, raw = read_observations(SimpleNamespace(open=open_stream, name=self.path.name))
        self.assertIn("ok=2 | error=0", report)
        self.assertEqual(raw.encode("utf-8"), payload * 2)
        self.assertEqual(events, ["decode", "released", "decode"])

    def test_prefers_the_used_source_then_first_source_then_asset_id(self):
        ok = dict(OK, source="backup/tile.png", sources=["old/tile.png", "backup/tile.png"])
        error = dict(ERROR, sources=[None, "bad/tile.png"])
        content = "\n".join(json.dumps(row) for row in (ok, error, OK))
        report, _ = self.read(content.encode("utf-8"))
        self.assertIn("ok  backup/tile.png  17 × 9", report)
        self.assertIn("error  bad/tile.png  无法解码。", report)
        self.assertIn(f"ok  {OK['asset']}  17 × 9", report)

    def test_empty_and_whitespace_only_files(self):
        for content in (b"", b"\r\n \t\n", "\u0085\u2000\u2003\u2028\u2029\u3000\r\n".encode("utf-8")):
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
        cases = (
            (b"{", "invalid JSON"), (b"NaN", "invalid JSON"), (b"\xff", "invalid UTF-8"),
            (b"\xef\xbb\xbf" + first_line, "invalid JSON.*Unexpected UTF-8 BOM"),
        )
        for bad_line, message in cases:
            with self.subTest(bad_line=bad_line), self.assertRaisesRegex(ValueError, f"line 2: {message}"):
                self.read(first_line + bad_line)

    def test_decoder_start_matches_standard_json_and_keeps_raw_text(self):
        row = json.dumps(dict(OK, source="图.png"), ensure_ascii=False)
        header = f"{row}\r\n\u2003\r\n"
        for prefix in ("", " \t", "\r", "\ufeff", " \ufeff", "\u00a0", "\u2028"):
            for text in (row, row + "\t[]", "{", "  {\"unterminated\":"):
                with self.subTest(prefix=prefix, text=text[:20]):
                    line = prefix + text
                    try:
                        json.loads(line)
                    except json.JSONDecodeError as error:
                        with self.assertRaises(ValueError) as observed:
                            self.read((header + line).encode("utf-8"))
                        self.assertEqual(str(observed.exception), f"results.jsonl, line 3: invalid JSON ({error})")
                    else:
                        report, raw = self.read((header + line).encode("utf-8"))
                        self.assertIn("ok=2 | error=0", report)
                        self.assertEqual(raw, header + line)

    def test_first_bad_line_keeps_json_and_utf8_diagnostic_order(self):
        first = json.dumps(dict(OK, source="图.png"), ensure_ascii=False).encode("utf-8")
        prefix = first + b"\r\n\t\r\n"
        for invalid in (first + b"\t[0]", first + b"\xc2\xa0", b"\xef\xbb\xbf" + first, b"\tNaN"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "line 3: invalid JSON"):
                self.read(prefix + invalid + b"\n\xff\n")
        with self.assertRaisesRegex(ValueError, "line 3: invalid UTF-8"):
            self.read(prefix + b"\xff\n{\n")

    def test_report_preserves_decoder_recursion_boundary(self):
        prefix = json.dumps(OK)[:-1] + ',"ignored":'
        decoder = json.JSONDecoder()

        def legacy(line):
            return decoder.decode(line)

        limit = sys.getrecursionlimit()
        for depth in range(max(0, limit - 32), limit + 4):
            with self.subTest(depth=depth):
                text = prefix + "[" * depth + "0" + "]" * depth + "}\n"
                self.path.write_bytes(text.encode("utf-8"))
                try:
                    legacy(text)
                except RecursionError as exc:
                    with self.assertRaises(ValueError) as failure:
                        read_observations(self.path)
                    self.assertEqual(str(failure.exception), f"results.jsonl, line 1: invalid JSON ({exc})")
                else:
                    self.assertEqual(read_observations(self.path)[1], text)

    @unittest.skipUnless(hasattr(sys, "set_int_max_str_digits"), "requires Python's JSON integer limit")
    def test_same_report_obeys_the_current_json_integer_limit(self):
        original = sys.get_int_max_str_digits()
        text = json.dumps(OK).encode("utf-8")[:-1] + b',"ignored":' + b"9" * 700 + b"}\n"
        try:
            sys.set_int_max_str_digits(0)
            self.assertEqual(self.read(text)[1].encode("utf-8"), text)
            sys.set_int_max_str_digits(640)
            with self.assertRaisesRegex(ValueError, "line 1: invalid JSON"):
                read_observations(self.path)
            sys.set_int_max_str_digits(0)
            self.assertEqual(read_observations(self.path)[1].encode("utf-8"), text)
        finally:
            sys.set_int_max_str_digits(original)

    def test_rejects_invalid_shared_fields(self):
        cases = (
            ([], "expected a JSON object"),
            (dict(OK, asset="sha256:abc"), "expected asset"),
            (dict(OK, detector="another"), "expected detector"),
            (dict(OK, dimension="image.aspect"), "expected detector"),
            (dict(OK, detector=[]), "expected detector"),
            (dict(OK, dimension={}), "expected detector"),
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
