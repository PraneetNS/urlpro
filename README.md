# Receipts

A free short link that remembers what a page said when it was shared, shows what changed since, and warns about suspicious destinations.

## Repository layout

- `/api` — Python FastAPI service, SQLAlchemy models, and Alembic migrations
- `/worker` — Background Python worker process
- `/web` — React + TypeScript + Vite web app
- `docker-compose.yml` — Local PostgreSQL (`pgvector`), automatic migration runner, API, worker, and web app

## Quick start (Docker)

```bash
cp .env.example .env
docker compose up --build
```

- API health: `http://localhost:8000/health`
- Web app: `http://localhost:5173`

## Local development (without Docker)

Requires Python 3.12 (`uv`), Node.js 22+ (`npm`), and PostgreSQL with the `pgvector` extension.

```bash
# API
cd api
uv sync --frozen
uv run alembic upgrade head
uv run uvicorn app.main:app --reload

# Worker
cd worker
uv sync --frozen
uv run python -m worker.main

# Web
cd web
npm ci
npm run dev
```

## Linting & tests

```bash
# API
cd api && uv run ruff check . && uv run pytest

# Worker
cd worker && uv run ruff check . && uv run pytest

# Web
cd web && npm run lint && npm test && npm run build
```
