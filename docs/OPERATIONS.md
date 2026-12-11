# SMIP — Operations & systemd Scheduling Guide

This guide covers deploying, scheduling, monitoring, troubleshooting, and backing up the SMIP automated research pipeline (`backend.scripts.run_pipeline --once`) on Linux using **systemd**.

> **Scheduling & Governance Invariants:**
> - **systemd** is the sole scheduling mechanism (do not install `cron` alongside it).
> - **PostgreSQL session advisory locking** (`pg_try_advisory_lock`) prevents overlapping runs across scheduled ticks and manual CLI invocations.
> - **Automated reports remain `draft` only** — human approval in `/review` and explicit Telegram publishing remain strictly manual.

---

## 1. Prerequisites

- Linux host with `systemd` (`systemctl`, `journalctl`, `systemd-analyze`).
- Python 3.14+ and `uv` (installed for the deployment user), with dependencies synced into `.venv` (`uv sync`).
- PostgreSQL 16 reachable locally (either native `postgresql.service` or Docker Compose via `docker-compose.yml`).
- Dedicated non-root Linux service user (example placeholder: `<SERVICE_USER>`, default template value `smip`).
- Deployment directory (example placeholder: `<DEPLOY_DIR>`, default template value `/opt/smip_coinverse`).

---

## 2. Initial Installation & Database Setup

1. Create a non-root service user (if not already present) and deploy the repository to `<DEPLOY_DIR>`:
   ```bash
   sudo useradd --system --create-home --shell /usr/sbin/nologin <SERVICE_USER>
   sudo mkdir -p <DEPLOY_DIR>
   sudo chown -R <SERVICE_USER>:<SERVICE_USER> <DEPLOY_DIR>
   ```
2. Install Python dependencies into `<DEPLOY_DIR>/.venv`:
   ```bash
   sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && uv sync --frozen'
   ```
3. Ensure PostgreSQL 16 is running and apply Alembic migrations using the migrator role:
   ```bash
   # Apply migrations to head (after PostgreSQL is up — see Section 2.1):
   sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/alembic -c database/alembic.ini upgrade head'
   ```

### 2.1 PostgreSQL Boot Readiness (Native vs. Docker Compose)

`smip-pipeline.timer` fires `2 minutes` after boot (`OnBootSec=2min`), and `run_pipeline.py --once` performs a **bounded PostgreSQL readiness wait** (`--db-wait-timeout 30`, polling `SELECT 1` every 2 seconds) before acquiring the advisory lock. If PostgreSQL is already ready, it proceeds immediately on attempt 1 with zero delay; if PostgreSQL is still starting, it waits up to the timeout and then fails cleanly with a clear error message rather than hanging indefinitely or silently suppressing database failures.

- **Option A — Native PostgreSQL (`postgresql.service`):**
  1. Enable the system PostgreSQL service at boot:
     ```bash
     sudo systemctl enable --now postgresql.service
     ```
  2. `smip-pipeline.service` already declares `After=network-online.target postgresql.service docker.service`, so systemd orders the pipeline after `postgresql.service`.
  3. Confirm readiness before enabling the timer:
     ```bash
     sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/python -m backend.scripts.preflight'
     ```

- **Option B — Docker Compose PostgreSQL (`docker-compose.yml`):**
  1. Enable Docker at boot and start the PostgreSQL container:
     ```bash
     sudo systemctl enable --now docker.service
     docker compose -f <DEPLOY_DIR>/docker-compose.yml up -d postgres
     ```
  2. **Important:** `After=docker.service` only guarantees the Docker daemon has started — it does **not** guarantee that the `smip-postgres` container has passed its `pg_isready` healthcheck.
  3. `docker-compose.yml` already sets `restart: unless-stopped` and a `pg_isready` healthcheck on `smip-postgres`. Combined with `OnBootSec=2min` on the timer and the bounded `--db-wait-timeout 30` check in `run_pipeline.py`, normal container startup lag after reboot is absorbed cleanly without failing the first tick.
  4. If your host takes longer than 30 seconds after `docker.service` to bring PostgreSQL up, pass a higher bounded timeout in `ExecStart` (e.g., `--db-wait-timeout 60`) or run a dedicated systemd unit for `docker compose up -d --wait postgres` before `smip-pipeline.service`.
  5. You can also test bounded readiness explicitly via preflight:
     ```bash
     sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/python -m backend.scripts.preflight --db-wait-timeout 30'
     ```
4. Seed the declarative watchlist once on a fresh database:
   ```bash
   sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/python -m backend.scripts.ingest --job seed'
   ```

---

## 3. Configuration and `.env` Permissions

Pydantic Settings (`backend/config.py`) loads `<DEPLOY_DIR>/.env` automatically from `WorkingDirectory`. **Never place API keys, bot tokens, database passwords, or chat IDs inside systemd unit files.**

1. Copy `.env.example` to `<DEPLOY_DIR>/.env` and populate required values:
   - **Mandatory for pipeline:** `DATABASE_URL` (using least-privilege `smip_app` role), `COINGECKO_API_KEY`, `SOLANA_RPC_URL`.
   - **Mandatory for migrations:** `DATABASE_MIGRATION_URL` (using `smip_migrator` role).
   - **Optional for automated draft reports:** `GEMINI_API` (or `GEMINI_API_KEY`), `GEMINI_MODEL` (default `gemini-3.8-flash`), `AUTO_REPORTS_ENABLED` (default `true`).
   - **Optional for manual Telegram publishing:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_CHAT_ID`, `TELEGRAM_PRIVATE_CHAT_ID`.
2. Restrict `.env` permissions so **only** the service user can read it:
   ```bash
   sudo chown <SERVICE_USER>:<SERVICE_USER> <DEPLOY_DIR>/.env
   sudo chmod 600 <DEPLOY_DIR>/.env
   ```
3. Run the preflight check (verifies required config, watchlist, and PostgreSQL connectivity without printing any secrets):
   ```bash
   sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/python -m backend.scripts.preflight'
   ```
   - `preflight` reports `ingestion_and_detection` and `automated_reporting` separately.
   - If `GEMINI_API` / `GEMINI_API_KEY` is omitted, `preflight` exits `0` (because Gemini is optional) while explicitly reporting `automated_reporting: UNAVAILABLE` so operators know automated draft generation will be skipped while ingestion and deterministic intelligence detection remain operational. `backend.scripts.monitor` surfaces the same `reporting_availability` status without treating healthy ingestion as a failure.

---

## 4. Installing and Enabling the systemd Service and Timer

Unit templates are located in `deploy/systemd/`:
- `deploy/systemd/smip-pipeline.service`
- `deploy/systemd/smip-pipeline.timer`

1. Copy the templates into `/etc/systemd/system/`:
   ```bash
   sudo cp <DEPLOY_DIR>/deploy/systemd/smip-pipeline.service /etc/systemd/system/
   sudo cp <DEPLOY_DIR>/deploy/systemd/smip-pipeline.timer /etc/systemd/system/
   ```
2. Edit `/etc/systemd/system/smip-pipeline.service` if your deployment user or directory differs from `smip` and `/opt/smip_coinverse`:
   - Update `User=`, `Group=`, `WorkingDirectory=`, `Documentation=`, and `ExecStart=`.
   - **Filesystem hardening:** The default `/opt/smip_coinverse` deployment works with `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, and `PYTHONDONTWRITEBYTECODE=1` because the pipeline only needs read access to `.env`, `database/seeds/watchlist.json`, and `.venv` (all state is persisted in PostgreSQL, and temporary files use private `/tmp`).
   - **Deploying under `/home/...`:** Because `ProtectHome=yes` hides `/home`, deployments located inside `/home/...` **must** change `ProtectHome=yes` to `ProtectHome=read-only` (keeping home directories read-only rather than removing `ProtectHome` entirely). Do not weaken `ProtectSystem=strict` or other hardening directives.
3. Validate the installed units before enabling:
   ```bash
   sudo systemd-analyze verify /etc/systemd/system/smip-pipeline.service /etc/systemd/system/smip-pipeline.timer
   ```
4. Reload systemd, enable the timer (do **not** enable the oneshot service directly), and start the timer:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now smip-pipeline.timer
   ```

---

## 5. Day-to-Day Operations

### Start a Manual Pipeline Execution
Run via systemd (recommended — captures logs in `journalctl` under the service user):
```bash
sudo systemctl start smip-pipeline.service
```
Or directly via CLI (protected by the same PostgreSQL advisory lock):
```bash
sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/python -m backend.scripts.run_pipeline --once'
```

### Check Timer Status and Next Scheduled Execution
```bash
systemctl status smip-pipeline.timer
systemctl list-timers smip-pipeline.timer
```

### View Service Logs with `journalctl`
```bash
# Latest run logs
journalctl -u smip-pipeline.service -n 100 --no-pager

# Follow live execution
journalctl -u smip-pipeline.service -f

# Logs from the last 24 hours
journalctl -u smip-pipeline.service --since "24 hours ago" --no-pager
```

### Check Pipeline History, Freshness, and Report Claims
```bash
sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/python -m backend.scripts.monitor'
```

### Verify Scheduled Report Generation Is Functioning
1. Inspect `Automated Report Claims` and `Pipeline Run Health` in `backend.scripts.monitor`.
2. Inspect `journalctl -u smip-pipeline.service` for the `reporting:` summary line (`discovered=`, `generated=`, `skipped=`, `deferred=`, `failures=`).
3. List persisted drafts via the FastAPI API (`GET /api/v1/reports?status=draft`) or open the Review Desk (`/review`).

### Apply Deployment Updates
```bash
# 1. Pull updated code and sync dependencies as <SERVICE_USER>
sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && git pull && uv sync --frozen'

# 2. Apply any new migrations
sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/alembic -c database/alembic.ini upgrade head'

# 3. If unit files changed, copy them and reload systemd
sudo systemctl daemon-reload

# 4. Run preflight check
sudo -u <SERVICE_USER> bash -lc 'cd <DEPLOY_DIR> && .venv/bin/python -m backend.scripts.preflight'
```

### Disable or Pause the Timer
```bash
sudo systemctl disable --now smip-pipeline.timer
```

---

## 6. Exit Codes and Troubleshooting

| Exit Code | Meaning | Operational Action |
|---|---|---|
| `0` | Pipeline succeeded, or exited cleanly because another run held the PostgreSQL advisory lock | Normal. |
| `2` | **Partial failure** (e.g., one provider job failed, detection failed, or a Gemini draft failed while other work succeeded) | Inspect `journalctl` and `monitor` output; failed jobs/claims retry automatically on subsequent cycles (after backoff for Gemini). |
| `1` | **Complete failure** (missing config, unreachable PostgreSQL, or all attempted ingestion jobs failed) | Check `.env` permissions, PostgreSQL health, and provider quotas. Future timer ticks continue normally. |
| `130` | Interrupted by `SIGINT` (`Ctrl+C`) | Graceful shutdown: stops further jobs, finalizes any active `ingestion_runs`, `report_trigger_claims`, and `pipeline_runs` as `failed`, and releases the PostgreSQL advisory lock. |
| `143` | Interrupted by `SIGTERM` (`systemctl stop`, `TimeoutStartSec`, or host shutdown) | Graceful shutdown: stops further jobs, finalizes any active `ingestion_runs`, `report_trigger_claims`, and `pipeline_runs` as `failed`, and releases the PostgreSQL advisory lock. |

### Common Troubleshooting Scenarios

- **Database unreachable (`SMIP Pipeline database error`):**
  - Check `docker ps` / `systemctl status postgresql`.
  - Run `backend.scripts.preflight` to verify connectivity without exposing `DATABASE_URL`.
- **Missing or unreadable configuration (`SMIP Pipeline configuration error`):**
  - Verify `<DEPLOY_DIR>/.env` exists, is owned by `<SERVICE_USER>`, and has mode `600`.
  - If `<DEPLOY_DIR>` is under `/home`, ensure `ProtectHome=yes` is relaxed in the service unit.
- **Reports skipped with `historical_stale_evidence`:**
  - Automated reporting intentionally skips Gemini calls when market/pool snapshots exceed their 60-minute freshness SLA. Allow 1–2 successful 15-minute ingestion cycles to refresh snapshots; the next due cycle will then generate the daily draft.
- **Orphaned `running` rows after host reboot or `SIGKILL`:**
  - On the next scheduled run, after acquiring the PostgreSQL advisory lock, SMIP automatically marks orphaned `pipeline_runs`, their correlated `ingestion_runs`, and abandoned `report_trigger_claims` as `failed` without touching independent manual ingestion runs.

---

## 7. PostgreSQL Backup and Recovery Considerations

PostgreSQL is SMIP's sole source of truth (including immutable `raw_api_responses`, `report_evidence`, and `report_approvals`).

- **Logical backup (recommended before upgrades or schema migrations):**
  ```bash
  # Native PostgreSQL:
  pg_dump -Fc -U smip_migrator -h 127.0.0.1 -p 5432 smip > /var/backups/smip_$(date -u +%Y%m%dT%H%M%SZ).dump

  # Docker Compose PostgreSQL:
  docker exec smip-postgres pg_dump -Fc -U smip_migrator smip > /var/backups/smip_$(date -u +%Y%m%dT%H%M%SZ).dump
  ```
- **Restore to a clean database:**
  ```bash
  pg_restore -U smip_migrator -h 127.0.0.1 -p 5432 -d smip --clean --if-exists /var/backups/<backup_file>.dump
  ```
- Restrict backup directory permissions (`chmod 700 /var/backups/smip`) and store off-host encrypted copies for production deployments.
- Pause `smip-pipeline.timer` (`sudo systemctl stop smip-pipeline.timer`) before performing a destructive restore, then verify with `backend.scripts.preflight` and `backend.scripts.monitor` before re-enabling.
