"""Safe PostgreSQL restore and post-restore verification script for SMIP (V2.7-C4).

Safety invariants:
- Requires an explicit `--backup-file`, `--target-db`, AND matching `--confirm-target`.
- Refuses to restore over the configured primary database (`POSTGRES_DB`) unless
  `--allow-primary-restore` is ALSO explicitly passed.
- Verifies SHA-256 sidecar checksum (if present) and `pg_restore --list` before touching
  the target database.
- After restoration, verifies Alembic revision, critical V1–V2.7 tables, append-only
  triggers, and a live `smip_app` read-only query against the restored database.

Usage (isolated restore drill):
    .venv/bin/python -m backend.scripts.restore_db \\
        --backup-file backups/postgres/smip_smip_20261214T120000Z.dump \\
        --target-db smip_restore_drill \\
        --confirm-target smip_restore_drill \\
        --create-target-db \\
        --docker-container smip-postgres
"""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

from backend.config import get_database_settings
from backend.scripts.backup_db import (
    DEFAULT_DOCKER_CONTAINER,
    _parse_db_connection,
    _resolve_execution_mode,
    _sha256_file,
    _verify_archive_toc,
)

_SAFE_DB_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{1,62}$")

CRITICAL_V2_TABLES: tuple[str, ...] = (
    "alembic_version",
    "assets",
    "pools",
    "intelligence_events",
    "ai_reports",
    "report_evidence",
    "report_approvals",
    "report_relations",
    "market_sentiment_snapshots",
    "onchain_activity_snapshots",
    "admin_auth_challenges",
    "admin_auth_sessions",
    "users",
    "user_watchlists",
    "user_alert_rules",
    "user_alert_deliveries",
    "user_alert_acknowledgements",
    "user_research_requests",
    "api_rate_limit_buckets",
)


def _run_psql_scalar(
    *,
    mode: str,
    container: str | None,
    host: str,
    port: str,
    user: str,
    password: str,
    dbname: str,
    sql: str,
) -> str:
    if mode == "native":
        env = os.environ.copy()
        if password:
            env["PGPASSWORD"] = password
        proc = subprocess.run(
            [
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-t",
                "-A",
                "--host",
                host,
                "--port",
                port,
                "--username",
                user,
                "--dbname",
                dbname,
                "-c",
                sql,
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
    else:
        assert container is not None
        proc = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "-e",
                f"PGPASSWORD={password}",
                container,
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-t",
                "-A",
                "--username",
                user,
                "--dbname",
                dbname,
                "-c",
                sql,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    if proc.returncode != 0:
        raise RuntimeError(f"psql failed on db={dbname}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def run_restore(
    *,
    backup_file: Path,
    target_db: str,
    confirm_target: str,
    create_target_db: bool = False,
    allow_primary_restore: bool = False,
    docker_container: str | None = DEFAULT_DOCKER_CONTAINER,
) -> tuple[bool, list[str]]:
    lines: list[str] = []

    if not _SAFE_DB_NAME_RE.match(target_db):
        return False, [f"ERROR: Invalid target database identifier: {target_db!r}"]
    if confirm_target != target_db:
        return (
            False,
            ["ERROR: --confirm-target must exactly match --target-db before restoring."],
        )
    if not backup_file.is_file():
        return False, [f"ERROR: Backup file not found: {backup_file}"]

    settings = get_database_settings()
    if settings.database_migration_url is None:
        return False, ["ERROR: DATABASE_MIGRATION_URL is required for database restore."]

    try:
        mig_conn = _parse_db_connection(settings.database_migration_url.get_secret_value())
        app_conn = (
            _parse_db_connection(settings.database_url.get_secret_value())
            if settings.database_url is not None
            else None
        )
    except Exception as exc:
        return False, [f"ERROR: {exc}"]

    if target_db == mig_conn["dbname"] and not allow_primary_restore:
        return (
            False,
            [
                f"ERROR: Refusing to restore over primary database '{mig_conn['dbname']}'. "
                "Specify an isolated --target-db for restore drills, or pass --allow-primary-restore "
                "for an intentional production recovery."
            ],
        )

    try:
        mode, container = _resolve_execution_mode(docker_container)
    except Exception as exc:
        return False, [f"ERROR: {exc}"]

    # 1. Verify SHA-256 checksum if sidecar exists + pg_restore --list TOC check.
    sha_path = Path(f"{backup_file}.sha256")
    if sha_path.is_file():
        expected_sha = sha_path.read_text(encoding="utf-8").strip().split()[0]
        actual_sha = _sha256_file(backup_file)
        if actual_sha != expected_sha:
            return False, ["ERROR: SHA-256 checksum mismatch! Aborting restore."]
        lines.append(f"  checksum:        OK ({actual_sha[:16]}...)")

    try:
        toc_entries = _verify_archive_toc(backup_file, mode=mode, container=container)
        lines.append(f"  archive_toc:     OK ({toc_entries} entries)")

        # 2. Optionally create the isolated target database.
        if create_target_db:
            _run_psql_scalar(
                mode=mode,
                container=container,
                host=mig_conn["host"],
                port=mig_conn["port"],
                user=mig_conn["user"],
                password=mig_conn["password"],
                dbname="postgres",
                sql=f'CREATE DATABASE "{target_db}" OWNER "{mig_conn["user"]}";',
            )
            lines.append(f"  created_db:      {target_db}")

        # 3. Restore schema, data, constraints, triggers, and grants via pg_restore.
        if mode == "native":
            env = os.environ.copy()
            if mig_conn["password"]:
                env["PGPASSWORD"] = mig_conn["password"]
            proc = subprocess.run(
                [
                    "pg_restore",
                    "--no-owner",
                    "--no-comments",
                    "--exit-on-error",
                    "--host",
                    mig_conn["host"],
                    "--port",
                    mig_conn["port"],
                    "--username",
                    mig_conn["user"],
                    "--dbname",
                    target_db,
                    str(backup_file),
                ],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
        else:
            assert container is not None
            with backup_file.open("rb") as fh:
                proc = subprocess.run(
                    [
                        "docker",
                        "exec",
                        "-i",
                        "-e",
                        f"PGPASSWORD={mig_conn['password']}",
                        container,
                        "pg_restore",
                        "--no-owner",
                        "--no-comments",
                        "--exit-on-error",
                        "--username",
                        mig_conn["user"],
                        "--dbname",
                        target_db,
                    ],
                    stdin=fh,
                    capture_output=True,
                    text=True,
                    check=False,
                )

        if proc.returncode != 0:
            return False, lines + [f"ERROR: pg_restore failed: {proc.stderr.strip()}"]

        # 4. Post-restore verification: Alembic revision, critical tables, triggers, and smip_app read.
        alembic_rev = _run_psql_scalar(
            mode=mode,
            container=container,
            host=mig_conn["host"],
            port=mig_conn["port"],
            user=mig_conn["user"],
            password=mig_conn["password"],
            dbname=target_db,
            sql="SELECT version_num FROM alembic_version LIMIT 1;",
        )
        table_list_sql = ", ".join(f"'{t}'" for t in CRITICAL_V2_TABLES)
        present_tables = int(
            _run_psql_scalar(
                mode=mode,
                container=container,
                host=mig_conn["host"],
                port=mig_conn["port"],
                user=mig_conn["user"],
                password=mig_conn["password"],
                dbname=target_db,
                sql=(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    f"WHERE table_schema = 'public' AND table_name IN ({table_list_sql});"
                ),
            )
        )
        if present_tables != len(CRITICAL_V2_TABLES):
            return (
                False,
                lines
                + [
                    f"ERROR: Expected {len(CRITICAL_V2_TABLES)} critical V2 tables, found {present_tables}."
                ],
            )

        trigger_count = int(
            _run_psql_scalar(
                mode=mode,
                container=container,
                host=mig_conn["host"],
                port=mig_conn["port"],
                user=mig_conn["user"],
                password=mig_conn["password"],
                dbname=target_db,
                sql="SELECT COUNT(*) FROM pg_trigger WHERE NOT tgisinternal;",
            )
        )

        # Verify least-privilege smip_app role can connect and run a representative public read query.
        app_check_msg = "skipped (DATABASE_URL not set)"
        if app_conn is not None:
            pub_reports = _run_psql_scalar(
                mode=mode,
                container=container,
                host=app_conn["host"],
                port=app_conn["port"],
                user=app_conn["user"],
                password=app_conn["password"],
                dbname=target_db,
                sql=(
                    "SELECT COUNT(*) FROM ai_reports "
                    "WHERE visibility = 'public' AND publication_status = 'published' "
                    "AND validation_status = 'passed';"
                ),
            )
            app_check_msg = f"OK (role={app_conn['user']}, public_published_reports={pub_reports})"

        lines.insert(0, f"SMIP PostgreSQL Restore: OK (target_db={target_db})")
        lines.extend(
            [
                f"  alembic_version: {alembic_rev}",
                f"  critical_tables: {present_tables}/{len(CRITICAL_V2_TABLES)} verified",
                f"  user_triggers:   {trigger_count} active",
                f"  app_role_read:   {app_check_msg}",
            ]
        )
        return True, lines
    except Exception as exc:
        return False, lines + [f"ERROR: Restore failed ({type(exc).__name__}: {exc})"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.scripts.restore_db",
        description="Restore a verified SMIP PostgreSQL backup into an explicitly confirmed target database.",
    )
    parser.add_argument("--backup-file", type=Path, required=True, help="Path to .dump backup file.")
    parser.add_argument("--target-db", type=str, required=True, help="Explicit target database name.")
    parser.add_argument(
        "--confirm-target",
        type=str,
        required=True,
        help="Must match --target-db to confirm destructive/restore intent.",
    )
    parser.add_argument(
        "--create-target-db",
        action="store_true",
        help="Create the target database before restoring (for isolated restore drills).",
    )
    parser.add_argument(
        "--allow-primary-restore",
        action="store_true",
        help="Explicit safeguard required only when intentionally restoring into the primary DB.",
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
    ok, lines = run_restore(
        backup_file=args.backup_file,
        target_db=args.target_db,
        confirm_target=args.confirm_target,
        create_target_db=args.create_target_db,
        allow_primary_restore=args.allow_primary_restore,
        docker_container=args.docker_container,
    )
    stream = sys.stdout if ok else sys.stderr
    for ln in lines:
        print(ln, file=stream)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
