"""DTOs puros de dominio para conectores cívicos (`gob.pe`, `SEACE`, `CONOSCE`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from kipu_knowledge.domain.contracts import CaptureRecord


@dataclass(frozen=True, slots=True)
class RawCaptureBlob:
    """Bytes crudos de una petición pública para archivado inmutable en CAS."""

    url: str
    content: bytes
    capture: CaptureRecord
    representation: str = "JSON"  # "JSON" | "HTML" | "XLSX"


@dataclass(frozen=True, slots=True)
class GobpeOfficialRecord:
    """Fila del directorio público `/institucion/<sigla>/funcionarios` de gob.pe."""

    full_name: str
    dni: str | None = None
    role_title: str = ""
    started_at_raw: str | None = None
    started_at: date | None = None
    resolution_raw: str | None = None
    email: str | None = None
    phone: str | None = None
    profile_url: str | None = None


@dataclass(frozen=True, slots=True)
class GobpeOfficialsBatch:
    institution_slug: str
    officials: tuple[GobpeOfficialRecord, ...]
    captures: tuple[RawCaptureBlob, ...]


@dataclass(frozen=True, slots=True)
class GobpeNormRecord:
    """Norma publicada en `/busquedas.json` de gob.pe."""

    external_id: str
    code: str | None
    title: str
    doc_type: str | None
    published_date: date | None
    published_raw: str | None
    issuer: str | None
    summary: str | None
    page_url: str | None
    pdf_url: str | None


@dataclass(frozen=True, slots=True)
class GobpeNormsBatch:
    institution_slug: str
    total_declared: int
    norms: tuple[GobpeNormRecord, ...]
    captures: tuple[RawCaptureBlob, ...]


@dataclass(frozen=True, slots=True)
class SeaceSupplierRef:
    ruc: str | None
    name: str | None


@dataclass(frozen=True, slots=True)
class SeaceProcessRecord:
    """Proceso de selección publicado en Contrataciones Abiertas (OCDS)."""

    ocid: str
    nomenclature: str | None
    description: str
    entity_name: str | None
    entity_ocds_id: str | None
    entity_ruc: str | None
    method: str | None
    category: str | None
    amount: float | None
    currency: str
    reserved_amount: bool
    published_date: date | None
    tenderers_count: int | None
    stage: str | None
    system: str | None
    portal_url: str
    suppliers: tuple[SeaceSupplierRef, ...] = ()
    documents: tuple[dict[str, Any], ...] = ()
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SeaceProcessBatch:
    total_declared: int
    processes: tuple[SeaceProcessRecord, ...]
    captures: tuple[RawCaptureBlob, ...]


@dataclass(frozen=True, slots=True)
class SeaceMinorItem:
    description: str
    classification: str | None
    quantity: float | None
    unit: str | None
    supplier_ruc: str | None
    supplier_name: str | None
    amount: float | None
    currency: str
    status: str | None


@dataclass(frozen=True, slots=True)
class SeaceMinorRecord:
    """Contratación menor o igual a 8 UIT (`prod6.seace.gob.pe`)."""

    contract_id: int
    nomenclature: str | None
    description: str
    entity_name: str | None
    entity_seace_id: str | None
    area_usuaria: str | None
    object_type: str | None
    status: str | None
    outcome: str | None
    invitation_type: str | None
    published_date: date | None
    portal_url: str
    items: tuple[SeaceMinorItem, ...] = ()
    documents: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class SeaceMinorBatch:
    total_declared: int
    contracts: tuple[SeaceMinorRecord, ...]
    captures: tuple[RawCaptureBlob, ...]


@dataclass(frozen=True, slots=True)
class ConosceOrderRecord:
    """Orden de compra o de servicio del Portal de Datos Abiertos CONOSCE."""

    period: str  # YYYY-MM (archivo fuente)
    entity_ruc: str
    entity_name: str
    entity_department: str | None
    order_type: str | None
    order_number: str | None
    order_code: str | None
    description: str
    object_type: str | None
    status: str | None
    contracting_type: str | None
    amount: float | None
    currency: str
    contractor_ruc: str
    contractor_name: str
    registered_at: date | None
    issued_at: date | None
    committed_at: date | None
    notified_at: date | None
