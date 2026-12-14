"""Focused unit tests for V2.7-C4 PostgreSQL backup and restore safety guards."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import time

from backend.scripts.backup_db import _prune_old_backups, run_backup
from backend.scripts.restore_db import run_restore


def test_restore_refuses_mismatched_confirmation_and_invalid_db_name(tmp_path: Path) -> None:
    dummy_dump = tmp_path / "sample.dump"
    dummy_dump.write_bytes(b"PGDMP")

    ok_bad_name, lines_bad = run_restore(
        backup_file=dummy_dump,
        target_db="bad; DROP DATABASE smip;",
        confirm_target="bad; DROP DATABASE smip;",
    )
    assert ok_bad_name is False
    assert any("Invalid target database" in ln for ln in lines_bad)

    ok_mismatch, lines_mis = run_restore(
        backup_file=dummy_dump,
        target_db="smip_drill",
        confirm_target="wrong_name",
    )
    assert ok_mismatch is False
    assert any("--confirm-target" in ln for ln in lines_mis)


def test_restore_refuses_primary_database_without_explicit_override(
    tmp_path: Path, monkeypatch
) -> None:
    from pydantic import SecretStr
    from backend.config import DatabaseSettings

    dummy_dump = tmp_path / "sample.dump"
    dummy_dump.write_bytes(b"PGDMP")

    fake_settings = DatabaseSettings(
        _env_file=None,
        database_migration_url=SecretStr("postgresql+asyncpg://smip_migrator:pw@127.0.0.1:5432/smip"),
    )
    monkeypatch.setattr("backend.scripts.restore_db.get_database_settings", lambda: fake_settings)

    ok, lines = run_restore(
        backup_file=dummy_dump,
        target_db="smip",
        confirm_target="smip",
        allow_primary_restore=False,
    )
    assert ok is False
    assert any("Refusing to restore over primary database" in ln for ln in lines)


def test_restore_refuses_sha256_mismatch(tmp_path: Path, monkeypatch) -> None:
    from pydantic import SecretStr
    from backend.config import DatabaseSettings

    dummy_dump = tmp_path / "sample.dump"
    dummy_dump.write_bytes(b"PGDMP_CORRUPTED")
    Path(f"{dummy_dump}.sha256").write_text("0" * 64 + "  sample.dump\n", encoding="utf-8")

    fake_settings = DatabaseSettings(
        _env_file=None,
        database_migration_url=SecretStr("postgresql+asyncpg://smip_migrator:pw@127.0.0.1:5432/smip"),
    )
    monkeypatch.setattr("backend.scripts.restore_db.get_database_settings", lambda: fake_settings)
    monkeypatch.setattr(
        "backend.scripts.restore_db._resolve_execution_mode", lambda _c: ("native", None)
    )

    ok, lines = run_restore(
        backup_file=dummy_dump,
        target_db="smip_drill",
        confirm_target="smip_drill",
    )
    assert ok is False
    assert any("SHA-256 checksum mismatch" in ln for ln in lines)


def test_backup_pruning_respects_retention_and_keep_min(tmp_path: Path) -> None:
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    files = []
    for days_ago in (1, 5, 10, 20, 30):
        p = tmp_path / f"smip_smip_202611{30 - days_ago:02d}T000000Z.dump"
        p.write_bytes(b"dump")
        s = Path(f"{p}.sha256")
        s.write_text("abc  x\n", encoding="utf-8")
        ts = (now - timedelta(days=days_ago)).timestamp()
        os.utime(p, (ts, ts))
        files.append(p)

    # retention_days=14, keep_min=3 -> keeps 1d, 5d, 10d and prunes 20d, 30d
    pruned = _prune_old_backups(tmp_path, dbname="smip", retention_days=14, keep_min=3, now_utc=now)
    assert pruned == 2
    remaining = sorted(p.name for p in tmp_path.glob("*.dump"))
    assert len(remaining) == 3
    assert len(list(tmp_path.glob("*.sha256"))) == 3


def test_backup_refuses_insufficient_disk_space(tmp_path: Path, monkeypatch) -> None:
    from pydantic import SecretStr
    from backend.config import DatabaseSettings

    fake_settings = DatabaseSettings(
        _env_file=None,
        database_migration_url=SecretStr("postgresql+asyncpg://smip_migrator:pw@127.0.0.1:5432/smip"),
    )
    monkeypatch.setattr("backend.scripts.backup_db.get_database_settings", lambda: fake_settings)
    monkeypatch.setattr(
        "backend.scripts.backup_db._resolve_execution_mode", lambda _c: ("native", None)
    )

    ok, lines, path = run_backup(backup_dir=tmp_path, min_free_mb=10**12)
    assert ok is False
    assert path is None
    assert any("Insufficient disk space" in ln for ln in lines)


def test_restore_passes_no_comments_for_non_superuser_pg16_extensions(
    tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace
    from pydantic import SecretStr
    from backend.config import DatabaseSettings

    dummy_dump = tmp_path / "sample.dump"
    dummy_dump.write_bytes(b"PGDMP")

    fake_settings = DatabaseSettings(
        _env_file=None,
        database_migration_url=SecretStr("postgresql+asyncpg://smip_migrator:pw@127.0.0.1:5432/smip"),
    )
    monkeypatch.setattr("backend.scripts.restore_db.get_database_settings", lambda: fake_settings)
    monkeypatch.setattr("backend.scripts.restore_db._verify_archive_toc", lambda *a, **kw: 10)
    monkeypatch.setattr(
        "backend.scripts.restore_db._run_psql_scalar", lambda *a, **kw: "0016_rate_limiting"
    )

    for mode, container in (("native", None), ("docker", "smip-postgres")):
        captured_cmds: list[list[str]] = []

        def _fake_run(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(
            "backend.scripts.restore_db._resolve_execution_mode",
            lambda _c, m=mode, ct=container: (m, ct),
        )
        monkeypatch.setattr("backend.scripts.restore_db.subprocess.run", _fake_run)

        run_restore(
            backup_file=dummy_dump,
            target_db="smip_drill",
            confirm_target="smip_drill",
            docker_container=container,
        )
        assert len(captured_cmds) == 1
        cmd = captured_cmds[0]
        assert "pg_restore" in cmd
        assert "--no-owner" in cmd
        assert "--no-comments" in cmd
        assert "--exit-on-error" in cmd
