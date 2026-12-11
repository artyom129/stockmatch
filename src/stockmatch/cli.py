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
from .normalize import barcode_key, sku_key
from .reconcile import Options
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
        ext = row[1].strip()
        key = barcode_key(ext) if ext.isdigit() and len(ext) >= 8 else sku_key(ext)
        aliases[(source, key)] = sku_key(row[2])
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
    if number < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    return number


def _money(value: Decimal) -> str:
    return f"{value:,.2f}".replace(",", " ")


def print_summary(result: Result, elapsed: float, out=None) -> None:
    out = out or sys.stdout
    head = f"{'channel':<16}{'checked':>8}{'match':>8}{'short':>8}{'over':>8}" \
           f"{'missing':>9}{'not 1C':>8}{'review':>8}{'shortage ₽':>16}{'surplus ₽':>15}"
    print(head, file=out)
    print("-" * len(head), file=out)
    for item in summarize(result):
        c = item.counts
        print(f"{item.channel.label:<16}{item.checked:>8}{c[Status.MATCH]:>8}"
              f"{c[Status.SHORTAGE]:>8}{c[Status.SURPLUS]:>8}{c[Status.MISSING_IN_CHANNEL]:>9}"
              f"{c[Status.NOT_IN_ONEC]:>8}{c[Status.REVIEW]:>8}"
              f"{_money(item.amount_short):>16}{_money(item.amount_over):>15}", file=out)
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


def cmd_serve(args) -> int:
    import uvicorn

    from .web.app import create_app

    app = create_app(Path(args.data_dir))
    print(f"stockmatch panel on http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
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
    serve.set_defaults(func=cmd_serve)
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
