"""Loading CSV and Excel files into rows and finding the header row."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from pathlib import Path

from openpyxl import load_workbook

from .normalize import clean_text

HEADER_SCAN_ROWS = 40


class InputError(ValueError):
    """A file that cannot be read the way the user asked. Message is user-facing."""


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _sniff_delimiter(sample: str) -> str:
    lines = [line for line in sample.splitlines()[:20] if line.strip()]
    best, best_score = ",", -1
    for delimiter in (";", ",", "\t", "|"):
        counts = [line.count(delimiter) for line in lines]
        if not counts or max(counts) == 0:
            continue
        # Prefer a delimiter that appears a steady number of times per line.
        steady = sum(1 for c in counts if c == max(counts))
        score = steady * 10 + max(counts)
        if score > best_score:
            best, best_score = delimiter, score
    return best


def read_rows(path: Path | str, data: bytes | None = None) -> list[list]:
    """Return all rows of the first meaningful sheet (Excel) or of a CSV file."""
    path = Path(path)
    suffix = path.suffix.lower()
    if data is None:
        if not path.exists():
            raise InputError(f"File not found: {path}")
        data = path.read_bytes()
    if not data.strip():
        raise InputError(f"{path.name}: the file is empty")

    if suffix in {".xlsx", ".xlsm"} or data[:4] == b"PK\x03\x04":
        try:
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # openpyxl raises many types for broken files
            raise InputError(f"{path.name}: not a readable Excel file ({exc})") from exc
        try:
            sheets = []
            for sheet in workbook.worksheets:
                rows = [list(row) for row in sheet.iter_rows(values_only=True)]
                if any(any(cell not in (None, "") for cell in row) for row in rows):
                    sheets.append(rows)
        finally:
            workbook.close()
        if not sheets:
            raise InputError(f"{path.name}: the workbook has no data")
        # Reports usually sit on the first non-empty sheet.
        return sheets[0]

    if suffix == ".xls":
        raise InputError(f"{path.name}: old .xls format; save the report as .xlsx or .csv")

    text = _decode(data)
    delimiter = _sniff_delimiter(text[:20000])
    return [row for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def header_text(cell) -> str:
    return clean_text(cell).lower().replace("ё", "е")


def find_header(rows: Sequence[Sequence], aliases: dict[str, Iterable[str]],
                required: Iterable[str]) -> tuple[int, dict[str, int]]:
    """Locate the header row and map logical fields to column indexes.

    ``aliases`` maps a field name to accepted header spellings (lower case).
    A header may be split over two rows (1C writes "Конечный остаток" above
    "Количество"); the row below is merged in when it adds missing fields.
    """
    required = list(required)
    best: tuple[int, int, dict[str, int]] | None = None
    for index, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        columns = _match_columns(row, aliases)
        if index + 1 < len(rows):
            below = _match_columns(rows[index + 1], aliases)
            for field_name, col in below.items():
                columns.setdefault(field_name, col)
        hits = sum(1 for name in required if name in columns)
        if best is None or (hits, len(columns)) > (best[0], len(best[2])):
            best = (hits, index, columns)
    if best is None or best[0] < len(required):
        missing = [name for name in required if best is None or name not in best[2]]
        raise InputError("could not find columns: " + ", ".join(missing))
    hits, index, columns = best
    # If the field came from the row below, data starts after that row.
    data_start = index + 1
    own = _match_columns(rows[index], aliases)
    if any(name not in own for name in columns):
        data_start = index + 2
    return data_start, columns


def _match_columns(row: Sequence, aliases: dict[str, Iterable[str]]) -> dict[str, int]:
    found: dict[str, int] = {}
    texts = [header_text(cell) for cell in row]
    # Spellings are in priority order: "артикул" beats "код" when a report has both.
    for field_name, spellings in aliases.items():
        for spelling in spellings:
            col = next((i for i, text in enumerate(texts)
                        if text == spelling and i not in found.values()), None)
            if col is not None:
                found[field_name] = col
                break
    return found


def cell(row: Sequence, columns: dict[str, int], name: str):
    index = columns.get(name)
    if index is None or index >= len(row):
        return None
    return row[index]
