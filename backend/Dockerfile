FROM python:3.12-slim AS base

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

RUN pip install --no-cache-dir uv

COPY pyproject.toml ./
COPY app ./app

# --- Local development & CI stage (includes ruff, mypy, pytest, fakeredis) ---
FROM base AS dev
RUN uv pip install --system --no-cache -e ".[dev]"
COPY config ./config
COPY tests ./tests
COPY scripts ./scripts
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]

# --- Production stage (default target for Render) ---
FROM base AS prod
RUN uv pip install --system --no-cache . \
    && groupadd --system appgroup \
    && useradd --system --gid appgroup appuser

COPY config ./config
USER appuser

EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*' --timeout-keep-alive 30"]