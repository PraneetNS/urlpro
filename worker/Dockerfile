FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

WORKDIR /app

ENV FASTEMBED_CACHE_PATH=/app/.model_cache

COPY shared /shared
COPY worker/pyproject.toml worker/uv.lock ./
RUN uv sync --frozen --no-dev

COPY worker/worker ./worker

# Bake the small multilingual CPU embedding model into the image so runtime never fetches models.
RUN uv run --frozen --no-dev python -c "from worker.embeddings import get_embedder; get_embedder()"

CMD ["uv", "run", "--frozen", "--no-dev", "python", "-m", "worker.main"]
