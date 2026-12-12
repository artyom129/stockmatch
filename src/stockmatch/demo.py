"""Demo data with a known answer.

Writes four files in the formats people actually get (a grouped 1C report in
Excel, an Ozon FBO CSV, a Wildberries Excel export and a count sheet in
Windows-1251) plus ``expected.json`` with the status every product must get.
"""

from __future__ import annotations

import csv
import json
import random
from pathlib import Path

from openpyxl import Workbook

from .models import Source, Status

MAIN, OZON_WH, WB_WH = "Основной склад", "Склад Ozon FBO", "Склад Wildberries"

ITEMS = [
    ("Кружка керамическая", "KR", ["350 мл", "450 мл"], ["белая", "черная", "мятная"]),
    ("Футболка хлопковая оверсайз", "TS", ["S", "M", "L", "XL"], ["черная", "белая", "серая"]),
    ("Худи с капюшоном", "HD", ["M", "L", "XL"], ["графит", "песочный", "оливковый"]),
    ("Термос стальной", "TH", ["500 мл", "750 мл", "1 л"], ["серебро", "черный"]),
    ("Рюкзак городской", "BP", ["20 л", "25 л"], ["черный", "синий", "хаки"]),
    ("Коврик для йоги", "YM", ["4 мм", "6 мм", "8 мм"], ["фиолетовый", "серый", "зеленый"]),
    ("Набор контейнеров", "FC", ["3 шт", "5 шт"], ["прозрачный", "голубой"]),
    ("Сковорода антипригарная", "PN", ["24 см", "26 см", "28 см"], ["черная"]),
    ("Плед флисовый", "PL", ["130x170", "150x200"], ["бежевый", "серый", "бордо"]),
    ("Бутылка для воды", "WB", ["600 мл", "1 л"], ["розовая", "черная", "прозрачная"]),
    ("Носки спортивные", "SK", ["36-38", "39-41", "42-44"], ["белые", "черные"]),
    ("Чехол для телефона", "CS", ["iPhone 15", "iPhone 16", "Galaxy S25"], ["прозрачный",
                                                                             "черный"]),
    ("Настольная лампа", "LM", ["LED 8 Вт", "LED 12 Вт"], ["белая", "черная"]),
    ("Полотенце махровое", "TW", ["50x90", "70x140"], ["белое", "серое", "голубое"]),
    ("Органайзер для ящика", "OR", ["малый", "большой"], ["белый", "серый"]),
    ("Зонт складной", "UM", ["автомат", "механика"], ["черный", "клетка", "синий"]),
]

# Cyrillic look-alikes that sometimes end up in 1C articles.
TO_CYRILLIC = str.maketrans({"A": "А", "B": "В", "C": "С", "E": "Е", "K": "К", "M": "М",
                             "H": "Н", "O": "О", "P": "Р", "T": "Т", "X": "Х"})


def _ean13(rng: random.Random, prefix: str) -> str:
    body = prefix + "".join(rng.choice("0123456789") for _ in range(12 - len(prefix)))
    total = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(body))
    return body + str((10 - total % 10) % 10)


def _catalog(rng: random.Random, size: int) -> list[dict]:
    products, seen = [], set()
    while len(products) < size:
        title, code, sizes, colors = rng.choice(ITEMS)
        size_label, color = rng.choice(sizes), rng.choice(colors)
        series = rng.randint(1, 999)
        sku = f"{code}-{series:03d}-{len(products) % 97:02d}"
        if sku in seen:
            continue
        seen.add(sku)
        products.append({
            "sku": sku,
            "name": f"{title} {size_label} {color} {series:03d}",
            # About one in ten codes starts with 0: Excel will eat that zero.
            "barcode": _ean13(rng, "0" if rng.random() < 0.1 else "460"),
            "cost": round(rng.uniform(80, 3500), 2),
        })
    return products


def generate(out_dir: Path | str, seed: int = 7, size: int = 1500,
             week: int = 0) -> dict[str, Path]:
    """Demo files with a known answer.

    ``week`` > 0 keeps the same catalog and draws new quantities, and a few
    "leaky" products (every 47th) come up short on the shelf every week: a run
    history for the panel's trend view. The known answer is checked for week 0.
    """
    rng = random.Random(seed)  # noqa: S311 - demo data, seeded on purpose
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    catalog = _catalog(rng, size)
    if week:
        rng = random.Random(f"{seed}-week-{week}")  # noqa: S311
    expected: dict[str, dict[str, str]] = {s.value: {} for s in (Source.COUNT, Source.OZON,
                                                                   Source.WB)}

    onec = {MAIN: [], OZON_WH: [], WB_WH: []}
    ozon_rows, wb_rows, count_rows = [], [], []

    for index, item in enumerate(catalog):
        # 1C article: a few are typed with Cyrillic look-alike letters.
        onec_sku = item["sku"].translate(TO_CYRILLIC) if index % 33 == 0 else item["sku"]
        main_qty = rng.randint(0, 120)
        ozon_qty = rng.randint(0, 60) if index % 3 != 2 else 0
        wb_qty = rng.randint(0, 60) if index % 4 != 3 else 0

        # --- main warehouse vs physical count ---
        if main_qty:
            onec[MAIN].append((item, onec_sku, main_qty))
            roll = rng.random()
            counted = main_qty
            if week and index % 47 == 5 and main_qty > 1:
                roll = 0.0  # the same shelf leaks every week
            if roll < 0.05:
                counted = main_qty - rng.randint(1, min(main_qty, 5))
                expected["count"][item["sku"]] = Status.SHORTAGE.value
            elif roll < 0.08:
                counted = main_qty + rng.randint(1, 4)
                expected["count"][item["sku"]] = Status.SURPLUS.value
            elif roll < 0.095:
                counted = None  # nobody counted the shelf
                expected["count"][item["sku"]] = Status.MISSING_IN_CHANNEL.value
            else:
                expected["count"][item["sku"]] = Status.MATCH.value
            if counted is not None:
                count_rows.append((item, counted))

        # --- Ozon (article only, no barcode; split over two FBO warehouses) ---
        if ozon_qty:
            onec[OZON_WH].append((item, onec_sku, ozon_qty))
            roll = rng.random()
            actual = ozon_qty
            offer = item["sku"].lower()  # Ozon offer_id typed in lower case
            listed = item
            status = Status.MATCH
            if roll < 0.04:
                actual = max(ozon_qty - rng.randint(1, 3), 0)
                status = Status.SHORTAGE
            elif roll < 0.06:
                actual = ozon_qty + rng.randint(1, 3)
                status = Status.SURPLUS
            elif roll < 0.075:
                actual = None
                status = Status.MISSING_IN_CHANNEL
            elif roll < 0.085:
                # The seller re-listed the product under a new offer and a reworded
                # card title, so only a similar name is left to go on.
                offer = f"NEW-{index:05d}"
                title, *rest = item["name"].split(" ", 1)
                listed = {**item, "name": f"{title} {rng.choice(['DemoHome', 'новинка'])} "
                                          f"{rest[0] if rest else ''}".strip()}
                status = Status.REVIEW
            if actual is not None:
                reserved = rng.randint(0, min(actual, 3))
                free = actual - reserved
                first = rng.randint(0, free)
                ozon_rows.append((offer, listed, "ХОРУГВИНО_РФЦ", first, reserved))
                if free - first:
                    ozon_rows.append((offer, listed, "ТВЕРЬ_РФЦ", free - first, 0))
            expected["ozon"][item["sku"]] = status.value

        # --- Wildberries (barcode as a number, vendor code with spaces) ---
        if wb_qty:
            onec[WB_WH].append((item, onec_sku, wb_qty))
            roll = rng.random()
            actual = wb_qty
            status = Status.MATCH
            vendor = item["sku"].replace("-", " ")
            if roll < 0.04:
                actual = max(wb_qty - rng.randint(1, 4), 0)
                status = Status.SHORTAGE
            elif roll < 0.06:
                actual = wb_qty + rng.randint(1, 4)
                status = Status.SURPLUS
            elif roll < 0.07:
                vendor = ""  # vendor code lost: barcode must do the job
            if actual is not None:
                in_transit = rng.randint(0, min(actual, 2))
                wb_rows.append((vendor, item, "Коледино", actual - in_transit, in_transit))
            expected["wb"][item["sku"]] = status.value

    # Products that sit on marketplaces but were never entered in 1C.
    strangers = _catalog(random.Random(seed + 1), 12)  # noqa: S311
    for number, item in enumerate(strangers):
        sku = f"ZZ-{number:03d}"
        item = {**item, "sku": sku, "name": f"Новинка без карточки 1С {number:03d} XYZ"}
        if number % 2:
            ozon_rows.append((sku.lower(), item, "ТВЕРЬ_РФЦ", rng.randint(1, 20), 0))
            expected["ozon"][sku] = Status.NOT_IN_ONEC.value
        else:
            wb_rows.append((sku, item, "Электросталь", rng.randint(1, 20), 0))
            expected["wb"][sku] = Status.NOT_IN_ONEC.value

    paths = {
        "onec": _write_onec(out / "1c_stock.xlsx", onec),
        "ozon": _write_ozon(out / "ozon_fbo_stock.csv", ozon_rows),
        "wb": _write_wb(out / "wb_stock.xlsx", wb_rows),
        "count": _write_count(out / "count_main.csv", count_rows),
    }
    expected_path = out / "expected.json"
    expected_path.write_text(json.dumps(expected, ensure_ascii=False, indent=1), encoding="utf-8")
    paths["expected"] = expected_path
    return paths


def _write_onec(path: Path, onec: dict[str, list]) -> Path:
    """Looks like "Остатки товаров" saved from 1C: title, filters, grouped by warehouse."""
    book = Workbook()
    sheet = book.active
    sheet.title = "TDSheet"
    sheet.append(["Остатки товаров"])
    sheet.append(["Параметры:", "Период: 11.12.2026"])
    sheet.append(["Отбор:", "Организация Равно \"ИП Демо\""])
    sheet.append([])
    sheet.append(["Склад, Номенклатура", "Артикул", "Штрихкод", "Ед. изм.", "Себестоимость",
                  "Конечный остаток"])
    sheet.append([None, None, None, None, None, "Количество"])
    grand = 0
    for warehouse, rows in onec.items():
        total = sum(qty for _, _, qty in rows)
        grand += total
        sheet.append([warehouse, None, None, None, None, total])
        for item, sku, qty in rows:
            # Barcodes in 1C reports come out as text, so the zero survives here.
            sheet.append([item["name"], sku, item["barcode"], "шт", item["cost"], qty])
    sheet.append(["Итого", None, None, None, None, grand])
    book.save(path)
    return path


def _write_ozon(path: Path, rows: list) -> Path:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["Артикул", "SKU", "Название товара", "Склад",
                         "Доступно к продаже", "Зарезервировано"])
        for offer, item, warehouse, free, reserved in rows:
            ozon_id = int(item["barcode"][-9:]) + 100_000_000
            writer.writerow([offer, ozon_id, item["name"], warehouse, free, reserved])
    return path


def _write_wb(path: Path, rows: list) -> Path:
    book = Workbook()
    sheet = book.active
    sheet.title = "Остатки"
    sheet.append(["Бренд", "Предмет", "Артикул продавца", "Артикул WB", "Баркод", "Склад",
                  "Количество", "В пути к клиенту", "В пути от клиента"])
    for vendor, item, warehouse, qty, in_transit in rows:
        sheet.append(["DemoBrand", item["name"].split()[0], vendor,
                      int(item["barcode"][-8:]) + 200_000_000,
                      int(item["barcode"]),  # number: a leading zero is lost
                      warehouse, qty, in_transit, 0])
    book.save(path)
    return path


def _write_count(path: Path, rows: list) -> Path:
    with path.open("w", newline="", encoding="cp1251") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["Штрихкод", "Наименование", "Факт"])
        for item, counted in rows:
            writer.writerow([item["barcode"], item["name"], counted])
    return path
