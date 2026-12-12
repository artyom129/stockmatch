"""Command line: run, demo, serve."""

from __future__ import annotations

import argparse
import csv
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import __version__, run_files
from .models import Result, Source, Status
from .normalize import sku_key
from .reconcile import Options, external_key
from .report import (
    DIFF_STATUSES,
    summarize,
    write_correction,
    write_csv,
    write_excel,
    write_json,
)
from .tables import InputError

EXIT_OK, EXIT_INPUT, EXIT_DIFF = 0, 1, 2


def load_aliases(path: Path) -> dict[tuple[str, str], str]:
    """CSV with columns source;channel_article;onec_article (barcodes work too)."""
    aliases: dict[tuple[str, str], str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise InputError(f"Alias file not found: {path}") from exc
    except UnicodeDecodeError:
        text = path.read_text(encoding="cp1251")
    delimiter = ";" if text.count(";") >= text.count(",") else ","
    for number, row in enumerate(csv.reader(text.splitlines(), delimiter=delimiter), 1):
        if not row or row[0].strip().lower() in {"source", "источник"}:
            continue
        if len(row) < 3:
            raise InputError(f"{path.name}, line {number}: expected source;channel;1c article")
        source = row[0].strip().lower()
        if source not in {s.value for s in Source if s is not Source.ONEC}:
            raise InputError(f"{path.name}, line {number}: unknown source '{row[0]}'")
        aliases[(source, external_key(row[1]))] = sku_key(row[2])
    return aliases


def _parse_map(values: list[str]) -> dict[Source, list[str]]:
    result: dict[Source, list[str]] = {}
    for value in values:
        name, sep, warehouses = value.partition("=")
        try:
            source = Source(name.strip().lower())
        except ValueError:
            raise InputError(f"--map {value}: use ozon=, wb= or count=") from None
        if not sep or source is Source.ONEC or not warehouses.strip():
            raise InputError(f"--map {value}: use ozon=, wb= or count=")
        result[source] = [w.strip() for w in warehouses.split("|") if w.strip()]
    return result


def _decimal(value: str) -> Decimal:
    try:
        number = Decimal(value.replace(",", "."))
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not a number: {value}") from None
    if not number.is_finite() or number < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    if number > 1_000_000:
        raise argparse.ArgumentTypeError("too large")
    return number


def _money(value: Decimal) -> str:
    return f"{value:,.2f}".replace(",", " ")


def print_summary(result: Result, elapsed: float, out=None) -> None:
    out = out or sys.stdout
    head = f"{'channel':<16}{'checked':>8}{'match':>8}{'short':>8}{'over':>8}" \
           f"{'missing':>9}{'not 1C':>8}{'review':>8}{'shortage ₽':>16}{'surplus ₽':>15}" \
           f"{'missing ₽':>15}"
    print(head, file=out)
    print("-" * len(head), file=out)
    for item in summarize(result):
        c = item.counts
        print(f"{item.channel.label:<16}{item.checked:>8}{c[Status.MATCH]:>8}"
              f"{c[Status.SHORTAGE]:>8}{c[Status.SURPLUS]:>8}{c[Status.MISSING_IN_CHANNEL]:>9}"
              f"{c[Status.NOT_IN_ONEC]:>8}{c[Status.REVIEW]:>8}"
              f"{_money(item.amount_short):>16}{_money(item.amount_over):>15}"
              f"{_money(item.amount_missing):>15}", file=out)
    for source, warehouses in result.warehouse_map.items():
        print(f"{source.label} compared with 1C warehouse: {', '.join(warehouses)}", file=out)
    for warning in result.warnings:
        print(f"warning: {warning}", file=out)
    print(f"done in {elapsed:.2f} s", file=out)


def _options(args) -> Options:
    return Options(
        tolerance_units=args.tolerance, tolerance_pct=args.tolerance_pct,
        include_reserved=not args.no_reserved, include_in_transit=not args.no_transit,
        warehouse_map=_parse_map(args.map or []),
        aliases=load_aliases(Path(args.aliases)) if args.aliases else {},
    )


def _write_outputs(result: Result, args) -> list[Path]:
    written = [write_excel(result, args.output)]
    base = Path(args.output).with_suffix("")
    if args.csv:
        written.append(write_csv(result, base.with_suffix(".csv")))
    if args.json:
        written.append(write_json(result, base.with_suffix(".json")))
    if Source.COUNT in result.warehouse_map:
        target = Path(args.correction) if args.correction else Path(f"{base}_1c_correction.csv")
        written.append(write_correction(result, target))
    return written


def cmd_run(args) -> int:
    if not (args.ozon or args.wb or args.count):
        raise InputError("Give at least one of --ozon, --wb or --count to compare with 1C")
    started = time.perf_counter()
    result = run_files(args.onec, args.ozon, args.wb, args.count, _options(args))
    elapsed = time.perf_counter() - started
    print_summary(result, elapsed)
    for path in _write_outputs(result, args):
        print(f"wrote {path}")
    if args.fail_on_diff and result.by_status(*DIFF_STATUSES, Status.NOT_IN_ONEC):
        return EXIT_DIFF
    return EXIT_OK


def cmd_demo(args) -> int:
    from .demo import generate

    out = Path(args.out)
    paths = generate(out, seed=args.seed, size=args.size)
    print(f"demo files in {out}")
    args.onec, args.ozon, args.wb, args.count = (paths["onec"], paths["ozon"], paths["wb"],
                                                 paths["count"])
    args.output = str(out / "stockmatch_report.xlsx")
    return cmd_run(args)


def _read_secret_file(path: str) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc.strerror}") from None
    if not text:
        raise InputError(f"{path} is empty")
    return text


def security_from_args(args):
    from .web.security import LOOPBACK_HOSTS, SecurityConfig, hash_password, is_loopback

    hosts = list(LOOPBACK_HOSTS)
    if not is_loopback(args.host) and args.host not in ("0.0.0.0", "::"):  # noqa: S104
        hosts.append(args.host)
    hosts += args.allowed_host or []
    try:
        config = SecurityConfig.from_env(allowed_hosts=hosts,
                                         secure_cookies=args.secure_cookies)
    except ValueError as exc:
        raise InputError(str(exc)) from None
    if args.password_file:
        secret = _read_secret_file(args.password_file)
        config.password_hash = secret if secret.startswith("scrypt$") else hash_password(secret)
    if args.ssl_certfile or args.ssl_keyfile:
        for flag, path in (("--ssl-certfile", args.ssl_certfile),
                           ("--ssl-keyfile", args.ssl_keyfile)):
            if not path or not Path(path).is_file():
                raise InputError(f"{flag}: file not found ({path or 'not given'})")
        config.secure_cookies = True
    if not is_loopback(args.host):
        if not (config.secure_cookies or args.insecure_http):
            raise InputError(
                f"--host {args.host} over plain http sends the panel password and session "
                "readable to anyone on the network. Use --ssl-certfile/--ssl-keyfile, or an "
                "HTTPS proxy with --secure-cookies, or accept the risk with --insecure-http.")
        if not config.auth_enabled:
            raise InputError(
                f"--host {args.host} makes the panel reachable from the network. "
                "Set a password first: STOCKMATCH_PASSWORD_HASH (see 'stockmatch hash-password'),"
                " STOCKMATCH_PASSWORD or --password-file.")
        if args.host in ("0.0.0.0", "::") and not args.allowed_host:  # noqa: S104
            raise InputError("--host 0.0.0.0 needs --allowed-host with the name or address "
                             "people will open, e.g. --allowed-host 192.168.1.20")
    return config


def is_loopback_host(host: str) -> bool:
    from .web.security import is_loopback

    return is_loopback(host)


def cmd_serve(args) -> int:
    import uvicorn

    from .web.app import create_app

    security = security_from_args(args)
    app = create_app(Path(args.data_dir), security=security)
    if args.keep_days:
        removed = app.state.store.purge(args.keep_days)
        if removed:
            print(f"removed {removed} run(s) older than {args.keep_days} days")
    scheme = "https" if security.secure_cookies else "http"
    if args.insecure_http and not is_loopback_host(args.host):
        print("warning: plain http on a network address, the password is not encrypted")
    print(f"stockmatch panel on {scheme}://{args.host}:{args.port}"
          + (" (password required)" if security.auth_enabled else ""))
    tls = {"ssl_certfile": args.ssl_certfile, "ssl_keyfile": args.ssl_keyfile} \
        if args.ssl_certfile else {}
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning",
                server_header=False, forwarded_allow_ips=args.forwarded_allow_ips,
                proxy_headers=bool(args.forwarded_allow_ips), **tls)
    return EXIT_OK


def cmd_fetch_1c(args) -> int:
    import os
    from datetime import datetime
    from getpass import getpass

    from .onec_odata import ODataSettings, fetch_stock, write_stock_csv

    user = args.user or os.environ.get("STOCKMATCH_1C_USER")
    if not user:
        raise InputError("give --user or STOCKMATCH_1C_USER")
    password = os.environ.get("STOCKMATCH_1C_PASSWORD")
    if password is None:
        if not sys.stdin.isatty():
            raise InputError("set STOCKMATCH_1C_PASSWORD (no terminal to ask for it)")
        password = getpass(f"1C password for {user}: ")
    try:
        if args.date:
            day = datetime.strptime(args.date, "%Y-%m-%d")
            at = day.replace(hour=23, minute=59, second=59)
        else:
            at = datetime.now().replace(microsecond=0)
    except ValueError:
        raise InputError("--date: use YYYY-MM-DD") from None
    settings = ODataSettings(url=args.url, user=user, password=password,
                             register=args.register, resource=args.resource,
                             price_kind=args.price_kind, timeout=args.timeout,
                             ca_file=args.ca_file, allow_http=args.allow_http)
    started = time.perf_counter()
    rows = fetch_stock(settings, at)
    path = write_stock_csv(rows, args.output)
    print(f"{len(rows)} stock rows on {at:%d.%m.%Y %H:%M} from 1C in "
          f"{time.perf_counter() - started:.1f} s")
    print(f"wrote {path}")
    return EXIT_OK


def cmd_sync(args) -> int:
    from .sync import run_sync

    result, _ = run_sync(Path(args.config))
    if args.fail_on_diff and result.by_status(*DIFF_STATUSES, Status.NOT_IN_ONEC):
        return EXIT_DIFF
    return EXIT_OK


def cmd_fetch_market(args) -> int:
    import os

    from .marketplaces import OZON_HEADERS, WB_HEADERS, fetch_ozon, fetch_wb, write_rows

    if args.command == "fetch-ozon":
        key = os.environ.get("STOCKMATCH_OZON_API_KEY", "")
        rows = fetch_ozon(args.client_id, key)
        path = write_rows(rows, OZON_HEADERS, args.output or "ozon_stock.csv")
    else:
        rows = fetch_wb(os.environ.get("STOCKMATCH_WB_TOKEN", ""))
        path = write_rows(rows, WB_HEADERS, args.output or "wb_stock.csv")
    print(f"{len(rows)} stock rows, wrote {path}")
    return EXIT_OK


def cmd_hash_password(args) -> int:
    from getpass import getpass

    from .web.security import hash_password

    first = getpass("New panel password: ")
    if len(first) < 10:
        raise InputError("use at least 10 characters")
    if getpass("Repeat: ") != first:
        raise InputError("the passwords differ")
    print(hash_password(first))
    return EXIT_OK


def _add_run_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-o", "--output", default="stockmatch_report.xlsx",
                        help="Excel report path (default: stockmatch_report.xlsx)")
    parser.add_argument("--csv", action="store_true", help="also write every line as CSV")
    parser.add_argument("--json", action="store_true", help="also write the result as JSON")
    parser.add_argument("--correction", help="path of the 1C correction file (count only)")
    parser.add_argument("--map", action="append", metavar="CHANNEL=WAREHOUSE",
                        help='1C warehouse for a channel, e.g. --map ozon="Склад Ozon"; '
                             'several warehouses: "A|B"')
    parser.add_argument("--aliases", help="CSV: source;channel_article;onec_article")
    parser.add_argument("--tolerance", type=_decimal, default=Decimal(0),
                        help="ignore differences up to this many units")
    parser.add_argument("--tolerance-pct", type=_decimal, default=Decimal(0),
                        help="ignore differences up to this percent of the 1C quantity")
    parser.add_argument("--no-reserved", action="store_true",
                        help="do not count Ozon reserve as stock")
    parser.add_argument("--no-transit", action="store_true",
                        help="do not count Wildberries 'on the way to client' as stock")
    parser.add_argument("--fail-on-diff", action="store_true",
                        help="exit with code 2 when differences are found (for schedulers)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stockmatch",
        description="Reconcile 1C stock with Ozon, Wildberries and physical counts.")
    parser.add_argument("--version", action="version", version=f"stockmatch {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="reconcile files")
    run.add_argument("--onec", required=True, help="1C stock report (.xlsx or .csv)")
    run.add_argument("--ozon", help="Ozon FBO stock (.csv or .xlsx)")
    run.add_argument("--wb", help="Wildberries stock (.xlsx or .csv)")
    run.add_argument("--count", help="physical count (.csv or .xlsx)")
    _add_run_options(run)
    run.set_defaults(func=cmd_run)

    demo = sub.add_parser("demo", help="generate demo files with a known answer and run them")
    demo.add_argument("--out", default="demo", help="folder for demo files (default: demo)")
    demo.add_argument("--seed", type=int, default=7)
    demo.add_argument("--size", type=int, default=1500, help="number of 1C products")
    _add_run_options(demo)
    demo.set_defaults(func=cmd_demo)

    serve = sub.add_parser("serve", help="start the web panel")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--data-dir", default="stockmatch_data",
                       help="where runs and uploaded files are kept")
    serve.add_argument("--password-file",
                       help="file with the panel password or its scrypt hash")
    serve.add_argument("--allowed-host", action="append", metavar="HOST",
                       help="extra Host name the panel answers to (repeatable)")
    serve.add_argument("--secure-cookies", action="store_true",
                       help="behind an HTTPS proxy: Secure cookies and HSTS")
    serve.add_argument("--ssl-certfile", help="serve HTTPS directly with this certificate")
    serve.add_argument("--ssl-keyfile", help="private key for --ssl-certfile")
    serve.add_argument("--insecure-http", action="store_true",
                       help="allow plain http on a network address (password not encrypted)")
    serve.add_argument("--forwarded-allow-ips", default=None, metavar="IPS",
                       help="reverse proxy address(es) whose X-Forwarded-* headers to trust")
    serve.add_argument("--keep-days", type=int, default=0, metavar="N",
                       help="on start, delete runs and uploaded files older than N days")
    serve.set_defaults(func=cmd_serve)

    fetch = sub.add_parser("fetch-1c", help="download stock from 1C through OData")
    fetch.add_argument("--url", required=True,
                       help="OData root, e.g. https://1c.example.ru/trade/odata/standard.odata")
    fetch.add_argument("--user", help="1C user (or STOCKMATCH_1C_USER); the password is read "
                                      "from STOCKMATCH_1C_PASSWORD or asked for")
    fetch.add_argument("--date", help="stock at the end of this day, YYYY-MM-DD (default: now)")
    fetch.add_argument("--price-kind", help="price kind for cost, e.g. Закупочная")
    fetch.add_argument("--register", default="ТоварыНаСкладах",
                       help="accumulation register with stock (default: ТоварыНаСкладах)")
    fetch.add_argument("--resource", default="ВНаличии",
                       help="quantity resource of that register (default: ВНаличии)")
    fetch.add_argument("--ca-file", help="CA bundle for a self-signed 1C certificate")
    fetch.add_argument("--allow-http", action="store_true",
                       help="allow plain http to a non-local server (password is visible)")
    fetch.add_argument("--timeout", type=float, default=60, help="seconds per request")
    fetch.add_argument("-o", "--output", default="1c_stock.csv", help="CSV to write")
    fetch.set_defaults(func=cmd_fetch_1c)

    sync = sub.add_parser("sync", help="fetch 1C, Ozon and Wildberries, reconcile, notify")
    sync.add_argument("--config", default="stockmatch.toml", help="settings (no secrets)")
    sync.add_argument("--fail-on-diff", action="store_true",
                      help="exit with code 2 when differences are found")
    sync.set_defaults(func=cmd_sync)

    ozon = sub.add_parser("fetch-ozon", help="download FBO stock from the Ozon Seller API")
    ozon.add_argument("--client-id", required=True, help="Client-Id; the key is read from "
                                                         "STOCKMATCH_OZON_API_KEY")
    ozon.add_argument("-o", "--output", help="CSV to write (default: ozon_stock.csv)")
    ozon.set_defaults(func=cmd_fetch_market)

    wb = sub.add_parser("fetch-wb", help="download stock from the Wildberries statistics API "
                                         "(token in STOCKMATCH_WB_TOKEN)")
    wb.add_argument("-o", "--output", help="CSV to write (default: wb_stock.csv)")
    wb.set_defaults(func=cmd_fetch_market)

    hashpw = sub.add_parser("hash-password",
                            help="print a scrypt hash for STOCKMATCH_PASSWORD_HASH")
    hashpw.set_defaults(func=cmd_hash_password)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT


if __name__ == "__main__":
    sys.exit(main())
