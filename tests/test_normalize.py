from decimal import Decimal

import pytest

from stockmatch.normalize import (
    barcode_key,
    clean_text,
    is_valid_ean,
    name_similarity,
    parse_number,
    sku_key,
    variant_tokens,
)


@pytest.mark.parametrize("raw, expected", [
    ("1 234,50", Decimal("1234.50")),
    ("1 234,5", Decimal("1234.5")),
    ("1,234.50", Decimal("1234.50")),
    ("1.234,50", Decimal("1234.50")),
    ("12", Decimal(12)),
    (12, Decimal(12)),
    (12.5, Decimal("12.5")),
    ("0,75", Decimal("0.75")),
    ("1,234,567", Decimal(1234567)),
    ("(15)", Decimal(-15)),
    ("-3", Decimal(-3)),
])
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


@pytest.mark.parametrize("raw", [None, "", " ", "-", "—"])
def test_parse_number_empty(raw):
    assert parse_number(raw) is None


@pytest.mark.parametrize("raw", ["abc", "12 шт", True])
def test_parse_number_rejects_text(raw):
    with pytest.raises(ValueError):
        parse_number(raw)


@pytest.mark.parametrize("raw", ["AB-100", "ab_100", " Ab 100 ", "AB/100", "AB.100"])
def test_sku_key_ignores_case_and_separators(raw):
    assert sku_key(raw) == "AB100"


def test_sku_key_maps_cyrillic_lookalikes():
    # "АВ-100" typed with Cyrillic А and В in 1C
    assert sku_key("АВ-100") == sku_key("AB-100") == "AB100"
    assert sku_key("ТС-12") == "TC12"


def test_sku_key_keeps_real_cyrillic():
    assert sku_key("ЖБ-1") == "ЖБ1"


def test_clean_text_whole_float():
    assert clean_text(42.0) == "42"
    assert clean_text("  a \n b ") == "a b"
    assert clean_text(None) == ""


@pytest.mark.parametrize("code", ["4600000000008", "4006381333931", "96385074", "036000291452"])
def test_valid_ean(code):
    assert is_valid_ean(code)


@pytest.mark.parametrize("code", ["4600000000009", "123", "abcdefghijklm", ""])
def test_invalid_ean(code):
    assert not is_valid_ean(code)


def test_barcode_restores_leading_zero_from_number():
    assert barcode_key(36000291452) == barcode_key("036000291452") == "0036000291452"
    assert barcode_key("0036000291452") == "0036000291452"


def test_barcode_from_float_and_scientific_text():
    assert barcode_key(4600000000008.0) == "4600000000008"
    assert barcode_key("4.600000000008E+12") == "4600000000008"
    assert barcode_key(1.5) == ""


def test_barcode_gtin14_with_zero_and_empty():
    assert barcode_key("04600000000008") == "4600000000008"
    assert barcode_key(None) == ""
    assert barcode_key("n/a") == ""


def test_variant_tokens():
    assert variant_tokens("Кружка 350 мл белая") == {"350"}
    assert variant_tokens("Футболка оверсайз XL") == {"xl"}
    assert variant_tokens("Плед флисовый 130x170") == {"130", "170"}
    assert variant_tokens("Полотенце 70х140 серое") == {"70", "140"}


def test_name_similarity_identical_and_variant_penalty():
    assert name_similarity("Кружка 350 мл", "кружка 350 МЛ") == 1.0
    same = name_similarity("Кружка керамическая 350 мл белая", "Кружка керамическая белая 350 мл")
    other_size = name_similarity("Кружка керамическая 350 мл белая",
                                 "Кружка керамическая 450 мл белая")
    assert same > other_size
    assert other_size < 0.7
    assert name_similarity("", "Кружка") == 0.0
