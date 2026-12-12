"""The 1C OData connector against a local fake of the 1C standard OData interface."""

import base64
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from stockmatch.cli import main
from stockmatch.models import Source
from stockmatch.onec_odata import ODataClient, ODataSettings, fetch_stock, write_stock_csv
from stockmatch.readers import read_source
from stockmatch.tables import InputError

USER, PASSWORD = "Обменщик", "s3cret pass"
ITEM_A = "a0000000-0000-0000-0000-000000000001"
ITEM_B = "b0000000-0000-0000-0000-000000000002"
ITEM_C = "c0000000-0000-0000-0000-000000000003"
MAIN = "d0000000-0000-0000-0000-000000000004"
OZON = "e0000000-0000-0000-0000-000000000005"
KIND = "f0000000-0000-0000-0000-000000000006"
EMPTY = "00000000-0000-0000-0000-000000000000"

DATA = {
    "AccumulationRegister_ТоварыНаСкладах/Balance": [
        # Two characteristics of the same item on one warehouse: summed.
        {"Номенклатура_Key": ITEM_A, "Склад_Key": MAIN, "ВНаличииBalance": 30},
        {"Номенклатура_Key": ITEM_A, "Склад_Key": MAIN, "ВНаличииBalance": 12},
        {"Номенклатура_Key": ITEM_A, "Склад_Key": OZON, "ВНаличииBalance": 5},
        {"Номенклатура_Key": ITEM_B, "Склад_Key": MAIN, "ВНаличииBalance": 7.5},
        {"Номенклатура_Key": ITEM_C, "Склад_Key": MAIN, "ВНаличииBalance": 0},
        {"Номенклатура_Key": EMPTY, "Склад_Key": MAIN, "ВНаличииBalance": 99},
    ],
    "Catalog_Номенклатура": [
        {"Ref_Key": ITEM_A, "Description": "Кружка керамическая 350 мл белая",
         "Артикул": "KR-350-01"},
        {"Ref_Key": ITEM_B, "Description": "=HYPERLINK(\"x\") Термос", "Артикул": "TH-750"},
        {"Ref_Key": ITEM_C, "Description": "Плед", "Артикул": "PL-1"},
    ],
    "Catalog_Склады": [
        {"Ref_Key": MAIN, "Description": "Основной склад"},
        {"Ref_Key": OZON, "Description": "Склад Ozon FBO"},
    ],
    "InformationRegister_ШтрихкодыНоменклатуры": [
        {"Штрихкод": "4600000000008", "Номенклатура_Key": ITEM_A},
        {"Штрихкод": "4690000000003", "Номенклатура_Key": ITEM_A},
    ],
    "Catalog_ВидыЦен": [{"Ref_Key": KIND, "Description": "Закупочная 'опт'"}],
    "InformationRegister_ЦеныНоменклатуры/SliceLast": [
        {"Номенклатура_Key": ITEM_A, "Цена": 118.4},
        {"Номенклатура_Key": ITEM_B, "Цена": 1240},
    ],
}


class FakeOneC(BaseHTTPRequestHandler):
    seen: list = []
    big = False

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        path = unquote(url.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        FakeOneC.seen.append((path, query, self.headers.get("Authorization")))
        if path.startswith("/elsewhere"):
            return self._send(200, {"value": []})
        if path == "/base/odata/standard.odata/moved":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.end_headers()
            return None
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if self.headers.get("Authorization") != expected:
            return self._send(401, {"odata.error": {"message": "no"}})
        if query.get("$format") != "json":
            return self._send(400, {})
        name = path.removeprefix("/base/odata/standard.odata/").split("(")[0]
        if FakeOneC.big:
            return self._send(200, {"value": [{"x": "y" * 1000}] * 2000})
        if name not in DATA:
            return self._send(404, {"odata.error": {"message": "not found"}})
        rows = DATA[name]
        if name == "Catalog_ВидыЦен":
            wanted = query["$filter"].removeprefix("Description eq ")
            rows = [r for r in rows if "'" + r["Description"].replace("'", "''") + "'" == wanted]
        if name.endswith("SliceLast"):
            assert f"guid''{KIND}''" in path
        skip, top = int(query.get("$skip", 0)), int(query.get("$top", 10 ** 6))
        return self._send(200, {"value": rows[skip:skip + top]})

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeOneC)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}/base/odata/standard.odata"
    httpd.shutdown()


def settings(url, **kw):
    return ODataSettings(url=url, user=USER, password=PASSWORD, **kw)


AT = datetime(2026, 12, 12, 23, 59, 59)


def test_stock_rows_with_barcodes_prices_and_paging(server):
    FakeOneC.seen.clear()
    rows = fetch_stock(settings(server, price_kind="Закупочная 'опт'", page_size=1), AT)
    by_key = {(r["sku"], r["warehouse"]): r for r in rows}
    assert by_key[("KR-350-01", "Основной склад")]["qty"] == "42"
    assert by_key[("KR-350-01", "Склад Ozon FBO")]["qty"] == "5"
    assert by_key[("KR-350-01", "Основной склад")]["barcode"] == "4600000000008"
    assert by_key[("KR-350-01", "Основной склад")]["cost"] == "118.4"
    assert by_key[("TH-750", "Основной склад")]["qty"] == "7.5"
    assert len(rows) == 3  # zero stock and the empty item are left out
    balance = [p for p, q, _ in FakeOneC.seen if "Balance" in p]
    assert balance == ["/base/odata/standard.odata/AccumulationRegister_ТоварыНаСкладах/"
                       "Balance(Period=datetime'2026-12-12T23:59:59')"]
    pages = [q["$skip"] for p, q, _ in FakeOneC.seen if p.endswith("Catalog_Номенклатура")]
    assert pages == ["0", "1", "2", "3"]
    # ЦеныНоменклатуры25 is not there, so the older register is used.
    assert any("ЦеныНоменклатуры25" in p for p, _, _ in FakeOneC.seen)


def test_csv_reads_back_as_a_1c_file_and_formulas_are_defused(server, tmp_path):
    rows = fetch_stock(settings(server), AT)
    path = write_stock_csv(rows, tmp_path / "1c.csv")
    assert "'=HYPERLINK" in path.read_text(encoding="utf-8-sig")
    stock = read_source(path, Source.ONEC)
    assert {(r.sku, r.warehouse, r.qty) for r in stock} >= {
        ("KR-350-01", "Основной склад", 42), ("KR-350-01", "Склад Ozon FBO", 5)}


def test_wrong_password_and_unpublished_register(server):
    with pytest.raises(InputError, match="rejected the login"):
        fetch_stock(ODataSettings(url=server, user=USER, password="wrong"), AT)
    with pytest.raises(InputError, match="not published in OData"):
        fetch_stock(settings(server, register="ОстаткиТоваров"), AT)
    with pytest.raises(InputError, match="price kind 'Розничная' not found"):
        fetch_stock(settings(server, price_kind="Розничная"), AT)


def test_redirect_is_not_followed_with_the_password(server):
    FakeOneC.seen.clear()
    with pytest.raises(InputError, match="redirect"):
        ODataClient(settings(server)).get("moved")
    assert not any(p.startswith("/elsewhere") for p, _, _ in FakeOneC.seen)


def test_answer_size_cap(server):
    FakeOneC.big = True
    try:
        with pytest.raises(InputError, match="larger than the limit"):
            fetch_stock(settings(server, max_bytes=100_000), AT)
    finally:
        FakeOneC.big = False


@pytest.mark.parametrize("url, message", [
    ("http://1c.example.ru/base/odata/standard.odata", "plain http"),
    ("https://user:pw@1c.example.ru/odata", "login into the URL"),
    ("ftp://1c.example.ru/odata", "not an OData address"),
    ("https://1c.example.ru/odata?$format=xml", "without"),
])
def test_unsafe_addresses_are_refused(url, message):
    with pytest.raises(InputError, match=message):
        ODataClient(settings(url))


def test_http_inside_a_trusted_network_needs_the_flag():
    ODataClient(settings("http://1c.local/base/odata/standard.odata", allow_http=True))


@pytest.mark.parametrize("field", ["register", "resource"])
def test_metadata_names_cannot_inject_into_the_url(field):
    with pytest.raises(InputError, match="not a metadata name"):
        ODataClient(settings("https://1c.example.ru/odata", **{field: "X/../Catalog?$x"}))


def test_cli_fetch_and_run(server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STOCKMATCH_1C_USER", USER)
    monkeypatch.setenv("STOCKMATCH_1C_PASSWORD", PASSWORD)
    out = tmp_path / "1c.csv"
    assert main(["fetch-1c", "--url", server, "--date", "2026-12-12", "-o", str(out)]) == 0
    assert "3 stock rows" in capsys.readouterr().out
    count = tmp_path / "count.csv"
    count.write_text("Артикул;Факт\nKR-350-01;40\nTH-750;7.5\n", encoding="utf-8")
    code = main(["run", "--onec", str(out), "--count", str(count),
                 "--map", "count=Основной склад", "-o", str(tmp_path / "r.xlsx")])
    assert code == 0
    assert main(["fetch-1c", "--url", server, "--date", "12.12.2026"]) == 1
