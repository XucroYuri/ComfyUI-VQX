import json
import re
from pathlib import Path


SCHEMA = "Observation/v1"
DETECTOR = "dimensions"
DIMENSION = "image.size"
ASSET_ID = re.compile(r"sha256:[0-9a-fA-F]{64}")


def _invalid_json_constant(token: str) -> None:
    raise ValueError(f"{token} is outside the JSON number syntax")


def _validate_observation(row: object) -> None:
    if not isinstance(row, dict):
        raise ValueError("expected a JSON object")
    if row.get("schema") != SCHEMA:
        raise ValueError(f"expected schema {SCHEMA!r}, received {row.get('schema')!r}")
    asset = row.get("asset")
    if not isinstance(asset, str) or not ASSET_ID.fullmatch(asset):
        raise ValueError("expected asset 'sha256:' followed by 64 hex digits")
    if row.get("detector") != DETECTOR or row.get("dimension") != DIMENSION:
        raise ValueError(f"expected detector {DETECTOR!r} and dimension {DIMENSION!r}")

    if row.get("status") == "ok":
        value = row.get("value")
        if not isinstance(value, dict) or any(type(value.get(key)) is not int for key in ("width", "height")):
            raise ValueError("expected integer width and height in value for status 'ok'")
    elif row.get("status") == "error":
        error = row.get("error")
        if "value" not in row or row["value"] is not None or not isinstance(error, str) or not error.strip():
            raise ValueError("expected value null and a non-empty error string for status 'error'")
    else:
        raise ValueError(f"expected status 'ok' or 'error', received {row.get('status')!r}")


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
    succeeded = failed = 0
    with path.open("rb") as source:
        for line_number, data in enumerate(source, 1):
            try:
                line = data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"{path.name}, line {line_number}: invalid UTF-8 ({exc.reason})") from None
            raw_lines.append(line)
            if not line.strip():
                continue
            try:
                row = json.loads(line, parse_constant=_invalid_json_constant)
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"{path.name}, line {line_number}: invalid JSON ({exc})") from None
            try:
                _validate_observation(row)
            except ValueError as exc:
                raise ValueError(f"{path.name}, line {line_number}: {exc}") from None

            label = _display_source(row)
            if row["status"] == "ok":
                value = row["value"]
                result_lines.append(f"ok  {label}  {value['width']} × {value['height']}")
                succeeded += 1
            else:
                result_lines.append(f"error  {label}  {row['error']}")
                failed += 1

    summary = f"{SCHEMA} | {DIMENSION} | ok={succeeded} | error={failed}"
    body = "\n".join(result_lines) or f"No {SCHEMA} rows found."
    return f"{summary}\n\n{body}", "".join(raw_lines)
