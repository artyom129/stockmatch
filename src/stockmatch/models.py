"""Plain data types shared by readers, matching, reconciliation and reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum


class Source(StrEnum):
    ONEC = "onec"
    OZON = "ozon"
    WB = "wb"
    COUNT = "count"

    @property
    def label(self) -> str:
        return {
            Source.ONEC: "1C",
            Source.OZON: "Ozon",
            Source.WB: "Wildberries",
            Source.COUNT: "Physical count",
        }[self]


class Status(StrEnum):
    MATCH = "match"
    SHORTAGE = "shortage"          # the channel has fewer units than 1C says
    SURPLUS = "surplus"            # the channel has more units than 1C says
    MISSING_IN_CHANNEL = "missing_in_channel"  # 1C has stock, channel has no row at all
    NOT_IN_ONEC = "not_in_onec"    # channel row matched no 1C product
    REVIEW = "review"              # matched only by a similar name; needs a human

    @property
    def label(self) -> str:
        return {
            Status.MATCH: "Match",
            Status.SHORTAGE: "Shortage",
            Status.SURPLUS: "Surplus",
            Status.MISSING_IN_CHANNEL: "Missing in channel",
            Status.NOT_IN_ONEC: "Not in 1C",
            Status.REVIEW: "Needs review",
        }[self]


@dataclass(slots=True)
class StockRow:
    """One line of stock from any source, already normalised."""

    source: Source
    sku: str
    sku_key: str
    barcode: str
    name: str
    warehouse: str
    qty: Decimal
    reserved: Decimal = Decimal(0)
    in_transit: Decimal = Decimal(0)
    cost: Decimal | None = None
    unit: str = ""
    line: int = 0               # 1-based line in the source file, for traceability


@dataclass(slots=True)
class Product:
    """A 1C product: rows from the 1C export grouped by article (or barcode)."""

    key: str
    sku: str
    barcodes: set[str]
    name: str
    cost: Decimal | None
    stock: dict[str, Decimal] = field(default_factory=dict)  # warehouse -> qty


@dataclass(slots=True)
class Match:
    product_key: str | None
    method: str                 # alias | sku | barcode | name | none
    score: float = 1.0


@dataclass(slots=True)
class Line:
    """Reconciliation result for one product in one channel."""

    channel: Source
    status: Status
    product_key: str | None
    sku: str
    barcode: str
    name: str
    onec_warehouse: str
    onec_qty: Decimal
    channel_qty: Decimal
    cost: Decimal | None
    method: str
    score: float = 1.0
    channel_sku: str = ""
    channel_name: str = ""
    channel_lines: list[int] = field(default_factory=list)

    @property
    def diff(self) -> Decimal:
        return self.channel_qty - self.onec_qty

    @property
    def amount(self) -> Decimal | None:
        if self.cost is None:
            return None
        return (self.diff * self.cost).quantize(Decimal("0.01"))


@dataclass(slots=True)
class Result:
    lines: list[Line]
    warehouse_map: dict[Source, list[str]]
    sources: dict[Source, int]          # rows read per source
    warnings: list[str] = field(default_factory=list)

    def by_status(self, *statuses: Status) -> list[Line]:
        return [line for line in self.lines if line.status in statuses]
