"""`stockmatch sync`: fetch everything, reconcile, save, notify. For a nightly job.

The config file holds only settings that are safe to commit; every secret comes
from the environment, and the config is refused if it carries one.

    [onec]
    url = "https://1c.example.ru/trade/odata/standard.odata"   # or: file = "ostatki.xlsx"
    user = "stockmatch"            # password: STOCKMATCH_1C_PASSWORD
    price_kind = "Закупочная"

    [ozon]
    client_id = "123456"           # key: STOCKMATCH_OZON_API_KEY

    [wb]
    enabled = true                 # token: STOCKMATCH_WB_TOKEN

    [count]
    file = "pereschet.csv"         # optional shelf count

    [options]
    tolerance = 0
    map = { ozon = "Склад Ozon FBO" }

    [output]
    dir = "reports"
    panel_data_dir = "stockmatch_data"   # also show the run in the panel

    [notify]
    telegram_chat = "-1001234567890"     # token: STOCKMATCH_TELEGRAM_TOKEN
    only_on_diff = true
"""

from __future__ import annotations

import os
import time
import tomllib
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import run_files
from .models import Result, Source, Status
from .reconcile import Options
from .report import DIFF_STATUSES, write_correction, write_excel, write_json
from .tables import InputError

SECRET_WORDS = ("password", "api_key", "apikey", "token", "secret", "key")
SECTIONS = {"onec", "ozon", "wb", "count", "options", "output", "notify"}


@dataclass
class Endpoints:
    """Base URLs; tests point them at local fakes."""
    ozon: str | None = None
    wb: str | None = None
    telegram: str | None = None


def load_config(path: Path) -> dict:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InputError(f"config not found: {path}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise InputError(f"{path.name}: not valid TOML ({exc})") from None
    unknown = set(data) - SECTIONS
    if unknown:
        raise InputError(f"{path.name}: unknown section(s) {', '.join(sorted(unknown))}")
    for section, values in data.items():
        if not isinstance(values, dict):
            raise InputError(f"{path.name}: [{section}] must be a table")
        for name in values:
            if name.lower() in SECRET_WORDS or name.lower().endswith(("_key", "_token",
                                                                      "password", "secret")):
                raise InputError(f"{path.name}: [{section}] {name}: keep secrets in environment "
                                 "variables, not in the config file")
    if "onec" not in data:
        raise InputError(f"{path.name}: [onec] is required (url or file)")
    return data


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise InputError(f"set the environment variable {name}")
    return value


def _decimal(value, label: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise InputError(f"[options] {label}: not a number") from None
    if not number.is_finite() or not 0 <= number <= 1_000_000:
        raise InputError(f"[options] {label}: out of range")
    return number


def run_sync(config_path: Path, *, endpoints: Endpoints | None = None,
             now: datetime | None = None, out=print) -> tuple[Result, Path]:
    from .marketplaces import OZON_HEADERS, WB_HEADERS, fetch_ozon, fetch_wb, write_rows

    endpoints = endpoints or Endpoints()
    config = load_config(config_path)
    base = config_path.parent
    now = now or datetime.now().replace(microsecond=0)
    out_dir = base / config.get("output", {}).get("dir", "reports") / now.strftime("%Y-%m-%d_%H%M")
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    files: dict[Source, Path] = {}

    onec = config["onec"]
    if onec.get("file"):
        files[Source.ONEC] = base / onec["file"]
    elif onec.get("url"):
        from .onec_odata import ODataSettings, fetch_stock, write_stock_csv

        user = onec.get("user") or _env("STOCKMATCH_1C_USER")
        settings = ODataSettings(url=onec["url"], user=user,
                                 password=_env("STOCKMATCH_1C_PASSWORD"),
                                 price_kind=onec.get("price_kind"),
                                 register=onec.get("register", "ТоварыНаСкладах"),
                                 resource=onec.get("resource", "ВНаличии"),
                                 ca_file=onec.get("ca_file"),
                                 allow_http=bool(onec.get("allow_http", False)))
        rows = fetch_stock(settings, now)
        files[Source.ONEC] = write_stock_csv(rows, out_dir / "1c_stock.csv")
        out(f"1C: {len(rows)} rows")
    else:
        raise InputError("[onec] needs url or file")

    if "ozon" in config:
        rows = fetch_ozon(str(config["ozon"].get("client_id", "")), _env("STOCKMATCH_OZON_API_KEY"),
                          **({"base_url": endpoints.ozon} if endpoints.ozon else {}))
        files[Source.OZON] = write_rows(rows, OZON_HEADERS, out_dir / "ozon_stock.csv")
        out(f"Ozon: {len(rows)} rows")
    if config.get("wb", {}).get("enabled", "wb" in config):
        rows = fetch_wb(_env("STOCKMATCH_WB_TOKEN"),
                        **({"base_url": endpoints.wb} if endpoints.wb else {}))
        files[Source.WB] = write_rows(rows, WB_HEADERS, out_dir / "wb_stock.csv")
        out(f"Wildberries: {len(rows)} rows")
    if config.get("count", {}).get("file"):
        files[Source.COUNT] = base / config["count"]["file"]
    if len(files) < 2:
        raise InputError("nothing to compare with 1C: add [ozon], [wb] or [count]")

    raw = config.get("options", {})
    warehouse_map = {}
    for name, value in (raw.get("map") or {}).items():
        try:
            source = Source(name)
        except ValueError:
            raise InputError(f"[options] map: unknown channel {name}") from None
        names = value if isinstance(value, list) else str(value).split("|")
        warehouse_map[source] = [str(w).strip() for w in names if str(w).strip()]
    options = Options(
        tolerance_units=_decimal(raw.get("tolerance", 0), "tolerance"),
        tolerance_pct=_decimal(raw.get("tolerance_pct", 0), "tolerance_pct"),
        include_reserved=bool(raw.get("include_reserved", True)),
        include_in_transit=bool(raw.get("include_in_transit", True)),
        warehouse_map=warehouse_map)
    panel = config.get("output", {}).get("panel_data_dir")
    store = None
    if panel:
        from .web.store import Store

        # Pairs confirmed in the panel's review queue apply to the nightly run too.
        store = Store(base / panel)
        options.aliases, options.rejections = store.aliases(), store.rejections()
    result = run_files(files[Source.ONEC], files.get(Source.OZON), files.get(Source.WB),
                       files.get(Source.COUNT), options)
    write_excel(result, out_dir / "stockmatch_report.xlsx")
    write_json(result, out_dir / "stockmatch_report.json")
    if Source.COUNT in result.warehouse_map:
        write_correction(result, out_dir / "1c_correction.csv")
    out(f"report in {out_dir} ({time.perf_counter() - started:.1f} s)")

    label = "Sync: 1C vs " + " · ".join(s.label for s in files if s is not Source.ONEC)
    if store is not None:
        try:
            uploads = {s: (p.name, p.read_bytes()) for s, p in files.items()}
            run_id = store.create_run(label, uploads, {
                "tolerance_units": str(options.tolerance_units),
                "tolerance_pct": str(options.tolerance_pct),
                "include_reserved": options.include_reserved,
                "include_in_transit": options.include_in_transit,
                "warehouse_map": {s.value: w for s, w in warehouse_map.items()}})
        finally:
            store.close()
        out(f"saved to the panel as run #{run_id}")

    notify = config.get("notify", {})
    has_diff = bool(result.by_status(*DIFF_STATUSES, Status.NOT_IN_ONEC))
    if notify.get("telegram_chat") and (has_diff or not notify.get("only_on_diff", False)):
        from .notify import send_telegram, summary_text

        send_telegram(_env("STOCKMATCH_TELEGRAM_TOKEN"), str(notify["telegram_chat"]),
                      summary_text(result, f"stockmatch, {now:%d.%m.%Y %H:%M}. {label}"),
                      **({"base_url": endpoints.telegram} if endpoints.telegram else {}))
        out("summary sent to Telegram")
    return result, out_dir
