"""Readers for each stock source. Every reader returns normalised StockRow lists."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from .models import Source, StockRow
from .normalize import barcode_key, clean_text, parse_number, sku_key
from .tables import InputError, cell, find_header, header_text, read_rows

ZERO = Decimal(0)

ALIASES: dict[Source, dict[str, list[str]]] = {
    Source.ONEC: {
        "name": ["номенклатура", "склад, номенклатура", "номенклатура, характеристика",
                 "товар", "наименование", "name", "товары"],
        "sku": ["артикул", "sku", "код", "article"],
        "barcode": ["штрихкод", "штрих-код", "штрихкоды", "barcode", "ean"],
        "warehouse": ["склад", "место хранения", "warehouse"],
        "qty": ["конечный остаток", "количество", "остаток", "количество (в ед. хранения)",
                "в наличии", "qty", "quantity", "кол-во"],
        "cost": ["себестоимость", "цена", "закупочная цена", "cost", "price", "учетная цена"],
        "unit": ["ед. изм.", "единица", "ед.", "unit", "единица измерения"],
    },
    Source.OZON: {
        "sku": ["артикул", "артикул продавца", "offer_id", "offer id"],
        "ozon_sku": ["sku", "ozon sku", "ozon id", "fbo ozon sku id"],
        "barcode": ["штрихкод", "barcode"],
        "name": ["название товара", "наименование товара", "товар", "name"],
        "warehouse": ["склад", "название склада", "warehouse", "warehouse_name"],
        "qty": ["доступно к продаже", "доступный к продаже товар", "доступно",
                "free_to_sell_amount", "в наличии", "present"],
        "reserved": ["зарезервировано", "резерв", "reserved", "reserved_amount"],
    },
    Source.WB: {
        "sku": ["артикул продавца", "артикул поставщика", "supplierarticle", "vendorcode"],
        "wb_sku": ["артикул wb", "nmid", "код номенклатуры"],
        "barcode": ["баркод", "штрихкод", "barcode"],
        "name": ["наименование", "предмет", "название", "subject"],
        "warehouse": ["склад", "warehousename", "название склада"],
        "qty": ["количество", "доступно для продажи", "остаток", "quantity", "в наличии"],
        "in_transit": ["в пути к клиенту", "inwaytoclient"],
        "returning": ["в пути от клиента", "inwayfromclient"],
    },
    Source.COUNT: {
        "sku": ["артикул", "sku", "article"],
        "barcode": ["штрихкод", "barcode", "ean", "баркод"],
        "name": ["наименование", "товар", "номенклатура", "name"],
        "warehouse": ["склад", "location", "warehouse", "место"],
        "qty": ["факт", "фактическое количество", "количество", "посчитано", "counted", "qty"],
    },
}

REQUIRED: dict[Source, list[str]] = {
    Source.ONEC: ["name", "qty"],
    Source.OZON: ["qty"],
    Source.WB: ["qty"],
    Source.COUNT: ["qty"],
}

# Headers that only one source uses; they decide the format of an unknown file.
SIGNATURES: dict[Source, list[str]] = {
    Source.ONEC: ["номенклатура", "конечный остаток", "ед. изм.", "себестоимость"],
    Source.OZON: ["доступно к продаже", "доступный к продаже товар", "зарезервировано",
                  "ozon sku", "offer_id", "free_to_sell_amount", "fbo ozon sku id"],
    Source.WB: ["баркод", "артикул wb", "nmid", "в пути к клиенту", "supplierarticle",
                "артикул поставщика"],
    Source.COUNT: ["факт", "фактическое количество", "посчитано", "counted"],
}

_TOTAL_WORDS = ("итого", "всего", "total")


def detect_source(rows: Sequence[Sequence]) -> Source | None:
    scores = dict.fromkeys(SIGNATURES, 0)
    for row in rows[:40]:
        texts = {header_text(c) for c in row}
        for source, words in SIGNATURES.items():
            scores[source] += sum(1 for word in words if word in texts)
    best = max(scores, key=lambda s: scores[s])
    return best if scores[best] else None


def _qty(value, field_name: str, line: int, path: str) -> Decimal:
    try:
        number = parse_number(value)
    except ValueError as exc:
        raise InputError(f"{path}, line {line}: {field_name} is not a number ({value!r})") from exc
    return number if number is not None else ZERO


def read_source(path: Path | str, source: Source, data: bytes | None = None) -> list[StockRow]:
    rows = read_rows(path, data)
    name = Path(path).name
    detected = detect_source(rows)
    if detected is not None and detected != source and source is not Source.COUNT:
        raise InputError(
            f"{name}: looks like a {detected.label} file, not {source.label}. "
            "Check that the file went into the right slot."
        )
    try:
        start, columns = find_header(rows, ALIASES[source], REQUIRED[source])
    except InputError as exc:
        raise InputError(f"{name}: {exc}") from exc
    if source is Source.ONEC:
        return _read_onec(rows, start, columns, name)
    return _read_channel(rows, start, columns, name, source)


def _is_total(text: str) -> bool:
    lowered = text.lower()
    return any(lowered.startswith(word) for word in _TOTAL_WORDS)


def _read_onec(rows, start, columns, name) -> list[StockRow]:
    """1C report. Without a warehouse column the report is grouped by warehouse:
    a row with a name but no article/barcode is the group heading."""
    result: list[StockRow] = []
    has_warehouse = "warehouse" in columns
    has_ids = "sku" in columns or "barcode" in columns
    group = ""
    for offset, row in enumerate(rows[start:]):
        line = start + offset + 1
        title = clean_text(cell(row, columns, "name"))
        if not title or _is_total(title):
            continue
        sku = clean_text(cell(row, columns, "sku"))
        barcode = barcode_key(cell(row, columns, "barcode"))
        if not has_warehouse and has_ids and not sku and not barcode:
            group = title
            continue
        warehouse = clean_text(cell(row, columns, "warehouse")) if has_warehouse else group
        cost_value = cell(row, columns, "cost")
        try:
            cost = parse_number(cost_value)
        except ValueError:
            cost = None
        result.append(StockRow(
            source=Source.ONEC, sku=sku, sku_key=sku_key(sku), barcode=barcode,
            name=title, warehouse=warehouse or "(no warehouse)",
            qty=_qty(cell(row, columns, "qty"), "quantity", line, name),
            cost=cost, unit=clean_text(cell(row, columns, "unit")), line=line,
        ))
    if not result:
        raise InputError(f"{name}: no product rows found under the header")
    return result


def _read_channel(rows, start, columns, name, source: Source) -> list[StockRow]:
    result: list[StockRow] = []
    if not any(k in columns for k in ("sku", "barcode", "name")):
        raise InputError(f"{name}: no article, barcode or name column")
    for offset, row in enumerate(rows[start:]):
        line = start + offset + 1
        if not any(clean_text(c) for c in row):
            continue
        sku = clean_text(cell(row, columns, "sku"))
        barcode = barcode_key(cell(row, columns, "barcode"))
        title = clean_text(cell(row, columns, "name"))
        if _is_total(sku or title):
            continue
        if not (sku or barcode or title):
            continue
        result.append(StockRow(
            source=source, sku=sku, sku_key=sku_key(sku), barcode=barcode, name=title,
            warehouse=clean_text(cell(row, columns, "warehouse")),
            qty=_qty(cell(row, columns, "qty"), "quantity", line, name),
            reserved=_qty(cell(row, columns, "reserved"), "reserve", line, name),
            in_transit=_qty(cell(row, columns, "in_transit"), "in transit", line, name),
            line=line,
        ))
    if not result:
        raise InputError(f"{name}: no stock rows found under the header")
    return result
