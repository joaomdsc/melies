# syntax=docker/dockerfile:1.7

# --- Stage 1: Resolve & install frozen dependencies with uv ---
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src

RUN uv sync --frozen --no-dev

# --- Stage 2: Minimal non-root runtime image for Cloud Run & local Docker ---
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    PORT=8080 \
    MELIES_ENV=production \
    MELIES_DATA_MODE=hybrid \
    MELIES_STORAGE_BACKEND=firestore \
    MELIES_OTEL_EXPORTER=cloud_trace

RUN groupadd --gid 10001 melies && \
    useradd --uid 10001 --gid melies --create-home --shell /usr/sbin/nologin melies

WORKDIR /app

COPY --from=builder --chown=melies:melies /app/.venv /app/.venv
COPY --from=builder --chown=melies:melies /app/src /app/src
COPY --chown=melies:melies pyproject.toml ./

USER melies

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8080\")}/healthz', timeout=3)"

CMD ["sh", "-c", "exec uvicorn melies.api.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8080}"]
