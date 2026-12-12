import pytest
from fastapi.testclient import TestClient

from stockmatch.web.app import create_app, money, qty, signed
from stockmatch.web.security import SecurityConfig
from stockmatch.web.visuals import ean13_modules, ean13_svg, strip_buckets, strip_svg

ONEC = ("Номенклатура;Артикул;Штрихкод;Склад;Количество;Себестоимость\n"
        "Кружка керамическая 350 мл белая;KR-1;4600000000008;Основной склад;10;100\n"
        "Термос стальной 1 л;TH-1;;Основной склад;4;500\n"
        "Плед флисовый 130x170 серый;PL-1;;Склад Ozon;6;900\n").encode()
COUNT = "Артикул;Факт\nKR-1;8\nTH-1;4\nZZ-9;1\n".encode()
OZON = "Артикул;Название товара;Доступно к продаже\nNEW-7;Плед флисовый 130x170 серый;6\n".encode()


class Client(TestClient):
    """Test client that sends the CSRF token like the panel's own forms do."""

    def post(self, url, data=None, **kwargs):
        data = dict(data or {})
        if "csrf_token" not in data:
            if not self.cookies.get("sm_csrf"):
                self.get("/health")
            data["csrf_token"] = self.cookies.get("sm_csrf")
        return super().post(url, data=data, **kwargs)


def make_app(path, **security):
    return create_app(path, ":memory:",
                      SecurityConfig(allowed_hosts=["testserver"], **security))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    app = make_app(tmp_path_factory.mktemp("data"))
    with Client(app) as c:
        yield c


def upload(client, **files):
    payload = {name: (f"{name}.csv", data, "text/csv") for name, data in files.items()}
    return client.post("/runs", files=payload, data={"tolerance_units": "0",
                                                     "include_reserved": "on",
                                                     "include_in_transit": "on"},
                       follow_redirects=False)


def test_home_and_health(client):
    assert client.get("/health").json()["status"] == "ok"
    page = client.get("/")
    assert page.status_code == 200
    assert "Reconcile stock" in page.text and "Try demo data" in page.text


def test_upload_run_and_pages(client):
    response = upload(client, onec=ONEC, count=COUNT, ozon=OZON)
    assert response.status_code == 303
    url = response.headers["location"]
    page = client.get(url)
    assert page.status_code == 200
    assert "Physical count" in page.text and "Shortage" in page.text
    assert 'class="strip"' in page.text and 'class="ean"' in page.text  # both moments render
    assert "KR-1" in client.get(url + "?status=shortage").text
    assert "TH-1" not in client.get(url + "?status=shortage").text
    assert "ZZ-9" in client.get(url + "?q=zz").text
    assert client.get(url + "?status=all&page=99").status_code == 200

    data = client.get(url + "/result.json").json()
    statuses = {(ln["channel"], ln["sku"] or ln["channel_sku"]): ln["status"]
                for ln in data["lines"]}
    assert statuses[("count", "KR-1")] == "shortage"
    assert statuses[("ozon", "PL-1")] == "review"

    xlsx = client.get(url + "/report.xlsx")
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    correction = client.get(url + "/correction.csv")
    assert correction.content.decode("cp1251").startswith("Склад;Артикул")


def test_review_accept_is_remembered_and_reject_is_not_suggested(client):
    url = upload(client, onec=ONEC, ozon=OZON).headers["location"]
    review = client.get(url + "/review")
    assert "Плед флисовый" in review.text and "Same product" in review.text
    response = client.post(url + "/review", data={"channel": "ozon", "channel_sku": "NEW-7",
                                                  "product_key": "PL1", "decision": "accept"},
                           follow_redirects=False)
    assert response.status_code == 303
    lines = client.get(url + "/result.json").json()["lines"]
    (line,) = [ln for ln in lines if ln["channel_sku"] == "NEW-7"]
    assert (line["status"], line["method"]) == ("match", "alias")
    # A new run uses the remembered match straight away.
    url2 = upload(client, onec=ONEC, ozon=OZON).headers["location"]
    lines2 = client.get(url2 + "/result.json").json()["lines"]
    assert [ln["method"] for ln in lines2 if ln["channel_sku"] == "NEW-7"] == ["alias"]


def test_reject_turns_suggestion_into_not_in_onec(tmp_path):
    app = make_app(tmp_path)
    with Client(app) as c:
        url = upload(c, onec=ONEC, ozon=OZON).headers["location"]
        c.post(url + "/review", data={"channel": "ozon", "channel_sku": "NEW-7",
                                      "product_key": "PL1", "decision": "reject"})
        lines = c.get(url + "/result.json").json()["lines"]
        statuses = {ln["channel_sku"] or ln["sku"]: ln["status"] for ln in lines}
        assert statuses["NEW-7"] == "not_in_onec"
        assert statuses["PL-1"] == "missing_in_channel"
        assert "nothing to confirm" in c.get(url).text.lower()


def test_review_rejects_bad_input(client):
    url = upload(client, onec=ONEC, ozon=OZON).headers["location"]
    bad = client.post(url + "/review", data={"channel": "onec", "channel_sku": "x",
                                             "product_key": "y", "decision": "accept"})
    assert bad.status_code == 400


@pytest.mark.parametrize("files, message", [
    ({"count": COUNT}, "Add the 1C stock report"),
    ({"onec": ONEC}, "at least one file"),
    ({"onec": b"a;b\n1;2\n", "count": COUNT}, "could not find columns"),
    ({"onec": ONEC, "ozon": "Артикул продавца;Баркод;Количество\nA;1;1\n".encode()},
     "looks like a Wildberries file"),
])
def test_upload_errors_are_shown_on_the_form(client, files, message):
    response = upload(client, **files)
    assert response.status_code == 400
    assert message in response.text


def test_bad_extension_and_tolerance(client):
    response = client.post("/runs", files={"onec": ("1c.pdf", b"%PDF", "application/pdf"),
                                           "count": ("c.csv", COUNT, "text/csv")})
    assert response.status_code == 400 and "use .xlsx or .csv" in response.text
    response = client.post("/runs", files={"onec": ("1c.csv", ONEC, "text/csv"),
                                           "count": ("c.csv", COUNT, "text/csv")},
                           data={"tolerance_units": "-1"})
    assert response.status_code == 400 and "zero or more" in response.text


def test_warehouse_map_from_form(client):
    onec = "Номенклатура;Артикул;Склад;Количество\nКружка;KR-1;Маркет;3\n".encode()
    ozon = "Артикул;Доступно к продаже\nKR-1;3\n".encode()
    response = client.post("/runs", files={"onec": ("1c.csv", onec, "text/csv"),
                                           "ozon": ("o.csv", ozon, "text/csv")},
                           data={"map_ozon": "маркет"}, follow_redirects=False)
    assert response.status_code == 303
    data = client.get(response.headers["location"] + "/result.json").json()
    assert data["warehouse_map"]["ozon"] == ["Маркет"]


def test_demo_delete_and_missing(client):
    response = client.post("/demo", follow_redirects=False)
    url = response.headers["location"]
    page = client.get(url)
    assert "Largest shortages" in page.text and "Needs review" in page.text
    assert client.post(url + "/delete", follow_redirects=False).status_code == 303
    assert client.get(url).status_code == 404
    assert client.get("/runs/99999/report.xlsx").status_code == 404


def test_correction_needs_count(client):
    url = upload(client, onec=ONEC, ozon=OZON).headers["location"]
    assert client.get(url + "/correction.csv").status_code == 404


def test_formatting_helpers():
    assert money("-1234567.5") == "−1 234 567,50 ₽"
    assert money(0) == "0,00 ₽"
    assert qty("12.000") == "12" and qty("-3") == "−3" and qty("1.5") == "1,5"
    assert signed("2") == "+2" and signed("-2") == "−2" and signed("0") == "0"


def test_ean13_modules_and_svg():
    modules = ean13_modules("4006381333931")
    assert modules is not None and len(modules) == 95
    assert modules.startswith("101") and modules.endswith("101") and modules[45:50] == "01010"
    assert ean13_modules("4006381333932") is None
    assert "<rect" in ean13_svg("4006381333931") and ean13_svg("123") == ""


def test_strip_buckets_take_the_worst_status():
    statuses = ["match"] * 10 + ["shortage"] + ["match"] * 9
    buckets = strip_buckets(statuses, columns=4)
    assert [b["status"] for b in buckets] == ["match", "match", "shortage", "match"]
    assert buckets[2]["problems"] == 1
    assert strip_buckets([]) == [] and strip_svg([]) == ""
    assert strip_svg(["review"]).count("<rect") == 1


def test_trends_appear_after_two_runs_and_name_repeat_shortages(tmp_path):
    from stockmatch.web.app import _history

    app = make_app(tmp_path)
    with Client(app) as c:
        c.post("/demo")
        assert "Losses per run" not in c.get("/").text
        c.post("/demo")
        c.post("/demo")
        page = c.get("/").text
    assert "Losses per run" in page and "Short again and again" in page
    assert 'class="trend"' in page and "mark-dot short" in page
    runs = app.state.store.list_runs(10)
    trend, recurring = _history(runs)
    assert [p["id"] for p in trend] == sorted(p["id"] for p in trend)
    assert recurring and all(item["count"] >= 2 for item in recurring)


def test_demo_week_zero_is_unchanged_and_later_weeks_differ(tmp_path):
    from stockmatch.demo import generate

    a = generate(tmp_path / "a", week=0)["count"].read_bytes()
    b = generate(tmp_path / "b")["count"].read_bytes()
    c = generate(tmp_path / "c", week=3)["count"].read_bytes()
    assert a == b and a != c
