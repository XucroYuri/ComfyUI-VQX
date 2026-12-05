import json
import re
from pathlib import Path


SCHEMA = "Observation/v1"
KINDS = (("dimensions", "image.size"), ("wd-tags", "image.tag_signals"))
(DETECTOR, DIMENSION), WD_KIND = KINDS
WD_SIGNALS = ("bad_hands", "bad_anatomy", "watermark")
_SCORE_TYPES = (int, float)
ASSET_ID = re.compile(r"sha256:[0-9a-fA-F]{64}")
_JSON_WHITESPACE = re.compile(r"[ \t\r\n]*").match


def _invalid_json_constant(token: str) -> None:
    raise ValueError(f"{token} is outside the JSON number syntax")


def _observation_detail(row: object) -> str:
    if not isinstance(row, dict):
        raise ValueError("expected a JSON object")
    if row.get("schema") != SCHEMA:
        raise ValueError(f"expected schema {SCHEMA!r}, received {row.get('schema')!r}")
    asset = row.get("asset")
    if not isinstance(asset, str) or not ASSET_ID.fullmatch(asset):
        raise ValueError("expected asset 'sha256:' followed by 64 hex digits")
    kind = (row.get("detector"), row.get("dimension"))
    if kind not in KINDS:
        raise ValueError(f"expected detector and dimension {DETECTOR}/{DIMENSION} or {'/'.join(WD_KIND)}")

    status = row.get("status")
    if status == "error":
        error = row.get("error")
        if "value" not in row or row["value"] is not None or not isinstance(error, str) or not error.strip():
            raise ValueError("expected value null and a non-empty error string for status 'error'")
        return error
    if status != "ok":
        raise ValueError(f"expected status 'ok' or 'error', received {status!r}")

    value = row.get("value")
    if kind[1] == DIMENSION:
        width, height = (value.get("width"), value.get("height")) if isinstance(value, dict) else (None, None)
        if type(width) is not int or type(height) is not int:
            raise ValueError("expected integer width and height in value for status 'ok'")
        return f"{width} × {height}"

    if not isinstance(value, dict) or not all(
        0.0 <= score <= 1.0 if type(score) is float else type(score) in _SCORE_TYPES and 0 <= score <= 1
        for score in map(value.get, WD_SIGNALS)
    ):
        raise ValueError("expected bad_hands, bad_anatomy and watermark scores in [0, 1] for status 'ok'")
    return (f"bad_hands={value['bad_hands']}  bad_anatomy={value['bad_anatomy']}  "
            f"watermark={value['watermark']}")


def _display_source(row: dict) -> str:
    source = row.get("source")
    if isinstance(source, str) and source.strip():
        return source
    sources = row.get("sources")
    if isinstance(sources, list):
        for source in sources:
            if isinstance(source, str) and source.strip():
                return source
    return row["asset"]


def read_observations(path: Path) -> tuple[str, str]:
    """Return a text report and the unchanged UTF-8 JSONL contents."""
    raw_lines = []
    result_lines = []
    dimensions: dict[str, None] = {}
    errors = 0
    raw_decode = json.JSONDecoder(parse_constant=_invalid_json_constant).raw_decode

    def decode(line):
        # Match JSONDecoder.decode's stack depth on Python 3.11.
        first = line[0]
        if first == "\ufeff":
            raise json.JSONDecodeError("Unexpected UTF-8 BOM (decode using utf-8-sig)", line, 0)
        row, end = raw_decode(line, 0 if first == "{" else _JSON_WHITESPACE(line).end())
        length = len(line)
        if end != length and (end + 1 != length or line[end] != "\n"):
            end = _JSON_WHITESPACE(line, end).end()
            if end != length:
                raise json.JSONDecodeError("Extra data", line, end)
        return row

    # Each previous physical line, including blanks, is already in raw_lines.
    with path.open("rb") as source:
        for data in source:
            try:
                line = data.decode("utf-8")
                if type(data) is bytes:
                    del data
                if not line or line.isspace():
                    raw_lines.append(line)
                    continue
                row = decode(line)
            except UnicodeDecodeError as exc:
                raise ValueError(f"{path.name}, line {len(raw_lines) + 1}: invalid UTF-8 ({exc.reason})") from None
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"{path.name}, line {len(raw_lines) + 1}: invalid JSON ({exc})") from None
            try:
                detail = _observation_detail(row)
            except ValueError as exc:
                raise ValueError(f"{path.name}, line {len(raw_lines) + 1}: {exc}") from None

            raw_lines.append(line)
            status = row["status"]
            dimensions[row["dimension"]] = None
            if status == "error":
                errors += 1
            result_lines.append(f"{status}  {_display_source(row)}  {detail}")
            del row, detail

    kinds = ", ".join(dimensions) or DIMENSION
    summary = f"{SCHEMA} | {kinds} | ok={len(result_lines) - errors} | error={errors}"
    report = "\n".join([summary, "", *(result_lines or [f"No {SCHEMA} rows found."])])
    del result_lines
    return report, "".join(raw_lines)
