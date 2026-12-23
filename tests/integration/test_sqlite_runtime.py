"""Pruebas del modo operativo SQLite sin Docker y respaldo online verificado (ADR-0010)."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from kipu_knowledge.adapters.db.session import (
    _engine_for,
    get_engine,
    get_session_factory,
    sqlite_db_path,
)
from kipu_knowledge.adapters.db.sqlite_backup import SqliteBackupError, backup_sqlite_database
from kipu_knowledge.adapters.storage.fs_store import FilesystemArtifactStore
from kipu_knowledge.application.ingest import IngestService
from kipu_knowledge.config import get_settings
from kipu_knowledge.interfaces.cli.main import app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = PROJECT_ROOT / "fixtures"


def _upgrade_sqlite(db_path: Path) -> str:
    url = f"sqlite:///{db_path.as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    return url


def test_sqlite_engine_enforces_foreign_keys_and_wal(tmp_path: Path):
    db_path = tmp_path / "nested" / "kipu.sqlite"
    url = f"sqlite:///{db_path.as_posix()}"

    assert sqlite_db_path(url) == db_path
    assert sqlite_db_path("sqlite:///:memory:") is None
    assert sqlite_db_path("postgresql+psycopg://u:p@localhost:5433/db") is None

    engine = get_engine(url)
    try:
        assert db_path.parent.is_dir()
        with engine.begin() as conn:
            fk = conn.execute(text("PRAGMA foreign_keys")).scalar()
            journal = conn.execute(text("PRAGMA journal_mode")).scalar()
            assert fk == 1
            assert str(journal).lower() == "wal"

            conn.execute(text("CREATE TABLE parent_t (id INTEGER PRIMARY KEY)"))
            conn.execute(
                text(
                    "CREATE TABLE child_t ("
                    "id INTEGER PRIMARY KEY, "
                    "parent_id INTEGER NOT NULL REFERENCES parent_t(id))"
                )
            )
            with pytest.raises(IntegrityError):
                conn.execute(text("INSERT INTO child_t (id, parent_id) VALUES (1, 999)"))
    finally:
        engine.dispose()
        _engine_for.cache_clear()


def test_sqlite_online_backup_creates_verified_copy_and_checksum(tmp_path: Path):
    db_path = tmp_path / "data" / "kipu.sqlite"
    url = _upgrade_sqlite(db_path)
    engine = get_engine(url)
    store = FilesystemArtifactStore(tmp_path / "artifacts")

    try:
        with Session(engine) as session:
            IngestService(session, store).ingest_fixture("2540861-1", FIXTURES_DIR)
            session.commit()

        result = backup_sqlite_database(
            db_path,
            tmp_path / "backups",
            timestamp=datetime(2026, 12, 23, 19, 30, 0, tzinfo=UTC),
        )
        assert result.integrity_ok is True
        assert result.backup_path.name == "kipu-20261223T193000Z.sqlite"
        assert result.backup_path.is_file()
        assert result.checksum_path.is_file()

        expected_sha = hashlib.sha256(result.backup_path.read_bytes()).hexdigest()
        assert result.sha256 == expected_sha
        assert result.checksum_path.read_text(encoding="utf-8").startswith(expected_sha)

        with closing(sqlite3.connect(str(result.backup_path))) as conn:
            count = conn.execute("SELECT COUNT(*) FROM publication_item").fetchone()[0]
            assert count == 1
    finally:
        engine.dispose()
        _engine_for.cache_clear()


def test_sqlite_backup_fails_when_source_missing(tmp_path: Path):
    with pytest.raises(SqliteBackupError, match="no existe"):
        backup_sqlite_database(tmp_path / "missing.sqlite", tmp_path / "backups")


def test_cli_db_status_and_backup_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "local" / "kipu.sqlite"
    artifacts_dir = tmp_path / "drive" / "artifacts"
    backups_dir = tmp_path / "drive" / "backups"
    url = _upgrade_sqlite(db_path)

    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("ARTIFACT_STORE", "fs")
    monkeypatch.setenv("ARTIFACT_FS_ROOT", str(artifacts_dir))
    monkeypatch.setenv("BACKUP_DIR", str(backups_dir))
    get_settings.cache_clear()
    get_session_factory.cache_clear()
    _engine_for.cache_clear()

    runner = CliRunner()
    try:
        res_status = runner.invoke(app, ["db-status"])
        assert res_status.exit_code == 0, res_status.output
        assert "motor=sqlite" in res_status.output
        assert "foreign_keys=1" in res_status.output
        assert "journal_mode=wal" in res_status.output

        res_backup = runner.invoke(app, ["backup-db"])
        assert res_backup.exit_code == 0, res_backup.output
        assert "respaldo OK:" in res_backup.output
        assert list(backups_dir.glob("kipu-*.sqlite"))
        assert list(backups_dir.glob("kipu-*.sqlite.sha256"))
    finally:
        get_engine(url).dispose()
        get_settings.cache_clear()
        get_session_factory.cache_clear()
        _engine_for.cache_clear()
