"""Composition root: el único lugar que elige implementaciones concretas.

La CLI y la API piden aquí sus adaptadores según la configuración, en vez de
construirlos cada una por su cuenta. Los servicios de aplicación reciben lo que
necesitan por constructor (ver docs/architecture.md).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from kipu_knowledge.adapters.search.backend import PostgresFtsBackend, SqlLikeBackend
from kipu_knowledge.adapters.sources.elperuano import ElPeruanoSourceAdapter
from kipu_knowledge.adapters.sources.gobpe import GobpeAdapter
from kipu_knowledge.adapters.sources.seace import SeaceAdapter
from kipu_knowledge.config import Settings, get_settings
from kipu_knowledge.domain.contracts import ArtifactStore, GobpeClient, SeaceClient


def build_store(settings: Settings | None = None) -> ArtifactStore:
    """ArtifactStore configurado: filesystem por defecto, MinIO con `ARTIFACT_STORE=minio`."""
    settings = settings or get_settings()
    if settings.artifact_store == "minio":
        from kipu_knowledge.adapters.storage.minio_store import MinioArtifactStore

        return MinioArtifactStore(
            endpoint=settings.minio_endpoint,
            access_key=settings.minio_access_key,
            secret_key=settings.minio_secret_key.get_secret_value(),
            bucket=settings.minio_bucket,
            secure=settings.minio_secure,
        )
    from kipu_knowledge.adapters.storage.fs_store import FilesystemArtifactStore

    return FilesystemArtifactStore(settings.artifact_fs_root)


def build_source_adapter(settings: Settings | None = None) -> ElPeruanoSourceAdapter:
    return ElPeruanoSourceAdapter(settings)


def build_gobpe_client(settings: Settings | None = None) -> GobpeClient:
    return GobpeAdapter(settings)


def build_seace_client(settings: Settings | None = None) -> SeaceClient:
    return SeaceAdapter(settings)


def build_search_backend(session: Session) -> PostgresFtsBackend | SqlLikeBackend:
    """FTS en español sobre PostgreSQL; LIKE donde no lo hay (SQLite en pruebas)."""
    if session.get_bind().dialect.name == "postgresql":
        return PostgresFtsBackend(session)
    return SqlLikeBackend(session)
