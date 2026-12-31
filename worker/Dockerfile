FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY worker ./worker

CMD ["uv", "run", "--frozen", "--no-dev", "python", "-m", "worker.main"]
