# ShortTrace

A short link that records what a page said when it was shared, shows confirmed changes since, and warns about suspicious destinations.

> **Promise limit:** A snapshot records what our server saw at a given time. Pages can differ by location, device, or visitor, so ShortTrace says *"we saw"* with UTC timestamps and never claims legal proof.

---

## Why

Links change after you share them: prices rise, return windows shrink, clauses are negated or removed, and destinations get repurposed. ShortTrace pairs a fast URL shortener with:

- **Background page snapshots and change detection** (prices, fees, percentages, durations, dates, negations, obligations, availability, and added/removed clauses), confirmed by a second fetch at least 10 minutes later.
- **Explainable destination risk checks** (brand look-alikes, subdomain spoofing, lure terms, punycode, raw IP addresses, RDAP domain age, redirect chains, credential forms, threat feeds, and open redirects) that show `low`, `caution`, or `high` with reasons and never use the word *"safe"*.
- **No external AI APIs and no LLM**: extraction, diffing, and multilingual rewrite ranking (`paraphrase-multilingual-MiniLM-L12-v2`) run locally on CPU.

---

## Screenshots (Light & Dark, 360px)

| Create link (Light) | Create link (Dark) | Receipt preview (Light) | Receipt preview (Dark) |
| :---: | :---: | :---: | :---: |
| ![Create light](docs/screenshots/create_light.png) | ![Create dark](docs/screenshots/create_dark.png) | ![Preview light](docs/screenshots/preview_light.png) | ![Preview dark](docs/screenshots/preview_dark.png) |

| Change notice (Light) | Change notice (Dark) | High-risk warning (Light) | High-risk warning (Dark) |
| :---: | :---: | :---: | :---: |
| ![Notice light](docs/screenshots/notice_light.png) | ![Notice dark](docs/screenshots/notice_dark.png) | ![Warning light](docs/screenshots/warning_light.png) | ![Warning dark](docs/screenshots/warning_dark.png) |

---

## Architecture

```mermaid
flowchart LR
  Visitor["Browser / Client"] -->|HTTPS 80/443| Proxy["Caddy (HTTPS + /ready health checks)"]
  Proxy -->|"/" "/{code}+" "/privacy" "/terms" "/admin"| Web["React + TS PWA (Nginx)"]
  Proxy -->|"/api/*" "/health" "/ready" "/{code}"| API["FastAPI Replicas (Stateless)"]
  API <-->|"Optional 30s cache & click stream"| Redis["Redis (Optional)"]
  API <-->|"Links, snapshots, changes, watchers, limits"| DB["PostgreSQL 17 + pgvector"]
  Worker["Worker Replicas (FOR UPDATE SKIP LOCKED)"] <--> DB
  Worker -->|"Hardened SSRF-safe fetcher + RDAP"| WebOut["Public Web"]
  Worker -->|"SMTP alerts (deduplicated)"| Mail["SMTP Server"]
```

### Stateless vs. Stateful Services

| Service | Statefulness | Where state lives | Horizontally scalable? |
| :--- | :--- | :--- | :--- |
| **`web` (Nginx + React SPA)** | Stateless | Static assets only; theme preference in browser `localStorage` | Yes (any number of replicas) |
| **`api` (FastAPI + Uvicorn)** | Stateless | PostgreSQL (`links`, `attempt_counters`, `sessions`, `link_watchers`, etc.); optional Redis hot cache | Yes (tested with 2 replicas behind Caddy) |
| **`worker` (Snapshot, diff, risk, watch alerts)** | Stateless | PostgreSQL job queue (`FOR UPDATE SKIP LOCKED`) and `watcher_deliveries` unique constraint | Yes (tested with concurrent workers; no duplicate jobs or emails) |
| **`webhooks` / `analytics`** | Stateless | PostgreSQL delivery queue and Redis click stream | Yes |
| **`proxy` (Caddy)** | Stateful (TLS certs) | `caddy_data` / `caddy_config` volumes | Single edge or shared storage |
| **`db` (PostgreSQL 17 + `pgvector`)** | Stateful | `postgres_data` volume + AES-256 encrypted `pg_dump` backups | Primary + backups |
| **`redis` (Optional)** | Ephemeral / optional | `redis_data` volume; API falls back to PostgreSQL if Redis is down | Optional |

---

## Tech Stack

- **Web**: React, TypeScript, Vite, installable PWA with Android `share_target`, served as static files by Nginx in production.
- **API**: Python 3.12 (`uv`), FastAPI, Uvicorn, SQLAlchemy 2, Alembic (migrations `0001`–`0016`).
- **Database**: PostgreSQL 17 with `pgvector`.
- **Worker**: Python 3.12, `httpx`, `trafilatura`, linear `HTMLParser` in a killable subprocess, `difflib`, `rapidfuzz`, `fastembed` CPU embeddings.
- **Proxy & Ops**: Caddy 2.9, Docker Compose, `pg_dump`/`pg_restore` with `openssl` AES-256 encryption, optional `rclone` off-site sync, structured JSON logs with token redaction, and webhook alerts.

---

## Core Features

- **Shortening & fast redirects**: `POST /api/links`, `GET /{code}`, `DELETE /api/links/{code}`, random 7-character codes, one-time owner tokens (stored hashed), and PostgreSQL-backed rate limits.
- **Receipts & change notices**: `/{code}+` lists confirmed changes (≤ 200-char escaped excerpts, `noindex`) with downloadable PNG cards; `GET /{code}` shows the net difference (`first accepted → latest accepted`) for meaningful changes and redirects directly otherwise.
- **Watch a link**: Per-link Atom feed (`GET /api/links/{code}/feed.atom`) and email alerts (`POST /api/links/{code}/watch`) with confirm-by-email and one-click unsubscribe (`List-Unsubscribe-Post`).
- **Check without shortening**: `POST /api/check` evaluates URL and page risk through the hardened fetcher without creating a link and without fetching token URLs.
- **Server-generated PNG preview cards**: `GET /api/links/{code}/card.png` renders a thermal-receipt PNG for changed public links; gated, blocked, and dismissed content never appears, and an owner's custom preview card takes priority.
- **Owner controls, routing, pages & developer API**: Accounts (`/account`), destination edit logs, password/one-time-code gates, click caps, geo/language/device/split routing, bot-separated click stats (`/stats/{code}`), link pages (`/p/{slug}`), threat feeds, open-redirect blocking, custom domains with on-demand TLS, scoped API tokens, idempotency keys, QR codes (`/api/links/{code}/qr.svg`), and signed webhooks (`ShortTrace-Signature`).
- **Private browser tools** (`/tools/*`): what you enter never reaches the server. They work offline, and the page's security policy (`connect-src 'none'`) stops them from contacting any server.
  - **Pocket receipt**: packs a quote from any page, even one behind a sign-in, into the link itself. Whoever opens it can go to the live page with the quote highlighted, or paste today's text to see what changed. Includes a bookmark button.
  - **Compare**: word-level differences plus a plain summary of changed prices, time limits, dates, negations and promises. No AI.
  - **Link X-ray**, **QR studio** and the daily **Spot the Stealth Edit** puzzle.
- **Protected admin & policies**: `/admin` (no default password; `ADMIN_TOKEN` required), `/privacy`, `/terms`, and configurable removal/abuse contact (`/api/info`).

---

## Measured Verification (CI)

Verified in GitHub Actions against `docker-compose.prod.yml` with **2 API replicas and 2 Worker replicas** behind Caddy:

- **External ports**: only `80` and `443` published (`5432`, `8000`, `5173` closed).
- **Encrypted backup & restore**: AES-256 `pg_dump` (`scripts/backup_db.sh`), table truncation (`404`), archive check (`--check`), and restore (`scripts/restore_db.sh --yes`) returning `302`.
- **100 RPS redirect load test**: `1,000 / 1,000` `302` responses, `0` errors, `100.1 req/s`, latency `p50 2.59 ms` / `p95 3.57 ms` / `p99 7.55 ms` / `max 17.79 ms`.
- **Live replica restart during 100 RPS load test**: restarting 1 of 2 API replicas mid-run yielded `1,200 / 1,200` `302` responses, `0` errors, `100.0 req/s`, latency `p50 2.67 ms` / `p95 4.64 ms` / `p99 5.41 ms` / `max 8.10 ms`.
- **Redis outage fallback**: stopping Redis keeps `GET /{code}` returning `302` directly from PostgreSQL.
- **Multi-process limits & concurrency**: PostgreSQL-backed admin login limits hold across replicas (`10` `401`s + `30` `429`s across 40 parallel requests), and concurrent worker tests verify zero duplicate job claims and zero duplicate watch emails.

---

## Quick Start

### Local Development (Docker)

```bash
cp .env.example .env
docker compose up --build
```

- Web UI: `http://localhost:5173`
- API health / readiness: `http://localhost:8000/health`, `http://localhost:8000/ready`

### Local Development (Without Docker)

Requires Python 3.12 (`uv`), Node.js 22+ (`npm`), and PostgreSQL 17 with `pgvector`.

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

### Production

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for full server setup.

```bash
cp .env.prod.example .env.prod
# Fill real SITE_DOMAIN, DATABASE_URL, DIRECT_DATABASE_URL, ADMIN_TOKEN, BACKUP_ENCRYPTION_KEY,
# REMOVAL_CONTACT_EMAIL, BOT_CONTACT_URL
docker compose --env-file .env.prod -f docker-compose.prod.yml up --build -d --scale api=2 --scale worker=2
```

Backups are made every day and encrypted when `BACKUP_ENCRYPTION_KEY` is set:

```bash
./scripts/backup_db.sh                                   # back up now
./scripts/restore_db.sh --check receipts_….dump.enc      # test restore into a temporary database
./scripts/restore_db.sh receipts_….dump.enc              # replace the live data, all or nothing
```

---

## Linting & Tests

PostgreSQL integration tests require `DATABASE_URL` pointing to a migrated test database, and cache tests require `TEST_REDIS_URL`. Worker integration tests truncate tables — never point them at a production database.

```bash
# API
cd api && uv run ruff check . && uv run pytest

# Worker
cd worker && uv run ruff check . && uv run pytest

# Web
cd web && npm run lint && npm test && npm run build
```
