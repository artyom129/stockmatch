"""Server-side SVG: the run strip and EAN-13 barcodes."""

from __future__ import annotations

from markupsafe import Markup

from ..normalize import is_valid_ean

# Worst first: a bucket takes the colour of its worst line.
SEVERITY = ["shortage", "surplus", "missing_in_channel", "not_in_onec", "review", "match"]


def strip_buckets(statuses: list[str], columns: int = 140) -> list[dict]:
    """Group lines (in article order) into columns for the run strip.

    Each column is drawn as one bar. Its colour is the worst status inside it and
    its width grows with the number of problem lines, so a run reads like a
    barcode whose thick coloured bars are the trouble spots.
    """
    if not statuses:
        return []
    count = min(columns, len(statuses))
    buckets = []
    for index in range(count):
        start = index * len(statuses) // count
        end = (index + 1) * len(statuses) // count
        chunk = statuses[start:end] or [statuses[-1]]
        worst = min(chunk, key=SEVERITY.index)
        problems = sum(1 for s in chunk if s != "match")
        buckets.append({"status": worst, "problems": problems, "size": len(chunk)})
    return buckets


def strip_svg(statuses: list[str], height: int = 56) -> Markup:
    buckets = strip_buckets(statuses)
    if not buckets:
        return Markup("")
    slot = 6
    width = slot * len(buckets)
    bars = []
    for index, bucket in enumerate(buckets):
        weight = 1 if bucket["problems"] == 0 else min(2 + bucket["problems"], 5)
        x = index * slot + (slot - weight) / 2
        bars.append(f'<rect x="{x:.1f}" y="0" width="{weight}" height="{height}" '
                    f'class="bar s-{bucket["status"]}"/>')
    return Markup(  # noqa: S704 - numbers and enum statuses only
        f'<svg class="strip" viewBox="0 0 {width} {height}" preserveAspectRatio="none" '
        f'role="img" aria-label="Run strip: one bar per group of products">'
        + "".join(bars) + "</svg>")


_L = ["0001101", "0011001", "0010011", "0111101", "0100011",
      "0110001", "0101111", "0111011", "0110111", "0001011"]
_G = ["0100111", "0110011", "0011011", "0100001", "0011101",
      "0111001", "0000101", "0010001", "0001001", "0010111"]
_R = ["1110010", "1100110", "1101100", "1000010", "1011100",
      "1001110", "1010000", "1000100", "1001000", "1110100"]
_PARITY = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG",
           "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def ean13_modules(code: str) -> str | None:
    """The 95 black/white modules of an EAN-13 code, or None if the code is not one."""
    if len(code) != 13 or not is_valid_ean(code):
        return None
    first, left, right = int(code[0]), code[1:7], code[7:]
    parts = ["101"]
    for digit, parity in zip(left, _PARITY[first], strict=True):
        parts.append((_L if parity == "L" else _G)[int(digit)])
    parts.append("01010")
    parts.extend(_R[int(d)] for d in right)
    parts.append("101")
    return "".join(parts)


def ean13_svg(code: str, height: int = 44) -> Markup:
    modules = ean13_modules(code)
    if modules is None:
        return Markup("")
    guards = {0, 1, 2, 45, 46, 47, 48, 49, 92, 93, 94}
    bars, x = [], 0
    while x < len(modules):
        if modules[x] == "1":
            run = x
            while run < len(modules) and modules[run] == "1":
                run += 1
            tall = any(i in guards for i in range(x, run))
            h = height + 5 if tall else height
            bars.append(f'<rect x="{x}" y="0" width="{run - x}" height="{h}"/>')
            x = run
        else:
            x += 1
    return Markup(  # noqa: S704 - code is checked to be 13 ASCII digits
        f'<svg class="ean" viewBox="0 0 95 {height + 5}" role="img" '
        f'aria-label="EAN-13 {code}">' + "".join(bars) + "</svg>")
