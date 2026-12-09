# SMIP — Solana Market Intelligence Platform

Operational data foundation for the Solana Market Intelligence Platform (SMIP), built on Python 3.14 (`uv`), PostgreSQL 16, SQLAlchemy 2.0 (async), and Alembic.

## Architecture Overview

- **External Providers (`backend/providers/`)**: Async CoinGecko Pro, On-Chain / GeckoTerminal, and Solana JSON-RPC clients with retry/backoff, URL masking, and `Decimal` JSON parsing.
- **Database Layer (`backend/db/`, `backend/models/`, `backend/repositories/`)**: Async SQLAlchemy 2.0 models across 17 tables, least-privilege role separation (`smip_app` vs. `smip_migrator`), unconstrained `NUMERIC` raw precision, idempotent upsert primitives, and polymorphic evidence reference validation.
- **Migrations (`database/migrations/`)**: Four logical Alembic revisions (`0001_core_foundation`, `0002_onchain_series_and_news`, `0003_intelligence_and_reporting`, `0004_append_only_audit_records`).
- **Append-Only Audit Records**: `report_evidence` and `report_approvals` are strictly append-only at the PostgreSQL level (via `BEFORE UPDATE OR DELETE` triggers and revoked `UPDATE`/`DELETE` grants for `smip_app`). Corrections are recorded by inserting subsequent records rather than modifying or deleting history.

See [docs/DATA_MODEL.md](docs/DATA_MODEL.md) for the full schema, precision policy, provenance rules, and evidence validation design, and [docs/endpoints.md](docs/endpoints.md) for verified provider endpoints.

---

## Local Setup

### 1. Install Dependencies

```bash
uv sync
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env` and fill in credentials (never commit `.env`):

```bash
cp .env.example .env
```

Required database variables:
- `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `SMIP_APP_USER`, `SMIP_APP_PASSWORD`
- `DATABASE_URL` (uses least-privilege `smip_app` role)
- `DATABASE_MIGRATION_URL` (uses `smip_migrator` role for Alembic DDL)

### 3. Start PostgreSQL 16

With Docker Desktop + Compose enabled:

```bash
docker compose up -d
```

If running in WSL without the Docker Desktop `docker compose` plugin enabled, you can start the equivalent container directly:

```bash
docker volume create smip_pgdata
docker run -d --name smip-postgres \
  --env-file .env \
  -p 127.0.0.1:5432:5432 \
  -v smip_pgdata:/var/lib/postgresql/data \
  -v "$(pwd)/database/init:/docker-entrypoint-initdb.d:ro" \
  postgres:16-alpine
```

> **Note:** `database/init/01_roles.sh` runs automatically on an empty `smip_pgdata` volume to create `smip_app` and configure least-privilege default grants.

### 4. Run Database Migrations

```bash
uv run alembic -c database/alembic.ini upgrade head
```

Check current revision or test rollback:

```bash
uv run alembic -c database/alembic.ini current
uv run alembic -c database/alembic.ini downgrade base
uv run alembic -c database/alembic.ini upgrade head
```

### 5. Run Tests

Run all unit + PostgreSQL integration tests:

```bash
uv run pytest -v
```

Run offline unit tests only (no Postgres required):

```bash
uv run pytest -v -m "not integration"
```
