FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

RUN useradd --create-home --shell /bin/sh appuser

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY data ./data
COPY docs/assets ./docs/assets

RUN uv sync --frozen --no-dev && chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

CMD ["sh", "-c", "exec /app/.venv/bin/uvicorn gemini_kedb.api:app --host 0.0.0.0 --port ${PORT:-8080}"]
