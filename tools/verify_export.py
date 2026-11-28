"""Check an ibaAnalyzer CSV export against the JSON that produced the .dat.

This covers the half of compatibility that cannot be checked locally: the
Analyzer's own reading of a generated file. Run it with the source JSON and the
CSV that the Analyzer produced after opening the .dat. No IBA software is
needed here, only its export.

    python tools/verify_export.py source.json analyzer_export.csv
    python tools/verify_export.py source.json export.csv --tolerance 1e-4
    python tools/verify_export.py source.json export.csv --delimiter ";"

Exit status: 0 everything checked matches, 1 a difference was found,
2 the inputs could not be interpreted.
"""

import argparse
import csv
import io
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path

_DELIMITERS = (";", "\t", ",", "|")
_TIME_FORMATS = (
    "%d.%m.%Y %H:%M:%S.%f",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
)
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_DECIMAL = re.compile(r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?")


class InputError(ValueError):
    """A file that this checker cannot interpret."""


def _load_source(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InputError(f"{path}: {exc}") from exc
    if not isinstance(data, list) or len(data) != 3 or not isinstance(data[2], dict):
        raise InputError(f"{path}: expected a JSON list of [begin, interval, channels]")
    begin, interval, channels = data
    if not isinstance(begin, str) or not _ISO.match(begin):
        raise InputError(f"{path}: begin is not an ISO 8601 date and time")
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or interval <= 0:
        raise InputError(f"{path}: interval must be a positive number")
    for name, values in channels.items():
        if not isinstance(values, list) or not values:
            raise InputError(f"{path}: channel {name!r} has no samples")
    return begin, float(interval), channels


def _cell(cell: str) -> str:
    return cell.strip().strip('"')


def _time(cell: str) -> datetime | None:
    text = _cell(cell)
    if not text:
        return None
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2},\d+", text):
        text = text.replace(",", ".")  # a decimal comma in the seconds field
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _numeric(cell: str) -> bool:
    return bool(_DECIMAL.fullmatch(_cell(cell).replace(" ", "")))


def _number(cell: str) -> float:
    text = _cell(cell).replace(" ", "")
    if not text:
        raise ValueError("empty cell")
    if "," in text and "." not in text:
        text = text.replace(",", ".")
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite value")
    return value


def _rows(text: str, delimiter=None):
    """Return the delimiter in use and the parsed rows."""
    if delimiter is None:
        first = text.splitlines()[0] if text.splitlines() else ""
        delimiter = max(_DELIMITERS, key=first.count)
        if first.count(delimiter) == 0:
            raise InputError("could not find a delimiter in the CSV header")
    return delimiter, list(csv.reader(io.StringIO(text), delimiter=delimiter))


def compare(source, rows, tolerance=1e-6):
    """Return (report lines, problems) for parsed CSV rows against the source JSON."""
    begin, interval, channels = source
    if not rows:
        raise InputError("the CSV has no rows")
    header, body = rows[0], [row for row in rows[1:] if any(_cell(cell) for cell in row)]
    # Some exports end with a unit or comment row; it is not a sample.
    while body and not any(_numeric(cell) or _time(cell) for cell in body[-1]):
        body = body[:-1]
    if not body:
        raise InputError("the CSV has a header but no sample rows")

    has_time = _time(body[0][0]) is not None
    names = [_cell(cell) for cell in header]
    if has_time:
        names = names[1:]
    lines, problems = [], []
    missing = [name for name in channels if name not in names]
    extra = [name for name in names if name and name not in channels]
    if missing:
        problems.append(f"channels missing from the export: {missing}")
    if extra:
        problems.append(f"channels only in the export: {extra}")

    frame_count = len(next(iter(channels.values())))
    lines.append(f"export rows: {len(body)}   expected frames: {frame_count}")
    if len(body) != frame_count:
        problems.append(f"sample count {len(body)} != expected {frame_count}")

    if has_time:
        stamps = [_time(row[0]) if row else None for row in body]
        if all(stamp is not None for stamp in stamps):
            want = datetime.fromisoformat(begin)
            drift = abs((stamps[0] - want).total_seconds())
            lines.append(f"start time: export {stamps[0]}   source {want}   drift {drift:g} s")
            # The DAT stores tenths of a millisecond, so allow one such tick.
            if drift > 0.00011:
                problems.append(f"start time differs by {drift:g} s")
            if len(stamps) > 1:
                steps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
                step = min(steps, key=lambda value: abs(value - interval))
                lines.append(f"interval: export {step:g} s   source {interval:g} s")
                if abs(step - interval) > max(1e-9, interval * 1e-6):
                    problems.append(f"interval {step:g} s != expected {interval:g} s")
        else:
            lines.append("time column: present but not parsed; interval not checked")

    for column, name in enumerate(names, start=has_time):
        if name not in channels:
            continue
        expected = channels[name]
        mismatches = 0
        worst = (0.0, None, None, None)
        for index, row in enumerate(body[:len(expected)]):
            if column >= len(row):
                problems.append(f"channel {name!r}: row {index + 1} is short")
                mismatches += 1
                break
            want = expected[index]
            try:
                got = _number(row[column])
            except ValueError:
                problems.append(f"channel {name!r}: row {index + 1} is not a number: {row[column]!r}")
                mismatches += 1
                break
            if isinstance(want, bool):
                target = 1.0 if want else 0.0
                ok = got == target
                delta = abs(got - target)
            else:
                target = float(want)
                delta = abs(got - target)
                ok = delta <= tolerance * max(1.0, abs(target))
            if not ok:
                mismatches += 1
                if delta > worst[0]:
                    worst = (delta, index, want, got)
        if mismatches:
            delta, index, want, got = worst
            detail = "" if index is None else f" (e.g. sample {index + 1}: expected {want!r}, got {got!r})"
            problems.append(f"channel {name!r}: {mismatches} differing sample(s){detail}")
        else:
            lines.append(f"channel {name!r}: {len(expected)} sample(s) match")
    return lines, problems


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python tools/verify_export.py",
        description="Compare an ibaAnalyzer CSV export with the JSON used to write the .dat.",
    )
    parser.add_argument("source", type=Path, help="the JSON file given to python -m iba_py")
    parser.add_argument("export", type=Path, help="CSV exported from ibaAnalyzer")
    parser.add_argument("--tolerance", type=float, default=1e-6,
                        help="relative tolerance for analog samples (default 1e-6)")
    parser.add_argument("--delimiter", help="CSV delimiter; default: auto-detect")
    args = parser.parse_args(argv)
    try:
        delimiter, rows = _rows(args.export.read_text(encoding="utf-8-sig"),
                                args.delimiter.replace("\\t", "\t") if args.delimiter else None)
        lines, problems = compare(_load_source(args.source), rows, args.tolerance)
    except (OSError, InputError, UnicodeError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    for line in lines:
        print(line)
    for problem in problems:
        print(f"MISMATCH: {problem}", file=sys.stderr)
    if problems:
        print(f"{len(problems)} problem(s); the export does not match this source.", file=sys.stderr)
        return 1
    print("All checked channels, samples, timing and sample count match.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
