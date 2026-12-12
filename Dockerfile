# stockmatch panel. Small, non-root, no compilers, data in one volume.
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin stockmatch \
    && mkdir /data && chown stockmatch /data
USER stockmatch
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
# Behind the Caddy container of deploy/compose.yaml: it terminates HTTPS and is the
# only one that reaches port 8000. Set STOCKMATCH_PASSWORD_HASH and DOMAIN.
# X-Forwarded-For is trusted only from FORWARDED_ALLOW_IPS (Caddy's fixed address in compose).
ENTRYPOINT ["sh", "-c", "exec stockmatch serve --host 0.0.0.0 --port 8000 --data-dir /data --allowed-host \"$DOMAIN\" --secure-cookies --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS:-127.0.0.1}\" --keep-days \"${KEEP_DAYS:-90}\""]
