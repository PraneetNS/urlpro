# ShortTrace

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

## Production

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for setup, backups, restores and updates.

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

## Owner controls

Creating links needs no account. Whoever holds a link's owner token, or the account that
claimed it, can manage it at `/manage/{code}`:

- **Destination edits** are logged and shown on `/{code}+`, and the new page is checked from scratch.
- **301 redirects** are refused on links with a schedule, expiry, click cap, gate or past edit.
- **Click caps** do not count known bots, unfurlers or previews.
- **Gates** ask for a password or a one-time code. The owner creates the codes and sends them;
  ShortTrace sends no email or SMS. While a gate is on, the public receipt hides the destination.

- **Routing** sends visitors elsewhere by country, region, language, device or a weighted split.
  Order: place and language, device, split test, main destination. Each destination gets its own
  snapshot and scam check and is listed on the receipt. A split test sets one cookie per link.
  Country rules need a local GeoIP file; see `GEOIP_DB_PATH` in `.env.example`.

- **Clicks** are shown at `/stats/{code}`. People, chat previews and bots are counted apart.

The account page can change the password, which signs out every other browser, and delete the
account. The owner chooses whether links are erased or keep working without an owner. Links on
custom domains always go, and blocked links stay blocked.

Forgotten passwords can be reset by email once the `SMTP_` settings in `.env.example` point at an
email provider. A reset also revokes the account's API tokens. Email addresses are not verified at
sign-up.

## Pages, cards and threat feeds

- **Link pages** at `/p/{name}` list several of your short links. Edit them at `/pages`.
- **Preview cards** set what chat apps show for a link. The site it opens is always named.
- **Threat feeds** (`THREAT_FEEDS`) are copied into PostgreSQL on a schedule. A match refuses new
  links and blocks existing ones. A failed or suspicious download keeps the last good copy.
- **Open redirects** are refused when a link is created if the address gives them away, and blocked
  at the next check if the page turns out to be one. An admin can undo a wrong block at `/admin`.

## Developer features

Sign in and open `/developer` to manage these. API docs are at `/docs` on the API.

- **Custom domains**: point the name at the server and add the TXT record shown. Certificates are
  issued on first use. An unverified domain serves nothing.
- **API tokens** go in `Authorization: Bearer rcpt_...` and only work for their scopes.
- **`Idempotency-Key`** on `POST /api/links` and `POST /api/links/bulk` makes a retry return the
  first result for 24 hours. Owner tokens are never stored, so a retry does not repeat them.
- **Webhooks** are signed: `ShortTrace-Signature: t=<time>,v1=<hmac>`, an HMAC-SHA256 of
  `<time>.<body>` with the webhook's secret. Failed deliveries are retried 5 times over 15 hours.
- **QR codes**: `GET /api/links/{code}/qr.svg`. Scans are counted separately.

## Speed and analytics

Redis is optional (`REDIS_URL`). It caches redirects for links without rules for up to 30 seconds,
and edits, kills and new warnings purge them at once. It also carries click events to
`python -m worker.analytics`, which stores them. If Redis is down, redirects read PostgreSQL and
those clicks are not counted.

## Linting & tests

The PostgreSQL tests need `DATABASE_URL` to point at a migrated test database, and the cache
tests need `TEST_REDIS_URL`. The worker tests empty their database, so never use a real one.


```bash
# API
cd api && uv run ruff check . && uv run pytest

# Worker
cd worker && uv run ruff check . && uv run pytest

# Web
cd web && npm run lint && npm test && npm run build
```
