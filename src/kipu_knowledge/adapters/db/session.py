"""Fábrica de motores y sesiones SQLAlchemy.

Un motor por URL, cacheado: crear uno por llamada abre un pool nuevo cada vez.
`pool_pre_ping` descarta conexiones que PostgreSQL cerró por inactividad, que es
lo normal entre las pausas corteses de una corrida diaria larga.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from kipu_knowledge.config import get_settings


@lru_cache
def _engine_for(database_url: str) -> Engine:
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
