"""Turning messy cell values into comparable keys and numbers."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

# Cyrillic letters that look like Latin ones. Articles typed in 1C often mix
# them ("АВ-100" with Cyrillic А and В) while the marketplace has Latin "AB-100".
_LOOKALIKES = str.maketrans({
    "А": "A", "В": "B", "Е": "E", "Ё": "E", "К": "K", "М": "M", "Н": "H",
    "О": "O", "Р": "P", "С": "C", "Т": "T", "У": "Y", "Х": "X",
})
_SKU_NOISE = re.compile(r"[\s\-_./\\]+")
_NUMBER_NOISE = re.compile(r"[\s  ']")
_TEXT_SPACES = re.compile(r"\s+")
# Control characters plus zero-width and bidi overrides (they make "KR-1" look like "1-RK").
_CONTROL = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def clean_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return _TEXT_SPACES.sub(" ", _CONTROL.sub("", str(value))).strip()


def sku_key(value) -> str:
    """Comparable article: upper case, Latin look-alikes, no separators.

    "ав-100 ", "AB_100" and "AB100" all become "AB100".
    """
    text = clean_text(value).upper().translate(_LOOKALIKES)
    return _SKU_NOISE.sub("", text)


def parse_number(value) -> Decimal | None:
    """Parse "1 234,50", "1,234.50", "12", 12.0 or "" into a Decimal.

    Returns None for empty cells; raises ValueError for text that is not a number.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"not a number: {value!r}")
    if isinstance(value, int):
        return _bounded(Decimal(value), value)
    if isinstance(value, float):
        return _bounded(Decimal(repr(value)), value)
    text = _NUMBER_NOISE.sub("", str(value)).strip()
    if text in {"", "-", "—"}:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    if "," in text and "." in text:
        # The separator that comes last is the decimal one.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        head, _, tail = text.rpartition(",")
        # "1,234" with exactly three digits after a single comma is ambiguous;
        # 1C and Russian Excel use the comma as the decimal separator, so treat
        # it as decimal unless there are several groups ("1,234,567").
        text = text.replace(",", "") if text.count(",") > 1 else f"{head}.{tail}"
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {value!r}") from exc
    return _bounded(-number if negative else number, value)


MAX_ABS = Decimal("1e12")


def _bounded(number: Decimal, original) -> Decimal:
    """NaN, infinities and absurd exponents would poison every sum after them."""
    if not number.is_finite() or abs(number) >= MAX_ABS:
        raise ValueError(f"not a usable number: {original!r}")
    if number.as_tuple().exponent < -6:
        number = number.quantize(Decimal("0.000001"))
    return number


def _ean_check_digit(body: str) -> int:
    total = 0
    for index, char in enumerate(reversed(body)):
        total += int(char) * (3 if index % 2 == 0 else 1)
    return (10 - total % 10) % 10


def is_valid_ean(code: str) -> bool:
    if not (code.isascii() and code.isdigit()) or len(code) not in (8, 12, 13, 14):
        return False
    return _ean_check_digit(code[:-1]) == int(code[-1])


def barcode_key(value) -> str:
    """Digits-only barcode; EAN-13 that lost its leading zero is restored.

    Excel turns "0460123456789" into the number 460123456789 and sometimes
    into 4.60123456789E+11. Both come back as the 13-digit code.
    """
    if value is None:
        return ""
    if isinstance(value, float):
        if not value.is_integer():
            return ""
        value = int(value)
    text = clean_text(value)
    # Excel's 4.60123456789E+11. A barcode has at most 14 digits, so a bigger
    # exponent is junk, not a code ("1E+100000000" would build a huge integer).
    match = re.fullmatch(r"\d+(\.\d+)?[eE]\+(\d+)", text)
    if match:
        if len(match.group(2)) > 2 or int(match.group(2)) > 20:
            return ""
        text = str(int(Decimal(text)))
    digits = re.sub(r"\D", "", text)
    if not digits:
        return ""
    # GTIN-12 (UPC-A) is GTIN-13 with a leading zero and the same check digit.
    # A number cell can lose more than one zero ("036000291452" -> 36000291452),
    # so 9-12 digits are padded to 13 when that gives a valid code.
    if 9 <= len(digits) <= 12:
        padded = digits.zfill(13)
        if len(digits) == 12 or is_valid_ean(padded):
            return padded
    if len(digits) == 14 and digits.startswith("0"):
        return digits[1:]
    return digits


def name_key(value) -> str:
    text = clean_text(value).lower().replace("ё", "е")
    return re.sub(r"[^\w]+", " ", text).strip()


NAME_LIMIT = 200  # characters of a name that matching looks at


def trigrams(text: str) -> set[str]:
    padded = f"  {text[:NAME_LIMIT]} "
    return {padded[i:i + 3] for i in range(len(padded) - 2)}


_VARIANT_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_VARIANT_SIZE = re.compile(r"\b(xxs|xs|s|m|l|xl|xxl|xxxl)\b")


def variant_tokens(name: str) -> set[str]:
    """Sizes and numbers in a name: "350", "70", "140" (from "70x140"), "xl"."""
    key = name_key(name)
    return set(_VARIANT_NUMBER.findall(key)) | set(_VARIANT_SIZE.findall(key))


def name_similarity(a: str, b: str) -> float:
    """Jaccard similarity of character trigrams of two normalised names.

    Names that differ in a size or a number ("350 мл" vs "450 мл", "L" vs "XL")
    are usually different variants of one product, so the score is cut by 30%.
    """
    a, b = a[:NAME_LIMIT], b[:NAME_LIMIT]
    ta, tb = trigrams(name_key(a)), trigrams(name_key(b))
    if not ta or not tb:
        return 0.0
    score = len(ta & tb) / len(ta | tb)
    if variant_tokens(a) != variant_tokens(b):
        score *= 0.7
    return score
