"""Matching channel rows to 1C products and comparing quantities."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from .models import Line, Match, Product, Result, Source, Status, StockRow
from .normalize import barcode_key, name_key, name_similarity, sku_key, trigrams
from .tables import InputError

ZERO = Decimal(0)

MARKETPLACE_HINTS: dict[Source, tuple[str, ...]] = {
    Source.OZON: ("ozon", "озон"),
    Source.WB: ("wildberries", "вайлдберриз", "валдберис", "wb", "вб"),
}


@dataclass
class Options:
    tolerance_units: Decimal = ZERO
    tolerance_pct: Decimal = ZERO
    include_reserved: bool = True       # Ozon reserve is still physically in stock
    include_in_transit: bool = True     # WB "on the way to client" is still on 1C balance
    fuzzy_threshold: float = 0.55
    warehouse_map: dict[Source, list[str]] = field(default_factory=dict)
    aliases: dict[tuple[str, str], str] = field(default_factory=dict)  # (source, key) -> product
    # (source, channel key, product) pairs a person said are different products
    rejections: set[tuple[str, str, str]] = field(default_factory=set)


def external_key(value: str) -> str:
    """Key under which a channel article or barcode is remembered in aliases."""
    value = value.strip()
    if value.isdigit() and len(value) >= 8:
        return barcode_key(value)
    return sku_key(value)


def product_key_for(row: StockRow) -> str:
    if row.sku_key:
        return row.sku_key
    if row.barcode:
        return "BC:" + row.barcode
    return "NM:" + name_key(row.name)


def build_products(rows: Iterable[StockRow], warnings: list[str]) -> dict[str, Product]:
    products: dict[str, Product] = {}
    for row in rows:
        key = product_key_for(row)
        product = products.get(key)
        if product is None:
            product = products[key] = Product(
                key=key, sku=row.sku, barcodes=set(), name=row.name, cost=row.cost)
        if row.barcode:
            product.barcodes.add(row.barcode)
        if product.cost is None and row.cost is not None:
            product.cost = row.cost
        product.stock[row.warehouse] = product.stock.get(row.warehouse, ZERO) + row.qty
    seen: dict[str, str] = {}
    for product in products.values():
        for code in sorted(product.barcodes):
            other = seen.setdefault(code, product.key)
            if other != product.key:
                warnings.append(
                    f"Barcode {code} belongs to two 1C products ({products[other].sku or other} "
                    f"and {product.sku or product.key}); it is not used for matching.")
    return products


def _word_in(hint: str, text: str) -> bool:
    if len(hint) <= 2:
        return hint in text.replace("-", " ").replace("_", " ").split()
    return hint in text


def resolve_warehouses(products: dict[str, Product], channels: dict[Source, list[StockRow]],
                       explicit: dict[Source, list[str]]) -> dict[Source, list[str]]:
    """Decide which 1C warehouses each channel is compared with."""
    all_warehouses = sorted({w for p in products.values() for w in p.stock})
    by_fold = {w.casefold(): w for w in all_warehouses}
    listed = ", ".join(all_warehouses) or "none"
    result: dict[Source, list[str]] = {}

    for source, names in explicit.items():
        resolved = []
        for name in names:
            actual = by_fold.get(name.strip().casefold())
            if actual is None:
                raise InputError(
                    f"1C has no warehouse named '{name}' for {source.label}. "
                    f"Warehouses in the 1C file: {listed}")
            resolved.append(actual)
        result[source] = resolved

    for source in (Source.OZON, Source.WB):
        if source in channels and source not in result:
            hits = [w for w in all_warehouses
                    if any(_word_in(h, w.casefold()) for h in MARKETPLACE_HINTS[source])]
            if not hits:
                raise InputError(
                    f"Could not tell which 1C warehouse holds {source.label} stock. "
                    f"Name it with --map {source.value}=\"<warehouse>\". "
                    f"Warehouses in the 1C file: {listed}")
            result[source] = hits

    if Source.COUNT in channels and Source.COUNT not in result:
        counted = {r.warehouse.casefold() for r in channels[Source.COUNT] if r.warehouse}
        if counted and counted <= set(by_fold):
            result[Source.COUNT] = sorted(by_fold[c] for c in counted)
        else:
            # Marketplace warehouses are never the counted shelf, even when that
            # marketplace has no file in this run.
            taken = {w for ws in result.values() for w in ws}
            taken |= {w for w in all_warehouses
                      if any(_word_in(h, w.casefold())
                             for hints in MARKETPLACE_HINTS.values() for h in hints)}
            rest = [w for w in all_warehouses if w not in taken]
            if len(rest) != 1:
                raise InputError(
                    "Could not tell which 1C warehouse was counted. Name it with "
                    f"--map count=\"<warehouse>\". Warehouses in the 1C file: {listed}")
            result[Source.COUNT] = rest
    return result


class Matcher:
    """Finds the 1C product for a channel row: alias, article, barcode, then name."""

    def __init__(self, products: dict[str, Product], aliases: dict[tuple[str, str], str],
                 threshold: float, rejections: set[tuple[str, str, str]] | None = None):
        self.products = products
        self.aliases = aliases
        self.threshold = threshold
        self.work = 0
        self.exhausted = False
        self.rejections = rejections or set()
        self.by_barcode: dict[str, str] = {}
        duplicates: set[str] = set()
        for product in products.values():
            for code in product.barcodes:
                if code in self.by_barcode and self.by_barcode[code] != product.key:
                    duplicates.add(code)
                self.by_barcode.setdefault(code, product.key)
        for code in duplicates:
            del self.by_barcode[code]
        self.index: dict[str, set[str]] = defaultdict(set)
        for product in products.values():
            for gram in trigrams(name_key(product.name)):
                self.index[gram].add(product.key)

    def exact(self, row: StockRow) -> Match | None:
        for ext in (row.sku_key, row.barcode):
            if ext and (row.source.value, ext) in self.aliases:
                key = self.aliases[(row.source.value, ext)]
                if key in self.products:
                    return Match(key, "alias")
        if row.sku_key and row.sku_key in self.products:
            return Match(row.sku_key, "sku")
        if row.barcode and row.barcode in self.by_barcode:
            return Match(self.by_barcode[row.barcode], "barcode")
        return None

    # A trigram shared by thousands of products says nothing about which one is
    # meant, and walking its list for every row is what makes matching quadratic.
    STOP_GRAM = 2000
    # Total postings that name matching may walk in one run. Real files stay far
    # below it; a crafted pair of files would otherwise keep the CPU busy for hours.
    WORK_BUDGET = 30_000_000

    def fuzzy(self, row: StockRow, taken: set[str],
              stocked: set[str] | None = None) -> Match | None:
        """Best product by name similarity, or None.

        Ties are broken the same way every run: a product that 1C holds on this
        channel's warehouse wins (a re-listed offer is most likely the product
        1C expects there), then the lower article.
        """
        if not row.name:
            return None
        votes: dict[str, int] = defaultdict(int)
        for gram in trigrams(name_key(row.name)):
            postings = self.index.get(gram, ())
            if len(postings) > self.STOP_GRAM:
                continue
            self.work += len(postings)
            if self.work > self.WORK_BUDGET:
                self.exhausted = True
                return None
            for key in postings:
                votes[key] += 1
        candidates = sorted(votes, key=lambda k: (-votes[k], k))[:40]
        ext = external_key(row.sku or row.barcode)
        stocked = stocked or set()
        ranked = []
        for key in candidates:
            if key in taken or (row.source.value, ext, key) in self.rejections:
                continue
            score = round(name_similarity(row.name, self.products[key].name), 3)
            ranked.append((-score, key not in stocked, key))
        if not ranked:
            return None
        neg_score, _, best = min(ranked)
        if -neg_score >= self.threshold:
            return Match(best, "name", -neg_score)
        return None


def _channel_qty(row: StockRow, options: Options) -> Decimal:
    qty = row.qty
    if options.include_reserved:
        qty += row.reserved
    if options.include_in_transit:
        qty += row.in_transit
    return qty


def _status(onec: Decimal, channel: Decimal, options: Options) -> Status:
    diff = channel - onec
    allowed = max(options.tolerance_units, abs(onec) * options.tolerance_pct / 100)
    if abs(diff) <= allowed:
        return Status.MATCH
    return Status.SHORTAGE if diff < 0 else Status.SURPLUS


def reconcile(onec_rows: list[StockRow], channels: dict[Source, list[StockRow]],
              options: Options | None = None) -> Result:
    options = options or Options()
    if not onec_rows:
        raise InputError("The 1C file has no stock rows")
    channels = {s: rows for s, rows in channels.items() if rows}
    if not channels:
        raise InputError("Add at least one file to compare with 1C (Ozon, Wildberries or a count)")

    warnings: list[str] = []
    products = build_products(onec_rows, warnings)
    warehouse_map = resolve_warehouses(products, channels, options.warehouse_map)
    matcher = Matcher(products, options.aliases, options.fuzzy_threshold, options.rejections)
    lines: list[Line] = []

    for source, rows in channels.items():
        warehouses = warehouse_map[source]
        per_warehouse = source is Source.COUNT and len(warehouses) > 1
        exact: dict[tuple[str, str], list[tuple[StockRow, Match]]] = defaultdict(list)
        pending: list[StockRow] = []
        for row in rows:
            match = matcher.exact(row)
            if match is None:
                pending.append(row)
                continue
            if row.barcode and row.barcode in matcher.by_barcode and match.method == "sku":
                other = matcher.by_barcode[row.barcode]
                if other != match.product_key:
                    warnings.append(
                        f"{source.label} line {row.line}: article {row.sku} points to "
                        f"{products[match.product_key].name}, barcode {row.barcode} to "
                        f"{products[other].name}; the article was used.")
            wh = _fold_warehouse(row.warehouse, warehouses) if per_warehouse else ""
            exact[(match.product_key, wh)].append((row, match))

        taken = {key for key, _ in exact}  # fuzzy matching never steals these
        for (key, wh), pairs in exact.items():
            product = products[key]
            onec_whs = [wh] if per_warehouse else warehouses
            onec_qty = sum((product.stock.get(w, ZERO) for w in onec_whs), ZERO)
            channel_qty = sum((_channel_qty(r, options) for r, _ in pairs), ZERO)
            methods = {m.method for _, m in pairs}
            first = pairs[0][0]
            lines.append(Line(
                channel=source, status=_status(onec_qty, channel_qty, options),
                product_key=key, sku=product.sku, barcode=_first(product.barcodes),
                name=product.name, onec_warehouse=", ".join(onec_whs),
                onec_qty=onec_qty, channel_qty=channel_qty, cost=product.cost,
                method="+".join(sorted(methods)), channel_sku=first.sku,
                channel_name=first.name, channel_lines=[r.line for r, _ in pairs]))

        # One unknown article may sit in several marketplace warehouses: group first,
        # so all its rows go to the same candidate.
        groups: dict[str, list[StockRow]] = defaultdict(list)
        for row in pending:
            groups[row.sku_key or row.barcode or name_key(row.name)].append(row)
        unmatched: list[list[StockRow]] = []
        reviewed: set[str] = set()
        stocked = {key for key, product in products.items()
                   if any(product.stock.get(w, ZERO) for w in warehouses)}
        scored = sorted(((matcher.fuzzy(rows_[0], taken, stocked), name, rows_)
                         for name, rows_ in groups.items()),
                        key=lambda item: (-(item[0].score if item[0] else 0), item[1]))
        for match, _, rows_ in scored:
            if match is not None and match.product_key in reviewed:
                match = matcher.fuzzy(rows_[0], taken | reviewed, stocked)
            if match is None:
                unmatched.append(rows_)
                continue
            reviewed.add(match.product_key)
            product = products[match.product_key]
            first = rows_[0]
            onec_qty = sum((product.stock.get(w, ZERO) for w in warehouses), ZERO)
            lines.append(Line(
                channel=source, status=Status.REVIEW, product_key=product.key,
                sku=product.sku, barcode=_first(product.barcodes), name=product.name,
                onec_warehouse=", ".join(warehouses), onec_qty=onec_qty,
                channel_qty=sum((_channel_qty(r, options) for r in rows_), ZERO),
                cost=product.cost, method="name", score=match.score,
                channel_sku=first.sku or first.barcode, channel_name=first.name,
                channel_lines=[r.line for r in rows_]))

        for rows_ in unmatched:
            first = rows_[0]
            lines.append(Line(
                channel=source, status=Status.NOT_IN_ONEC, product_key=None,
                sku=first.sku, barcode=first.barcode, name=first.name,
                onec_warehouse=", ".join(warehouses), onec_qty=ZERO,
                channel_qty=sum((_channel_qty(r, options) for r in rows_), ZERO),
                cost=None, method="none", channel_sku=first.sku, channel_name=first.name,
                channel_lines=[r.line for r in rows_]))

        for product in products.values():
            targets = [[w] for w in warehouses] if per_warehouse else [warehouses]
            for whs in targets:
                wh_key = whs[0] if per_warehouse else ""
                if (product.key, wh_key) in exact or product.key in reviewed:
                    continue
                onec_qty = sum((product.stock.get(w, ZERO) for w in whs), ZERO)
                if onec_qty == ZERO:
                    continue
                lines.append(Line(
                    channel=source, status=Status.MISSING_IN_CHANNEL, product_key=product.key,
                    sku=product.sku, barcode=_first(product.barcodes), name=product.name,
                    onec_warehouse=", ".join(whs), onec_qty=onec_qty, channel_qty=ZERO,
                    cost=product.cost, method="none"))

    order = {s: i for i, s in enumerate(Status)}
    lines.sort(key=lambda ln: (ln.channel.value, order[ln.status], ln.sku or ln.name))
    if matcher.exhausted:
        warnings.append("Matching by name stopped early: the files are too large for it. "
                        "Rows left over are listed as not in 1C.")
    return Result(lines=lines, warehouse_map=warehouse_map,
                  sources={Source.ONEC: len(onec_rows),
                           **{s: len(r) for s, r in channels.items()}},
                  warnings=warnings)


def _fold_warehouse(name: str, warehouses: list[str]) -> str:
    folded = name.casefold()
    for warehouse in warehouses:
        if warehouse.casefold() == folded:
            return warehouse
    return warehouses[0]


def _first(values: set[str]) -> str:
    return min(values) if values else ""
