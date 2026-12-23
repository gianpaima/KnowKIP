"""Contratos (puertos) del núcleo. Los adaptadores concretos los implementan.

El código de dominio y aplicación depende solo de estos protocolos, nunca de
FastAPI, MinIO, un proveedor LLM ni otra infraestructura concreta.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from kipu_knowledge.domain.extraction_models import ExtractionResult
from kipu_knowledge.domain.parsed import ParsedDocument


@dataclass(frozen=True)
class SourceReference:
    """Identificación de un dispositivo dentro de una fuente."""

    source_family: str  # "EL_PERUANO_NL"
    source_series: str  # "NL"
    publication_code: str  # "2540861-1"
    canonical_url: str | None = None


@dataclass(frozen=True)
class ListingEntry:
    """Lo que el índice de una fecha declara sobre un dispositivo.

    Es información de catálogo, no del documento: la sumilla y el emisor los
    escribe el buscador, no la norma. Sirve para decidir qué se ingiere y para
    dejar constancia de lo que se vio y se descartó, nunca como evidencia de un
    hecho: para eso hay que capturar el dispositivo y citar su texto.
    """

    reference: SourceReference
    issuer_raw: str | None = None
    document_type_raw: str | None = None
    number_raw: str | None = None
    summary_raw: str | None = None
    listed_date_raw: str | None = None


@dataclass(frozen=True)
class CaptureRecord:
    """Metadatos completos de una captura (antes de cualquier parsing)."""

    requested_url: str | None
    final_url: str | None
    http_status: int | None
    content_type: str | None
    byte_length: int
    captured_at: datetime
    etag: str | None = None
    last_modified: str | None = None
    response_headers: dict[str, str] = field(default_factory=dict)
    crawler_version: str = ""
    retries: int = 0
    error_summary: str | None = None


@dataclass(frozen=True)
class ListingPage:
    """Una página del índice, tal como la declara la fuente."""

    entries: tuple[ListingEntry, ...]
    total_declared: int
    range_from: date
    range_to: date
    # Valores de `start` enlazados por la paginación de esta página. El
    # recolector los usa para saber qué queda por visitar sin suponer un tamaño
    # de página fijo.
    pagination_starts: tuple[int, ...]


@dataclass(frozen=True)
class FetchResult:
    reference: SourceReference
    content: bytes
    capture: CaptureRecord


@dataclass(frozen=True)
class StoredObject:
    sha256: str
    object_key: str
    byte_length: int
    already_existed: bool


@runtime_checkable
class SourceAdapter(Protocol):
    """Adaptador de una fuente de publicaciones (p. ej. El Peruano)."""

    source_family: str

    def discover(self, publication_date: date) -> Iterable[SourceReference]:
        """Enumera los dispositivos que la fuente publicó en una fecha."""
        ...

    def discover_entries(self, publication_date: date) -> Sequence[ListingEntry]:
        """Igual que `discover`, conservando lo que el índice declara de cada uno.

        Va aparte porque el filtro de relevancia decide con la sumilla del
        catálogo, y quien solo necesita las referencias no debería cargar con
        metadatos de listado."""
        ...

    def fetch(self, reference: SourceReference) -> FetchResult: ...

    def parse_source_reference(self, url_or_code: str) -> SourceReference: ...


class DeviceFetcher(Protocol):
    """Lo mínimo para ingerir un dispositivo: resolver su referencia y capturarlo."""

    def parse_source_reference(self, url_or_code: str) -> SourceReference: ...

    def fetch(self, reference: SourceReference) -> FetchResult: ...


class ListingSourceAdapter(DeviceFetcher, Protocol):
    """Lo que el recolector diario necesita de una fuente con índice por fecha.

    Además de capturar dispositivos, recorre el índice devolviendo también sus
    bytes (el índice es evidencia). Lo implementan el adaptador de El Peruano y
    el doble de pruebas sin red.
    """

    source_family: str

    def iter_listing_pages(
        self, publication_date: date, series: str = "NL"
    ) -> Iterator[tuple[str, bytes, CaptureRecord, ListingPage]]: ...


@runtime_checkable
class ArtifactStore(Protocol):
    """Almacenamiento inmutable direccionado por contenido (sha256/ab/cd/<hash>)."""

    def put_immutable(self, content: bytes) -> StoredObject: ...

    def get(self, object_key: str) -> bytes: ...

    def exists_by_hash(self, sha256: str) -> bool: ...


@runtime_checkable
class DocumentParser(Protocol):
    def parse(self, content: bytes, reference: SourceReference) -> ParsedDocument: ...


@runtime_checkable
class StructuredExtractor(Protocol):
    extractor_version: str

    def extract(self, document: ParsedDocument) -> ExtractionResult: ...


@dataclass(frozen=True)
class MatchProposal:
    """Propuesta de vinculación mención -> entidad canónica. Nunca es un auto-merge."""

    entity_id: str
    entity_label: str
    score: float
    rationale: str


@runtime_checkable
class EntityResolver(Protocol):
    def propose_matches(
        self, mention_text_normalized: str, context: dict[str, Any]
    ) -> Sequence[MatchProposal]: ...


@runtime_checkable
class AssertionRepository(Protocol):
    def save_candidates(self, assertion_ids: Sequence[str]) -> None: ...

    def accept(self, assertion_id: str, reviewer: str | None = None) -> None: ...

    def reject(self, assertion_id: str, reviewer: str | None = None) -> None: ...

    def supersede(self, assertion_id: str, replacement_id: str) -> None: ...


@runtime_checkable
class KnowledgeProjection(Protocol):
    def rebuild(self, publication_code: str | None = None) -> None: ...

    def export_rdf(self, publication_code: str, destination: Path | None = None) -> str: ...

    def export_jsonld(self, publication_code: str, destination: Path | None = None) -> str: ...


@runtime_checkable
class SearchBackend(Protocol):
    """Interfaz de búsqueda; el MVP usa PostgreSQL FTS, OpenSearch puede sustituirla."""

    def index_document(self, document_id: str) -> None: ...

    def search(self, query: str, limit: int = 20) -> Sequence[dict[str, Any]]: ...


@runtime_checkable
class GobpeClient(Protocol):
    """Puerto para consultar gob.pe (directorio de funcionarios y normas)."""

    def fetch_officials(self, slug: str, *, max_pages: int = 50) -> Any: ...

    def fetch_norms(
        self,
        slug: str,
        *,
        term: str = "",
        date_from: str = "",
        date_to: str = "",
        limit: int = 100,
    ) -> Any: ...


@runtime_checkable
class SeaceClient(Protocol):
    """Puerto para consultar SEACE (OCDS, ≤ 8 UIT y CONOSCE)."""

    def fetch_ocds_processes(
        self,
        *,
        entity_ocds_id: str = "",
        year: int | None = None,
        query: str = "",
        max_pages: int = 10,
        fetch_details: bool = False,
    ) -> Any: ...

    def fetch_minor_contracts(
        self,
        *,
        entity_seace_id: str = "",
        query: str = "",
        max_pages: int = 10,
        fetch_details: bool = False,
    ) -> Any: ...

    def download_conosce_month(self, period: str, dest_dir: Path) -> Path: ...

    def iter_conosce_xlsx(
        self,
        path: Path,
        *,
        period: str,
        entity_rucs: set[str] | None = None,
        contractor_rucs: set[str] | None = None,
    ) -> Iterator[Any]: ...

    def iter_conosce_sqlite(
        self,
        sqlite_path: Path,
        *,
        entity_rucs: set[str] | None = None,
        contractor_rucs: set[str] | None = None,
        period_from: str = "",
        period_to: str = "",
    ) -> Iterator[Any]: ...
