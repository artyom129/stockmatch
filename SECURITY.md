# Security

stockmatch handles stock levels and cost prices, which a seller usually keeps to themselves. This file lists what protects that data and how to report a problem.

## Reporting a problem

Please do not open a public issue for a vulnerability. Use GitHub's private report (“Security → Report a vulnerability” on the repository page). I answer within a week.

## Running the panel safely

| Where | How |
|---|---|
| Your own computer | `stockmatch serve` listens on `127.0.0.1` only. A password is optional |
| Office network | `stockmatch hash-password`, then `STOCKMATCH_PASSWORD_HASH=... stockmatch serve --host <ip> --allowed-host <ip> --ssl-certfile panel.crt --ssl-keyfile panel.key`. On a network address the panel refuses to start without a password, and without HTTPS unless you pass `--insecure-http` |
| Internet | Behind an HTTPS reverse proxy (nginx, Caddy) with `--secure-cookies --forwarded-allow-ips <proxy ip>`. Set `STOCKMATCH_SECRET` (32+ characters) if sessions should survive a restart |

`--keep-days N` deletes old runs and their uploaded files on start.

## What the panel does

**Access**
- Password stored as a scrypt hash (`STOCKMATCH_PASSWORD_HASH`, or `STOCKMATCH_PASSWORD` hashed at start, or `--password-file`).
- Session cookie signed with HMAC-SHA256, `HttpOnly`, `SameSite=Strict`, `Secure` behind HTTPS, 12 hours. The signing key includes the password hash, so changing the password logs everyone out. Logging out revokes the session in the database, so it stays revoked after a restart.
- 5 wrong passwords from one address lock it for 15 minutes, 50 in total lock the login for everyone. Even the right password waits out the lockout. Each attempt is booked before the password check, so parallel guesses cannot slip past the limit.
- After login only same-site paths are followed (no open redirect).

**Requests**
- Every form carries a CSRF token compared in constant time with a `SameSite=Strict` cookie. On top of that a POST whose `Origin`, `Referer` or `Sec-Fetch-Site` points at another site is refused.
- Host header allow-list, so DNS rebinding cannot reach a panel on `127.0.0.1`.
- Request bodies over 201 MB are cut off before multipart parsing, and a request without a session may carry at most 16 KB. Form fields are length-limited.
- A GET from another site's image, script or fetch (`Sec-Fetch-Site: cross-site`) is refused, so a web page cannot make the panel recompute reports. Downloads are refused cross-site even as navigation.
- No `/docs`, no `/openapi.json`, no server or version banner.

**Responses**
- `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; ...; frame-ancestors 'none'`, with no inline script or style anywhere.
- `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, COOP/CORP `same-origin`, a `Permissions-Policy` that turns off camera, microphone and location, HSTS behind HTTPS.
- `Cache-Control: no-store` on every page and download with data.
- Jinja autoescaping on all templates. The only raw SVG is built from numbers and checked 13-digit barcodes.
- Fonts are served by the panel. No request leaves for Google or a CDN.

**Files**
- The extension must match the content: an `.xlsx` must be a zip, a `.csv` must not contain binary data.
- Before openpyxl opens a workbook, the zip is checked: at most 2 000 parts, 512 MB unpacked, no part that inflates more than 250 times.
- Workbook XML is parsed through defusedxml (no entity expansion, no external entities). The package refuses to load without it.
- Macros in `.xlsm` and external links are never loaded.
- At most 1 000 000 rows, 500 columns and 8 000 000 cells per file, counted after the sheet's own size claim is ignored. Quantities of `NaN`, `Infinity` or beyond 10¹² are errors, not numbers.
- Uploaded names are shown only after control and bidi characters are stripped. Files are stored under names stockmatch picks itself (`onec.xlsx`, `ozon.csv`), never under the uploaded name.
- On Linux the data folder is `700` and the database `600`. SQLite runs with `secure_delete`.

**Outputs**
- Text that a spreadsheet could run as a formula (`=`, `+`, `-`, `@`, tab, newline, also after leading spaces and in full-width form) is written with a leading apostrophe in Excel, CSV and the 1C correction file.

## 1C

- `stockmatch fetch-1c` takes the password only from `STOCKMATCH_1C_PASSWORD` or a prompt, never from arguments or the URL. HTTPS with certificate checks and TLS 1.2+, `--ca-file` for an own CA, plain http only with `--allow-http`. Redirects are refused so the password cannot be forwarded to another host. Answers are capped at 200 MB, requests time out after 60 s. Keys from 1C are checked to be GUIDs before they go into a query, strings are escaped by OData rules.
- Use a separate 1C user with read-only rights to the published objects, not an administrator.
- The external processor only reads, with the rights of the user who runs it, builds the file in memory (no files on the 1C server) and passes values to queries as parameters.

## Marketplaces, Telegram and sync

- Ozon, Wildberries and Telegram keys come only from `STOCKMATCH_OZON_API_KEY`, `STOCKMATCH_WB_TOKEN` and `STOCKMATCH_TELEGRAM_TOKEN`. `stockmatch.toml` is refused when any setting looks like a secret (`password`, `token`, `*_key`, ...), so the config can live in git.
- One HTTPS client for all three: certificate checks, TLS 1.2+, no redirects, 60 s timeout, 200 MB cap, and error messages that never contain the key or the URL (the Telegram token sits in the path).
- The Ozon Client-Id, the Telegram token and chat id are checked against their formats before use, so they cannot inject a path or a header.
- Text from the APIs is formula-escaped in the CSV files, quantities must be finite numbers below 10¹², and the Telegram summary is plain text without markup.

## Docker

- Two stages, `python:3.12-slim`, no compilers in the final image, user 10001, a `HEALTHCHECK`.
- `deploy/compose.yaml`: the panel has no published port, runs with `read_only`, a `tmpfs` for `/tmp`, `cap_drop: ALL` and `no-new-privileges`. Caddy terminates HTTPS with a Let's Encrypt certificate, sits at a fixed address of its own network, and the panel trusts `X-Forwarded-For` only from that address (`FORWARDED_ALLOW_IPS`; the image default is `127.0.0.1`), so publishing the panel port directly cannot be used to fake client addresses.
- Secrets go into `deploy/.env`, which git ignores.

## Supply chain

- Dependency lower bounds sit above releases with published advisories. `pip-audit` runs in CI and Dependabot watches pip and GitHub Actions.
- Ruff runs the bandit (`S`) rules on every push.
- Actions are pinned to commit hashes, the workflow token is read-only, checkout does not keep credentials.
