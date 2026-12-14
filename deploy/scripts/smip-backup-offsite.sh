#!/usr/bin/env bash
# SMIP Production Off-Site PostgreSQL Backup Wrapper (AES-256-GCM SMIPENC1 -> Private GCS)
#
# Review before deploying to /usr/local/bin/smip-backup-offsite.sh on the production VM:
#   1. Runs backend.scripts.backup_db (consistent pg_dump custom archive, pg_restore --list
#      TOC verification, SHA-256 sidecar, chmod 0600, 14-day local retention).
#   2. Encrypts the verified dump using backend.scripts.backup_crypto (SMIPENC1, AES-256-GCM)
#      with /etc/smip/backup.key (64-hex-char 256-bit key, chmod 0600, never uploaded to GCS).
#   3. Writes an accompanying .enc.sha256 transport checksum and uploads both objects to the
#      private GCS backup bucket using the VM's least-privilege service account.
#   4. Fails before upload if dump verification or encryption fails; cleans up all temporary
#      artifacts via trap EXIT.

set -euo pipefail
umask 0077

DEPLOY_DIR="${SMIP_DEPLOY_DIR:-/opt/smip_coinverse}"
BACKUP_DIR="${SMIP_BACKUP_DIR:-/var/backups/smip/postgres}"
KEY_FILE="${SMIP_BACKUP_KEY_FILE:-/etc/smip/backup.key}"
BUCKET="${SMIP_GCS_BACKUP_BUCKET:-smip-prod-backups-data-engineering-gcp-514411}"
RETENTION_DAYS="${SMIP_BACKUP_RETENTION_DAYS:-14}"

cd "$DEPLOY_DIR"
"${DEPLOY_DIR}/.venv/bin/python" -m backend.scripts.backup_db \
  --backup-dir "$BACKUP_DIR" \
  --retention-days "$RETENTION_DAYS"

LATEST_DUMP="$(ls -1t "${BACKUP_DIR}"/smip_*.dump | head -n 1)"
if [ -z "$LATEST_DUMP" ] || [ ! -f "$LATEST_DUMP" ]; then
  echo "ERROR: No verified backup dump found in ${BACKUP_DIR}" >&2
  exit 1
fi

BASE_NAME="$(basename "$LATEST_DUMP")"
WORK_DIR="$(mktemp -d -t smip-enc-XXXXXXXX)"
chmod 700 "$WORK_DIR"
trap 'rm -rf "$WORK_DIR"' EXIT

TMP_ENC="${WORK_DIR}/${BASE_NAME}.enc"
TMP_SHA="${WORK_DIR}/${BASE_NAME}.enc.sha256"

"${DEPLOY_DIR}/.venv/bin/python" -m backend.scripts.backup_crypto encrypt \
  --input "$LATEST_DUMP" \
  --output "$TMP_ENC" \
  --key-file "$KEY_FILE"

sha256sum "$TMP_ENC" | awk "{print \$1 \"  ${BASE_NAME}.enc\"}" > "$TMP_SHA"
chmod 600 "$TMP_SHA"

"${DEPLOY_DIR}/.venv/bin/python" - "$BUCKET" "$TMP_ENC" "$TMP_SHA" "${BASE_NAME}.enc" <<'PYEOF'
import sys
import httpx

bucket, enc_path, sha_path, obj_base = sys.argv[1:5]
tok_resp = httpx.get(
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
    headers={"Metadata-Flavor": "Google"},
    timeout=10.0,
)
tok_resp.raise_for_status()
token = tok_resp.json()["access_token"]
headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"}

for local_path, remote_name in (
    (enc_path, f"postgres/{obj_base}"),
    (sha_path, f"postgres/{obj_base}.sha256"),
):
    with open(local_path, "rb") as fh:
        data = fh.read()
    resp = httpx.post(
        f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o",
        params={"uploadType": "media", "name": remote_name},
        headers=headers,
        content=data,
        timeout=120.0,
    )
    resp.raise_for_status()
    print(f"Uploaded authenticated encrypted artifact gs://{bucket}/{remote_name} ({len(data)} bytes)")
PYEOF
