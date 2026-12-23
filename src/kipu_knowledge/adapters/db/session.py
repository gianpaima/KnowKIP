"""Fábrica de motores y sesiones SQLAlchemy.

Un motor por URL, cacheado: crear uno por llamada abre un pool nuevo cada vez.
`pool_pre_ping` descarta conexiones que PostgreSQL cerró por inactividad, que es
lo normal entre las pausas corteses de una corrida diaria larga.

Cuando la URL apunta a SQLite (modo operativo liviano sin Docker, ADR-0010):
- Crea el directorio padre si la BD es un archivo local.
- Activa `PRAGMA foreign_keys=ON` y `busy_timeout=5000` en cada conexión.
- En SQLite en archivo, habilita `journal_mode=WAL` y `synchronous=NORMAL`, y
  permite acceso entre hilos de FastAPI (`check_same_thread=False`).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from kipu_knowledge.config import get_settings


def sqlite_db_path(database_url: str | None = None) -> Path | None:
    """Devuelve la ruta en disco si la URL es SQLite en archivo; None en otro caso."""
    url = make_url(database_url or get_settings().database_url)
    if not url.drivername.startswith("sqlite"):
        return None
    if not url.database or url.database == ":memory:":
        return None
    return Path(url.database)


def _configure_sqlite_engine(engine: Engine, *, is_file_backed: bool) -> None:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if is_file_backed:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


@lru_cache
def _engine_for(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.drivername.startswith("sqlite"):
        db_path = sqlite_db_path(database_url)
        if db_path is not None:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            database_url,
            connect_args={"check_same_thread": False, "timeout": 15.0},
            pool_pre_ping=True,
        )
        _configure_sqlite_engine(engine, is_file_backed=db_path is not None)
        return engine
    return create_engine(database_url, pool_pre_ping=True)


def get_engine(database_url: str | None = None) -> Engine:
    return _engine_for(database_url or get_settings().database_url)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Unidad de trabajo: commit al salir, rollback ante cualquier excepción.

    Es el único sitio donde se confirma una transacción; los servicios de
    aplicación solo hacen `flush`.
    """
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
