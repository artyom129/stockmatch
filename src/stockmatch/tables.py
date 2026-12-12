"""Loading CSV and Excel files into rows and finding the header row."""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Iterable, Sequence
from pathlib import Path

import openpyxl.xml
from openpyxl import load_workbook

from .normalize import clean_text

HEADER_SCAN_ROWS = 40
MAX_ROWS = 1_000_000
MAX_COLUMNS = 500
MAX_CELLS = 8_000_000
# Limits for what an .xlsx may unpack to: real stock reports are far below them,
# a zip bomb is far above.
MAX_UNPACKED = 512 * 1024 * 1024
MAX_ZIP_ENTRIES = 2_000
MAX_RATIO = 250

# openpyxl parses XML through defusedxml when it is installed (no entity expansion,
# no external entities). Refuse to run without it rather than parse unsafely.
if not openpyxl.xml.DEFUSEDXML:  # pragma: no cover - guarded by the dependency list
    raise ImportError("stockmatch needs the defusedxml package to read Excel files safely")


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


def _check_zip(data: bytes, name: str) -> None:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InputError(f"{name}: not a readable Excel file ({exc})") from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise InputError(f"{name}: too many parts inside the workbook")
        total = 0
        for entry in entries:
            total += entry.file_size
            ratio = entry.file_size / max(entry.compress_size, 1)
            if entry.file_size > 1024 * 1024 and ratio > MAX_RATIO:
                raise InputError(f"{name}: the workbook unpacks suspiciously large")
        if total > MAX_UNPACKED:
            raise InputError(f"{name}: the workbook unpacks to more than 512 MB")


def _limited(rows: Iterable, name: str) -> list[list]:
    result = []
    cells = 0
    for row in rows:
        if len(result) >= MAX_ROWS:
            raise InputError(f"{name}: more than {MAX_ROWS:,} rows".replace(",", " "))
        row = list(row[:MAX_COLUMNS])
        cells += len(row)  # padding counts too: it is what costs memory and time
        if cells > MAX_CELLS:
            raise InputError(f"{name}: more than {MAX_CELLS:,} cells".replace(",", " "))
        result.append(row)
    return result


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
        _check_zip(data, path.name)
        try:
            # keep_vba=False: macros in .xlsm are never loaded, let alone run.
            workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True,
                                     keep_vba=False, keep_links=False)
        except Exception as exc:  # openpyxl raises many types for broken files
            raise InputError(f"{path.name}: not a readable Excel file ({exc})") from exc
        try:
            # Reports usually sit on the first non-empty sheet.
            for sheet in workbook.worksheets:
                # The <dimension> tag is written by whoever made the file. Ignore it, or a
                # 5 KB file that claims A1:XFD1048576 is padded into billions of empty cells.
                sheet.reset_dimensions()
                rows = _limited(sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS),
                                path.name)
                if any(any(cell not in (None, "") for cell in row) for row in rows):
                    return rows
        except InputError:
            raise
        except Exception as exc:
            raise InputError(f"{path.name}: not a readable Excel file ({exc})") from exc
        finally:
            workbook.close()
        raise InputError(f"{path.name}: the workbook has no data")

    if suffix == ".xls":
        raise InputError(f"{path.name}: old .xls format; save the report as .xlsx or .csv")

    text = _decode(data)
    delimiter = _sniff_delimiter(text[:20000])
    try:
        return _limited(csv.reader(io.StringIO(text), delimiter=delimiter), path.name)
    except csv.Error as exc:
        raise InputError(f"{path.name}: broken CSV ({exc})") from exc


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
