<div align="center">

# stockmatch

**Stock reconciliation for sellers who keep their books in 1C and sell on Ozon and Wildberries.**
It matches every product across the 1C report, the marketplace exports and a shelf count, then tells you what is short, what is over and what nobody has heard of, in rubles.

[![tests](https://github.com/artyom129/stockmatch/actions/workflows/tests.yml/badge.svg)](https://github.com/artyom129/stockmatch/actions/workflows/tests.yml)
![version](https://img.shields.io/badge/version-v1.3-15171C)
![python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-panel-009688?logo=fastapi&logoColor=white)
![1C](https://img.shields.io/badge/1C-8.3-F2C200)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

**Language:** **English** · [Русский](README.ru.md) · [Қазақша](README.kk.md)

</div>

![A reconciliation run: shortages and surpluses in rubles, one strip per channel and the largest shortages as shelf tags](docs/screenshots/run.webp)

## What's new

<details open>
<summary><b>v1.3</b>: new look</summary>

- Graphite desk with white paper sheets and one coral signal instead of a plain white page
- Unbounded for headlines and the big figures, Golos Text for the interface (both with proper Cyrillic, served by the panel itself)
- The run opens with the shortage in large type inside corner marks, the largest shortages lie as thermal shelf labels, table rows carry their status as a coloured edge
- Every recent run on the home page shows its own status strip

</details>

<details>
<summary><b>v1.2</b>: hands-off sync, trends, Telegram, Docker</summary>

- `stockmatch sync`: one command pulls 1C (OData), Ozon (Seller API) and Wildberries (statistics API), reconciles and writes the report. For a nightly job
- Summary to Telegram after each sync: differences per channel and the largest shortages
- The panel shows losses per run and the products that come up short again and again, with a dot per run
- Pairs confirmed in the review queue apply to the nightly sync too
- `docker compose up` with Caddy: automatic HTTPS, read-only container, non-root user. CI builds and starts the image
- `fetch-ozon` and `fetch-wb` on their own; keys only from the environment, the config file refuses secrets

</details>

<details>
<summary><b>v1.1.2</b>: fixes from the Cloudflare security-audit skill</summary>

- A 5 KB .xlsx that claims a sheet of A1:XFD1048576 kept the server busy for about a minute and took gigabytes of memory. Now it is refused in 0.1 s
- Name matching has a work budget and ignores trigrams that thousands of products share, so a crafted pair of files cannot run it for hours
- On a network address the panel needs HTTPS (`--ssl-certfile` or a proxy with `--secure-cookies`) or an explicit `--insecure-http`
- Parallel login guesses cannot slip past the limit, and a request without a session may carry at most 16 KB
- Logout is stored in the database and survives a restart
- Another site cannot make the panel recompute reports through an image or fetch
- Warehouse names in the summary sheet and barcodes from 1C are escaped against formulas

</details>

<details>
<summary><b>v1.1.1</b>: fixes from an attack run</summary>

- A barcode like `1E+100000000` in a file froze the process while it built a 100-million-digit number. Now such exponents are junk, not codes
- Control and bidi characters in a product name crashed the Excel report. They are stripped on read
- A tolerance of `1e999999` or a run id beyond SQLite's range gave error 500 and could leave a half-made run. Now a form error or 404, and failed runs are always cleaned up
- Cross-site POSTs are refused before the body is read, not after
- OData answers with overflowing numbers or deeply nested JSON give a clear error

</details>

<details>
<summary><b>v1.1</b>: security and a direct line to 1C</summary>

- Password login for the panel (scrypt hash, signed session, lockout after 5 wrong tries). It refuses to listen on a network address without a password
- CSRF token on every form plus an Origin check, Host allow-list, strict Content-Security-Policy, no caching of pages with data
- Upload checks: content must match the extension, xlsx zip bombs and XML entity tricks are refused, row and size limits, NaN and absurd numbers rejected
- Formula injection closed in Excel, CSV and the 1C correction file, including leading spaces and full-width signs
- Fonts served by the panel itself, no third-party requests
- `stockmatch fetch-1c`: stock straight from the 1C base through OData, HTTPS only, password from the environment, redirects not followed
- The 1C processor builds the file in memory (works in safe mode), checks read rights, finds `ЦеныНоменклатуры25`, works in the web client
- CI: bandit rules in ruff, `pip-audit`, pinned actions, read-only token, Dependabot

</details>

<details>
<summary><b>v1.0</b></summary>

- Reads the 1C “Остатки товаров” report exactly as 1C saves it (warehouse groups, two-row header, totals) and the stockmatch export from 1C
- Reads Ozon FBO and Wildberries stock exports and a shelf count, and recognises each format by its headers
- Matches by remembered pair, article and barcode. A match by name alone goes to a review queue
- Shortage, surplus, missing and unknown products per channel, valued at 1C cost
- Excel report, CSV, JSON and a correction file for the 1C “Пересчёт товаров” document
- Web panel: a strip per channel, the largest shortages, a review queue that remembers decisions
- Code of a 1C external processor that exports stock in one click (УТ 11, КА 2, ERP 2, Бухгалтерия 3.0)
- Demo with 1 500 products and a known answer: all 3 589 lines get the right status

</details>

## The problem

The 1C balance, the marketplace dashboards and the shelf never quite agree. Ozon shows 23 mugs, 1C says 26, the count sheet says 21. Finding the wrong product takes an evening in Excel, and the files cannot even agree on how to write an article: `KR-350`, `kr 350`, `КR-350` with a Cyrillic К, or a barcode that Excel turned into `4.60123E+12`.

stockmatch gets through that evening in about a second.

## What it does

| | |
|---|---|
| **Reads real exports** | 1C reports with titles, filters, warehouse groups, two-row headers and “Итого” lines. Ozon FBO stock with reserve, Wildberries stock with “on the way to client”, any shelf count with a barcode or an article. CSV in UTF-8 or Windows-1251 with `;`, `,` or tab, and `.xlsx` |
| **Cleans keys** | Articles lose case, spaces and dashes, Cyrillic look-alikes become Latin (`АВ-100` = `AB-100`). Barcodes get back the leading zero Excel removed, and `1 234,50` reads as a number |
| **Matches carefully** | Remembered pair, then article, then barcode. A name match is never final: it goes to review, one channel product per 1C product, and sizes must agree (`350 мл` is not `450 мл`) |
| **Knows the warehouses** | Ozon is compared with the 1C warehouse called Ozon, Wildberries with the WB one, the count with the warehouse that is left or the ones the count file names. Any of it can be set by hand |
| **Counts money** | Every difference is valued at 1C cost. Shortages, surpluses and rows a channel did not list at all are added up separately |
| **Hands back files** | Excel report, CSV, JSON, and a correction CSV in Windows-1251 for the 1C “Пересчёт товаров” document |
| **Learns** | In the panel a person confirms or rejects each name match once. Confirmed pairs are used in every later run, rejected ones are not suggested again |

## How a run works

```mermaid
flowchart LR
    A["1C report or 1C export"] --> R[Readers]
    B["Ozon FBO stock"] --> R
    C["Wildberries stock"] --> R
    D["Shelf count"] --> R
    R --> N["Clean articles, barcodes, numbers"]
    N --> W["Pick the 1C warehouse for each channel"]
    W --> M{"Match"}
    M -->|pair, article, barcode| Q["Compare quantities"]
    M -->|similar name only| V["Review queue"]
    M -->|nothing| X["Not in 1C"]
    Q --> S["Match, shortage, surplus, missing"]
    S --> O["Excel, CSV, JSON, 1C correction"]
    V --> O
    X --> O
```

| Status | Meaning |
|---|---|
| Match | Quantities agree within the tolerance you set |
| Shortage | The channel has fewer units than 1C |
| Surplus | The channel has more units than 1C |
| Missing in channel | 1C has stock on that warehouse, the channel file has no row for the product |
| Not in 1C | The channel lists a product that matches nothing in 1C |
| Needs review | Only the name is similar. A person decides |

## Quick start

```bash
git clone https://github.com/artyom129/stockmatch.git
cd stockmatch
python -m venv .venv
.venv\Scripts\activate            # macOS / Linux: source .venv/bin/activate
pip install -e .
```

Demo data with a known answer:

```bash
stockmatch demo --out demo
```

```text
channel          checked   match   short    over  missing  not 1C  review      shortage ₽      surplus ₽      missing ₽
-----------------------------------------------------------------------------------------------------------------------
Physical count      1486    1347      73      53       13       0       0      355 452.78     261 329.48   1 899 486.11
Ozon                 988     893      42      24       15       6       8      152 160.60      81 207.39     923 534.76
Wildberries         1115    1032      47      30        0       6       0      241 382.84     122 217.17           0.00
done in 1.11 s
```

Your own files:

```bash
stockmatch run --onec ostatki.xlsx --ozon ozon.csv --wb wb.xlsx --count pereschet.csv -o report.xlsx
```

The panel:

```bash
stockmatch serve            # http://127.0.0.1:8000, “Try demo data” fills it in a few seconds
```

For the office network, set a password first. The panel will not start on a network address without one:

```bash
stockmatch hash-password                       # prints scrypt$...
export STOCKMATCH_PASSWORD_HASH='scrypt$...'
stockmatch serve --host 192.168.1.20 --allowed-host 192.168.1.20 --keep-days 30 \
    --ssl-certfile panel.crt --ssl-keyfile panel.key
```

Behind an HTTPS reverse proxy use `--secure-cookies --forwarded-allow-ips 127.0.0.1` instead of the certificate. Plain http on a network address needs `--insecure-http`, because the password would cross the network readable. More in [SECURITY.md](SECURITY.md).

### Options

| Flag | What it does |
|---|---|
| `--map ozon="Склад Ozon"` | The 1C warehouse for a channel, when its name does not say Ozon, WB or Wildberries. Several: `"A\|B"` |
| `--tolerance 1`, `--tolerance-pct 2` | Ignore small differences, in units or in percent of the 1C quantity |
| `--no-reserved`, `--no-transit` | Do not count Ozon reserve or Wildberries “on the way to client” as stock |
| `--aliases aliases.csv` | Known pairs `source;channel_article;onec_article`, see [examples/aliases.csv](examples/aliases.csv) |
| `--csv`, `--json`, `--correction` | Extra outputs. The correction file is written whenever the run has a count |
| `--fail-on-diff` | Exit code 2 when there are differences, for a nightly job. Code 1 means a file could not be read |

## Getting stock out of 1C

Three ways, all described in [onec/README.md](onec/README.md) (in Russian, for whoever works in 1C):

1. The standard “Остатки товаров” report saved as `.xlsx`. Nothing changes in 1C.
2. An external processor, code in [onec/ВыгрузкаОстатковStockmatch.bsl](onec/ВыгрузкаОстатковStockmatch.bsl). One click writes `sku;barcode;name;warehouse;qty;unit;cost`. It reads `ТоварыНаСкладах` in УТ 11, КА 2 and ERP 2, and account 41.01 in Бухгалтерия 3.0, with the user's own rights.
3. Straight from the base through the standard OData interface:

```bash
export STOCKMATCH_1C_USER=stockmatch STOCKMATCH_1C_PASSWORD=...
stockmatch fetch-1c --url https://1c.example.ru/trade/odata/standard.odata --price-kind "Закупочная"
stockmatch run --onec 1c_stock.csv --ozon ozon.csv --wb wb.xlsx
```

The password never goes on the command line or into the URL, plain http needs an explicit flag, and redirects are not followed, so the password cannot leak to another host.

## Hands-off: sync, Telegram, Docker

Put the settings into a file (no secrets in it, stockmatch refuses one that has them) and the keys into environment variables:

```bash
export STOCKMATCH_1C_PASSWORD=... STOCKMATCH_OZON_API_KEY=... STOCKMATCH_WB_TOKEN=... STOCKMATCH_TELEGRAM_TOKEN=...
stockmatch sync --config stockmatch.toml      # example: examples/stockmatch.toml
```

```text
1C: 1486 rows
Ozon: 988 rows
Wildberries: 1115 rows
report in reports/2026-12-12_0300 (4.2 s)
saved to the panel as run #14
summary sent to Telegram
```

Run it every night with cron (`0 3 * * * cd /srv/stock && stockmatch sync`) or the Windows Task Scheduler. Each run lands in the panel, so the trends fill up on their own.

To host the panel: `cp deploy/.env.example deploy/.env`, fill in the domain and the password hash, then `docker compose -f deploy/compose.yaml up -d`. Caddy gets a Let's Encrypt certificate, and the panel container runs read-only, without capabilities, as an unprivileged user.

The Ozon, Wildberries and Telegram clients follow the public API documentation and are tested against local fakes of those APIs, not yet with live seller accounts.

## Security

The panel holds stock and cost prices, so it is locked down even on `127.0.0.1`: optional password login with lockout, CSRF tokens and an Origin check on every form, a Host allow-list against DNS rebinding, a strict CSP, upload checks against zip bombs, XML entities and formula injection. [SECURITY.md](SECURITY.md) lists every measure and how to report a problem.

## Screenshots

<table>
  <tr>
    <td><img src="docs/screenshots/lines.webp" alt="Every line with its status, quantities and value, filtered to problems"></td>
    <td><img src="docs/screenshots/review.webp" alt="Name-only matches waiting for a person, with the 1C barcode drawn from its code"></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/trends.webp" alt="Losses per run and the products that come up short again and again"></td>
    <td align="center"><img src="docs/screenshots/mobile.webp" alt="The run page on a phone" width="220"></td>
  </tr>
</table>

Each channel gets a strip that reads like a barcode: products in article order, one bar per group, thick coloured bars where something is off. The shelf tags under “Largest shortages” carry a real EAN-13 drawn from the product's own code.

## Accuracy and speed

`stockmatch demo` builds four files the way they arrive in real life: a grouped 1C report in Excel, an Ozon CSV with lower-case offers split over two warehouses, a Wildberries workbook where barcodes are numbers and some vendor codes are empty, a count sheet in Windows-1251. It mixes in Cyrillic articles, re-listed offers with reworded titles, uncounted shelves and products 1C never saw, and writes `expected.json` with the right status for every product.

On 1 500 products that is 3 589 lines, and stockmatch gets every one right. A test checks it on every push, including under different `PYTHONHASHSEED` values, so the answer does not depend on hash order. A full run takes about 1.1 s on an Intel i7-3612QM.

## Tests

```bash
pip install -e ".[dev]"
python -m pytest -q
ruff check src tests
```

211 tests cover number and barcode parsing, every reader, warehouse choice, each matching rule, one-to-one name matches, tolerances, reports and the 1C correction file, the CLI and its exit codes, every page and action of the panel, the demo with its known answer, the OData, Ozon, Wildberries and Telegram clients against local fakes, `sync` end to end, the trends, and an attack test for every security measure (forged forms, foreign Origin and Host, zip bomb, billion laughs, XXE, formula injection, login lockout). GitHub Actions runs them on Linux and Windows with Python 3.11, 3.12 and 3.13, plus `pip-audit`.

## Project structure

```text
src/stockmatch/
├── normalize.py     articles, barcodes, numbers, name similarity
├── tables.py        CSV and Excel loading, header search
├── readers.py       1C, Ozon, Wildberries and count formats
├── reconcile.py     warehouses, matching, statuses
├── report.py        summary, Excel, CSV, JSON, 1C correction
├── demo.py          demo files with a known answer
├── onec_odata.py    stock from 1C through OData
├── marketplaces.py  stock from the Ozon and Wildberries APIs
├── sync.py          stockmatch sync: fetch, reconcile, save, notify
├── notify.py        run summary and Telegram
├── transport.py     HTTPS client: no redirects, size cap, no keys in errors
├── cli.py           run, demo, serve, sync, fetch-1c, fetch-ozon, fetch-wb, hash-password
└── web/             FastAPI panel, security layer, SQLite store, SVG strip and EAN-13
onec/                1C export processor code and instructions
examples/            small sample files, aliases, expected answer
tests/               pytest suite
```

## Limits

- The 1C processor and the OData client are written for standard УТ 11 / КА 2 / ERP 2 (and Бухгалтерия 3.0 for the processor) and are tested against a fake of the 1C interface, not yet in a working base.
- Old `.xls` files are refused with a hint to save them as `.xlsx`.
- One password for the whole panel, no user accounts or roles. For the internet, put it behind an HTTPS reverse proxy.

## License

MIT, [Koncha Artyom](https://github.com/artyom129).
