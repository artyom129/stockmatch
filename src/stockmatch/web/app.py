"""The web panel: upload files, look at a run, settle name-only matches."""

from __future__ import annotations

import io
import mimetypes
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__
from ..demo import generate
from ..models import Source, Status
from ..readers import read_source
from ..reconcile import external_key, reconcile
from ..report import correction_csv, write_excel
from ..tables import InputError
from .security import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    GuardMiddleware,
    LoginLimiter,
    SecurityConfig,
    Sessions,
    cookie_header,
    safe_next,
    verify_csrf,
    verify_password,
)
from .store import Store, clean_filename
from .visuals import ean13_svg, strip_svg, trend_svg

HERE = Path(__file__).parent
mimetypes.add_type("font/woff2", ".woff2")
MAX_UPLOAD = 50 * 1024 * 1024
ALLOWED = {".csv", ".txt", ".xlsx", ".xlsm"}
PAGE_SIZE = 100
CHANNEL_ORDER = ["count", "ozon", "wb"]
CHANNEL_LABEL = {s.value: s.label for s in Source}
STATUS_LABEL = {s.value: s.label for s in Status}
PROBLEMS = ["shortage", "surplus", "missing_in_channel", "not_in_onec", "review"]
MAX_FIELD = 1000
CSRF = [Depends(verify_csrf)]
THIN_SPACE, NBSP = " ", " "


def money(value) -> str:
    """12345.6 -> "12 345,60 ₽" with thin spaces, the way Russian accounting writes it."""
    number = Decimal(str(value or 0)).quantize(Decimal("0.01"))
    sign = "−" if number < 0 else ""
    whole, _, cents = f"{abs(number):.2f}".partition(".")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    return sign + THIN_SPACE.join(groups) + "," + cents + NBSP + "₽"


def qty(value) -> str:
    number = Decimal(str(value or 0))
    text = format(number.normalize(), "f") if number == number.to_integral_value() \
        else f"{number:.3f}".rstrip("0")
    return text.replace("-", "−").replace(".", ",")


def signed(value) -> str:
    number = Decimal(str(value or 0))
    return ("+" if number > 0 else "") + qty(number)


def when(value: str) -> str:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    return moment.strftime("%d %b %Y, %H:%M").lstrip("0")


def _short(value: str, label: str) -> str:
    if len(value) > MAX_FIELD:
        raise InputError(f"{label}: too long")
    return value


def _check_content(filename: str, suffix: str, data: bytes) -> None:
    """The extension must match what is inside: no HTML or binaries posing as CSV."""
    is_zip = data[:4] == b"PK\x03\x04"
    if suffix in {".xlsx", ".xlsm"} and not is_zip:
        raise InputError(f"{filename}: not an Excel workbook inside")
    if suffix in {".csv", ".txt"} and (is_zip or b"\x00" in data[:65536]):
        raise InputError(f"{filename}: binary data in a text file")


def create_app(data_dir: Path | str = "stockmatch_data", db_path: str | None = None,
               security: SecurityConfig | None = None) -> FastAPI:
    store = Store(Path(data_dir), db_path)
    security = security or SecurityConfig()
    sessions = Sessions(security, store)
    limiter = LoginLimiter(security)
    app = FastAPI(title="stockmatch", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.store = store
    app.state.security = security
    app.add_middleware(GuardMiddleware, config=security, sessions=sessions)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=security.allowed_hosts)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    env = templates.env
    env.filters.update(money=money, qty=qty, signed=signed, when=when)
    env.globals.update(channel_label=CHANNEL_LABEL, status_label=STATUS_LABEL,
                       version=__version__, ean13_svg=ean13_svg)

    def render(request: Request, name: str, status_code: int = 200, **context):
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    def load(run_id: int) -> dict:
        if not 0 < run_id < 2 ** 62:
            raise HTTPException(404, "Run not found")
        run = store.get_run(run_id)
        if run is None or run["result"] is None:
            raise HTTPException(404, "Run not found")
        return run

    # --- home -----------------------------------------------------------------

    def home(request: Request, error: str | None = None, form: dict | None = None,
             status_code: int = 200):
        runs = []
        for run in store.list_runs(8):
            summary = run["result"]["summary"]
            problems = sum(sum(s["counts"].get(p, 0) for p in PROBLEMS) for s in summary)
            short = sum(Decimal(s["amount_short"]) for s in summary)
            lines = sorted(run["result"]["lines"],
                           key=lambda ln: (ln["sku"] or ln["channel_sku"]).upper())
            runs.append({**run, "problems": problems, "short": short,
                         "channels": [s["channel"] for s in summary],
                         "strip": strip_svg([ln["status"] for ln in lines], height=14)})
        trend, recurring = _history(store.list_runs(TREND_RUNS))
        return render(request, "home.html", status_code, runs=runs, error=error,
                      form=form or {}, decisions=store.counts(),
                      trend_svg=trend_svg(trend) if len(trend) > 1 else "",
                      trend=trend, recurring=recurring)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return home(request)

    # --- login ----------------------------------------------------------------

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/"):
        if not security.auth_enabled or request.state.authed:
            return RedirectResponse(safe_next(next), status_code=303)
        return render(request, "login.html", next=safe_next(next))

    @app.post("/login", dependencies=CSRF)
    def login(request: Request, password: str = Form(""), next: str = Form("/")):
        target = safe_next(next)
        if not security.auth_enabled:
            return RedirectResponse(target, status_code=303)
        address = request.client.host if request.client else "?"
        wait, ticket = limiter.begin(address)
        if wait:
            response = render(request, "login.html", 429, next=target,
                              error=f"Too many attempts. Try again in {wait // 60 + 1} min.")
            response.headers["Retry-After"] = str(wait)
            return response
        if len(password) > 1024 or not verify_password(password, security.password_hash):
            return render(request, "login.html", 401, next=target, error="Wrong password")
        limiter.succeed(address, ticket)
        response = RedirectResponse(target, status_code=303)
        response.raw_headers.append((b"set-cookie", cookie_header(
            SESSION_COOKIE, sessions.issue(), security,
            max_age=int(security.session_hours * 3600))))
        return response

    @app.post("/logout", dependencies=CSRF)
    def logout(request: Request):
        sessions.revoke(request.cookies.get(SESSION_COOKIE))
        response = RedirectResponse("/login" if security.auth_enabled else "/", status_code=303)
        response.raw_headers.append((b"set-cookie", cookie_header(
            SESSION_COOKIE, "", security, max_age=0)))
        response.raw_headers.append((b"set-cookie", cookie_header(
            CSRF_COOKIE, "", security, max_age=0)))
        return response

    @app.post("/runs", dependencies=CSRF)
    async def create_run(
        request: Request,
        onec: UploadFile | None = File(None),
        ozon: UploadFile | None = File(None),
        wb: UploadFile | None = File(None),
        count: UploadFile | None = File(None),
        tolerance_units: str = Form("0"),
        tolerance_pct: str = Form("0"),
        include_reserved: str | None = Form(None),
        include_in_transit: str | None = Form(None),
        map_ozon: str = Form(""),
        map_wb: str = Form(""),
        map_count: str = Form(""),
    ):
        form = {"tolerance_units": tolerance_units[:50], "tolerance_pct": tolerance_pct[:50],
                "include_reserved": include_reserved is not None,
                "include_in_transit": include_in_transit is not None,
                "map_ozon": map_ozon[:MAX_FIELD], "map_wb": map_wb[:MAX_FIELD],
                "map_count": map_count[:MAX_FIELD]}
        try:
            for value, label in ((tolerance_units, "Tolerance"), (tolerance_pct, "Tolerance %"),
                                 (map_ozon, "Ozon warehouse"), (map_wb, "WB warehouse"),
                                 (map_count, "Counted warehouse")):
                _short(value, label)
            uploads = {}
            for source, upload in ((Source.ONEC, onec), (Source.OZON, ozon),
                                   (Source.WB, wb), (Source.COUNT, count)):
                if upload is None or not upload.filename:
                    continue
                filename = clean_filename(upload.filename)
                suffix = Path(filename).suffix.lower()
                if suffix not in ALLOWED:
                    raise InputError(f"{filename}: use .xlsx or .csv")
                data = await upload.read(MAX_UPLOAD + 1)
                if len(data) > MAX_UPLOAD:
                    raise InputError(f"{filename}: larger than 50 MB")
                _check_content(filename, suffix, data)
                uploads[source] = (filename, data)
            if Source.ONEC not in uploads:
                raise InputError("Add the 1C stock report")
            if len(uploads) == 1:
                raise InputError("Add at least one file to compare with 1C")
            options = {
                "tolerance_units": str(_non_negative(tolerance_units, "Tolerance")),
                "tolerance_pct": str(_non_negative(tolerance_pct, "Tolerance %")),
                "include_reserved": form["include_reserved"],
                "include_in_transit": form["include_in_transit"],
                "warehouse_map": {k: [w.strip() for w in v.split("|") if w.strip()]
                                  for k, v in (("ozon", map_ozon), ("wb", map_wb),
                                               ("count", map_count)) if v.strip()},
            }
            label = ", ".join(CHANNEL_LABEL[s.value] for s in uploads if s is not Source.ONEC)
            run_id = store.create_run(f"1C vs {label}", uploads, options)
        except InputError as exc:
            return home(request, error=str(exc), form=form, status_code=400)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/demo", dependencies=CSRF)
    def demo_run():
        # Each press is the next "week" of the same shop, so a few presses fill the trends.
        week = store.count_runs()
        folder = store.data_dir / "demo"
        paths = generate(folder, seed=7, size=1500, week=week)
        uploads = {
            Source.ONEC: ("1c_stock.xlsx", paths["onec"].read_bytes()),
            Source.OZON: ("ozon_fbo_stock.csv", paths["ozon"].read_bytes()),
            Source.WB: ("wb_stock.xlsx", paths["wb"].read_bytes()),
            Source.COUNT: ("count_main.csv", paths["count"].read_bytes()),
        }
        options = {"tolerance_units": "0", "tolerance_pct": "0", "include_reserved": True,
                   "include_in_transit": True, "warehouse_map": {}}
        run_id = store.create_run("Demo: 1C vs shelf, Ozon, Wildberries",
                                  uploads, options)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    # --- a run ----------------------------------------------------------------

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: int, channel: str = "", status: str = "",
                 q: str = "", page: int = 1):
        run = load(run_id)
        result = run["result"]
        summary = {s["channel"]: s for s in result["summary"]}
        channels = [c for c in CHANNEL_ORDER if c in summary]

        strips = []
        for name in channels:
            lines = sorted((ln for ln in result["lines"] if ln["channel"] == name),
                           key=lambda ln: (ln["sku"] or ln["channel_sku"]).upper())
            strips.append({"channel": name, "summary": summary[name],
                           "svg": strip_svg([ln["status"] for ln in lines]),
                           "problems": sum(summary[name]["counts"].get(p, 0) for p in PROBLEMS)})

        totals = {
            "short": sum(Decimal(s["amount_short"]) for s in result["summary"]),
            "over": sum(Decimal(s["amount_over"]) for s in result["summary"]),
            "missing": sum(Decimal(s["amount_missing"]) for s in result["summary"]),
            "differences": sum(s["counts"].get(p, 0) for s in result["summary"]
                               for p in ("shortage", "surplus", "missing_in_channel")),
            "not_in_onec": sum(s["counts"].get("not_in_onec", 0) for s in result["summary"]),
            "review": sum(s["counts"].get("review", 0) for s in result["summary"]),
        }
        losses = sorted((ln for ln in result["lines"]
                         if ln["status"] == "shortage" and ln["amount"] is not None),
                        key=lambda ln: Decimal(ln["amount"]))[:5]
        worst = abs(Decimal(losses[0]["amount"])) if losses else Decimal(1)

        q_norm = q.strip().casefold()
        status_filter = status or "problems"
        filtered = [
            ln for ln in result["lines"]
            if (not channel or ln["channel"] == channel)
            and (status_filter == "all" or (status_filter == "problems"
                                            and ln["status"] in PROBLEMS)
                 or ln["status"] == status_filter)
            and (not q_norm or q_norm in " ".join(
                [ln["sku"], ln["barcode"], ln["name"], ln["channel_sku"],
                 ln["channel_name"]]).casefold())
        ]
        rank = {s: i for i, s in enumerate(PROBLEMS + ["match"])}
        filtered.sort(key=lambda ln: (rank.get(ln["status"], 9),
                                      -abs(Decimal(ln["amount"] or 0)),
                                      ln["sku"]))
        pages = max(1, (len(filtered) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(max(page, 1), pages)
        shown = filtered[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]

        def link(**changes):
            params = {"channel": channel, "status": status, "q": q, "page": 1, **changes}
            return f"/runs/{run_id}?" + urlencode({k: v for k, v in params.items()
                                                    if v not in ("", None, 1)})

        status_counts = {}
        for ln in result["lines"]:
            if not channel or ln["channel"] == channel:
                status_counts[ln["status"]] = status_counts.get(ln["status"], 0) + 1

        return render(request, "run.html", run=run, result=result, channels=channels,
                      strips=strips, totals=totals, losses=losses, worst=worst,
                      lines=shown, total_lines=len(filtered), page=page, pages=pages,
                      channel=channel, status=status_filter, q=q, link=link,
                      status_counts=status_counts, problems=PROBLEMS,
                      has_count="count" in summary)

    @app.get("/runs/{run_id}/review", response_class=HTMLResponse)
    def review_page(request: Request, run_id: int):
        run = load(run_id)
        items = [ln for ln in run["result"]["lines"] if ln["status"] == "review"]
        items.sort(key=lambda ln: -ln["score"])
        return render(request, "review.html", run=run, items=items)

    @app.post("/runs/{run_id}/review", dependencies=CSRF)
    def decide(run_id: int, channel: str = Form(...), channel_sku: str = Form(...),
               product_key: str = Form(...), decision: str = Form(...)):
        load(run_id)
        if channel not in {"ozon", "wb", "count"} or decision not in {"accept", "reject"}:
            raise HTTPException(400, "Unknown channel or decision")
        if len(channel_sku) > MAX_FIELD or len(product_key) > MAX_FIELD:
            raise HTTPException(400, "Field too long")
        key = external_key(channel_sku)
        if not key:
            raise HTTPException(400, "Empty channel article")
        if decision == "accept":
            store.remember(channel, key, product_key)
        else:
            store.reject(channel, key, product_key)
        store.execute(run_id)
        return RedirectResponse(f"/runs/{run_id}/review", status_code=303)

    @app.post("/runs/{run_id}/delete", dependencies=CSRF)
    def delete(run_id: int):
        load(run_id)
        store.delete_run(run_id)
        return RedirectResponse("/", status_code=303)

    # --- files ----------------------------------------------------------------

    def recompute(run_id: int):
        run = load(run_id)
        folder = store.run_dir(run_id)
        rows = {Source(name): read_source(folder / Path(info["path"]).name, Source(name))
                for name, info in run["files"].items()}
        onec = rows.pop(Source.ONEC)
        return run, reconcile(onec, rows, store.options_for(run["options"]))

    @app.get("/runs/{run_id}/report.xlsx")
    def report(run_id: int):
        _, result = recompute(run_id)
        buffer = io.BytesIO()
        write_excel(result, buffer)
        return Response(
            buffer.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="stockmatch_{run_id}.xlsx"'})

    @app.get("/runs/{run_id}/correction.csv")
    def correction(run_id: int):
        _, result = recompute(run_id)
        if Source.COUNT not in result.warehouse_map:
            raise HTTPException(404, "This run has no physical count")
        return Response(
            correction_csv(result).encode("cp1251", errors="replace"),
            media_type="text/csv; charset=windows-1251",
            headers={"Content-Disposition":
                     f'attachment; filename="stockmatch_{run_id}_1c_correction.csv"'})

    @app.get("/runs/{run_id}/result.json")
    def result_json(run_id: int):
        return JSONResponse(load(run_id)["result"])

    @app.get("/health")
    def health():
        store.ping()
        return {"status": "ok"}

    return app


TREND_RUNS = 20
RECURRING_RUNS = 10


def _history(runs: list[dict]) -> tuple[list[dict], list[dict]]:
    """Losses per run (oldest first) and products that came up short again and again."""
    runs = sorted(runs, key=lambda r: r["id"])
    trend = [{"id": r["id"],
              "short": sum(Decimal(s["amount_short"]) for s in r["result"]["summary"]),
              "missing": sum(Decimal(s["amount_missing"]) for s in r["result"]["summary"])}
             for r in runs]
    recent = runs[-RECURRING_RUNS:]
    seen: dict[tuple[str, str], dict] = {}
    for position, run in enumerate(recent):
        for ln in run["result"]["lines"]:
            if not ln["product_key"]:
                continue
            key = (ln["channel"], ln["product_key"])
            item = seen.setdefault(key, {
                "channel": ln["channel"], "name": ln["name"], "sku": ln["sku"] or ln["barcode"],
                "marks": [None] * len(recent), "count": 0, "amount": Decimal(0)})
            short = ln["status"] == "shortage"
            item["marks"][position] = "short" if short else "ok"
            if short:
                item["count"] += 1
                item["amount"] += abs(Decimal(ln["amount"] or 0))
    recurring = sorted((i for i in seen.values() if i["count"] >= 2),
                       key=lambda i: (-i["count"], -i["amount"], i["sku"]))[:10]
    return trend, recurring


def _non_negative(value: str, label: str) -> Decimal:
    try:
        number = Decimal((value or "0").replace(",", ".").strip() or "0")
    except InvalidOperation:
        raise InputError(f"{label}: not a number") from None
    if not number.is_finite() or number < 0:
        raise InputError(f"{label}: must be zero or more")
    if number > 1_000_000:
        raise InputError(f"{label}: too large")
    return number

