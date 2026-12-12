"""Security layer of the web panel.

The panel holds commercial data (stock, cost prices), so it is locked down even
when it only listens on 127.0.0.1:

* optional password login (scrypt hash, signed session cookie, lockout after
  repeated failures); a non-loopback bind refuses to start without it;
* CSRF token on every form plus an Origin / Sec-Fetch-Site check, so another
  site open in the same browser cannot delete runs or post files;
* Host header allow-list against DNS rebinding;
* strict Content-Security-Policy and the usual hardening headers, no caching of
  pages with data;
* a hard cap on the request body before multipart parsing starts.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from urllib.parse import quote

from fastapi import HTTPException, Request

SESSION_COOKIE = "sm_session"
CSRF_COOKIE = "sm_csrf"
CSRF_FIELD = "csrf_token"
LOOPBACK_HOSTS = ["127.0.0.1", "localhost", "::1", "[::1]"]
PUBLIC_PATHS = ("/login", "/health", "/static/")
PUBLIC_MAX_BODY = 16 * 1024  # a login form is a few hundred bytes

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
       "frame-ancestors 'none'; object-src 'none'")
HEADERS = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
]

# --- passwords ---------------------------------------------------------------

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 14, 8, 1


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """scrypt hash in the form scrypt$N$r$p$salt$hash (base64)."""
    if not password:
        raise ValueError("empty password")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R,
                            p=_SCRYPT_P, dklen=32)
    b64 = base64.b64encode
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${b64(salt).decode()}${b64(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n), int(r), int(p)
        if not (2 ** 10 <= n <= 2 ** 20 and 1 <= r <= 32 and 1 <= p <= 16):
            return False
        expected = base64.b64decode(digest, validate=True)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt, validate=True),
                                n=n, r=r, p=p, dklen=len(expected), maxmem=256 * 1024 * 1024)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def is_loopback(host: str) -> bool:
    host = host.strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def safe_next(target: str | None) -> str:
    """Only same-site paths after login: no //evil.com, no backslashes, no schemes."""
    if not target or not target.startswith("/") or target.startswith("//") \
            or "\\" in target or any(ord(c) < 32 for c in target):
        return "/"
    return target


# --- configuration -----------------------------------------------------------


@dataclass
class SecurityConfig:
    password_hash: str | None = None
    secret: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    allowed_hosts: list[str] = field(default_factory=lambda: list(LOOPBACK_HOSTS))
    secure_cookies: bool = False
    session_hours: float = 12
    max_body: int = 4 * 50 * 1024 * 1024 + 1024 * 1024
    max_failures: int = 5
    lockout_seconds: int = 15 * 60

    @property
    def auth_enabled(self) -> bool:
        return bool(self.password_hash)

    @classmethod
    def from_env(cls, **overrides) -> SecurityConfig:
        """STOCKMATCH_PASSWORD_HASH (preferred) or STOCKMATCH_PASSWORD, STOCKMATCH_SECRET."""
        password_hash = os.environ.get("STOCKMATCH_PASSWORD_HASH") or None
        plain = os.environ.get("STOCKMATCH_PASSWORD")
        if not password_hash and plain:
            password_hash = hash_password(plain)
        config = cls(password_hash=password_hash, **overrides)
        secret = os.environ.get("STOCKMATCH_SECRET")
        if secret:
            if len(secret) < 32:
                raise ValueError("STOCKMATCH_SECRET must be at least 32 characters")
            config.secret = secret.encode()
        return config


class Sessions:
    """Signed, expiring session tokens. The key includes the password hash, so a
    password change logs everybody out."""

    def __init__(self, config: SecurityConfig, store=None):
        self.config = config
        self._key = hashlib.sha256(config.secret + (config.password_hash or "").encode()).digest()
        self._revoked: dict[str, float] = {}
        self._lock = threading.Lock()
        # With a store, logout survives a restart (a stable STOCKMATCH_SECRET would
        # otherwise bring a logged-out cookie back to life).
        self._store = store
        if store is not None:
            self._revoked.update(store.revoked_sessions(time.time()
                                                        - config.session_hours * 3600))

    def _sign(self, body: str) -> str:
        return hmac.new(self._key, body.encode(), hashlib.sha256).hexdigest()

    def issue(self) -> str:
        body = f"{int(time.time())}.{secrets.token_urlsafe(16)}"
        return f"{body}.{self._sign(body)}"

    def valid(self, token: str | None) -> bool:
        if not token or token.count(".") != 2:
            return False
        issued, nonce, signature = token.split(".")
        if not hmac.compare_digest(signature, self._sign(f"{issued}.{nonce}")):
            return False
        try:
            age = time.time() - int(issued)
        except ValueError:
            return False
        if not 0 <= age <= self.config.session_hours * 3600:
            return False
        with self._lock:
            return nonce not in self._revoked

    def revoke(self, token: str | None) -> None:
        if not token or token.count(".") != 2:
            return
        now = time.time()
        if self._store is not None:
            self._store.revoke_session(token.split(".")[1], now)
        with self._lock:
            self._revoked[token.split(".")[1]] = now
            horizon = now - self.config.session_hours * 3600
            for nonce in [n for n, t in self._revoked.items() if t < horizon]:
                del self._revoked[nonce]


class LoginLimiter:
    """At most N failed logins per address in the lockout window, and 10×N overall."""

    def __init__(self, config: SecurityConfig):
        self.config = config
        self._failures: dict[str, deque[float]] = {}
        self._all: deque[float] = deque()
        self._lock = threading.Lock()

    def _trim(self, queue: deque[float], now: float) -> None:
        while queue and queue[0] < now - self.config.lockout_seconds:
            queue.popleft()

    def begin(self, address: str) -> tuple[int, float]:
        """Check the limit and book this attempt as a failure in one locked step.

        Booking it before the slow password check means parallel requests cannot all
        pass the check during the scrypt window. Returns (seconds to wait, ticket).
        """
        now = time.time()
        with self._lock:
            queue = self._failures.setdefault(address, deque())
            self._trim(queue, now)
            self._trim(self._all, now)
            if len(queue) >= self.config.max_failures:
                return int(queue[0] + self.config.lockout_seconds - now) + 1, 0.0
            if len(self._all) >= self.config.max_failures * 10:
                return int(self._all[0] + self.config.lockout_seconds - now) + 1, 0.0
            queue.append(now)
            self._all.append(now)
            if len(self._failures) > 10_000:  # do not let random addresses grow memory
                self._failures = {address: queue}
        return 0, now

    def succeed(self, address: str, ticket: float) -> None:
        """The password was right: drop this address's failures and the booked attempt."""
        with self._lock:
            self._failures.pop(address, None)
            try:
                self._all.remove(ticket)
            except ValueError:
                pass

    # Kept for callers and tests that count a failure directly.
    def retry_after(self, address: str) -> int:
        now = time.time()
        with self._lock:
            queue = self._failures.get(address, deque())
            self._trim(queue, now)
            self._trim(self._all, now)
            if len(queue) >= self.config.max_failures:
                return int(queue[0] + self.config.lockout_seconds - now) + 1
            if len(self._all) >= self.config.max_failures * 10:
                return int(self._all[0] + self.config.lockout_seconds - now) + 1
        return 0


# --- ASGI middleware ---------------------------------------------------------


def _cookies(scope) -> dict[str, str]:
    raw = b"; ".join(v for k, v in scope.get("headers", []) if k == b"cookie")
    jar = SimpleCookie()
    try:
        jar.load(raw.decode("latin-1"))
    except Exception:  # a malformed cookie header must not take the page down
        return {}
    return {k: m.value for k, m in jar.items()}


def _header(scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def cookie_header(name: str, value: str, config: SecurityConfig, *, max_age: int | None = None,
                  http_only: bool = True) -> bytes:
    parts = [f"{name}={value}", "Path=/", "SameSite=Strict"]
    if http_only:
        parts.append("HttpOnly")
    if config.secure_cookies:
        parts.append("Secure")
    if max_age is not None:
        parts.append(f"Max-Age={max_age}")
    return "; ".join(parts).encode()


class GuardMiddleware:
    """Body limit, CSRF cookie, login gate and security headers in one pass."""

    def __init__(self, app, config: SecurityConfig, sessions: Sessions):
        self.app = app
        self.config = config
        self.sessions = sessions

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        method = scope.get("method", "GET")

        length = _header(scope, b"content-length")
        if length is not None:
            try:
                too_big = int(length) > self.config.max_body
            except ValueError:
                too_big = True
            if too_big:
                await _plain(send, 413, "Request too large")
                return

        if method not in ("GET", "HEAD", "OPTIONS") and not _same_origin_scope(scope):
            await _plain(send, 403, "Cross-site request refused")
            return
        fetch_site = _header(scope, b"sec-fetch-site")
        if (method in ("GET", "HEAD") and fetch_site == "cross-site"
                and not path.startswith("/static/")
                and (_header(scope, b"sec-fetch-mode") != "navigate"
                     or path.endswith((".xlsx", ".csv", ".json")))):
            # Another site's <img> or fetch() must not make this panel re-read and
            # reconcile stored files on its behalf. A link a person clicks still works.
            await _plain(send, 403, "Cross-site request refused")
            return

        cookies = _cookies(scope)
        csrf = cookies.get(CSRF_COOKIE, "")
        new_csrf = None
        if len(csrf) != 43 or not csrf.replace("-", "").replace("_", "").isalnum():
            csrf = new_csrf = secrets.token_urlsafe(32)
        scope.setdefault("state", {})["csrf"] = csrf

        has_session = self.sessions.valid(cookies.get(SESSION_COOKIE))
        authed = not self.config.auth_enabled or has_session
        scope["state"]["authed"] = authed
        scope["state"]["auth_enabled"] = self.config.auth_enabled
        if not authed and not path.startswith(PUBLIC_PATHS):
            if method == "GET" and "text/html" in (_header(scope, b"accept") or ""):
                query = scope.get("query_string", b"").decode("latin-1")
                target = path + ("?" + query if query else "")
                await _redirect(send, "/login?next=" + quote(target, safe=""), new_csrf,
                                self.config)
            else:
                await _plain(send, 401, "Log in first", new_csrf, self.config)
            return

        received = 0
        # Before login only a small body is accepted: nobody parses 200 MB for a stranger.
        limit = self.config.max_body if (has_session or not self.config.auth_enabled) \
            else PUBLIC_MAX_BODY
        if length is not None and length.isdigit() and int(length) > limit:
            await _plain(send, 413, "Request too large")
            return

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, "Request too large")
            return message

        static = path.startswith("/static/")

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(HEADERS)
                if not static:
                    headers.append((b"cache-control", b"no-store"))
                if self.config.secure_cookies:
                    headers.append((b"strict-transport-security", b"max-age=31536000"))
                if new_csrf:
                    headers.append((b"set-cookie",
                                    cookie_header(CSRF_COOKIE, new_csrf, self.config)))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, limited_receive, send_wrapper)


async def _plain(send, status: int, text: str, csrf: str | None = None,
                 config: SecurityConfig | None = None) -> None:
    headers = [(b"content-type", b"text/plain; charset=utf-8"), *HEADERS,
               (b"cache-control", b"no-store")]
    if csrf and config:
        headers.append((b"set-cookie", cookie_header(CSRF_COOKIE, csrf, config)))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": text.encode()})


async def _redirect(send, location: str, csrf: str | None, config: SecurityConfig) -> None:
    headers = [(b"location", location.encode()), *HEADERS, (b"cache-control", b"no-store")]
    if csrf:
        headers.append((b"set-cookie", cookie_header(CSRF_COOKIE, csrf, config)))
    await send({"type": "http.response.start", "status": 303, "headers": headers})
    await send({"type": "http.response.body", "body": b""})


# --- CSRF ----------------------------------------------------------------------


def _origin_ok(fetch_site: str | None, origin: str | None, referer: str | None,
               host: str) -> bool:
    """Browsers send Origin on every POST; it must name this very host."""
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return False
    if origin is None or origin == "null":
        # Older browsers or privacy tools: fall back to the Referer, if any.
        if referer is None:
            return origin is None  # "null" origin (sandboxed iframe) is never ours
        origin = "/".join(referer.split("/", 3)[:3])
    return origin in (f"http://{host}", f"https://{host}")


def _same_origin_scope(scope) -> bool:
    return _origin_ok(_header(scope, b"sec-fetch-site"), _header(scope, b"origin"),
                      _header(scope, b"referer"), _header(scope, b"host") or "")


def same_origin(request: Request) -> bool:
    h = request.headers
    return _origin_ok(h.get("sec-fetch-site"), h.get("origin"), h.get("referer"),
                      h.get("host", ""))


async def verify_csrf(request: Request) -> None:
    """FastAPI dependency for every state-changing route."""
    if not same_origin(request):
        raise HTTPException(403, "Cross-site request refused")
    form = await request.form()
    sent = form.get(CSRF_FIELD)
    cookie = request.cookies.get(CSRF_COOKIE)
    if not isinstance(sent, str) or not cookie or not hmac.compare_digest(sent, cookie):
        raise HTTPException(403, "Form expired, reload the page and try again")
