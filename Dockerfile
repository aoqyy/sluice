FROM python:3.12-slim AS dependencies

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --no-dev

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app
WORKDIR /app

COPY --from=dependencies /app/.venv /app/.venv
COPY sluice ./sluice

RUN useradd --create-home --uid 10001 sluice
USER sluice

EXPOSE 8000
CMD ["uvicorn", "sluice.main:app", "--host", "0.0.0.0", "--port", "8000"]
