# syntax=docker/dockerfile:1

# ---- deps stage: wheels layer, cached independently of app code ----------
FROM python:3.12-slim AS deps

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements.txt \
    && /opt/venv/bin/pip uninstall -y pip setuptools wheel

# ---- runtime stage: only venv + app, no build tooling --------------------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME="/app" \
    PATH="/opt/venv/bin:$PATH"

# libpq5 for psycopg; curl for the container HEALTHCHECK probe. System pip is
# stripped too: python:3.12-slim ships an old pip (CVE-carrying) that Trivy
# would flag on the final image — the app venv is the only Python env here.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 curl zlib1g libzstd1 \
    && rm -rf /usr/local/lib/python3.12/site-packages/pip* \
        /usr/local/lib/python3.12/site-packages/setuptools* \
        /usr/local/lib/python3.12/site-packages/wheel* \
        /usr/local/bin/pip* \
    && rm -rf /var/lib/apt/lists/*

COPY --from=deps /opt/venv /opt/venv

RUN adduser --disabled-password --gecos "" --home /app appuser

WORKDIR /app

COPY --chown=appuser:appuser . .
RUN chmod +x /app/docker/entrypoint.sh /app/docker/push-entrypoint.sh \
    && mkdir -p /app/staticfiles /app/media \
    && chown -R appuser:appuser /app

# The entrypoint fixes ownership on mounted volumes, then drops to appuser.
USER root

EXPOSE 8080

# Container-level healthcheck: /healthz does a DB round-trip (see api/health.py).
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT:-8080}/healthz" || exit 1

ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["sh", "-c", "gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8080}"]
