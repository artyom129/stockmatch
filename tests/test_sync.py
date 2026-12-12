"""Marketplace APIs, Telegram and `stockmatch sync`, against local fakes."""

import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from stockmatch.cli import main
from stockmatch.marketplaces import fetch_ozon, fetch_wb
from stockmatch.models import Source
from stockmatch.notify import send_telegram, summary_text
from stockmatch.readers import read_source
from stockmatch.sync import Endpoints, load_config, run_sync
from stockmatch.tables import InputError
from stockmatch.transport import SecureHTTP

# Fake credentials for the local fake servers. They are built at run time so that no
# string in the repository looks like a real key to secret scanners.
OZON_KEY = "fake-ozon-key-" + "0" * 8
WB_TOKEN = "fake-wb-token-" + "0" * 8
TG_TOKEN = "123456789:" + "FAKE" + "x" * 31

OZON_ROWS = [
    {"sku": 1001, "item_code": "KR-1", "item_name": "Кружка белая", "warehouse_name": "Хоругвино",
     "free_to_sell_amount": 7, "promised_amount": 0, "reserved_amount": 1},
    {"sku": 1002, "item_code": "TH-1", "item_name": "Термос", "warehouse_name": "Хоругвино",
     "free_to_sell_amount": 4, "promised_amount": 0, "reserved_amount": 0},
    {"sku": 1003, "item_code": "=HYPERLINK(1)", "item_name": "x", "warehouse_name": "Тверь",
     "free_to_sell_amount": 1, "promised_amount": 0, "reserved_amount": 0},
]
WB_PAGE_1 = [{"supplierArticle": "PL-1", "nmId": 5, "barcode": "4600000000008", "subject": "Плед",
              "warehouseName": "Коледино", "quantity": 3, "inWayToClient": 1,
              "lastChangeDate": "2026-12-01T10:00:00"}]


class Fake(BaseHTTPRequestHandler):
    calls: list = []
    wb_pages = 1

    def log_message(self, *args):
        pass

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        path = urlsplit(self.path).path
        Fake.calls.append((path, dict(self.headers), body))
        if path == "/v2/analytics/stock_on_warehouses":
            if self.headers.get("Api-Key") != OZON_KEY or self.headers.get("Client-Id") != "777":
                return self._json(403, {"message": "invalid Api-Key"})
            rows = OZON_ROWS[body["offset"]:body["offset"] + body["limit"]]
            return self._json(200, {"result": {"rows": rows}})
        if path == f"/bot{TG_TOKEN}/sendMessage":
            return self._json(200, {"ok": True})
        if path.startswith("/bot"):
            return self._json(401, {"ok": False, "description": "Unauthorized"})
        if path == "/moved":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/steal")
            self.end_headers()
            return None
        return self._json(404, {})

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        Fake.calls.append((url.path, dict(self.headers), query))
        if url.path == "/api/v1/supplier/stocks":
            if self.headers.get("Authorization") != WB_TOKEN:
                return self._json(401, {"errors": ["unauthorized"]})
            return self._json(200, WB_PAGE_1)
        return self._json(404, {})


@pytest.fixture(scope="module")
def base():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def test_ozon_pages_and_headers(base):
    Fake.calls.clear()
    rows = fetch_ozon("777", OZON_KEY, base_url=base, page_size=2)
    assert [r["offer_id"] for r in rows] == ["KR-1", "TH-1", "=HYPERLINK(1)"]
    offsets = [b["offset"] for p, _, b in Fake.calls if p.startswith("/v2")]
    assert offsets == [0, 2]


def test_ozon_csv_reads_back_and_defuses_formulas(base, tmp_path):
    from stockmatch.marketplaces import OZON_HEADERS, write_rows

    path = write_rows(fetch_ozon("777", OZON_KEY, base_url=base), OZON_HEADERS,
                      tmp_path / "o.csv")
    assert "'=HYPERLINK" in path.read_text(encoding="utf-8-sig")
    stock = read_source(path, Source.OZON)
    assert {(r.sku, r.qty, r.reserved) for r in stock} >= {("KR-1", 7, 1), ("TH-1", 4, 0)}


def test_wb_rows_read_back(base, tmp_path):
    from stockmatch.marketplaces import WB_HEADERS, write_rows

    path = write_rows(fetch_wb(WB_TOKEN, base_url=base), WB_HEADERS, tmp_path / "w.csv")
    stock = read_source(path, Source.WB)
    assert stock[0].sku == "PL-1" and stock[0].qty == 3 and stock[0].in_transit == 1


def test_wrong_keys_give_a_message_without_the_key(base):
    with pytest.raises(InputError) as ozon:
        fetch_ozon("777", "wrong-key", base_url=base)
    assert "rejected the key" in str(ozon.value) and "wrong-key" not in str(ozon.value)
    with pytest.raises(InputError, match="rejected the key"):
        fetch_wb("bad", base_url=base)
    with pytest.raises(InputError) as tg:
        send_telegram("123456789:" + "B" * 35, "-100123", "hi", base_url=base)
    assert "B" * 35 not in str(tg.value)


@pytest.mark.parametrize("client_id, key", [("abc", OZON_KEY), ("777", ""), ("777", "a\r\nb")])
def test_ozon_inputs_are_checked(client_id, key):
    with pytest.raises(InputError):
        fetch_ozon(client_id, key)


def test_transport_refuses_http_redirects_and_credentials_in_url(base):
    with pytest.raises(InputError, match="https"):
        SecureHTTP("http://api-seller.ozon.ru", "Ozon")
    with pytest.raises(InputError, match="plain API address"):
        SecureHTTP("https://user:pw@api-seller.ozon.ru", "Ozon")
    with pytest.raises(InputError, match="redirect"):
        SecureHTTP(base, "Ozon").call("POST", "/moved", body={})


@pytest.mark.parametrize("token, chat", [("nope", "-100123"), (TG_TOKEN, "chat; rm -rf"),
                                         (TG_TOKEN + "/../x", "-100123")])
def test_telegram_inputs_are_checked(token, chat):
    with pytest.raises(InputError):
        send_telegram(token, chat, "hi")


def test_secrets_in_config_are_refused(tmp_path):
    for body in ('[onec]\nfile = "a.csv"\npassword = "x"\n',
                 '[ozon]\nclient_id = "1"\napi_key = "x"\n[onec]\nfile="a"\n',
                 '[notify]\ntelegram_token = "x"\n[onec]\nfile="a"\n'):
        path = tmp_path / "c.toml"
        path.write_text(body, encoding="utf-8")
        with pytest.raises(InputError, match="secrets"):
            load_config(path)
    path.write_text('[evil]\nx = 1\n[onec]\nfile="a"\n', encoding="utf-8")
    with pytest.raises(InputError, match="unknown section"):
        load_config(path)


def test_sync_end_to_end(base, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STOCKMATCH_OZON_API_KEY", OZON_KEY)
    monkeypatch.setenv("STOCKMATCH_WB_TOKEN", WB_TOKEN)
    monkeypatch.setenv("STOCKMATCH_TELEGRAM_TOKEN", TG_TOKEN)
    (tmp_path / "1c.csv").write_text(
        "Номенклатура;Артикул;Штрихкод;Склад;Количество;Себестоимость\n"
        "Кружка белая;KR-1;;Склад Ozon;10;100\n"
        "Термос;TH-1;;Склад Ozon;4;500\n"
        "Плед;PL-1;4600000000008;Склад Wildberries;4;900\n", encoding="utf-8")
    config = tmp_path / "stockmatch.toml"
    config.write_text('[onec]\nfile = "1c.csv"\n[ozon]\nclient_id = "777"\n[wb]\nenabled = true\n'
                      '[output]\ndir = "reports"\npanel_data_dir = "panel"\n'
                      '[notify]\ntelegram_chat = "-1001234567890"\n', encoding="utf-8")
    Fake.calls.clear()
    result, out_dir = run_sync(config, endpoints=Endpoints(ozon=base, wb=base, telegram=base),
                               now=datetime(2026, 12, 12, 3, 0))
    assert (out_dir / "stockmatch_report.xlsx").exists()
    assert out_dir.name == "2026-12-12_0300"
    kr = next(ln for ln in result.lines if ln.sku == "KR-1")
    assert kr.status.value == "shortage" and kr.channel_qty == 8  # 7 free + 1 reserved
    sent = [b for p, _, b in Fake.calls if p.endswith("/sendMessage")]
    assert len(sent) == 1 and "Кружка белая" in sent[0]["text"]
    assert sent[0]["chat_id"] == "-1001234567890"
    from stockmatch.web.store import Store

    store = Store(tmp_path / "panel")
    assert store.list_runs()[0]["label"].startswith("Sync: 1C vs Ozon")
    store.close()


def test_sync_cli_needs_env(tmp_path, monkeypatch):
    monkeypatch.delenv("STOCKMATCH_OZON_API_KEY", raising=False)
    (tmp_path / "1c.csv").write_text("Номенклатура;Количество\nКружка;1\n", encoding="utf-8")
    config = tmp_path / "s.toml"
    config.write_text('[onec]\nfile = "1c.csv"\n[ozon]\nclient_id = "777"\n', encoding="utf-8")
    assert main(["sync", "--config", str(config)]) == 1


def test_summary_text_is_plain_and_short():
    from conftest import onec, row

    from stockmatch.reconcile import reconcile

    result = reconcile([onec("K1", 10, name="<b>Кружка</b>", cost=100)],
                       {Source.COUNT: [row(Source.COUNT, "K1", 3)]})
    text = summary_text(result, "test")
    assert "Physical count" in text and "700 ₽" in text and len(text) <= 4000


def test_example_config_has_no_secrets_and_loads():
    from pathlib import Path

    config = load_config(Path(__file__).parent.parent / "examples" / "stockmatch.toml")
    assert config["ozon"]["client_id"] and "api_key" not in config["ozon"]
