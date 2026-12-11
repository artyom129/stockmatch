# stockmatch: portfolio note

**Client type:** a seller with 1 000 to 10 000 products who keeps books in 1C and sells through Ozon FBO and Wildberries.

**Their pain:** every month the 1C balance, both marketplace dashboards and the shelf disagree, and someone spends a day in Excel finding which products are wrong. Articles are typed differently in each system, barcodes lose their leading zero in Excel, and a re-listed offer on a marketplace no longer matches anything.

**What was built:**

- Readers for the real exports: the grouped 1C stock report, Ozon FBO and Wildberries stock files, a shelf count, plus a stockmatch export from 1C
- Matching by remembered pair, article and barcode, with name similarity only as a suggestion that a person confirms
- Shortages, surpluses and unlisted stock per channel, valued at 1C cost
- An Excel report and a Windows-1251 correction file for the 1C “Пересчёт товаров” document
- A FastAPI panel with a review queue that remembers decisions
- The BSL code of a 1C external processor for one-click export (УТ 11, КА 2, ERP 2, Бухгалтерия 3.0)

**Proof:** a generated demo of 1 500 products with a known answer. All 3 589 lines get the right status, checked by a test on every push. A full run takes about 1.1 s. 105 tests, CI on Linux and Windows with Python 3.11 to 3.13.

**Stack:** Python, openpyxl, FastAPI, Jinja2, SQLite, 1C:Enterprise 8.3 (BSL).
