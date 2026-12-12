"""Stock straight from the Ozon Seller API and the Wildberries statistics API.

Each fetcher writes a CSV whose headers are the API field names, which the
regular Ozon and Wildberries readers already understand, so a fetched file and a
file downloaded from the seller account go through the same code.

* Ozon: ``POST /v2/analytics/stock_on_warehouses`` (FBO stock by warehouse),
  headers ``Client-Id`` and ``Api-Key``, paged with ``limit``/``offset``.
* Wildberries: ``GET /api/v1/supplier/stocks?dateFrom=...``, header
  ``Authorization`` with a token of the "Statistics" category. One answer holds up
  to 60 000 rows; the next page starts at the last ``lastChangeDate``.

Keys come only from the environment (``STOCKMATCH_OZON_API_KEY``,
``STOCKMATCH_WB_TOKEN``), never from arguments or the config file.
"""

from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .report import _safe
from .tables import InputError
from .transport import SecureHTTP

OZON_URL = "https://api-seller.ozon.ru"
WB_URL = "https://statistics-api.wildberries.ru"
OZON_HEADERS = ["offer_id", "ozon sku", "name", "warehouse_name", "free_to_sell_amount",
                "reserved_amount"]
WB_HEADERS = ["supplierArticle", "nmId", "barcode", "subject", "warehouseName", "quantity",
              "inWayToClient"]
MAX_PAGES = 500
NUMERIC = {"free_to_sell_amount", "reserved_amount", "quantity", "inWayToClient"}
WB_PAGE = 60_000


def _qty(value, service: str) -> str:
    try:
        number = Decimal(str(value if value is not None else 0))
    except InvalidOperation:
        raise InputError(f"{service} sent a quantity that is not a number: {value!r}") from None
    if not number.is_finite() or abs(number) >= Decimal("1e12"):
        raise InputError(f"{service} sent a quantity that is not a usable number: {value!r}")
    return format(number.normalize(), "f")


def _text(value) -> str:
    return "" if value is None else str(value).strip()[:500]


def fetch_ozon(client_id: str, api_key: str, *, base_url: str = OZON_URL,
               page_size: int = 1000) -> list[dict]:
    if not client_id.isdigit() or len(client_id) > 20:
        raise InputError("Ozon Client-Id is a number from the seller account (Settings → API keys)")
    if not api_key or len(api_key) > 200 or any(c in api_key for c in "\r\n"):
        raise InputError("set STOCKMATCH_OZON_API_KEY to the Ozon API key")
    http = SecureHTTP(base_url, "Ozon")
    rows: list[dict] = []
    for page in range(MAX_PAGES):
        answer = http.call("POST", "/v2/analytics/stock_on_warehouses",
                           headers={"Client-Id": client_id, "Api-Key": api_key},
                           body={"limit": page_size, "offset": page * page_size,
                                 "warehouse_type": "ALL"})
        batch = (answer or {}).get("result", {}).get("rows") if isinstance(answer, dict) else None
        if not isinstance(batch, list):
            raise InputError("unexpected answer from Ozon (no result.rows)")
        for item in batch:
            if not isinstance(item, dict):
                continue
            rows.append({
                "offer_id": _text(item.get("item_code")),
                "ozon sku": _text(item.get("sku")),
                "name": _text(item.get("item_name")),
                "warehouse_name": _text(item.get("warehouse_name")),
                "free_to_sell_amount": _qty(item.get("free_to_sell_amount"), "Ozon"),
                "reserved_amount": _qty(item.get("reserved_amount"), "Ozon"),
            })
        if len(batch) < page_size:
            return rows
    raise InputError(f"Ozon returned more than {MAX_PAGES} pages; stopped")


def fetch_wb(token: str, *, base_url: str = WB_URL) -> list[dict]:
    if not token or len(token) > 2000 or any(c in token for c in "\r\n "):
        raise InputError("set STOCKMATCH_WB_TOKEN to a Wildberries token (category Statistics)")
    http = SecureHTTP(base_url, "Wildberries")
    seen: dict[tuple, dict] = {}
    since = "2019-01-01T00:00:00"
    for _ in range(MAX_PAGES):
        batch = http.call("GET", "/api/v1/supplier/stocks", headers={"Authorization": token},
                          query={"dateFrom": since})
        if batch is None:
            batch = []
        if not isinstance(batch, list):
            raise InputError("unexpected answer from Wildberries (not a list)")
        for item in batch:
            if not isinstance(item, dict):
                continue
            row = {
                "supplierArticle": _text(item.get("supplierArticle")),
                "nmId": _text(item.get("nmId")),
                "barcode": _text(item.get("barcode")),
                "subject": _text(item.get("subject")),
                "warehouseName": _text(item.get("warehouseName")),
                "quantity": _qty(item.get("quantity"), "Wildberries"),
                "inWayToClient": _qty(item.get("inWayToClient"), "Wildberries"),
            }
            # Pages overlap at the boundary date: keep the latest row per barcode and warehouse.
            seen[(row["barcode"], row["supplierArticle"], row["warehouseName"])] = row
        if len(batch) < WB_PAGE:
            return list(seen.values())
        last = _text(batch[-1].get("lastChangeDate"))
        if not last or last <= since:
            return list(seen.values())
        since = last
    raise InputError(f"Wildberries returned more than {MAX_PAGES} pages; stopped")


def write_rows(rows: list[dict], headers: list[str], path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, headers, delimiter=";")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: v if k in NUMERIC else _safe(v) for k, v in row.items()})
    return path
