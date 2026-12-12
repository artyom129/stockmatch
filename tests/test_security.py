"""Every hole closed in 1.1 has a test that tries to open it again."""

import argparse
import io
import zipfile

import pytest
from openpyxl import Workbook
from test_web import COUNT, ONEC, Client, make_app

from stockmatch.cli import security_from_args
from stockmatch.report import _safe
from stockmatch.tables import InputError, read_rows
from stockmatch.web.app import create_app
from stockmatch.web.security import (
    CSP,
    SecurityConfig,
    Sessions,
    hash_password,
    safe_next,
    verify_password,
)
from stockmatch.web.store import clean_filename

PASSWORD = "correct horse battery"


@pytest.fixture
def client(tmp_path):
    with Client(make_app(tmp_path)) as c:
        yield c


@pytest.fixture
def locked(tmp_path):
    with Client(make_app(tmp_path, password_hash=hash_password(PASSWORD))) as c:
        yield c


def login(client, password=PASSWORD, next_="/"):
    return client.post("/login", data={"password": password, "next": next_},
                       follow_redirects=False)


# --- passwords and sessions ----------------------------------------------------


def test_password_hash_roundtrip_and_bad_input():
    stored = hash_password(PASSWORD)
    assert stored.startswith("scrypt$") and PASSWORD not in stored
    assert verify_password(PASSWORD, stored)
    assert not verify_password(PASSWORD + "!", stored)
    assert hash_password(PASSWORD) != stored  # random salt
    for broken in ("", "plain", "md5$1$2$3$4$5", "scrypt$99999999$8$1$AA==$AA==",
                   "scrypt$16384$8$1$!!$!!"):
        assert not verify_password(PASSWORD, broken)


def test_session_tokens_are_signed_expire_and_revoke():
    config = SecurityConfig(password_hash=hash_password(PASSWORD), session_hours=1)
    sessions = Sessions(config)
    token = sessions.issue()
    assert sessions.valid(token)
    issued, nonce, sig = token.split(".")
    assert not sessions.valid(f"{int(issued) + 1}.{nonce}.{sig}")
    assert not sessions.valid(f"{int(issued) - 7200}.{nonce}.{sig}")
    assert not sessions.valid("garbage") and not sessions.valid(None)
    # Another secret or another password: old cookies stop working.
    assert not Sessions(SecurityConfig(password_hash=config.password_hash)).valid(token)
    sessions.revoke(token)
    assert not sessions.valid(token)


@pytest.mark.parametrize("target, expected", [
    ("/runs/3?page=2", "/runs/3?page=2"),
    ("//evil.example/x", "/"),
    ("https://evil.example", "/"),
    ("/\\evil.example", "/"),
    ("/x\r\nSet-Cookie: a=b", "/"),
    ("", "/"),
])
def test_login_redirect_stays_on_site(target, expected):
    assert safe_next(target) == expected


# --- login gate ----------------------------------------------------------------------


def test_everything_but_login_health_static_needs_a_session(locked):
    page = locked.get("/", headers={"accept": "text/html"}, follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].startswith("/login?next=")
    assert locked.get("/runs/1/result.json").status_code == 401
    assert locked.post("/demo", follow_redirects=False).status_code == 401
    assert locked.get("/health").status_code == 200
    assert locked.get("/static/app.css").status_code == 200
    assert locked.get("/login").status_code == 200


def test_login_logout_and_lockout(locked):
    wrong = login(locked, "nope")
    assert wrong.status_code == 401 and "Wrong password" in wrong.text
    good = login(locked, next_="//evil.example")
    assert good.status_code == 303 and good.headers["location"] == "/"
    cookie = good.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert locked.get("/").status_code == 200
    assert "Log out" in locked.get("/").text
    session = locked.cookies.get("sm_session")
    assert locked.post("/logout", follow_redirects=False).status_code == 303
    # The old cookie is dead even if someone kept a copy.
    locked.cookies.set("sm_session", session)
    assert locked.get("/runs/1/result.json").status_code == 401

    for _ in range(5):
        login(locked, "nope")
    blocked = login(locked)  # even the right password waits out the lockout
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0


# --- CSRF, Host, headers, body size ----------------------------------------------


def test_forms_without_a_valid_token_are_refused(client):
    assert client.post("/demo", data={"csrf_token": "forged"},
                       follow_redirects=False).status_code == 403
    client.cookies.clear()
    no_cookie = client.post("/demo", data={"csrf_token": "x" * 43}, follow_redirects=False)
    assert no_cookie.status_code == 403


@pytest.mark.parametrize("headers", [
    {"origin": "https://evil.example"},
    {"origin": "null"},
    {"sec-fetch-site": "cross-site"},
    {"referer": "https://evil.example/page"},
])
def test_cross_site_posts_are_refused(client, headers):
    client.get("/health")
    response = client.post("/demo", headers=headers, follow_redirects=False)
    assert response.status_code == 403


def test_same_origin_post_passes(client):
    response = client.post("/demo", headers={"origin": "http://testserver",
                                             "sec-fetch-site": "same-origin"},
                           follow_redirects=False)
    assert response.status_code == 303


def test_unknown_host_header_is_refused(client):
    assert client.get("/", headers={"host": "attacker.example"}).status_code == 400


def test_security_headers_and_no_cache(client):
    response = client.get("/")
    assert response.headers["content-security-policy"] == CSP
    assert "frame-ancestors 'none'" in CSP and "unsafe-inline" not in CSP
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    assert "server" not in response.headers or "uvicorn" not in response.headers["server"]
    assert "googleapis" not in response.text and 'style="' not in response.text
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert "version" not in client.get("/health").json()


def test_request_body_cap(tmp_path):
    with Client(make_app(tmp_path, max_body=10_000)) as c:
        big = c.post("/runs", files={"onec": ("1c.csv", b"x" * 20_000, "text/csv")})
        assert big.status_code == 413


# --- uploads -------------------------------------------------------------------------


def upload(client, name, data):
    return client.post("/runs", files={"onec": (name, data, "text/csv"),
                                       "count": ("count.csv", COUNT, "text/csv")})


def test_content_must_match_the_extension(client):
    assert "not an Excel workbook" in upload(client, "1c.xlsx", b"<html>hi</html>").text
    assert "binary data" in upload(client, "1c.csv", ONEC + b"\x00\x01").text


def test_uploaded_name_is_cleaned_and_never_used_as_a_path(client, tmp_path):
    response = upload(client, "..\\..\\evil\u202egpj.csv", ONEC)
    assert response.status_code == 200
    data = client.get(str(response.url).rstrip("/") + "/result.json")
    assert data.status_code == 200
    assert not (tmp_path / "evil.csv").exists()
    assert clean_filename("../../a\u202eb\x00c.csv") == "abc.csv"
    assert clean_filename("C:\\Users\\x\\1c.xlsx") == "1c.xlsx"
    assert clean_filename("...") == "file"


def zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_zip_bomb_is_refused_before_unpacking():
    bomb = zip_bytes({"xl/worksheets/sheet1.xml": b"\0" * (4 * 1024 * 1024)})
    with pytest.raises(InputError, match="suspiciously large"):
        read_rows("bomb.xlsx", bomb)


def real_workbook() -> dict[str, bytes]:
    book = Workbook()
    book.active.append(["Номенклатура", "Количество"])
    book.active.append(["Кружка", 1])
    buffer = io.BytesIO()
    book.save(buffer)
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


@pytest.mark.parametrize("doctype", [
    # billion laughs
    b'<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>',
    # external entity (XXE)
    b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>',
])
def test_xml_entities_in_xlsx_are_refused(doctype):
    parts = real_workbook()
    sheet = parts["xl/worksheets/sheet1.xml"]
    head, _, rest = sheet.partition(b"?>")
    parts["xl/worksheets/sheet1.xml"] = head + b"?>" + doctype + rest
    with pytest.raises(InputError):
        read_rows("evil.xlsx", zip_bytes(parts))


def test_row_limit(monkeypatch):
    import stockmatch.tables as tables

    monkeypatch.setattr(tables, "MAX_ROWS", 10)
    with pytest.raises(InputError, match="more than 10 rows"):
        read_rows("big.csv", ("a;b\n" * 50).encode())


@pytest.mark.parametrize("text", ["=HYPERLINK(\"http://x\")", " =1+1", "+7", "-1+1", "@SUM(A1)",
                                  "\tcmd", "\uff1d1+1", "\n=1"])
def test_formula_like_text_is_escaped(text):
    assert _safe(text).startswith("'")


def test_plain_text_is_left_alone():
    assert _safe("Кружка 350 мл") == "Кружка 350 мл" and _safe(5) == 5


# --- serve ---------------------------------------------------------------------------


def serve_args(**kw):
    base = dict(host="127.0.0.1", allowed_host=None, secure_cookies=False, password_file=None,
                ssl_certfile=None, ssl_keyfile=None, insecure_http=False)
    return argparse.Namespace(**{**base, **kw})


def test_network_bind_needs_a_password(monkeypatch, tmp_path):
    monkeypatch.delenv("STOCKMATCH_PASSWORD", raising=False)
    monkeypatch.delenv("STOCKMATCH_PASSWORD_HASH", raising=False)
    assert not security_from_args(serve_args()).auth_enabled
    with pytest.raises(InputError, match="password"):
        security_from_args(serve_args(host="192.168.1.20"))
    secret = tmp_path / "pw.txt"
    secret.write_text(PASSWORD, encoding="utf-8")
    # A password alone is not enough on the network: it would cross the LAN readable.
    with pytest.raises(InputError, match="plain http"):
        security_from_args(serve_args(host="192.168.1.20", password_file=str(secret)))
    config = security_from_args(serve_args(host="192.168.1.20", password_file=str(secret),
                                           secure_cookies=True))
    assert config.auth_enabled and "192.168.1.20" in config.allowed_hosts
    tls = security_from_args(serve_args(host="192.168.1.20", password_file=str(secret),
                                        ssl_certfile=str(secret), ssl_keyfile=str(secret)))
    assert tls.secure_cookies
    assert security_from_args(serve_args(host="192.168.1.20", password_file=str(secret),
                                         insecure_http=True)).auth_enabled
    with pytest.raises(InputError, match="allowed-host"):
        security_from_args(serve_args(host="0.0.0.0", password_file=str(secret),
                                      secure_cookies=True))
    monkeypatch.setenv("STOCKMATCH_SECRET", "short")
    with pytest.raises(InputError, match="32"):
        security_from_args(serve_args())


@pytest.mark.parametrize("value", ["nan", "NaN", "sNaN", "Infinity", "-inf", "1e999999",
                                   float("nan"), float("inf"), 10 ** 15])
def test_non_finite_and_absurd_numbers_are_refused(value):
    from stockmatch.normalize import parse_number

    with pytest.raises(ValueError):
        parse_number(value)


def test_nan_quantity_in_a_file_is_a_clear_error():
    from stockmatch.models import Source
    from stockmatch.readers import read_source

    data = "Номенклатура;Артикул;Количество" + chr(10) + "Кружка;KR-1;nan" + chr(10)
    data = data.encode()
    with pytest.raises(InputError, match="quantity is not a number"):
        read_source("1c.csv", Source.ONEC, data)


# --- found by attacking the panel (12.12.2026) ---------------------------------------


@pytest.mark.parametrize("code", ["1e+999999", "1E+100000000", "4.6e+999"])
def test_barcode_with_a_huge_exponent_is_junk_not_a_hang(code):
    from stockmatch.normalize import barcode_key

    assert barcode_key(code) == ""
    assert barcode_key("4.60123456789E+12") == "4601234567890"


def test_tiny_exponent_does_not_explode_into_zeros():
    from stockmatch.normalize import parse_number

    assert str(parse_number("1e-999999999")) == "0.000000"
    assert parse_number("0.30000000000000004") == parse_number("0.3")


def test_control_characters_do_not_break_the_excel_report(tmp_path):
    from stockmatch import run_files
    from stockmatch.normalize import clean_text
    from stockmatch.report import write_excel

    onec = tmp_path / "1c.csv"
    onec.write_bytes("Номенклатура;Артикул;Количество\nКруж\x0bка\x01‮;K1;5\n".encode())
    count = tmp_path / "c.csv"
    count.write_bytes("Артикул;Наименование;Факт\nK2;Bad\x02name;3\n".encode())
    write_excel(run_files(onec, count=count), io.BytesIO())
    assert clean_text("a\x00b\x1bc​d") == "abcd"


@pytest.mark.parametrize("value", ["1e999999", "NaN", "-1", "2000000"])
def test_absurd_tolerance_is_a_form_error_and_leaves_no_run(client, value):
    response = client.post("/runs", files={"onec": ("1c.csv", ONEC, "text/csv"),
                                           "count": ("c.csv", COUNT, "text/csv")},
                           data={"tolerance_pct": value})
    assert response.status_code == 400
    store = client.app.state.store
    assert store._query("SELECT COUNT(*) FROM runs")[0][0] == 0


@pytest.mark.parametrize("run_id", ["99999999999999999999999", "0", "-5"])
def test_out_of_range_run_ids_are_404(client, run_id):
    assert client.get(f"/runs/{run_id}").status_code in (404, 422)
    assert client.get(f"/runs/{run_id}/result.json").status_code in (404, 422)


def test_cross_site_post_is_refused_before_the_body_is_read(client):
    sent = []

    def body():
        for _ in range(200):
            sent.append(1)
            yield b"x" * 1024 * 1024

    response = client.post("/runs", content=body(), headers={
        "origin": "https://evil.example", "content-type": "multipart/form-data; boundary=x"})
    assert response.status_code == 403 and len(sent) < 200


def test_chunked_body_over_the_cap_is_cut_off(tmp_path):
    with Client(make_app(tmp_path, max_body=2 * 1024 * 1024)) as c:
        c.get("/health")

        def body():
            yield (b"--x\r\nContent-Disposition: form-data; name=\"onec\"; "
                   b"filename=\"a.csv\"\r\n\r\n")
            for _ in range(10):
                yield b"y" * 1024 * 1024
            yield b"\r\n--x--\r\n"

        response = c.post("/runs", content=body(),
                          headers={"content-type": "multipart/form-data; boundary=x"})
        assert response.status_code in (400, 413)
        assert c.get("/health").status_code == 200


def test_odata_rejects_overflowing_numbers_and_nested_json():
    from stockmatch import onec_odata

    with pytest.raises(InputError):
        onec_odata._number("1e999999")
    client = onec_odata.ODataClient(onec_odata.ODataSettings("https://1c.example.ru/o", "u", "p"))
    chunks = [b"[" * 200_000, b""]

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size):
            return chunks.pop(0)

    client._opener.open = lambda *a, **k: Answer()
    with pytest.raises(InputError, match="not JSON"):
        client.get("Catalog_X")


# --- findings of the security-audit skill run (12.12.2026) -------------------------


def test_lying_xlsx_dimension_is_not_padded():
    """F-7eaa7f81a6: 5 KB file claiming A1:XFD1048576 with a cell near row 1 000 000."""
    import time

    parts = real_workbook()
    sheet = (b'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.'
             b'openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:XFD1048576"/>'
             b'<sheetData><row r="1"><c r="A1"><v>1</v></c></row><row r="999999">'
             b'<c r="A999999"><v>1</v></c></row></sheetData></worksheet>')
    parts["xl/worksheets/sheet1.xml"] = sheet
    started = time.perf_counter()
    with pytest.raises(InputError, match="cells"):
        read_rows("pad.xlsx", zip_bytes(parts))
    assert time.perf_counter() - started < 5  # was about 56 s before the fix


def test_cell_budget(monkeypatch):
    import stockmatch.tables as tables

    monkeypatch.setattr(tables, "MAX_CELLS", 100)
    with pytest.raises(InputError, match="more than 100 cells"):
        read_rows("wide.csv", ((";" * 20 + "\n") * 10).encode())


def test_fuzzy_matching_has_a_work_budget(monkeypatch):
    """F-ae5e779adb: shared trigrams times unmatched rows must not run for hours."""
    from conftest import onec, row

    from stockmatch.models import Source
    from stockmatch.reconcile import Matcher, reconcile

    monkeypatch.setattr(Matcher, "WORK_BUDGET", 5_000)
    products = [onec(f"P{i}", 1, name=f"Кружка керамическая белая {i}") for i in range(300)]
    channel = [row(Source.COUNT, f"X{i}", 1, name=f"Кружка керамическая белая {i}x")
               for i in range(300)]
    result = reconcile(products, {Source.COUNT: channel})
    assert any("stopped early" in w for w in result.warnings)


def test_long_names_are_cut_for_matching():
    from stockmatch.normalize import name_similarity, trigrams

    assert len(trigrams("я" * 100_000)) < 10
    assert name_similarity("Кружка" + "я" * 50_000, "Кружка" + "я" * 50_000) == 1.0


def test_warehouse_names_in_summary_are_escaped(tmp_path):
    """F-6b9af0eab3."""
    from openpyxl import load_workbook

    from stockmatch import run_files
    from stockmatch.report import write_excel

    onec = tmp_path / "1c.csv"
    onec.write_bytes("Номенклатура;Артикул;Склад;Количество\n"
                     "Кружка;K1;=HYPERLINK(1) Ozon;5\n".encode())
    ozon = tmp_path / "o.csv"
    ozon.write_bytes("Артикул;Название товара;Доступно к продаже\nK1;Кружка;5\n".encode())
    buffer = io.BytesIO()
    write_excel(run_files(onec, ozon=ozon), buffer)
    book = load_workbook(io.BytesIO(buffer.getvalue()))
    texts = [c.value for sheet in book for r in sheet.iter_rows() for c in r
             if isinstance(c.value, str)]
    assert not any(t.startswith("=") for t in texts)


def test_fetch_1c_barcode_keeps_digits_only(tmp_path):
    """F-e4ef274876."""
    from stockmatch.onec_odata import write_stock_csv

    path = write_stock_csv([{"sku": "K1", "barcode": "=cmd|' /c calc'!A1", "name": "n",
                             "warehouse": "w", "qty": "1", "unit": "", "cost": ""}],
                           tmp_path / "s.csv")
    assert "'=cmd" in path.read_text(encoding="utf-8-sig")


def test_login_limit_holds_under_parallel_requests(tmp_path):
    """F-5ba3cc75b0: a burst of parallel guesses gets no more than the limit."""
    from concurrent.futures import ThreadPoolExecutor

    with Client(make_app(tmp_path, password_hash=hash_password(PASSWORD))) as c:
        c.get("/health")
        token = c.cookies.get("sm_csrf")

        def guess(i):
            return c.post("/login", data={"password": f"guess{i}", "csrf_token": token},
                          follow_redirects=False).status_code

        with ThreadPoolExecutor(20) as pool:
            codes = list(pool.map(guess, range(20)))
    assert codes.count(401) == 5 and codes.count(429) == 15


def test_right_password_does_not_use_up_the_budget(locked):
    for _ in range(3):
        assert login(locked).status_code == 303
    for _ in range(4):
        login(locked, "nope")
    assert login(locked).status_code == 303


def test_login_body_is_small_before_a_session(locked):
    """F-2259243e49: strangers cannot make the panel parse megabytes."""
    locked.get("/health")
    big = locked.post("/login", data={"password": "x" * 100_000})
    assert big.status_code == 413


def test_logout_survives_a_restart(tmp_path):
    """F-51b28ab672: with a stable secret, a logged-out cookie stays dead after restart."""
    secret = b"s" * 32
    stored = hash_password(PASSWORD)
    db = str(tmp_path / "db.sqlite")
    app = create_app(tmp_path, db, SecurityConfig(allowed_hosts=["testserver"],
                                                  password_hash=stored, secret=secret))
    with Client(app) as first:
        login(first)
        session = first.cookies.get("sm_session")
        first.post("/logout")
    app.state.store.close()
    again = create_app(tmp_path, db, SecurityConfig(allowed_hosts=["testserver"],
                                                    password_hash=stored, secret=secret))
    with Client(again) as second:
        second.cookies.set("sm_session", session)
        assert second.get("/runs/1/result.json").status_code == 401


@pytest.mark.parametrize("headers, expected", [
    ({"sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors"}, 403),
    ({"sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate"}, 200),
    ({"sec-fetch-site": "same-origin", "sec-fetch-mode": "cors"}, 200),
])
def test_cross_site_subresource_gets_are_refused(client, headers, expected):
    """X-bbccacd461: another site's <img> cannot make the panel recompute reports."""
    assert client.get("/", headers=headers).status_code == expected


def test_cross_site_download_is_refused_even_as_navigation(client):
    url = client.post("/demo", follow_redirects=False).headers["location"]
    response = client.get(url + "/report.xlsx", headers={"sec-fetch-site": "cross-site",
                                                         "sec-fetch-mode": "navigate"})
    assert response.status_code == 403


def test_missing_certificate_is_a_clear_error(tmp_path):
    with pytest.raises(InputError, match="--ssl-certfile: file not found"):
        security_from_args(serve_args(ssl_certfile=str(tmp_path / "no.pem"),
                                      ssl_keyfile=str(tmp_path / "no.key")))
    cert = tmp_path / "c.pem"
    cert.write_text("x", encoding="utf-8")
    with pytest.raises(InputError, match="--ssl-keyfile: file not found"):
        security_from_args(serve_args(ssl_certfile=str(cert)))
