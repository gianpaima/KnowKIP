"""Dependencias de FastAPI: sesión de BD por request y ArtifactStore."""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy.orm import Session

from kipu_knowledge.adapters.db.session import session_scope
from kipu_knowledge.bootstrap import build_store
from kipu_knowledge.domain.contracts import ArtifactStore


@lru_cache
def _store_singleton() -> ArtifactStore:
    return build_store()


def get_store() -> ArtifactStore:
    return _store_singleton()


def get_db() -> Iterator[Session]:
    """Una unidad de trabajo por request (commit al terminar, rollback si falla)."""
    with session_scope() as session:
        yield session
