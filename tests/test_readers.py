from decimal import Decimal

import pytest
from conftest import write_csv, write_xlsx

from stockmatch.models import Source
from stockmatch.readers import detect_source, read_source
from stockmatch.tables import InputError, find_header, read_rows


def test_onec_grouped_report_with_two_row_header(tmp):
    path = write_xlsx(tmp / "1c.xlsx", [
        ["Остатки товаров"],
        ["Параметры:", "Период: 11.12.2026"],
        [],
        ["Склад, Номенклатура", "Артикул", "Штрихкод", "Ед. изм.", "Себестоимость",
         "Конечный остаток"],
        [None, None, None, None, None, "Количество"],
        ["Основной склад", None, None, None, None, 15],
        ["Кружка 350 мл", "KR-1", "4600000000008", "шт", "120,50", 10],
        ["Термос 1 л", "TH-1", None, "шт", None, 5],
        ["Склад Ozon", None, None, None, None, 3],
        ["Кружка 350 мл", "KR-1", "4600000000008", "шт", "120,50", 3],
        ["Итого", None, None, None, None, 18],
    ])
    rows = read_source(path, Source.ONEC)
    assert [(r.sku, r.warehouse, r.qty) for r in rows] == [
        ("KR-1", "Основной склад", 10), ("TH-1", "Основной склад", 5), ("KR-1", "Склад Ozon", 3)]
    assert rows[0].cost == Decimal("120.50")
    assert rows[1].cost is None
    assert rows[0].line == 7


def test_onec_flat_report_with_warehouse_column(tmp):
    path = write_csv(tmp / "1c.csv", [
        "Номенклатура;Артикул;Склад;Количество;Себестоимость",
        "Кружка;KR-1;Основной;10;100",
        "Кружка;KR-1;Ozon;2;100",
        "Всего;;;12;",
    ])
    rows = read_source(path, Source.ONEC)
    assert [(r.warehouse, r.qty) for r in rows] == [("Основной", 10), ("Ozon", 2)]


def test_onec_export_from_processing_in_english_headers(tmp):
    path = write_csv(tmp / "export.csv", [
        "sku;barcode;name;warehouse;qty;unit;cost",
        "KR-1;4600000000008;Кружка;Основной склад;7;шт;99,90",
    ])
    (r,) = read_source(path, Source.ONEC)
    assert (r.sku_key, r.barcode, r.qty, r.cost) == ("KR1", "4600000000008", 7, Decimal("99.90"))


def test_onec_cp1251_csv(tmp):
    path = write_csv(tmp / "1c.csv", ["Номенклатура;Артикул;Склад;Остаток",
                                       "Плед;PL-1;Основной;4"], encoding="cp1251")
    (r,) = read_source(path, Source.ONEC)
    assert r.name == "Плед"


def test_ozon_reads_reserve(tmp):
    path = write_csv(tmp / "ozon.csv", [
        "Артикул;SKU;Название товара;Склад;Доступно к продаже;Зарезервировано",
        "kr-1;100;Кружка;ХОРУГВИНО;5;2",
        "Итого;;;;5;2",
    ])
    (r,) = read_source(path, Source.OZON)
    assert (r.sku_key, r.qty, r.reserved, r.warehouse) == ("KR1", 5, 2, "ХОРУГВИНО")


def test_wb_barcode_number_and_transit(tmp):
    path = write_xlsx(tmp / "wb.xlsx", [
        ["Бренд", "Предмет", "Артикул продавца", "Артикул WB", "Баркод", "Склад",
         "Количество", "В пути к клиенту", "В пути от клиента"],
        ["B", "Кружки", "KR 1", 123, 36000291452, "Коледино", 4, 1, 0],
    ])
    (r,) = read_source(path, Source.WB)
    assert (r.barcode, r.qty, r.in_transit) == ("0036000291452", 4, 1)


def test_count_comma_csv(tmp):
    path = write_csv(tmp / "count.csv", ["Штрихкод,Наименование,Факт", "4600000000008,Кружка,3"])
    (r,) = read_source(path, Source.COUNT)
    assert (r.barcode, r.qty) == ("4600000000008", 3)


def test_wrong_slot_is_reported(tmp):
    path = write_csv(tmp / "wb.csv", ["Артикул продавца;Баркод;Количество", "KR-1;1;1"])
    with pytest.raises(InputError, match="looks like a Wildberries file"):
        read_source(path, Source.OZON)


def test_bad_number_names_the_line(tmp):
    path = write_csv(tmp / "count.csv", ["Артикул;Факт", "KR-1;3", "KR-2;много"])
    with pytest.raises(InputError, match="line 3"):
        read_source(path, Source.COUNT)


def test_missing_columns(tmp):
    path = write_csv(tmp / "x.csv", ["a;b", "1;2"])
    with pytest.raises(InputError, match="could not find columns"):
        read_source(path, Source.ONEC)


def test_empty_and_missing_files(tmp):
    (tmp / "empty.csv").write_text("", encoding="utf-8")
    with pytest.raises(InputError, match="empty"):
        read_rows(tmp / "empty.csv")
    with pytest.raises(InputError, match="not found"):
        read_rows(tmp / "nope.csv")


def test_old_xls_and_broken_xlsx(tmp):
    (tmp / "old.xls").write_bytes(b"\xd0\xcf\x11\xe0 old")
    with pytest.raises(InputError, match=".xlsx"):
        read_rows(tmp / "old.xls")
    (tmp / "bad.xlsx").write_bytes(b"PK\x03\x04 not really a zip")
    with pytest.raises(InputError, match="not a readable Excel"):
        read_rows(tmp / "bad.xlsx")


def test_header_without_data_rows(tmp):
    path = write_csv(tmp / "ozon.csv", ["Артикул;Доступно к продаже"])
    with pytest.raises(InputError, match="no stock rows"):
        read_source(path, Source.OZON)


def test_detect_source():
    assert detect_source([["Номенклатура", "Конечный остаток"]]) is Source.ONEC
    assert detect_source([["Артикул", "Доступно к продаже"]]) is Source.OZON
    assert detect_source([["Баркод", "Количество"]]) is Source.WB
    assert detect_source([["Штрихкод", "Факт"]]) is Source.COUNT
    assert detect_source([["a", "b"]]) is None


def test_find_header_prefers_article_over_code():
    rows = [["Код", "Номенклатура", "Артикул", "Количество"], ["001", "Кружка", "KR-1", 1]]
    start, cols = find_header(rows, {"sku": ["артикул", "код"], "name": ["номенклатура"],
                                     "qty": ["количество"]}, ["name", "qty"])
    assert start == 1 and cols["sku"] == 2
