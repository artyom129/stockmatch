from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from stockmatch.models import Source, StockRow
from stockmatch.normalize import barcode_key, sku_key


def write_csv(path: Path, lines: list[str], encoding: str = "utf-8") -> Path:
    path.write_text("\n".join(lines) + "\n", encoding=encoding)
    return path


def write_xlsx(path: Path, rows: list[list]) -> Path:
    book = Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    book.save(path)
    return path


def row(source: Source, sku: str = "", qty=0, *, barcode: str = "", name: str = "",
        warehouse: str = "", cost=None, reserved=0, in_transit=0, line: int = 1) -> StockRow:
    return StockRow(
        source=source, sku=sku, sku_key=sku_key(sku), barcode=barcode_key(barcode),
        name=name or sku, warehouse=warehouse, qty=Decimal(str(qty)),
        reserved=Decimal(str(reserved)), in_transit=Decimal(str(in_transit)),
        cost=None if cost is None else Decimal(str(cost)), line=line)


def onec(sku, qty, warehouse="Основной склад", **kw) -> StockRow:
    return row(Source.ONEC, sku, qty, warehouse=warehouse, **kw)


@pytest.fixture
def tmp(tmp_path: Path) -> Path:
    return tmp_path
