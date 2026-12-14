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

## 7. V2 Authentication, Rate Limiting, Quotas & Housekeeping Operations

### 7.1 Wallet Authentication & Trusted-Proxy Requirements
- Configure in `.env` (`chmod 600`, never in systemd units or backups):
  - `SMIP_ADMIN_WALLET_ADDRESS`: authorised Solana Base58 Ed25519 public key for the bootstrap administrator (idempotently reconciled into `users`).
  - `SMIP_AUTH_SESSION_SECRET`: random secret of at least 32 characters (e.g., `openssl rand -hex 32`); missing or short secrets fail closed (`503`).
  - `SMIP_AUTH_TRUST_PROXY_HEADERS=false` by default. Set to `true` **only** when FastAPI runs behind a trusted reverse proxy (Nginx/Caddy/ALB) that overwrites client-supplied `X-Forwarded-For` and `X-Forwarded-Proto`.
- **Important:** Never request, store, or back up wallet private keys. Rotating `SMIP_AUTH_SESSION_SECRET` invalidates active sessions and resets active HMAC rate-limit windows cleanly.

### 7.2 Distributed PostgreSQL Rate Limiting (`0016_rate_limiting`)
- Rate limits are stored in the PostgreSQL `UNLOGGED` table `api_rate_limit_buckets` (shared across Uvicorn workers; resets on unclean PostgreSQL crash).
- Defaults (configurable in `.env`, see `.env.example`):
  - `POST /api/v1/auth/challenge`: `10/min` per IP, `5/min` per validated wallet.
  - `POST /api/v1/auth/verify`: `10/min` per IP, `5/min` per validated wallet.
  - `POST/PATCH/DELETE /api/v1/workspace/*` & `/api/v1/admin/*`: `60/min` per authenticated user.
  - Public `GET /api/v1/*`: `120/min` per IP (`/health` exempted).
- Auth and authenticated mutations **fail closed** (`503`) if PostgreSQL is unreachable; public read-only `GET` uses `SMIP_RATE_LIMIT_PUBLIC_GET_FAILURE_MODE` (`fallback_memory` emergency limiter by default, or `fail_closed`).

### 7.3 Shared Gemini Budget, Subscriber Research Queue & Housekeeping
- **Shared V2 Gemini ceiling:** Public hierarchical reports and subscriber private research requests share `3` actual Gemini calls per pipeline cycle and `16` calls per UTC day (`2/cycle`, `6/day` when V1 reporting policy is active), tracked atomically via `report_trigger_claims`.
- **Subscriber quota:** `5` research requests per subscriber per UTC day (`V2_SUBSCRIBER_DAILY_RESEARCH_QUOTA`).
- **Automated 6-hour housekeeping:** Prunes `admin_auth_challenges` (> 24h expired/consumed), `admin_auth_sessions` (> 7d revoked/expired), and expired `api_rate_limit_buckets` in bounded batches of `1000` rows per table inside `run_pipeline_once()`, without touching business or append-only tables.
- **[SAFE / READ-ONLY] Inspect operational health, Gemini usage, queue, and housekeeping:**
  ```bash
  .venv/bin/python -m backend.scripts.preflight
  .venv/bin/python -m backend.scripts.monitor
  curl -fsS http://127.0.0.1:8000/health
  ```

---

## 8. User-Level systemd Deployment Templates (No Root Required)

Review-first user-level templates live under `deploy/systemd/user/`:
- `deploy/systemd/user/smip-api.service` (FastAPI on `127.0.0.1:8000`, `Restart=on-failure`)
- `deploy/systemd/user/smip-pipeline.service` & `deploy/systemd/user/smip-pipeline.timer` (15-minute pipeline)
- `deploy/systemd/user/smip-backup.service` & `deploy/systemd/user/smip-backup.timer` (daily 03:15 backup)

**[STATE-CHANGING] Review and install manually when ready:**
```bash
mkdir -p ~/.config/systemd/user
cp deploy/systemd/user/smip-*.service deploy/systemd/user/smip-*.timer ~/.config/systemd/user/
# Review paths in ~/.config/systemd/user/smip-*.service before enabling
systemd-analyze --user verify ~/.config/systemd/user/smip-api.service ~/.config/systemd/user/smip-pipeline.timer ~/.config/systemd/user/smip-backup.timer
systemctl --user daemon-reload
systemctl --user enable --now smip-api.service smip-pipeline.timer smip-backup.timer
```

**[SAFE / READ-ONLY] Inspect user-level services and logs:**
```bash
systemctl --user status smip-api.service smip-pipeline.timer smip-backup.timer
systemctl --user list-timers 'smip-*'
journalctl --user -u smip-api.service -u smip-pipeline.service -u smip-backup.service -n 100 --no-pager
```

---

## 9. PostgreSQL Backup, Verification & Restore Runbook

> **Data Sensitivity Warning:** PostgreSQL backups contain sensitive subscriber allowlist wallets, personal watchlists, alert rules, private research reports, and operational audit records. Store production backups on **encrypted storage** with **protected off-site replication** and strict access controls. Never expose backup directories via FastAPI, Next.js, or git (`/backups` is gitignored).

### 9.1 Create and Verify a Backup `[STATE-CHANGING — NON-DESTRUCTIVE]`
Uses PostgreSQL custom format (`pg_dump --format=custom --compress=6 --no-owner`), verifies archive TOC with `pg_restore --list`, writes a `.sha256` sidecar, enforces `0700` directory / `0600` file permissions, and prunes old backups (`retention=14d`, `keep_min=3`) **only after** the new backup passes verification:
```bash
# Auto-detects native pg_dump or running smip-postgres Docker container:
.venv/bin/python -m backend.scripts.backup_db

# Explicit Docker container mode:
.venv/bin/python -m backend.scripts.backup_db --docker-container smip-postgres --retention-days 14
```
Output convention: `backups/postgres/smip_<dbname>_<YYYYMMDDTHHMMSSZ>.dump` + `.dump.sha256`.

### 9.2 Isolated Restore Drill (Recommended Periodic Test) `[STATE-CHANGING — ISOLATED DB]`
Never defaults to the primary database. Requires matching `--target-db` and `--confirm-target`:
```bash
# 1. Restore into a fresh isolated database and run automated post-restore checks
#    (SHA-256, pg_restore --list, Alembic revision, 19 critical V2 tables, triggers, smip_app read):
.venv/bin/python -m backend.scripts.restore_db \
  --backup-file backups/postgres/<backup_file>.dump \
  --target-db smip_restore_drill \
  --confirm-target smip_restore_drill \
  --create-target-db \
  --docker-container smip-postgres

# 2. [DESTRUCTIVE — ISOLATED DRILL DB ONLY] Drop the disposable drill database after verification:
docker exec smip-postgres psql -U smip_migrator -d postgres -c "DROP DATABASE smip_restore_drill;"
```

### 9.3 Production Disaster Recovery `[DESTRUCTIVE]`
1. Pause scheduled writers before restoring:
   ```bash
   systemctl --user stop smip-pipeline.timer smip-api.service
   ```
2. Ensure roles `smip_migrator` (owner/DDL) and `smip_app` (least-privilege DML) exist on the PostgreSQL instance (see `database/init/`).
3. Restore into a clean target database (explicit `--allow-primary-restore` required if targeting the configured primary DB name):
   ```bash
   .venv/bin/python -m backend.scripts.restore_db \
     --backup-file backups/postgres/<backup_file>.dump \
     --target-db smip \
     --confirm-target smip \
     --allow-primary-restore \
     --docker-container smip-postgres
   ```
4. Verify Alembic migration head, preflight, and operational monitor:
   ```bash
   .venv/bin/alembic -c database/alembic.ini current
   .venv/bin/python -m backend.scripts.preflight
   .venv/bin/python -m backend.scripts.monitor
   ```
5. Restart `smip-api.service` and `smip-pipeline.timer` and confirm `GET /health` returns HTTP `200`.

### 9.4 Authenticated Off-Site Encryption (`SMIPENC1`) & GCS Backups

All new off-site PostgreSQL backups uploaded to GCS (`deploy/scripts/smip-backup-offsite.sh`) use authenticated encryption via `backend.scripts.backup_crypto`:

- **Format (`SMIPENC1`):** `SMIPENC1` (8-byte magic) + `uint16_be` metadata length + UTF-8 JSON metadata (`format`, `version=1`, `cipher=aes-256-gcm`, `plaintext_size`, `plaintext_sha256`) + random 96-bit (12-byte) CSPRNG nonce + AES-256-GCM ciphertext + 128-bit (16-byte) authentication tag.
- **Associated Authenticated Data (AAD):** Authenticates the `SMIPENC1` magic header and immutable metadata JSON without binding to mutable filenames (renaming an archive does not break decryption).
- **Key Requirements:** `/etc/smip/backup.key` (`chmod 600`, owned by `smip:smip` inside `chmod 700 /etc/smip`) must contain exactly 64 hexadecimal characters (32 raw bytes / 256-bit key, generated via `openssl rand -hex 32`).
- **Recovery-Key Storage Requirements:**
  - **NEVER** upload `/etc/smip/backup.key` to the GCS backup bucket, commit it to git, or store it in `.env`.
  - Store an offline copy of `/etc/smip/backup.key` in an operator password manager or encrypted hardware vault outside GCP. Without this key, encrypted GCS backups are permanently unrecoverable if the VM boot disk is lost.
- **Legacy Compatibility (`Salted__` AES-256-CBC):**
  - Earlier OpenSSL `Salted__` AES-256-CBC archives (PBKDF2-HMAC-SHA256, 600,000 iterations) remain decryptable via `backend.scripts.backup_crypto decrypt`, which emits an explicit warning identifying them as **unauthenticated**.
  - A failed `SMIPENC1` GCM authentication **never** silently falls back to legacy CBC. Pass `--disallow-legacy-cbc` to reject legacy archives once all retained backups are `SMIPENC1`.
- **GCS 30-Day Lifecycle Policy:**
  - Review `deploy/gcp/gcs-backup-lifecycle.json` (deletes only objects matching prefix `postgres/smip_` and suffixes `.dump.enc` / `.dump.enc.sha256` older than 30 days). Apply manually during rollout with:
    ```bash
    gcloud storage buckets update gs://smip-prod-backups-data-engineering-gcp-514411 \
      --lifecycle-file=deploy/gcp/gcs-backup-lifecycle.json
    ```

### 9.5 GCS Download, Authenticated Decryption & Isolated Restore

```bash
# 1. Create a private working directory (0700)
WORK_DIR="$(mktemp -d -t smip-restore-XXXXXXXX)" && chmod 700 "$WORK_DIR"

# 2. Download encrypted archive + transport checksum from private GCS bucket
gcloud storage cp \
  gs://smip-prod-backups-data-engineering-gcp-514411/postgres/<backup_name>.dump.enc \
  gs://smip-prod-backups-data-engineering-gcp-514411/postgres/<backup_name>.dump.enc.sha256 \
  "$WORK_DIR/"

# 3. Verify transport checksum (detects accidental transfer corruption)
(cd "$WORK_DIR" && sha256sum -c <backup_name>.dump.enc.sha256)

# 4. Decrypt and verify AES-256-GCM authentication tag + plaintext SHA-256
.venv/bin/python -m backend.scripts.backup_crypto decrypt \
  --input "$WORK_DIR/<backup_name>.dump.enc" \
  --output "$WORK_DIR/<backup_name>.dump" \
  --key-file /etc/smip/backup.key

# 5. Run isolated restore drill (never touches the primary database)
.venv/bin/python -m backend.scripts.restore_db \
  --backup-file "$WORK_DIR/<backup_name>.dump" \
  --target-db smip_restore_drill \
  --confirm-target smip_restore_drill \
  --create-target-db

# 6. Clean up decrypted plaintext dump after verification
rm -rf "$WORK_DIR"
```

- **Authentication Failure Handling:** If `backup_crypto decrypt` exits non-zero with `AES-256-GCM authentication failed`, **stop immediately** — do not attempt to force-decrypt or restore the file. Verify you are using the correct key file; if the key is confirmed correct, treat the GCS object as corrupted or tampered, preserve it for investigation, and select the next most recent verified backup.

### 9.6 Disaster Recovery After Complete Original VM Loss

1. Provision a replacement Ubuntu 24.04 VM with PostgreSQL 16 (`listen_addresses = '127.0.0.1'`), non-root user `smip`, and deployed SMIP `smip_v2` release + `.venv`.
2. Recreate roles `smip_migrator` and `smip_app` and fresh production `.env` (`chmod 600`).
3. Restore `/etc/smip/backup.key` (`chmod 600`, `smip:smip`) from your offline password manager / hardware vault.
4. Download the latest `.dump.enc` + `.dump.enc.sha256` from `gs://smip-prod-backups-data-engineering-gcp-514411/postgres/`, verify SHA-256, decrypt via `backend.scripts.backup_crypto decrypt`, and restore into `smip` using `backend.scripts.restore_db --allow-primary-restore`.
5. Verify `.venv/bin/alembic -c database/alembic.ini current`, `backend.scripts.preflight`, and `GET /health`, then start `smip-api.service`, `smip-frontend.service`, `smip-pipeline.timer`, and `smip-backup.timer`.
