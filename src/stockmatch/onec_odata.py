"""Read 1C stock straight from the base through the standard OData interface.

1C:Enterprise publishes every object of the configuration at
``https://<server>/<base>/odata/standard.odata`` once the web publication has
OData switched on and the objects are added to the interface ("Настройка
стандартного интерфейса OData" in УТ / КА / ERP). This module asks for:

* ``AccumulationRegister_ТоварыНаСкладах/Balance(Period=...)``: stock by item and warehouse;
* ``Catalog_Номенклатура`` and ``Catalog_Склады``: names and articles;
* ``InformationRegister_ШтрихкодыНоменклатуры``: barcodes, when published;
* ``InformationRegister_ЦеныНоменклатуры[25]/SliceLast``: cost for a price kind, optional.

The result is the same CSV the 1C processing in ``onec/`` writes, so the rest of
stockmatch does not care where it came from.

Security: HTTPS only (plain HTTP just for localhost or with an explicit flag),
certificate checks on, no redirects followed (a redirect would carry the password
to another host), credentials never taken from the command line, a size cap on
every answer, and keys checked to be GUIDs before they go into a query.
"""

from __future__ import annotations

import base64
import csv
import json
import re
import ssl
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote, urlsplit

from .report import _safe
from .tables import InputError
from .web.security import is_loopback

GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
EMPTY_GUID = "00000000-0000-0000-0000-000000000000"
HEADERS = ["sku", "barcode", "name", "warehouse", "qty", "unit", "cost"]
NAME = re.compile(r"^[A-Za-zА-Яа-яЁё_][0-9A-Za-zА-Яа-яЁё_]{0,79}$")


@dataclass
class ODataSettings:
    url: str
    user: str
    password: str
    register: str = "ТоварыНаСкладах"
    resource: str = "ВНаличии"
    price_kind: str | None = None
    timeout: float = 60
    ca_file: str | None = None
    allow_http: bool = False
    page_size: int = 5000
    max_bytes: int = 200 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise InputError(f"1C answered with a redirect to {newurl}; give the final OData "
                         "address instead (redirects are not followed to keep the password safe)")


class ODataClient:
    def __init__(self, settings: ODataSettings):
        self.settings = settings
        self.base = self._check_url(settings.url)
        for value, label in ((settings.register, "register"), (settings.resource, "resource")):
            if not NAME.match(value):
                raise InputError(f"1C {label} name '{value}' is not a metadata name")
        context = ssl.create_default_context(cafile=settings.ca_file)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context), _NoRedirect())
        token = base64.b64encode(f"{settings.user}:{settings.password}".encode()).decode()
        self._auth = f"Basic {token}"

    def _check_url(self, url: str) -> str:
        parts = urlsplit(url.strip())
        if parts.username or parts.password:
            raise InputError("do not put the login into the URL; use STOCKMATCH_1C_USER "
                             "and STOCKMATCH_1C_PASSWORD")
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise InputError(f"not an OData address: {url}")
        if parts.scheme == "http" and not (is_loopback(parts.hostname)
                                           or self.settings.allow_http):
            raise InputError("plain http sends the 1C password readable to anyone on the way; "
                             "use https (or --allow-http inside a trusted network)")
        if parts.query or parts.fragment:
            raise InputError("give the OData root without ?query or #fragment")
        return url.strip().rstrip("/")

    # --- transport ----------------------------------------------------------

    def get(self, resource: str, params: dict[str, str] | None = None,
            *, optional: bool = False) -> list[dict] | None:
        query = {"$format": "json", **(params or {})}
        url = self.base + "/" + quote(resource, safe="/()=',$") + "?" + "&".join(
            f"{quote(k, safe='$')}={quote(v, safe='')}" for k, v in query.items())
        # The scheme is checked to be https/http in _check_url.
        request = urllib.request.Request(url, headers={  # noqa: S310
            "Authorization": self._auth, "Accept": "application/json",
            "User-Agent": "stockmatch"})
        try:
            with self._opener.open(request, timeout=self.settings.timeout) as response:
                body = self._read(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and optional:
                return None
            raise InputError(self._explain(exc, resource)) from None
        except urllib.error.URLError as exc:
            raise InputError(f"cannot reach 1C at {self.base}: {exc.reason}") from None
        except TimeoutError:
            raise InputError(f"1C did not answer in {self.settings.timeout:.0f} s") from None
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise InputError(f"1C sent something that is not JSON for {resource}") from None
        value = data.get("value") if isinstance(data, dict) else None
        if not isinstance(value, list):
            raise InputError(f"unexpected answer from 1C for {resource}")
        return value

    def _read(self, response) -> bytes:
        chunks, total = [], 0
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > self.settings.max_bytes:
                raise InputError("the answer from 1C is larger than the limit "
                                 f"({self.settings.max_bytes // 1024 // 1024} MB)")
            chunks.append(chunk)
        return b"".join(chunks)

    def _explain(self, exc: urllib.error.HTTPError, resource: str) -> str:
        if exc.code == 401:
            return "1C rejected the login (check user, password and that the user may use OData)"
        if exc.code == 403:
            return f"the 1C user has no right to read {resource}"
        if exc.code == 404:
            return (f"{resource} is not published in OData. In 1C open "
                    "'Настройка стандартного интерфейса OData' and add it")
        detail = exc.read(300).decode("utf-8", "replace").strip()
        return f"1C answered {exc.code} for {resource}" + (f": {detail}" if detail else "")

    def pages(self, resource: str, select: str, order: str, *,
              optional: bool = False, extra: dict[str, str] | None = None) -> list[dict] | None:
        rows: list[dict] = []
        skip = 0
        while True:
            params = {"$select": select, "$orderby": order,
                      "$top": str(self.settings.page_size), "$skip": str(skip), **(extra or {})}
            page = self.get(resource, params, optional=optional)
            if page is None:
                return None
            rows.extend(page)
            if len(page) < self.settings.page_size:
                return rows
            skip += len(page)


def _guid(value) -> str | None:
    text = str(value or "").lower()
    return text if GUID.match(text) and text != EMPTY_GUID else None


def _odata_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _number(value) -> Decimal:
    try:
        number = Decimal(str(value))
    except ArithmeticError:
        raise InputError(f"1C sent a quantity that is not a number: {value!r}") from None
    if not number.is_finite() or abs(number) >= Decimal("1e12"):
        raise InputError(f"1C sent a quantity that is not a usable number: {value!r}")
    return number


def fetch_stock(settings: ODataSettings, at: datetime) -> list[dict]:
    """Stock on ``at`` as rows with the columns of the 1C processing export."""
    client = ODataClient(settings)
    period = f"datetime'{at:%Y-%m-%dT%H:%M:%S}'"
    resource = settings.resource + "Balance"

    balance = client.get(f"AccumulationRegister_{settings.register}/Balance(Period={period})")
    qty: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for row in balance:
        item = _guid(row.get("Номенклатура_Key"))
        if item is None:
            continue
        warehouse = _guid(row.get("Склад_Key")) or ""
        qty[(item, warehouse)] += _number(row.get(resource, 0))

    items = {_guid(r.get("Ref_Key")): r for r in client.pages(
        "Catalog_Номенклатура", "Ref_Key,Description,Артикул", "Ref_Key")}
    warehouses = {_guid(r.get("Ref_Key")): r.get("Description", "") for r in client.pages(
        "Catalog_Склады", "Ref_Key,Description", "Ref_Key")}

    barcodes: dict[str, str] = {}
    found = client.pages("InformationRegister_ШтрихкодыНоменклатуры",
                         "Штрихкод,Номенклатура_Key", "Штрихкод", optional=True)
    for row in found or []:
        key = _guid(row.get("Номенклатура_Key"))
        # A barcode is digits; anything else (a formula, a note) is not a code.
        code = "".join(c for c in str(row.get("Штрихкод") or "") if c.isascii() and c.isdigit())
        if key and code and (key not in barcodes or code < barcodes[key]):
            barcodes[key] = code

    prices = _prices(client, settings, period) if settings.price_kind else {}

    result = []
    for (item, warehouse), amount in sorted(
            qty.items(), key=lambda kv: (warehouses.get(kv[0][1], ""),
                                         items.get(kv[0][0], {}).get("Description", ""))):
        if amount == 0:
            continue
        info = items.get(item, {})
        price = prices.get(item)
        result.append({
            "sku": str(info.get("Артикул") or "").strip(),
            "barcode": barcodes.get(item, ""),
            "name": str(info.get("Description") or f"(item {item})").strip(),
            "warehouse": warehouses.get(warehouse, "") or "(no warehouse)",
            "qty": format(amount.normalize(), "f"),
            "unit": "",
            "cost": format(price, "f") if price else "",
        })
    if not result:
        raise InputError("1C returned no stock for this date")
    return result


def _prices(client: ODataClient, settings: ODataSettings, period: str) -> dict[str, Decimal]:
    kinds = client.get("Catalog_ВидыЦен", {
        "$select": "Ref_Key,Description",
        "$filter": f"Description eq {_odata_string(settings.price_kind)}"})
    kind = _guid(kinds[0].get("Ref_Key")) if kinds else None
    if kind is None:
        raise InputError(f"price kind '{settings.price_kind}' not found in 1C")
    condition = _odata_string(f"ВидЦены_Key eq guid'{kind}'")
    for register in ("ЦеныНоменклатуры25", "ЦеныНоменклатуры"):
        rows = client.get(
            f"InformationRegister_{register}/SliceLast(Period={period},Condition={condition})",
            optional=True)
        if rows is not None:
            break
    else:
        raise InputError("price register ЦеныНоменклатуры is not published in OData")
    prices: dict[str, Decimal] = {}
    for row in rows:
        key = _guid(row.get("Номенклатура_Key"))
        if key is None:
            continue
        price = _number(row.get("Цена", 0))
        prices[key] = max(price, prices.get(key, Decimal(0)))
    return prices


def write_stock_csv(rows: list[dict], path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, HEADERS, delimiter=";")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _safe(v) if isinstance(v, str) else v for k, v in row.items()})
    return path
