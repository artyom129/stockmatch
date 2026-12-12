"""Summaries and output files: Excel workbook, CSV, JSON and the 1C correction file."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import Line, Result, Source, Status

ZERO = Decimal(0)
DIFF_STATUSES = (Status.SHORTAGE, Status.SURPLUS, Status.MISSING_IN_CHANNEL)


@dataclass
class ChannelSummary:
    channel: Source
    warehouses: list[str]
    rows: int
    counts: dict[Status, int] = field(default_factory=dict)
    units_short: Decimal = ZERO
    units_over: Decimal = ZERO
    units_missing: Decimal = ZERO
    amount_short: Decimal = ZERO
    amount_over: Decimal = ZERO
    # Rows that 1C has but the channel file does not list at all. Kept apart from
    # shortages: an uncounted shelf is not the same news as a counted gap.
    amount_missing: Decimal = ZERO
    missing_cost: int = 0

    @property
    def checked(self) -> int:
        return sum(self.counts.values())

    @property
    def net_amount(self) -> Decimal:
        return self.amount_over - self.amount_short - self.amount_missing


def summarize(result: Result) -> list[ChannelSummary]:
    summaries: dict[Source, ChannelSummary] = {}
    for source, warehouses in result.warehouse_map.items():
        summaries[source] = ChannelSummary(
            source, warehouses, result.sources.get(source, 0), dict.fromkeys(Status, 0))
    for line in result.lines:
        summary = summaries[line.channel]
        summary.counts[line.status] += 1
        if line.status not in DIFF_STATUSES:
            continue
        diff = line.diff
        amount = line.amount
        if amount is None:
            summary.missing_cost += 1
        if line.status is Status.MISSING_IN_CHANNEL:
            summary.units_missing += -diff
            summary.amount_missing += -(amount or ZERO)
        elif diff < 0:
            summary.units_short += -diff
            summary.amount_short += -(amount or ZERO)
        else:
            summary.units_over += diff
            summary.amount_over += amount or ZERO
    order = [Source.COUNT, Source.OZON, Source.WB]
    return [summaries[s] for s in order if s in summaries]


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def _safe(value):
    """Stop spreadsheet apps from running cell text as a formula (CSV/DDE injection).

    Text from marketplace files ends up in Excel and in 1C, so a product called
    "=HYPERLINK(...)" or " =cmd|..." is written with a leading apostrophe.
    """
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        if value.lstrip(" ")[:1] in _FORMULA_START:
            return "'" + value
    return value


def _num(value: Decimal | None):
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


LINE_HEADERS = ["Channel", "Status", "Article", "Barcode", "Product", "1C warehouse",
                "1C qty", "Channel qty", "Difference", "Cost", "Amount", "Matched by",
                "Name score", "Channel article", "Channel name", "Source lines"]


def line_values(line: Line) -> list:
    return [
        line.channel.label, line.status.label, line.sku, line.barcode, line.name,
        line.onec_warehouse, _num(line.onec_qty), _num(line.channel_qty), _num(line.diff),
        _num(line.cost), _num(line.amount), line.method,
        line.score if line.method == "name" else None, line.channel_sku, line.channel_name,
        ", ".join(str(n) for n in line.channel_lines),
    ]


HEADER_FILL = PatternFill("solid", fgColor="1F2A2E")
STATUS_FILL = {
    Status.SHORTAGE: "F6D5CF", Status.SURPLUS: "D7E8D2", Status.MISSING_IN_CHANNEL: "F3E1C4",
    Status.NOT_IN_ONEC: "E3DDF0", Status.REVIEW: "F7EEB9",
}


def _sheet(workbook: Workbook, title: str, headers: list[str], rows: list[list],
           status_col: int | None = None, statuses: list[Status] | None = None):
    sheet = workbook.create_sheet(title)
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(vertical="center")
    for index, row in enumerate(rows):
        sheet.append([_safe(v) for v in row])
        if statuses is not None and status_col is not None:
            color = STATUS_FILL.get(statuses[index])
            if color:
                sheet.cell(row=index + 2, column=status_col).fill = PatternFill("solid",
                                                                              fgColor=color)
    sheet.freeze_panes = "A2"
    if rows:
        sheet.auto_filter.ref = sheet.dimensions
    for col in range(1, len(headers) + 1):
        width = max(len(str(sheet.cell(row=r, column=col).value or ""))
                    for r in range(1, min(sheet.max_row, 300) + 1))
        sheet.column_dimensions[get_column_letter(col)].width = min(max(width + 2, 9), 48)
    return sheet


def write_excel(result: Result, path):
    """Write the workbook to a path (returned) or to a binary file object."""
    if not hasattr(path, "write"):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "Summary"
    summary_sheet.append(["stockmatch report"])
    summary_sheet["A1"].font = Font(size=14, bold=True)
    summary_sheet.append([])
    headers = ["Channel", "1C warehouses", "Rows read", "Checked", *[s.label for s in Status],
               "Units short", "Units over", "Units missing", "Shortage amount", "Surplus amount",
               "Missing amount", "Net amount", "Lines without cost"]
    summary_sheet.append(headers)
    for cell in summary_sheet[3]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
    for item in summarize(result):
        summary_sheet.append([
            item.channel.label, _safe(", ".join(item.warehouses)), item.rows, item.checked,
            *[item.counts[s] for s in Status], _num(item.units_short), _num(item.units_over),
            _num(item.units_missing), _num(item.amount_short), _num(item.amount_over),
            _num(item.amount_missing), _num(item.net_amount), item.missing_cost])
    if result.warnings:
        summary_sheet.append([])
        summary_sheet.append(["Warnings"])
        for warning in result.warnings:
            summary_sheet.append([_safe(warning)])
    for col in range(1, len(headers) + 1):
        summary_sheet.column_dimensions[get_column_letter(col)].width = 16

    def section(title: str, lines: list[Line]):
        _sheet(workbook, title, LINE_HEADERS, [line_values(ln) for ln in lines],
               status_col=2, statuses=[ln.status for ln in lines])

    section("Differences", result.by_status(*DIFF_STATUSES))
    section("Needs review", result.by_status(Status.REVIEW))
    section("Not in 1C", result.by_status(Status.NOT_IN_ONEC))
    section("All lines", result.lines)
    workbook.save(path)
    return path


def write_csv(result: Result, path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(LINE_HEADERS)
        for line in result.lines:
            writer.writerow([_safe(v) if v is not None else "" for v in line_values(line)])
    return path


def to_json(result: Result) -> dict:
    return {
        "summary": [
            {
                "channel": s.channel.value, "warehouses": s.warehouses, "rows": s.rows,
                "counts": {status.value: n for status, n in s.counts.items()},
                "units_short": str(s.units_short), "units_over": str(s.units_over),
                "units_missing": str(s.units_missing),
                "amount_short": str(s.amount_short), "amount_over": str(s.amount_over),
                "amount_missing": str(s.amount_missing),
                "net_amount": str(s.net_amount), "lines_without_cost": s.missing_cost,
            }
            for s in summarize(result)
        ],
        "warnings": result.warnings,
        "lines": [
            {
                "channel": ln.channel.value, "status": ln.status.value,
                "product_key": ln.product_key, "sku": ln.sku,
                "barcode": ln.barcode, "name": ln.name, "onec_warehouse": ln.onec_warehouse,
                "onec_qty": str(ln.onec_qty), "channel_qty": str(ln.channel_qty),
                "diff": str(ln.diff), "cost": None if ln.cost is None else str(ln.cost),
                "amount": None if ln.amount is None else str(ln.amount),
                "method": ln.method, "score": ln.score, "channel_sku": ln.channel_sku,
                "channel_name": ln.channel_name, "source_lines": ln.channel_lines,
            }
            for ln in result.lines
        ],
    }


def write_json(result: Result, path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_json(result), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


CORRECTION_HEADERS = ["Склад", "Артикул", "Штрихкод", "Номенклатура", "Количество учет",
                      "Количество факт", "Отклонение", "Цена", "Сумма отклонения"]


def correction_rows(result: Result) -> list[list]:
    """Rows for a 1C "Пересчёт товаров" document: physical count differences only."""
    rows = []
    for line in result.lines:
        if line.channel is not Source.COUNT or line.status not in DIFF_STATUSES:
            continue
        rows.append([
            line.onec_warehouse, line.sku, line.barcode, line.name, _fmt(line.onec_qty),
            _fmt(line.channel_qty), _fmt(line.diff), _fmt(line.cost), _fmt(line.amount)])
    return rows


def _fmt(value: Decimal | None) -> str:
    if value is None:
        return ""
    text = format(value.normalize(), "f") if value == value.to_integral_value() else f"{value:.2f}"
    return text.replace(".", ",")


def correction_csv(result: Result) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(CORRECTION_HEADERS)
    for row in correction_rows(result):
        # Only the text columns can carry a formula; numbers like "-3" must stay as they are.
        writer.writerow([_safe(v) if i < 4 else v for i, v in enumerate(row)])
    return buffer.getvalue()


def write_correction(result: Result, path: Path | str) -> Path:
    """CSV in Windows-1251 with ';' so 1C and Russian Excel open it without questions."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(correction_csv(result).encode("cp1251", errors="replace"))
    return path
