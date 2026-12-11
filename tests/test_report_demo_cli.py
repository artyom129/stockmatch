import json
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import onec, row, write_csv
from openpyxl import load_workbook

from stockmatch import run_files
from stockmatch.cli import load_aliases, main
from stockmatch.demo import generate
from stockmatch.models import Source, Status
from stockmatch.normalize import sku_key
from stockmatch.reconcile import reconcile
from stockmatch.report import (
    correction_csv,
    summarize,
    to_json,
    write_correction,
    write_excel,
)
from stockmatch.report import write_csv as write_lines_csv
from stockmatch.tables import InputError


@pytest.fixture
def small_result():
    base = [onec("=CMD()", 10, cost=100, name="=HYPERLINK(\"x\")"), onec("B-1", 5, cost="12.5")]
    count = [row(Source.COUNT, "=CMD()", 7), row(Source.COUNT, "B-1", 6)]
    return reconcile(base, {Source.COUNT: count})


def test_summary_counts_and_money(small_result):
    (item,) = summarize(small_result)
    assert item.counts[Status.SHORTAGE] == 1 and item.counts[Status.SURPLUS] == 1
    assert (item.units_short, item.units_over) == (3, 1)
    assert (item.amount_short, item.amount_over) == (Decimal("300.00"), Decimal("12.50"))
    assert item.net_amount == Decimal("-287.50")


def test_excel_sheets_and_formula_safety(small_result, tmp):
    path = write_excel(small_result, tmp / "out" / "r.xlsx")
    book = load_workbook(path)
    assert book.sheetnames == ["Summary", "Differences", "Needs review", "Not in 1C", "All lines"]
    diffs = book["Differences"]
    values = [c.value for c in diffs[2]]
    assert values[2] == "'=CMD()" and values[4].startswith("'=HYPERLINK")
    assert values[8] == -3  # numbers stay numbers


def test_correction_file_is_cp1251_with_plain_negative_numbers(small_result, tmp):
    text = correction_csv(small_result)
    lines = text.strip().split("\r\n")
    assert lines[0].startswith("Склад;Артикул;Штрихкод;Номенклатура")
    assert ";'=CMD();" in lines[1] or lines[1].split(";")[1] == "'=CMD()"
    assert lines[1].endswith(";10;7;-3;100;-300")
    assert lines[2].endswith(";5;6;1;12,50;12,50")
    path = write_correction(small_result, tmp / "c.csv")
    assert path.read_bytes().decode("cp1251").startswith("Склад")


def test_json_and_csv(small_result, tmp):
    data = to_json(small_result)
    assert data["summary"][0]["channel"] == "count"
    assert {ln["status"] for ln in data["lines"]} == {"shortage", "surplus"}
    json.dumps(data)
    text = write_lines_csv(small_result, tmp / "l.csv").read_text(encoding="utf-8-sig")
    assert text.splitlines()[0].startswith("Channel;Status;Article")


def check_known_answer(paths) -> None:
    result = run_files(paths["onec"], paths["ozon"], paths["wb"], paths["count"])
    expected = json.loads(paths["expected"].read_text(encoding="utf-8"))
    got: dict[str, dict[str, str]] = {}
    lines_per_channel: dict[str, int] = {}
    for line in result.lines:
        key = line.channel_sku if line.status is Status.NOT_IN_ONEC else line.sku
        got.setdefault(line.channel.value, {})[sku_key(key)] = line.status.value
        lines_per_channel[line.channel.value] = lines_per_channel.get(line.channel.value, 0) + 1
    for channel, items in expected.items():
        want = {sku_key(k): v for k, v in items.items()}
        assert got[channel] == want, channel
        # One line per product: a wrong name match would add a second line.
        assert lines_per_channel[channel] == len(items), channel


def test_demo_known_answer_is_found_exactly(tmp):
    paths = generate(tmp, seed=3, size=600)
    check_known_answer(paths)
    expected = json.loads(paths["expected"].read_text(encoding="utf-8"))
    kinds = {v for items in expected.values() for v in items.values()}
    assert kinds == {s.value for s in Status}


@pytest.mark.parametrize("hash_seed", ["0", "1", "7", "123"])
def test_known_answer_does_not_depend_on_hash_order(tmp, hash_seed):
    """Name ties used to be broken by set order, which changes with PYTHONHASHSEED."""
    import os
    import subprocess
    import sys

    script = (
        "import sys; sys.path.insert(0, 'tests'); from pathlib import Path;"
        "from stockmatch.demo import generate;"
        "from test_report_demo_cli import check_known_answer;"
        f"check_known_answer(generate(Path(r'{tmp}'), seed=7, size=1500))"
    )
    env = {**os.environ, "PYTHONHASHSEED": hash_seed}
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run([sys.executable, "-c", script], cwd=root, env=env,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-2000:]


def test_demo_is_deterministic(tmp):
    a = generate(tmp / "a", seed=11, size=50)["expected"].read_text(encoding="utf-8")
    b = generate(tmp / "b", seed=11, size=50)["expected"].read_text(encoding="utf-8")
    assert a == b


def test_cli_run_and_fail_on_diff(tmp, capsys):
    base = write_csv(tmp / "1c.csv", ["Номенклатура;Артикул;Склад;Количество",
                                       "Кружка;A-1;Основной;5"])
    good = write_csv(tmp / "c1.csv", ["Артикул;Факт", "A-1;5"])
    bad = write_csv(tmp / "c2.csv", ["Артикул;Факт", "A-1;4"])
    out = tmp / "r.xlsx"
    assert main(["run", "--onec", str(base), "--count", str(good), "-o", str(out),
                 "--fail-on-diff"]) == 0
    assert out.exists() and (tmp / "r_1c_correction.csv").exists()
    assert main(["run", "--onec", str(base), "--count", str(bad), "-o", str(out),
                 "--fail-on-diff", "--json", "--csv"]) == 2
    assert (tmp / "r.json").exists() and (tmp / "r.csv").exists()
    assert "Physical count" in capsys.readouterr().out


def test_cli_errors(tmp, capsys):
    base = write_csv(tmp / "1c.csv", ["Номенклатура;Артикул;Склад;Количество", "К;A-1;О;5"])
    assert main(["run", "--onec", str(base)]) == 1
    assert "at least one" in capsys.readouterr().err
    assert main(["run", "--onec", str(tmp / "none.csv"), "--count", str(base)]) == 1
    assert "not found" in capsys.readouterr().err
    assert main(["run", "--onec", str(base), "--count", str(base), "--map", "x=y"]) == 1
    assert "--map" in capsys.readouterr().err


def test_cli_map_and_aliases(tmp):
    base = write_csv(tmp / "1c.csv", ["Номенклатура;Артикул;Склад;Количество",
                                       "Кружка;A-1;Маркет;5"])
    ozon = write_csv(tmp / "oz.csv", ["Артикул;Доступно к продаже", "old-1;5"])
    aliases = write_csv(tmp / "al.csv", ["source;channel_article;onec_article", "ozon;OLD-1;A-1"])
    assert main(["run", "--onec", str(base), "--ozon", str(ozon), "--map", "ozon=маркет",
                 "--aliases", str(aliases), "-o", str(tmp / "r.xlsx"), "--fail-on-diff"]) == 0


def test_load_aliases_errors(tmp):
    with pytest.raises(InputError, match="unknown source"):
        load_aliases(write_csv(tmp / "a.csv", ["onec;A;B"]))
    with pytest.raises(InputError, match="expected"):
        load_aliases(write_csv(tmp / "b.csv", ["ozon;A"]))
    assert load_aliases(write_csv(tmp / "c.csv", ["wb,4600000000008,A-1"])) == {
        ("wb", "4600000000008"): "A1"}


def test_cli_demo(tmp, capsys):
    assert main(["demo", "--out", str(tmp / "d"), "--size", "80"]) == 0
    assert (tmp / "d" / "stockmatch_report.xlsx").exists()
    assert "Ozon" in capsys.readouterr().out
