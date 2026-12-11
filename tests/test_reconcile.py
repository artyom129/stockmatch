from decimal import Decimal

import pytest
from conftest import onec, row

from stockmatch.models import Source, Status
from stockmatch.reconcile import Options, reconcile
from stockmatch.tables import InputError

OZ = "Склад Ozon"


def statuses(result, channel=None):
    return {(ln.channel_sku or ln.sku if ln.status is Status.NOT_IN_ONEC else ln.sku): ln.status
            for ln in result.lines if channel is None or ln.channel is channel}


def test_count_statuses_and_amounts():
    base = [onec("A-1", 10, cost=100), onec("B-1", 5, cost=50), onec("C-1", 3, cost=10),
            onec("D-1", 4)]
    count = [row(Source.COUNT, "a1", 10), row(Source.COUNT, "B-1", 3),
             row(Source.COUNT, "D 1", 6), row(Source.COUNT, "X-9", 2)]
    result = reconcile(base, {Source.COUNT: count})
    got = statuses(result)
    assert got == {"A-1": Status.MATCH, "B-1": Status.SHORTAGE, "C-1": Status.MISSING_IN_CHANNEL,
                   "D-1": Status.SURPLUS, "X-9": Status.NOT_IN_ONEC}
    b = next(ln for ln in result.lines if ln.sku == "B-1")
    assert (b.diff, b.amount) == (-2, Decimal("-100.00"))
    d = next(ln for ln in result.lines if ln.sku == "D-1")
    assert d.amount is None


def test_zero_stock_product_without_row_is_ignored():
    result = reconcile([onec("A-1", 0), onec("B-1", 1)], {Source.COUNT: [row(Source.COUNT,
                                                                             "B-1", 1)]})
    assert [ln.sku for ln in result.lines] == ["B-1"]


def test_marketplace_warehouses_found_by_name_and_rows_summed():
    base = [onec("A-1", 5, warehouse=OZ), onec("A-1", 50), onec("B-1", 2, warehouse="WB склад")]
    ozon = [row(Source.OZON, "a-1", 2, reserved=1, warehouse="ТВЕРЬ"),
            row(Source.OZON, "A-1", 2, warehouse="ХОРУГВИНО")]
    wb = [row(Source.WB, "B-1", 1, in_transit=1)]
    result = reconcile(base, {Source.OZON: ozon, Source.WB: wb})
    assert result.warehouse_map == {Source.OZON: [OZ], Source.WB: ["WB склад"]}
    assert statuses(result) == {"A-1": Status.MATCH, "B-1": Status.MATCH}


def test_reserved_and_transit_can_be_excluded():
    base = [onec("A-1", 5, warehouse=OZ), onec("B-1", 2, warehouse="Wildberries")]
    opts = Options(include_reserved=False, include_in_transit=False)
    result = reconcile(base, {Source.OZON: [row(Source.OZON, "A-1", 3, reserved=2)],
                              Source.WB: [row(Source.WB, "B-1", 1, in_transit=1)]}, opts)
    assert statuses(result) == {"A-1": Status.SHORTAGE, "B-1": Status.SHORTAGE}


def test_wb_hint_needs_whole_word():
    base = [onec("A-1", 1, warehouse="Склад WB"), onec("B-1", 1, warehouse="Webshop")]
    result = reconcile(base, {Source.WB: [row(Source.WB, "A-1", 1)]})
    assert result.warehouse_map[Source.WB] == ["Склад WB"]


def test_unknown_marketplace_warehouse_asks_for_map():
    with pytest.raises(InputError, match="--map ozon"):
        reconcile([onec("A-1", 1)], {Source.OZON: [row(Source.OZON, "A-1", 1)]})


def test_explicit_map_and_unknown_name():
    base = [onec("A-1", 3, warehouse="Маркетплейс 1")]
    opts = Options(warehouse_map={Source.OZON: ["маркетплейс 1"]})
    result = reconcile(base, {Source.OZON: [row(Source.OZON, "A-1", 3)]}, opts)
    assert result.warehouse_map[Source.OZON] == ["Маркетплейс 1"]
    with pytest.raises(InputError, match="no warehouse named 'Нет'"):
        reconcile(base, {Source.OZON: [row(Source.OZON, "A-1", 3)]},
                  Options(warehouse_map={Source.OZON: ["Нет"]}))


def test_count_warehouse_must_be_clear():
    base = [onec("A-1", 1, warehouse="Склад 1"), onec("A-1", 1, warehouse="Склад 2")]
    with pytest.raises(InputError, match="--map count"):
        reconcile(base, {Source.COUNT: [row(Source.COUNT, "A-1", 1)]})


def test_count_skips_marketplace_warehouses_without_their_file():
    base = [onec("A-1", 5), onec("A-1", 2, warehouse=OZ)]
    result = reconcile(base, {Source.COUNT: [row(Source.COUNT, "A-1", 5)]})
    assert result.warehouse_map[Source.COUNT] == ["Основной склад"]
    assert statuses(result) == {"A-1": Status.MATCH}


def test_count_per_warehouse_when_file_names_them():
    base = [onec("A-1", 5, warehouse="Склад 1"), onec("A-1", 7, warehouse="Склад 2"),
            onec("B-1", 2, warehouse="Склад 2")]
    count = [row(Source.COUNT, "A-1", 5, warehouse="склад 1"),
             row(Source.COUNT, "A-1", 6, warehouse="Склад 2")]
    result = reconcile(base, {Source.COUNT: count})
    got = {(ln.sku, ln.onec_warehouse): ln.status for ln in result.lines}
    assert got == {("A-1", "Склад 1"): Status.MATCH, ("A-1", "Склад 2"): Status.SHORTAGE,
                   ("B-1", "Склад 2"): Status.MISSING_IN_CHANNEL}


def test_tolerance_units_and_percent():
    base = [onec("A-1", 100), onec("B-1", 10)]
    count = [row(Source.COUNT, "A-1", 98), row(Source.COUNT, "B-1", 8)]
    assert statuses(reconcile(base, {Source.COUNT: count}, Options(tolerance_units=Decimal(2)))) \
        == {"A-1": Status.MATCH, "B-1": Status.MATCH}
    got = statuses(reconcile(base, {Source.COUNT: count}, Options(tolerance_pct=Decimal(5))))
    assert got == {"A-1": Status.MATCH, "B-1": Status.SHORTAGE}


def test_barcode_match_when_article_missing():
    base = [onec("A-1", 4, barcode="4600000000008")]
    result = reconcile(base, {Source.COUNT: [row(Source.COUNT, "", 4, barcode="4600000000008")]})
    (line,) = result.lines
    assert (line.status, line.method) == (Status.MATCH, "barcode")


def test_fuzzy_name_goes_to_review_one_to_one():
    base = [onec("A-1", 5, warehouse=OZ, name="Кружка керамическая 350 мл белая"),
            onec("A-2", 5, warehouse=OZ, name="Кружка керамическая 450 мл белая")]
    ozon = [row(Source.OZON, "NEW-1", 3, name="Кружка керамическая 350 мл белая",
                warehouse="ТВЕРЬ"),
            row(Source.OZON, "NEW-1", 2, name="Кружка керамическая 350 мл белая",
                warehouse="ХОРУГВИНО")]
    result = reconcile(base, {Source.OZON: ozon})
    review = result.by_status(Status.REVIEW)
    assert len(review) == 1
    assert (review[0].sku, review[0].channel_qty, review[0].score) == ("A-1", 5, 1.0)
    # A-2 is not claimed by the second warehouse row; it is reported as missing.
    assert statuses(result)["A-2"] is Status.MISSING_IN_CHANNEL


def test_fuzzy_never_takes_exactly_matched_product():
    base = [onec("A-1", 5, warehouse=OZ, name="Термос стальной 1 л")]
    ozon = [row(Source.OZON, "A-1", 5, name="Термос стальной 1 л"),
            row(Source.OZON, "OTHER", 1, name="Термос стальной 1 л")]
    result = reconcile(base, {Source.OZON: ozon})
    assert statuses(result) == {"A-1": Status.MATCH, "OTHER": Status.NOT_IN_ONEC}


def test_aliases_win():
    base = [onec("A-1", 2)]
    opts = Options(aliases={("count", "OLD7"): "A1"})
    result = reconcile(base, {Source.COUNT: [row(Source.COUNT, "old-7", 2)]}, opts)
    (line,) = result.lines
    assert (line.status, line.method) == (Status.MATCH, "alias")


def test_duplicate_barcode_in_1c_is_not_used_and_warned():
    base = [onec("A-1", 1, barcode="4600000000008"), onec("B-1", 1, barcode="4600000000008")]
    result = reconcile(base, {Source.COUNT: [row(Source.COUNT, "", 1, barcode="4600000000008",
                                                 name="zzz")]})
    assert any("belongs to two 1C products" in w for w in result.warnings)
    assert Status.NOT_IN_ONEC in {ln.status for ln in result.lines}


def test_article_and_barcode_disagree_warning():
    base = [onec("A-1", 1, barcode="4600000000008", name="Кружка"),
            onec("B-1", 1, barcode="4006381333931", name="Термос")]
    result = reconcile(base, {Source.COUNT: [row(Source.COUNT, "A-1", 1,
                                                 barcode="4006381333931")]})
    assert any("the article was used" in w for w in result.warnings)


def test_requires_inputs():
    with pytest.raises(InputError, match="no stock rows"):
        reconcile([], {Source.COUNT: [row(Source.COUNT, "A", 1)]})
    with pytest.raises(InputError, match="at least one file"):
        reconcile([onec("A-1", 1)], {Source.COUNT: []})


def test_cyrillic_article_in_1c_matches_latin_channel():
    base = [onec("ТС-200", 4, warehouse=OZ)]  # "ТС-200" with Cyrillic letters
    result = reconcile(base, {Source.OZON: [row(Source.OZON, "tc-200", 4)]})
    assert statuses(result) == {"ТС-200": Status.MATCH}
