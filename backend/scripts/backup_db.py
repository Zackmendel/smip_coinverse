"""PostgreSQL-native backup script for SMIP (V2.7-C4).

Creates a consistent custom-format (`pg_dump --format=custom`) backup, verifies its
archive TOC via `pg_restore --list`, writes a SHA-256 sidecar checksum, enforces
restrictive permissions (dir 0700, files 0600), and prunes expired backups ONLY after
the new backup succeeds and passes verification.

Supports both native `pg_dump` and Docker Compose (`--docker-container smip-postgres`).
Never prints database passwords, connection URLs with credentials, or `.env` contents.

Usage:
    .venv/bin/python -m backend.scripts.backup_db
    .venv/bin/python -m backend.scripts.backup_db --docker-container smip-postgres
"""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

from backend.config import get_database_settings

DEFAULT_BACKUP_DIR = Path(os.environ.get("SMIP_BACKUP_DIR", "backups/postgres"))
DEFAULT_RETENTION_DAYS = int(os.environ.get("SMIP_BACKUP_RETENTION_DAYS", "14"))
DEFAULT_KEEP_MIN = 3
DEFAULT_MIN_FREE_MB = 256
DEFAULT_DOCKER_CONTAINER = os.environ.get("SMIP_BACKUP_DOCKER_CONTAINER", "").strip() or None


def _parse_db_connection(url_str: str) -> dict[str, str]:
    """Parse SQLAlchemy PostgreSQL URL into host, port, user, password, dbname without logging secrets."""
    normalized = url_str.replace("postgresql+asyncpg://", "postgresql://", 1)
    parts = urlsplit(normalized)
    dbname = parts.path.lstrip("/")
    if not dbname or not parts.username:
        raise ValueError("Database URL must include username and database name.")
    return {
        "host": parts.hostname or "127.0.0.1",
        "port": str(parts.port or 5432),
        "user": parts.username,
        "password": parts.password or "",
        "dbname": dbname,
    }


def _resolve_execution_mode(docker_container: str | None) -> tuple[str, str | None]:
    """Return ('native', None) or ('docker', container_name)."""
    if docker_container:
        if not shutil.which("docker"):
            raise RuntimeError("Docker CLI not found on PATH for --docker-container mode.")
        return "docker", docker_container
    if shutil.which("pg_dump") and shutil.which("pg_restore"):
        return "native", None
    if shutil.which("docker"):
        # Auto-detect running smip-postgres container when native pg_dump is not installed.
        probe = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", "smip-postgres"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0 and probe.stdout.strip() == "true":
            return "docker", "smip-postgres"
    raise RuntimeError(
        "Neither native pg_dump/pg_restore nor a running 'smip-postgres' Docker container was found."
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_archive_toc(
    backup_path: Path,
    *,
    mode: str,
    container: str | None,
) -> int:
    """Run `pg_restore --list` on the custom archive and return the TOC entry count."""
    if mode == "native":
        proc = subprocess.run(
            ["pg_restore", "--list", str(backup_path)],
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        assert container is not None
        with backup_path.open("rb") as fh:
            proc = subprocess.run(
                ["docker", "exec", "-i", container, "pg_restore", "--list"],
                stdin=fh,
                capture_output=True,
                text=True,
                check=False,
            )

    if proc.returncode != 0:
        raise RuntimeError(f"Archive integrity check (pg_restore --list) failed: {proc.stderr.strip()}")
    entries = [ln for ln in proc.stdout.splitlines() if ln.strip() and not ln.startswith(";")]
    if not entries:
        raise RuntimeError("Archive integrity check failed: backup TOC is empty.")
    return len(entries)


def _prune_old_backups(
    backup_dir: Path,
    *,
    dbname: str,
    retention_days: int,
    keep_min: int,
    now_utc: datetime,
) -> int:
    """Prune verified `.dump` (and `.sha256`) backups older than `retention_days`, keeping at least `keep_min`."""
    prefix = f"smip_{dbname}_"
    dumps = sorted(
        (p for p in backup_dir.glob(f"{prefix}*.dump") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if len(dumps) <= keep_min:
        return 0

    cutoff_ts = (now_utc - timedelta(days=retention_days)).timestamp()
    pruned = 0
    for old_dump in dumps[keep_min:]:
        if old_dump.stat().st_mtime < cutoff_ts:
            old_dump.unlink(missing_ok=True)
            Path(f"{old_dump}.sha256").unlink(missing_ok=True)
            pruned += 1
    return pruned


def run_backup(
    *,
    backup_dir: Path = DEFAULT_BACKUP_DIR,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    keep_min: int = DEFAULT_KEEP_MIN,
    min_free_mb: int = DEFAULT_MIN_FREE_MB,
    docker_container: str | None = DEFAULT_DOCKER_CONTAINER,
) -> tuple[bool, list[str], Path | None]:
    lines: list[str] = []
    now_utc = datetime.now(timezone.utc)

    settings = get_database_settings()
    raw_url = (
        settings.database_migration_url.get_secret_value()
        if settings.database_migration_url is not None
        else (settings.database_url.get_secret_value() if settings.database_url is not None else None)
    )
    if not raw_url:
        return False, ["ERROR: DATABASE_MIGRATION_URL or DATABASE_URL must be configured."], None

    try:
        conn = _parse_db_connection(raw_url)
        mode, container = _resolve_execution_mode(docker_container)
    except Exception as exc:
        return False, [f"ERROR: {exc}"], None

    # Create backup directory with restrictive 0700 permissions.
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)

    # Check available disk space before dumping.
    free_mb = shutil.disk_usage(backup_dir).free // (1024 * 1024)
    if free_mb < min_free_mb:
        return (
            False,
            [
                f"ERROR: Insufficient disk space in {backup_dir} "
                f"(free={free_mb}MB < required={min_free_mb}MB). Older backups were not modified."
            ],
            None,
        )

    ts_label = now_utc.strftime("%Y%m%dT%H%M%SZ")
    final_path = backup_dir / f"smip_{conn['dbname']}_{ts_label}.dump"
    part_path = backup_dir / f".smip_{conn['dbname']}_{ts_label}.dump.part"
    sha_path = Path(f"{final_path}.sha256")

    try:
        # Create .part file with 0600 permissions before writing any database bytes.
        fd = os.open(part_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out_fh:
            if mode == "native":
                env = os.environ.copy()
                if conn["password"]:
                    env["PGPASSWORD"] = conn["password"]
                cmd = [
                    "pg_dump",
                    "--format=custom",
                    "--compress=6",
                    "--no-owner",
                    "--host",
                    conn["host"],
                    "--port",
                    conn["port"],
                    "--username",
                    conn["user"],
                    conn["dbname"],
                ]
                proc = subprocess.run(cmd, stdout=out_fh, stderr=subprocess.PIPE, env=env, check=False)
            else:
                assert container is not None
                cmd = [
                    "docker",
                    "exec",
                    "-i",
                    "-e",
                    f"PGPASSWORD={conn['password']}",
                    container,
                    "pg_dump",
                    "--format=custom",
                    "--compress=6",
                    "--no-owner",
                    "--username",
                    conn["user"],
                    conn["dbname"],
                ]
                proc = subprocess.run(cmd, stdout=out_fh, stderr=subprocess.PIPE, check=False)

        if proc.returncode != 0:
            part_path.unlink(missing_ok=True)
            err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
            return (
                False,
                [
                    f"ERROR: pg_dump failed (exit={proc.returncode}): {err_msg}",
                    "Older backups were NOT deleted.",
                ],
                None,
            )

        # Verify archive integrity before finalizing or pruning older backups.
        toc_entries = _verify_archive_toc(part_path, mode=mode, container=container)
        os.chmod(part_path, 0o600)
        part_path.replace(final_path)

        digest = _sha256_file(final_path)
        sha_fd = os.open(sha_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(sha_fd, "w", encoding="utf-8") as sfh:
            sfh.write(f"{digest}  {final_path.name}\n")

        pruned = _prune_old_backups(
            backup_dir,
            dbname=conn["dbname"],
            retention_days=retention_days,
            keep_min=keep_min,
            now_utc=now_utc,
        )
        size_bytes = final_path.stat().st_size
        lines.extend(
            [
                "SMIP PostgreSQL Backup: OK",
                f"  mode:           {mode}{f' ({container})' if container else ''}",
                f"  database:       {conn['dbname']}",
                f"  backup_file:    {final_path}",
                f"  checksum_file:  {sha_path}",
                f"  sha256:         {digest}",
                f"  size_bytes:     {size_bytes}",
                f"  toc_entries:    {toc_entries}",
                f"  pruned_backups: {pruned} (retention_days={retention_days}, keep_min={keep_min})",
            ]
        )
        return True, lines, final_path
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        return (
            False,
            [
                f"ERROR: Backup failed ({type(exc).__name__}: {exc})",
                "Older backups were NOT deleted.",
            ],
            None,
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.scripts.backup_db",
        description="Create and verify a PostgreSQL custom-format backup of the SMIP database.",
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=DEFAULT_BACKUP_DIR,
        help=f"Destination directory (chmod 0700; default: {DEFAULT_BACKUP_DIR}).",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=DEFAULT_RETENTION_DAYS,
        help=f"Delete backups older than N days after a verified backup (default: {DEFAULT_RETENTION_DAYS}).",
    )
    parser.add_argument(
        "--keep-min",
        type=int,
        default=DEFAULT_KEEP_MIN,
        help=f"Minimum number of recent backups to always retain (default: {DEFAULT_KEEP_MIN}).",
    )
    parser.add_argument(
        "--min-free-mb",
        type=int,
        default=DEFAULT_MIN_FREE_MB,
        help=f"Minimum free disk space in MB required before dumping (default: {DEFAULT_MIN_FREE_MB}).",
    )
    parser.add_argument(
        "--docker-container",
        type=str,
        default=DEFAULT_DOCKER_CONTAINER,
        help="Optional Docker container name running PostgreSQL (e.g. 'smip-postgres').",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ok, lines, _ = run_backup(
        backup_dir=args.backup_dir,
        retention_days=args.retention_days,
        keep_min=args.keep_min,
        min_free_mb=args.min_free_mb,
        docker_container=args.docker_container,
    )
    stream = sys.stdout if ok else sys.stderr
    for ln in lines:
        print(ln, file=stream)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
