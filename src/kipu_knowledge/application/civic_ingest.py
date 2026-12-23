"""Servicios de aplicación para conectores cívicos (gob.pe, SEACE, CONOSCE).

Orquesta la captura inmutable en CAS (`upsert_version`), el registro de
entidades vigiladas, funcionarios de `gob.pe`, contratistas y contrataciones
públicas, sin importar adaptadores concretos (depende solo de los Protocols de
`domain/contracts.py` y el ORM compartido).

Nunca hace `commit`: solo `flush`. La unidad de trabajo es `session_scope()`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.application.capture import upsert_version
from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.civic_models import (
    ConosceOrderRecord,
    GobpeNormsBatch,
    GobpeOfficialsBatch,
    RawCaptureBlob,
    SeaceMinorBatch,
    SeaceProcessBatch,
)
from kipu_knowledge.domain.contracts import ArtifactStore, GobpeClient, SeaceClient
from kipu_knowledge.domain.normalization import normalize_person_name
from kipu_knowledge.domain.text_repair import classify_contractor_ruc, strip_diacritics_upper


class CivicIngestError(RuntimeError):
    """Error de dominio/operación al ingerir o consultar fuentes cívicas."""


@dataclass(frozen=True, slots=True)
class SyncSummary:
    source: str
    entity_slug: str | None
    created: int
    updated: int
    skipped: int
    artifacts_stored: int


def _get_or_create_source_system(
    session: Session,
    *,
    name: str,
    base_url: str,
    source_family: str,
    authority: e.SourceAuthority,
) -> m.SourceSystem:
    existing = session.scalar(select(m.SourceSystem).where(m.SourceSystem.name == name))
    if existing is not None:
        return existing
    system = m.SourceSystem(
        name=name,
        base_url=base_url,
        source_family=source_family,
        authority=authority,
    )
    session.add(system)
    session.flush()
    return system


def _archive_captures(
    session: Session,
    store: ArtifactStore,
    *,
    system: m.SourceSystem,
    series: str,
    publication_code: str,
    captures: Iterable[RawCaptureBlob],
) -> tuple[str | None, int]:
    """Archiva capturas crudas en el CAS y devuelve `(último artifact_version_id, count)`."""
    item = session.scalar(
        select(m.PublicationItem).where(
            m.PublicationItem.source_system_id == system.id,
            m.PublicationItem.source_series == series,
            m.PublicationItem.publication_code == publication_code,
        )
    )
    if item is None:
        item = m.PublicationItem(
            source_system_id=system.id,
            source_series=series,
            publication_code=publication_code,
            canonical_url=system.base_url,
        )
        session.add(item)
        session.flush()

    last_version_id: str | None = None
    stored_count = 0
    for blob in captures:
        rep = (
            e.RepresentationType.HTML
            if blob.representation.upper() == "HTML"
            else (
                e.RepresentationType.XLSX
                if blob.representation.upper() == "XLSX"
                else e.RepresentationType.JSON
            )
        )
        stored = upsert_version(
            session,
            store,
            item=item,
            representation=rep,
            content=blob.content,
            capture=blob.capture,
        )
        last_version_id = stored.version.id
        if stored.created:
            stored_count += 1
    return last_version_id, stored_count


def register_watched_entity(
    session: Session,
    *,
    slug: str,
    name: str,
    ruc: str,
    gobpe_slug: str | None = None,
    seace_ocds_id: str | None = None,
    seace_8uit_id: str | None = None,
) -> tuple[m.WatchedEntity, bool]:
    """Registra o actualiza una entidad pública vigilada (idempotente por `slug`)."""
    clean_slug = slug.strip().lower()
    clean_ruc = ruc.strip()
    if not clean_slug or not clean_ruc or not name.strip():
        raise CivicIngestError("slug, name y ruc son obligatorios para registrar una entidad.")

    existing = session.scalar(select(m.WatchedEntity).where(m.WatchedEntity.slug == clean_slug))
    if existing is not None:
        existing.name = name.strip()
        existing.ruc = clean_ruc
        if gobpe_slug is not None:
            existing.gobpe_slug = gobpe_slug.strip().lower() or None
        if seace_ocds_id is not None:
            existing.seace_ocds_id = seace_ocds_id.strip() or None
        if seace_8uit_id is not None:
            existing.seace_8uit_id = seace_8uit_id.strip() or None
        existing.active = True
        session.flush()
        return existing, False

    entity = m.WatchedEntity(
        slug=clean_slug,
        name=name.strip(),
        ruc=clean_ruc,
        gobpe_slug=(gobpe_slug or clean_slug).strip().lower(),
        seace_ocds_id=seace_ocds_id.strip() if seace_ocds_id else None,
        seace_8uit_id=seace_8uit_id.strip() if seace_8uit_id else None,
        active=True,
    )
    session.add(entity)
    session.flush()
    return entity, True


def require_watched_entity(session: Session, slug: str) -> m.WatchedEntity:
    entity = session.scalar(
        select(m.WatchedEntity).where(m.WatchedEntity.slug == slug.strip().lower())
    )
    if entity is None:
        raise CivicIngestError(
            f"Entidad vigilada no encontrada: '{slug}'. Regístrala primero con `kipu entity-add`."
        )
    return entity


def _find_person_by_dni(session: Session, dni: str | None) -> str | None:
    """Regla 1: solo vincula a `person` si el DNI coincide con un `person_identifier` unívoco."""
    digits = "".join(ch for ch in (dni or "") if ch.isdigit())
    if len(digits) < 8:
        return None
    person_ids = set(
        session.scalars(
            select(m.PersonMention.canonical_person_id)
            .join(m.PersonIdentifier, m.PersonIdentifier.person_mention_id == m.PersonMention.id)
            .where(
                m.PersonIdentifier.scheme == e.IdentifierScheme.DNI,
                m.PersonIdentifier.value_normalized == digits,
                m.PersonMention.canonical_person_id.is_not(None),
            )
        ).all()
    )
    if len(person_ids) == 1:
        return next(iter(person_ids))
    return None


def _upsert_contractor(
    session: Session,
    *,
    ruc: str | None,
    name: str | None,
    seen_at: datetime,
    cache: dict[str, m.Contractor] | None = None,
) -> m.Contractor | None:
    clean_ruc = (ruc or "").strip().upper()
    if not clean_ruc:
        return None
    contractor: m.Contractor | None
    if cache is not None and clean_ruc in cache:
        contractor = cache[clean_ruc]
    else:
        contractor = session.scalar(select(m.Contractor).where(m.Contractor.ruc == clean_ruc))
        if contractor is not None and cache is not None:
            cache[clean_ruc] = contractor

    clean_name = " ".join((name or "").split()) or clean_ruc
    norm_name = strip_diacritics_upper(clean_name)
    if contractor is not None:
        if "¿" in contractor.name_canonical and "¿" not in clean_name:
            contractor.name_canonical = clean_name
            contractor.name_normalized = norm_name
        contractor.last_seen_at = seen_at
        return contractor

    contractor = m.Contractor(
        ruc=clean_ruc,
        name_canonical=clean_name,
        name_normalized=norm_name,
        kind=e.ContractorKind(classify_contractor_ruc(clean_ruc)),
        first_seen_at=seen_at,
        last_seen_at=seen_at,
    )
    session.add(contractor)
    session.flush()
    if cache is not None:
        cache[clean_ruc] = contractor
    return contractor


def _official_entry_key(name_norm: str, role_title: str, resolution_raw: str | None) -> str:
    payload = "|".join(
        [
            name_norm,
            strip_diacritics_upper(role_title),
            strip_diacritics_upper(resolution_raw or ""),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sync_gobpe_officials(
    session: Session,
    store: ArtifactStore,
    client: GobpeClient,
    entity_slug: str,
    *,
    max_pages: int = 50,
) -> SyncSummary:
    """Captura y persiste el directorio oficial de funcionarios de `gob.pe`."""
    entity = require_watched_entity(session, entity_slug)
    gob_slug = entity.gobpe_slug or entity.slug
    batch: GobpeOfficialsBatch = client.fetch_officials(gob_slug, max_pages=max_pages)

    system = _get_or_create_source_system(
        session,
        name="Gob.pe — Portal del Estado Peruano",
        base_url="https://www.gob.pe",
        source_family="GOBPE",
        authority=e.SourceAuthority.ISSUING_ENTITY,
    )
    version_id, stored_count = _archive_captures(
        session,
        store,
        system=system,
        series="GOBPE_OFF",
        publication_code=f"{gob_slug}-funcionarios",
        captures=batch.captures,
    )

    now = datetime.now(UTC)
    created = 0
    updated = 0
    for rec in batch.officials:
        name_norm = normalize_person_name(rec.full_name)
        key = _official_entry_key(name_norm, rec.role_title, rec.resolution_raw)
        existing = session.scalar(
            select(m.GobpeOfficialSnapshot).where(
                m.GobpeOfficialSnapshot.watched_entity_id == entity.id,
                m.GobpeOfficialSnapshot.entry_key == key,
            )
        )
        person_id = _find_person_by_dni(session, rec.dni)
        if existing is not None:
            existing.last_seen_at = now
            existing.artifact_version_id = version_id or existing.artifact_version_id
            if rec.dni and not existing.identifier_value:
                existing.identifier_value = rec.dni
            if person_id and not existing.person_id:
                existing.person_id = person_id
            if rec.email:
                existing.email = rec.email
            if rec.phone:
                existing.phone = rec.phone
            if rec.profile_url:
                existing.profile_url = rec.profile_url
            updated += 1
        else:
            session.add(
                m.GobpeOfficialSnapshot(
                    watched_entity_id=entity.id,
                    entry_key=key,
                    full_name=rec.full_name,
                    name_normalized=name_norm,
                    identifier_value=rec.dni,
                    role_title=rec.role_title,
                    started_at_raw=rec.started_at_raw,
                    started_at=rec.started_at,
                    resolution_raw=rec.resolution_raw,
                    email=rec.email,
                    phone=rec.phone,
                    profile_url=rec.profile_url,
                    person_id=person_id,
                    artifact_version_id=version_id,
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
            created += 1

    session.flush()
    return SyncSummary(
        source="gobpe_officials",
        entity_slug=entity.slug,
        created=created,
        updated=updated,
        skipped=0,
        artifacts_stored=stored_count,
    )


def sync_gobpe_norms(
    session: Session,
    store: ArtifactStore,
    client: GobpeClient,
    entity_slug: str,
    *,
    term: str = "",
    date_from: str = "",
    date_to: str = "",
    limit: int = 100,
) -> SyncSummary:
    """Captura y persiste normas publicadas por una entidad en `gob.pe`."""
    entity = require_watched_entity(session, entity_slug)
    gob_slug = entity.gobpe_slug or entity.slug
    batch: GobpeNormsBatch = client.fetch_norms(
        gob_slug, term=term, date_from=date_from, date_to=date_to, limit=limit
    )

    system = _get_or_create_source_system(
        session,
        name="Gob.pe — Portal del Estado Peruano",
        base_url="https://www.gob.pe",
        source_family="GOBPE",
        authority=e.SourceAuthority.ISSUING_ENTITY,
    )
    version_id, stored_count = _archive_captures(
        session,
        store,
        system=system,
        series="GOBPE_NORM",
        publication_code=f"{gob_slug}-normas",
        captures=batch.captures,
    )

    now = datetime.now(UTC)
    created = 0
    updated = 0
    for rec in batch.norms:
        existing = session.scalar(
            select(m.GobpeNorm).where(
                m.GobpeNorm.watched_entity_id == entity.id,
                m.GobpeNorm.external_id == rec.external_id,
            )
        )
        if existing is not None:
            existing.title = rec.title
            existing.code = rec.code or existing.code
            existing.summary = rec.summary or existing.summary
            existing.pdf_url = rec.pdf_url or existing.pdf_url
            existing.page_url = rec.page_url or existing.page_url
            existing.artifact_version_id = version_id or existing.artifact_version_id
            existing.captured_at = now
            updated += 1
        else:
            session.add(
                m.GobpeNorm(
                    watched_entity_id=entity.id,
                    external_id=rec.external_id,
                    code=rec.code,
                    title=rec.title,
                    doc_type=rec.doc_type,
                    published_date=rec.published_date,
                    published_raw=rec.published_raw,
                    issuer=rec.issuer,
                    summary=rec.summary,
                    page_url=rec.page_url,
                    pdf_url=rec.pdf_url,
                    artifact_version_id=version_id,
                    captured_at=now,
                )
            )
            created += 1

    session.flush()
    return SyncSummary(
        source="gobpe_norms",
        entity_slug=entity.slug,
        created=created,
        updated=updated,
        skipped=0,
        artifacts_stored=stored_count,
    )


def _upsert_procurement(
    session: Session,
    *,
    source_kind: e.ProcurementKind,
    external_key: str,
    values: dict[str, Any],
) -> bool:
    """Inserta o actualiza un `ProcurementRecord`. Devuelve True si se creó."""
    existing = session.scalar(
        select(m.ProcurementRecord).where(
            m.ProcurementRecord.source_kind == source_kind,
            m.ProcurementRecord.external_key == external_key,
        )
    )
    if existing is not None:
        for field_name, val in values.items():
            if val is not None:
                setattr(existing, field_name, val)
        return False
    session.add(
        m.ProcurementRecord(
            source_kind=source_kind,
            external_key=external_key,
            **values,
        )
    )
    return True


def sync_seace_ocds(
    session: Session,
    store: ArtifactStore,
    client: SeaceClient,
    entity_slug: str,
    *,
    year: int | None = None,
    query: str = "",
    max_pages: int = 10,
    fetch_details: bool = False,
) -> SyncSummary:
    """Captura y persiste procedimientos de selección OCDS para una entidad vigilada."""
    entity = require_watched_entity(session, entity_slug)
    if not entity.seace_ocds_id and not query:
        raise CivicIngestError(
            f"La entidad '{entity.slug}' no tiene `seace_ocds_id` configurado "
            "(p. ej. PE-CONSUCODE-201186)."
        )
    batch: SeaceProcessBatch = client.fetch_ocds_processes(
        entity_ocds_id=entity.seace_ocds_id or "",
        year=year,
        query=query,
        max_pages=max_pages,
        fetch_details=fetch_details,
    )
    system = _get_or_create_source_system(
        session,
        name="OECE — Contrataciones Abiertas (SEACE OCDS)",
        base_url="https://contratacionesabiertas.oece.gob.pe",
        source_family="SEACE_OCDS",
        authority=e.SourceAuthority.ISSUING_ENTITY,
    )
    version_id, stored_count = _archive_captures(
        session,
        store,
        system=system,
        series="SEACE_OCDS",
        publication_code=f"{entity.slug}-ocds-{year or 'all'}",
        captures=batch.captures,
    )

    now = datetime.now(UTC)
    cache: dict[str, m.Contractor] = {}
    created = 0
    updated = 0

    for proc in batch.processes:
        suppliers = proc.suppliers or ()
        period = proc.published_date.strftime("%Y-%m") if proc.published_date else None
        base_details = {
            **proc.details,
            "system": proc.system,
            "suppliers": [{"ruc": s.ruc, "name": s.name} for s in suppliers],
        }
        if len(suppliers) <= 1:
            sup = suppliers[0] if suppliers else None
            contractor = (
                _upsert_contractor(session, ruc=sup.ruc, name=sup.name, seen_at=now, cache=cache)
                if sup
                else None
            )
            is_new = _upsert_procurement(
                session,
                source_kind=e.ProcurementKind.OCDS_PROCESS,
                external_key=proc.ocid,
                values={
                    "watched_entity_id": entity.id,
                    "entity_ruc": proc.entity_ruc or entity.ruc,
                    "entity_name": proc.entity_name or entity.name,
                    "contractor_id": contractor.id if contractor else None,
                    "contractor_ruc": contractor.ruc if contractor else (sup.ruc if sup else None),
                    "contractor_name": (
                        contractor.name_canonical if contractor else (sup.name if sup else None)
                    ),
                    "nomenclature": proc.nomenclature,
                    "order_type": "Procedimiento de selección",
                    "description": proc.description,
                    "object_type": proc.category,
                    "method": proc.method,
                    "status": proc.stage,
                    "outcome": proc.stage,
                    "amount": proc.amount,
                    "currency": proc.currency,
                    "reserved_amount": proc.reserved_amount,
                    "issued_date": proc.published_date,
                    "period": period,
                    "tenderers_count": proc.tenderers_count,
                    "source_url": proc.portal_url,
                    "documents_json": list(proc.documents),
                    "details_json": base_details,
                    "artifact_version_id": version_id,
                    "captured_at": now,
                },
            )
            created += int(is_new)
            updated += int(not is_new)
        else:
            for idx, sup in enumerate(suppliers, start=1):
                contractor = _upsert_contractor(
                    session, ruc=sup.ruc, name=sup.name, seen_at=now, cache=cache
                )
                ext_key = f"{proc.ocid}::sup:{sup.ruc or idx}"
                is_new = _upsert_procurement(
                    session,
                    source_kind=e.ProcurementKind.OCDS_PROCESS,
                    external_key=ext_key,
                    values={
                        "watched_entity_id": entity.id,
                        "entity_ruc": proc.entity_ruc or entity.ruc,
                        "entity_name": proc.entity_name or entity.name,
                        "contractor_id": contractor.id if contractor else None,
                        "contractor_ruc": contractor.ruc if contractor else sup.ruc,
                        "contractor_name": (contractor.name_canonical if contractor else sup.name),
                        "nomenclature": proc.nomenclature,
                        "order_type": "Procedimiento de selección",
                        "description": proc.description,
                        "object_type": proc.category,
                        "method": proc.method,
                        "status": proc.stage,
                        "outcome": proc.stage,
                        "amount": proc.amount,
                        "currency": proc.currency,
                        "reserved_amount": proc.reserved_amount,
                        "issued_date": proc.published_date,
                        "period": period,
                        "tenderers_count": proc.tenderers_count,
                        "source_url": proc.portal_url,
                        "documents_json": list(proc.documents),
                        "details_json": base_details,
                        "artifact_version_id": version_id,
                        "captured_at": now,
                    },
                )
                created += int(is_new)
                updated += int(not is_new)

    session.flush()
    return SyncSummary(
        source="seace_ocds",
        entity_slug=entity.slug,
        created=created,
        updated=updated,
        skipped=0,
        artifacts_stored=stored_count,
    )


def sync_seace_minor_contracts(
    session: Session,
    store: ArtifactStore,
    client: SeaceClient,
    entity_slug: str,
    *,
    query: str = "",
    max_pages: int = 10,
    fetch_details: bool = False,
) -> SyncSummary:
    """Captura y persiste contrataciones menores ≤ 8 UIT para una entidad vigilada."""
    entity = require_watched_entity(session, entity_slug)
    if not entity.seace_8uit_id and not query:
        raise CivicIngestError(
            f"La entidad '{entity.slug}' no tiene `seace_8uit_id` configurado (p. ej. 23308)."
        )
    batch: SeaceMinorBatch = client.fetch_minor_contracts(
        entity_seace_id=entity.seace_8uit_id or "",
        query=query,
        max_pages=max_pages,
        fetch_details=fetch_details,
    )
    system = _get_or_create_source_system(
        session,
        name="SEACE — Contrataciones menores ≤ 8 UIT",
        base_url="https://prod6.seace.gob.pe",
        source_family="SEACE_8UIT",
        authority=e.SourceAuthority.ISSUING_ENTITY,
    )
    version_id, stored_count = _archive_captures(
        session,
        store,
        system=system,
        series="SEACE_8UIT",
        publication_code=f"{entity.slug}-8uit",
        captures=batch.captures,
    )

    now = datetime.now(UTC)
    cache: dict[str, m.Contractor] = {}
    created = 0
    updated = 0

    for contract in batch.contracts:
        period = contract.published_date.strftime("%Y-%m") if contract.published_date else None
        if contract.items:
            for idx, item in enumerate(contract.items, start=1):
                contractor = _upsert_contractor(
                    session,
                    ruc=item.supplier_ruc,
                    name=item.supplier_name,
                    seen_at=now,
                    cache=cache,
                )
                is_new = _upsert_procurement(
                    session,
                    source_kind=e.ProcurementKind.MINOR_8UIT,
                    external_key=f"8uit:{contract.contract_id}:item:{idx}",
                    values={
                        "watched_entity_id": entity.id,
                        "entity_ruc": entity.ruc,
                        "entity_name": contract.entity_name or entity.name,
                        "contractor_id": contractor.id if contractor else None,
                        "contractor_ruc": contractor.ruc if contractor else item.supplier_ruc,
                        "contractor_name": (
                            contractor.name_canonical if contractor else item.supplier_name
                        ),
                        "nomenclature": contract.nomenclature,
                        "order_type": "Contratación ≤ 8 UIT",
                        "description": item.description or contract.description,
                        "object_type": contract.object_type,
                        "method": contract.invitation_type,
                        "status": contract.status,
                        "outcome": item.status or contract.outcome,
                        "amount": item.amount,
                        "currency": item.currency,
                        "reserved_amount": False,
                        "issued_date": contract.published_date,
                        "period": period,
                        "area_usuaria": contract.area_usuaria,
                        "source_url": contract.portal_url,
                        "documents_json": list(contract.documents),
                        "details_json": {
                            "contract_id": contract.contract_id,
                            "classification": item.classification,
                            "quantity": item.quantity,
                            "unit": item.unit,
                        },
                        "artifact_version_id": version_id,
                        "captured_at": now,
                    },
                )
                created += int(is_new)
                updated += int(not is_new)
        else:
            is_new = _upsert_procurement(
                session,
                source_kind=e.ProcurementKind.MINOR_8UIT,
                external_key=f"8uit:{contract.contract_id}",
                values={
                    "watched_entity_id": entity.id,
                    "entity_ruc": entity.ruc,
                    "entity_name": contract.entity_name or entity.name,
                    "nomenclature": contract.nomenclature,
                    "order_type": "Contratación ≤ 8 UIT",
                    "description": contract.description,
                    "object_type": contract.object_type,
                    "method": contract.invitation_type,
                    "status": contract.status,
                    "outcome": contract.outcome,
                    "currency": "PEN",
                    "reserved_amount": False,
                    "issued_date": contract.published_date,
                    "period": period,
                    "area_usuaria": contract.area_usuaria,
                    "source_url": contract.portal_url,
                    "documents_json": list(contract.documents),
                    "details_json": {"contract_id": contract.contract_id},
                    "artifact_version_id": version_id,
                    "captured_at": now,
                },
            )
            created += int(is_new)
            updated += int(not is_new)

    session.flush()
    return SyncSummary(
        source="seace_8uit",
        entity_slug=entity.slug,
        created=created,
        updated=updated,
        skipped=0,
        artifacts_stored=stored_count,
    )


def _conosce_external_key(rec: ConosceOrderRecord) -> str:
    payload = "|".join(
        [
            rec.period,
            rec.entity_ruc,
            rec.order_type or "",
            rec.order_number or "",
            rec.order_code or "",
            rec.contractor_ruc,
            rec.issued_at.isoformat() if rec.issued_at else "",
            f"{rec.amount:.2f}" if rec.amount is not None else "",
            rec.description[:80],
        ]
    )
    return "conosce:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:40]


def ingest_conosce_orders(
    session: Session,
    records: Iterable[ConosceOrderRecord],
    *,
    scope_key: str,
    source_kind: str,
    entity_slug: str | None = None,
) -> SyncSummary:
    """Persiste órdenes CONOSCE filtradas (desde Excel mensual o SQLite local)."""
    watched_by_ruc: dict[str, str] = {
        row.ruc: row.id for row in session.scalars(select(m.WatchedEntity)).all()
    }
    now = datetime.now(UTC)
    cache: dict[str, m.Contractor] = {}
    created = 0
    updated = 0
    counts_by_period: dict[str, int] = {}

    for rec in records:
        contractor = _upsert_contractor(
            session,
            ruc=rec.contractor_ruc,
            name=rec.contractor_name,
            seen_at=now,
            cache=cache,
        )
        ext_key = _conosce_external_key(rec)
        issued = rec.issued_at or rec.registered_at
        period = issued.strftime("%Y-%m") if issued else (rec.period or None)
        is_new = _upsert_procurement(
            session,
            source_kind=e.ProcurementKind.CONOSCE_ORDER,
            external_key=ext_key,
            values={
                "watched_entity_id": watched_by_ruc.get(rec.entity_ruc),
                "entity_ruc": rec.entity_ruc,
                "entity_name": rec.entity_name,
                "contractor_id": contractor.id if contractor else None,
                "contractor_ruc": contractor.ruc if contractor else rec.contractor_ruc,
                "contractor_name": (
                    contractor.name_canonical if contractor else rec.contractor_name
                ),
                "nomenclature": rec.order_code or rec.order_number,
                "order_type": rec.order_type,
                "description": rec.description,
                "object_type": rec.object_type,
                "method": rec.contracting_type,
                "status": rec.status,
                "outcome": rec.status,
                "amount": rec.amount,
                "currency": rec.currency,
                "reserved_amount": False,
                "issued_date": issued,
                "period": period,
                "details_json": {
                    "source_period": rec.period,
                    "entity_department": rec.entity_department,
                    "order_number": rec.order_number,
                    "registered_at": rec.registered_at.isoformat() if rec.registered_at else None,
                    "committed_at": rec.committed_at.isoformat() if rec.committed_at else None,
                    "notified_at": rec.notified_at.isoformat() if rec.notified_at else None,
                },
                "captured_at": now,
            },
        )
        created += int(is_new)
        updated += int(not is_new)
        p_key = rec.period or (period or "unknown")
        counts_by_period[p_key] = counts_by_period.get(p_key, 0) + 1

    for p_key, matched in counts_by_period.items():
        log_row = session.scalar(
            select(m.ConosceLoadedPeriod).where(
                m.ConosceLoadedPeriod.period == p_key,
                m.ConosceLoadedPeriod.scope_key == scope_key,
            )
        )
        if log_row is not None:
            log_row.rows_matched = matched
            log_row.source_kind = source_kind
            log_row.loaded_at = now
        else:
            session.add(
                m.ConosceLoadedPeriod(
                    period=p_key,
                    scope_key=scope_key,
                    source_kind=source_kind,
                    rows_matched=matched,
                    loaded_at=now,
                )
            )

    session.flush()
    return SyncSummary(
        source=f"conosce_{source_kind}",
        entity_slug=entity_slug,
        created=created,
        updated=updated,
        skipped=0,
        artifacts_stored=0,
    )


def import_conosce_from_source(
    session: Session,
    client: SeaceClient,
    *,
    entity_slug: str | None = None,
    contractor_rucs: set[str] | None = None,
    xlsx_path: Path | None = None,
    sqlite_path: Path | None = None,
    period: str = "",
    period_from: str = "",
    period_to: str = "",
    download_dir: Path | None = None,
) -> SyncSummary:
    """Importa órdenes CONOSCE desde un `.xlsx`, un `ordenes.sqlite` o descarga online."""
    entity_rucs: set[str] | None = None
    scope_parts: list[str] = []
    if entity_slug:
        entity = require_watched_entity(session, entity_slug)
        entity_rucs = {entity.ruc}
        scope_parts.append(f"entity:{entity.ruc}")
    if contractor_rucs:
        clean_cons = {r.strip().upper() for r in contractor_rucs if r.strip()}
        contractor_rucs = clean_cons or None
        if contractor_rucs:
            scope_parts.append("contractor:" + ",".join(sorted(contractor_rucs)))
    if not entity_rucs and not contractor_rucs:
        raise CivicIngestError(
            "Debes indicar al menos `--entity <slug>` o `--contractor-ruc <ruc>` para evitar "
            "cargar millones de filas ajenas a tus entidades/proveedores vigilados."
        )
    scope_key = "|".join(scope_parts)

    if sqlite_path is not None:
        rows = client.iter_conosce_sqlite(
            sqlite_path,
            entity_rucs=entity_rucs,
            contractor_rucs=contractor_rucs,
            period_from=period_from,
            period_to=period_to,
        )
        return ingest_conosce_orders(
            session,
            rows,
            scope_key=scope_key,
            source_kind="sqlite_import",
            entity_slug=entity_slug,
        )

    if xlsx_path is not None:
        if not period:
            raise CivicIngestError("Indica `--period AAAA-MM` al importar un archivo Excel.")
        rows = client.iter_conosce_xlsx(
            xlsx_path,
            period=period,
            entity_rucs=entity_rucs,
            contractor_rucs=contractor_rucs,
        )
        return ingest_conosce_orders(
            session,
            rows,
            scope_key=scope_key,
            source_kind="xlsx_file",
            entity_slug=entity_slug,
        )

    if not period:
        raise CivicIngestError(
            "Indica `--period AAAA-MM`, `--xlsx <archivo>` o `--from-sqlite <ordenes.sqlite>`."
        )
    dest = download_dir or Path("var/tmp_conosce")
    downloaded = client.download_conosce_month(period, dest)
    rows = client.iter_conosce_xlsx(
        downloaded,
        period=period,
        entity_rucs=entity_rucs,
        contractor_rucs=contractor_rucs,
    )
    return ingest_conosce_orders(
        session,
        rows,
        scope_key=scope_key,
        source_kind="xlsx_live",
        entity_slug=entity_slug,
    )


# ---------------------------------------------------------------------------
# Consultas de lectura para CLI y API /v1 (Regla 6: jamás exponer DNI en /v1)
# ---------------------------------------------------------------------------


def list_watched_entities(session: Session) -> list[dict[str, Any]]:
    entities = session.scalars(select(m.WatchedEntity).order_by(m.WatchedEntity.slug)).all()
    out: list[dict[str, Any]] = []
    for ent in entities:
        off_cnt = (
            session.scalar(
                select(func.count())
                .select_from(m.GobpeOfficialSnapshot)
                .where(m.GobpeOfficialSnapshot.watched_entity_id == ent.id)
            )
            or 0
        )
        norm_cnt = (
            session.scalar(
                select(func.count())
                .select_from(m.GobpeNorm)
                .where(m.GobpeNorm.watched_entity_id == ent.id)
            )
            or 0
        )
        proc_cnt = (
            session.scalar(
                select(func.count())
                .select_from(m.ProcurementRecord)
                .where(m.ProcurementRecord.watched_entity_id == ent.id)
            )
            or 0
        )
        out.append(
            {
                "id": ent.id,
                "slug": ent.slug,
                "name": ent.name,
                "ruc": ent.ruc,
                "gobpe_slug": ent.gobpe_slug,
                "seace_ocds_id": ent.seace_ocds_id,
                "seace_8uit_id": ent.seace_8uit_id,
                "active": ent.active,
                "counts": {
                    "officials": off_cnt,
                    "norms": norm_cnt,
                    "procurements": proc_cnt,
                },
            }
        )
    return out


def list_entity_officials(
    session: Session,
    slug: str,
    *,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Devuelve funcionarios públicos sin `identifier_value` (Regla 6)."""
    entity = require_watched_entity(session, slug)
    rows = session.scalars(
        select(m.GobpeOfficialSnapshot)
        .where(m.GobpeOfficialSnapshot.watched_entity_id == entity.id)
        .order_by(m.GobpeOfficialSnapshot.full_name)
        .limit(limit)
        .offset(offset)
    ).all()
    return [
        {
            "id": r.id,
            "full_name": r.full_name,
            "name_normalized": r.name_normalized,
            "role_title": r.role_title,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "started_at_raw": r.started_at_raw,
            "resolution_raw": r.resolution_raw,
            "email": r.email,
            "phone": r.phone,
            "profile_url": r.profile_url,
            "person_id": r.person_id,
            "has_declared_identifier": bool(r.identifier_value),
            "first_seen_at": r.first_seen_at.isoformat(),
            "last_seen_at": r.last_seen_at.isoformat(),
        }
        for r in rows
    ]


def list_entity_procurements(
    session: Session,
    slug: str,
    *,
    source_kind: str | None = None,
    contractor_ruc: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    query: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    entity = require_watched_entity(session, slug)
    stmt = select(m.ProcurementRecord).where(
        or_(
            m.ProcurementRecord.watched_entity_id == entity.id,
            m.ProcurementRecord.entity_ruc == entity.ruc,
        )
    )
    if source_kind:
        stmt = stmt.where(m.ProcurementRecord.source_kind == e.ProcurementKind(source_kind))
    if contractor_ruc:
        stmt = stmt.where(m.ProcurementRecord.contractor_ruc == contractor_ruc.strip().upper())
    if date_from:
        stmt = stmt.where(m.ProcurementRecord.issued_date >= date_from)
    if date_to:
        stmt = stmt.where(m.ProcurementRecord.issued_date <= date_to)
    if query and query.strip():
        pat = f"%{query.strip().lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(m.ProcurementRecord.description).like(pat),
                func.lower(m.ProcurementRecord.nomenclature).like(pat),
                func.lower(m.ProcurementRecord.contractor_name).like(pat),
            )
        )
    stmt = stmt.order_by(m.ProcurementRecord.issued_date.desc(), m.ProcurementRecord.id.desc())
    rows = session.scalars(stmt.limit(limit).offset(offset)).all()
    return [_serialize_procurement(r) for r in rows]


def contractor_dossier(session: Session, ruc: str, *, limit: int = 100) -> dict[str, Any] | None:
    """Resumen consolidado de un contratista (en todas las entidades cargadas)."""
    clean_ruc = ruc.strip().upper()
    contractor = session.scalar(select(m.Contractor).where(m.Contractor.ruc == clean_ruc))
    if contractor is None:
        return None
    rows = session.scalars(
        select(m.ProcurementRecord)
        .where(m.ProcurementRecord.contractor_ruc == clean_ruc)
        .order_by(m.ProcurementRecord.issued_date.desc(), m.ProcurementRecord.id.desc())
        .limit(limit)
    ).all()

    totals_by_entity: dict[tuple[str, str], dict[str, Any]] = {}
    for row in session.scalars(
        select(m.ProcurementRecord).where(m.ProcurementRecord.contractor_ruc == clean_ruc)
    ).all():
        if (row.status or "").strip().lower() == "anulada":
            continue
        ent_ruc = row.entity_ruc or ""
        ent_name = row.entity_name or ent_ruc
        curr = row.currency or "PEN"
        key = (ent_ruc, curr)
        bucket = totals_by_entity.setdefault(
            key,
            {
                "entity_ruc": ent_ruc,
                "entity_name": ent_name,
                "currency": curr,
                "records_count": 0,
                "total_amount": 0.0,
            },
        )
        if len(ent_name) > len(str(bucket["entity_name"])):
            bucket["entity_name"] = ent_name
        bucket["records_count"] += 1
        bucket["total_amount"] = round(bucket["total_amount"] + (row.amount or 0.0), 2)

    return {
        "ruc": contractor.ruc,
        "name_canonical": contractor.name_canonical,
        "name_normalized": contractor.name_normalized,
        "kind": str(contractor.kind),
        "first_seen_at": contractor.first_seen_at.isoformat(),
        "last_seen_at": contractor.last_seen_at.isoformat(),
        "totals_by_entity": sorted(
            totals_by_entity.values(), key=lambda x: x["total_amount"], reverse=True
        ),
        "records": [_serialize_procurement(r) for r in rows],
    }


def _serialize_procurement(r: m.ProcurementRecord) -> dict[str, Any]:
    return {
        "id": r.id,
        "source_kind": str(r.source_kind),
        "external_key": r.external_key,
        "entity_ruc": r.entity_ruc,
        "entity_name": r.entity_name,
        "contractor_ruc": r.contractor_ruc,
        "contractor_name": r.contractor_name,
        "nomenclature": r.nomenclature,
        "order_type": r.order_type,
        "description": r.description,
        "object_type": r.object_type,
        "method": r.method,
        "status": r.status,
        "outcome": r.outcome,
        "amount": r.amount,
        "currency": r.currency,
        "reserved_amount": r.reserved_amount,
        "issued_date": r.issued_date.isoformat() if r.issued_date else None,
        "period": r.period,
        "area_usuaria": r.area_usuaria,
        "tenderers_count": r.tenderers_count,
        "source_url": r.source_url,
        "artifact_version_id": r.artifact_version_id,
    }
