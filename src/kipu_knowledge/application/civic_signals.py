"""Servicios de aplicación para el motor determinista de señales (Fase 3 / ADR-0010).

Carga hechos de contratación y funcionarios de una entidad vigilada, ejecuta
las reglas puras de `domain/signals.py` y persiste las señales en
`integrity_signal` de manera idempotente sin sobreescribir decisiones humanas
de triaje (`REVIEWING`, `PROMOTED_TO_CASE`, `DISMISSED`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.application.civic_ingest import CivicIngestError, require_watched_entity
from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.signals import (
    OfficialFact,
    ProcurementFact,
    detect_all_signals,
)


@dataclass(frozen=True, slots=True)
class SignalRunSummary:
    entity_slug: str
    total_detected: int
    created: int
    updated: int
    counts_by_code: dict[str, int]
    counts_by_severity: dict[str, int]


def _load_procurement_facts(session: Session, entity: m.WatchedEntity) -> list[ProcurementFact]:
    contractor_kinds: dict[str, str] = {
        ruc: str(kind) for ruc, kind in session.execute(select(m.Contractor.ruc, m.Contractor.kind))
    }
    rows = session.scalars(
        select(m.ProcurementRecord).where(
            or_(
                m.ProcurementRecord.watched_entity_id == entity.id,
                m.ProcurementRecord.entity_ruc == entity.ruc,
            )
        )
    ).all()
    return [
        ProcurementFact(
            record_id=r.id,
            source_kind=str(r.source_kind),
            external_key=r.external_key,
            entity_ruc=r.entity_ruc or entity.ruc,
            contractor_ruc=r.contractor_ruc,
            contractor_name=r.contractor_name,
            contractor_kind=contractor_kinds.get(r.contractor_ruc or ""),
            nomenclature=r.nomenclature,
            order_type=r.order_type,
            description=r.description or "",
            method=r.method,
            status=r.status,
            amount=r.amount,
            currency=r.currency or "PEN",
            issued_date=r.issued_date,
            tenderers_count=r.tenderers_count,
            source_url=r.source_url,
            artifact_version_id=r.artifact_version_id,
        )
        for r in rows
    ]


def _load_official_facts(session: Session, entity: m.WatchedEntity) -> list[OfficialFact]:
    """Carga inicios de cargo desde `gobpe_official_snapshot` (sin DNI) y `role_assignment`."""
    facts: list[OfficialFact] = []
    snaps = session.scalars(
        select(m.GobpeOfficialSnapshot).where(
            m.GobpeOfficialSnapshot.watched_entity_id == entity.id,
            m.GobpeOfficialSnapshot.started_at.is_not(None),
        )
    ).all()
    for snap in snaps:
        if snap.started_at is None:
            continue
        facts.append(
            OfficialFact(
                official_snapshot_id=snap.id,
                full_name=snap.full_name,
                role_title=snap.role_title or "",
                started_at=snap.started_at,
                resolution_raw=snap.resolution_raw,
                source_label="gob.pe",
            )
        )

    if entity.organization_id:
        stmt = (
            select(m.RoleAssignment, m.Person, m.Position)
            .join(m.Person, m.Person.id == m.RoleAssignment.person_id)
            .join(m.Position, m.Position.id == m.RoleAssignment.position_id)
            .where(m.Position.organization_id == entity.organization_id)
        )
        for assignment, person, position in session.execute(stmt).all():
            start_dt = assignment.valid_from
            if start_dt is None:
                continue
            facts.append(
                OfficialFact(
                    official_snapshot_id=None,
                    full_name=person.preferred_name,
                    role_title=position.title_canonical,
                    started_at=start_dt,
                    resolution_raw=None,
                    source_label="El Peruano",
                )
            )
    return facts


def run_entity_signals(
    session: Session,
    entity_slug: str,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> SignalRunSummary:
    """Ejecuta el motor determinista de señales sobre una entidad y persiste resultados."""
    entity = require_watched_entity(session, entity_slug)
    proc_facts = _load_procurement_facts(session, entity)
    official_facts = _load_official_facts(session, entity)
    detected = detect_all_signals(proc_facts, official_facts, date_from=date_from, date_to=date_to)

    now = datetime.now(UTC)
    created = 0
    updated = 0
    counts_by_code: dict[str, int] = {}
    counts_by_severity: dict[str, int] = {}

    for sig in detected:
        code_str = str(sig.signal_code)
        sev_str = str(sig.severity)
        counts_by_code[code_str] = counts_by_code.get(code_str, 0) + 1
        counts_by_severity[sev_str] = counts_by_severity.get(sev_str, 0) + 1

        existing = session.scalar(
            select(m.IntegritySignal).where(
                m.IntegritySignal.watched_entity_id == entity.id,
                m.IntegritySignal.fingerprint == sig.fingerprint,
            )
        )
        if existing is not None:
            existing.rule_version = sig.rule_version
            existing.severity = sig.severity
            existing.title = sig.title
            existing.summary = sig.summary
            existing.period_from = sig.period_from
            existing.period_to = sig.period_to
            existing.total_amount = sig.total_amount
            existing.currency = sig.currency
            existing.records_count = sig.records_count
            existing.contractor_ruc = sig.contractor_ruc
            existing.contractor_name = sig.contractor_name
            existing.official_snapshot_id = sig.official_snapshot_id
            existing.official_name = sig.official_name
            existing.official_role = sig.official_role
            existing.evidence_json = sig.evidence
            existing.updated_at = now
            updated += 1
        else:
            session.add(
                m.IntegritySignal(
                    watched_entity_id=entity.id,
                    signal_code=sig.signal_code,
                    rule_version=sig.rule_version,
                    fingerprint=sig.fingerprint,
                    severity=sig.severity,
                    status=e.SignalStatus.NEW,
                    title=sig.title,
                    summary=sig.summary,
                    period_from=sig.period_from,
                    period_to=sig.period_to,
                    total_amount=sig.total_amount,
                    currency=sig.currency,
                    records_count=sig.records_count,
                    contractor_ruc=sig.contractor_ruc,
                    contractor_name=sig.contractor_name,
                    official_snapshot_id=sig.official_snapshot_id,
                    official_name=sig.official_name,
                    official_role=sig.official_role,
                    evidence_json=sig.evidence,
                    detected_at=now,
                    updated_at=now,
                )
            )
            created += 1

    session.flush()
    return SignalRunSummary(
        entity_slug=entity.slug,
        total_detected=len(detected),
        created=created,
        updated=updated,
        counts_by_code=counts_by_code,
        counts_by_severity=counts_by_severity,
    )


def list_entity_signals(
    session: Session,
    entity_slug: str,
    *,
    signal_code: str | None = None,
    severity: str | None = None,
    status: str | None = None,
    contractor_ruc: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    entity = require_watched_entity(session, entity_slug)
    stmt = select(m.IntegritySignal).where(m.IntegritySignal.watched_entity_id == entity.id)
    if signal_code:
        stmt = stmt.where(m.IntegritySignal.signal_code == e.SignalCode(signal_code))
    if severity:
        stmt = stmt.where(m.IntegritySignal.severity == e.SignalSeverity(severity))
    if status:
        stmt = stmt.where(m.IntegritySignal.status == e.SignalStatus(status))
    if contractor_ruc:
        stmt = stmt.where(m.IntegritySignal.contractor_ruc == contractor_ruc.strip().upper())

    sev_rank = case(
        (m.IntegritySignal.severity == e.SignalSeverity.HIGH, 0),
        (m.IntegritySignal.severity == e.SignalSeverity.MEDIUM, 1),
        else_=2,
    )
    stmt = stmt.order_by(
        sev_rank,
        m.IntegritySignal.total_amount.desc(),
        m.IntegritySignal.detected_at.desc(),
    )
    rows = session.scalars(stmt.limit(limit).offset(offset)).all()
    return [_serialize_signal(r, include_evidence=False) for r in rows]


def get_signal_detail(session: Session, signal_id: str) -> dict[str, Any] | None:
    row = session.get(m.IntegritySignal, signal_id)
    if row is None:
        return None
    return _serialize_signal(row, include_evidence=True)


def update_signal_status(session: Session, signal_id: str, new_status: str) -> dict[str, Any]:
    row = session.get(m.IntegritySignal, signal_id)
    if row is None:
        raise CivicIngestError(f"Señal no encontrada: {signal_id}")
    row.status = e.SignalStatus(new_status)
    row.updated_at = datetime.now(UTC)
    session.flush()
    return _serialize_signal(row, include_evidence=False)


def _serialize_signal(r: m.IntegritySignal, *, include_evidence: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": r.id,
        "signal_code": str(r.signal_code),
        "rule_version": r.rule_version,
        "severity": str(r.severity),
        "status": str(r.status),
        "title": r.title,
        "summary": r.summary,
        "period_from": r.period_from.isoformat() if r.period_from else None,
        "period_to": r.period_to.isoformat() if r.period_to else None,
        "total_amount": r.total_amount,
        "currency": r.currency,
        "records_count": r.records_count,
        "contractor_ruc": r.contractor_ruc,
        "contractor_name": r.contractor_name,
        "official_snapshot_id": r.official_snapshot_id,
        "official_name": r.official_name,
        "official_role": r.official_role,
        "detected_at": r.detected_at.isoformat(),
        "updated_at": r.updated_at.isoformat(),
    }
    if include_evidence:
        payload["evidence"] = r.evidence_json
    return payload
