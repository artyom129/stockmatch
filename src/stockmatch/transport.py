"""One careful HTTPS client for the marketplace APIs and Telegram.

The same rules as the 1C connector: HTTPS with certificate checks (plain http
only to localhost, which the tests use), TLS 1.2+, no redirects (a redirect would
carry the API key to another host), a timeout, a size cap on every answer, and
error messages that never contain the key or the URL it may sit in.
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

from .tables import InputError
from .web.security import is_loopback


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise InputError("the API answered with a redirect; it is not followed so the key "
                         "cannot leak to another host")


class SecureHTTP:
    def __init__(self, base_url: str, service: str, *, timeout: float = 60,
                 max_bytes: int = 200 * 1024 * 1024):
        parts = urlsplit(base_url)
        if parts.username or parts.password or parts.query or parts.fragment:
            raise InputError(f"{service}: give a plain API address")
        if parts.scheme != "https" and not (parts.scheme == "http"
                                            and is_loopback(parts.hostname or "")):
            raise InputError(f"{service}: the API address must use https")
        self.base = base_url.rstrip("/")
        self.service = service
        self.timeout = timeout
        self.max_bytes = max_bytes
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context), _NoRedirect())

    def call(self, method: str, path: str, *, headers: dict[str, str] | None = None,
             body: dict | None = None, query: dict[str, str] | None = None):
        url = self.base + path + ("?" + urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(  # noqa: S310 - scheme checked in __init__
            url, data=data, method=method,
            headers={"Accept": "application/json", "User-Agent": "stockmatch",
                     **({"Content-Type": "application/json"} if data else {}),
                     **(headers or {})})
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = self._read(response)
        except urllib.error.HTTPError as exc:
            raise InputError(self._explain(exc)) from None
        except urllib.error.URLError as exc:
            raise InputError(f"cannot reach {self.service}: {exc.reason}") from None
        except TimeoutError:
            raise InputError(f"{self.service} did not answer in {self.timeout:.0f} s") from None
        try:
            return json.loads(raw) if raw.strip() else None
        except (ValueError, RecursionError):
            raise InputError(f"{self.service} sent something that is not JSON") from None

    def _read(self, response) -> bytes:
        chunks, total = [], 0
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > self.max_bytes:
                raise InputError(f"the answer from {self.service} is larger than the limit")
            chunks.append(chunk)
        return b"".join(chunks)

    def _explain(self, exc: urllib.error.HTTPError) -> str:
        if exc.code in (401, 403):
            return f"{self.service} rejected the key (check it and its access rights)"
        if exc.code == 429:
            return f"{self.service} asks to slow down (rate limit); try again in a minute"
        detail = exc.read(300).decode("utf-8", "replace").strip()
        return f"{self.service} answered {exc.code}" + (f": {detail}" if detail else "")
