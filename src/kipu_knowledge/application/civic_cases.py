"""Servicios de aplicación para Casos, Paquete Probatorio y Seguimiento (Fase 4 / ADR-0010).

Permite:
- Agrupar señales, compras, funcionarios, normas y archivos adjuntos (en CAS) en
  expedientes (`InvestigationCase`).
- Llevar seguimiento de trámites SAIP (Ley 27806) y denuncias (Contraloría,
  PCM, OCI, Fiscalía) con cálculo automático de plazos en días hábiles.
- Exportar el contexto Markdown para redactar con un agente IA externo y el
  paquete probatorio ZIP con manifiesto SHA-256 hacia `CASES_DIR` (Drive).
- Buscar personas/actores de forma separada en `gob.pe` y `SEACE/CONOSCE`.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.application.civic_ingest import CivicIngestError, require_watched_entity
from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.clock import civil_today
from kipu_knowledge.domain.contracts import ArtifactStore
from kipu_knowledge.domain.deadlines import (
    add_business_days,
    business_days_remaining,
    default_deadline_days,
)
from kipu_knowledge.domain.text_repair import strip_diacritics_upper


@dataclass(frozen=True, slots=True)
class ExportedPackage:
    case_code: str
    directory: Path
    markdown_path: Path
    zip_path: Path
    manifest_path: Path
    attachments_included: int


def _next_case_code(session: Session) -> str:
    year = civil_today().year
    prefix = f"CASO-{year}-"
    existing_codes = session.scalars(
        select(m.InvestigationCase.code).where(m.InvestigationCase.code.like(f"{prefix}%"))
    ).all()
    max_seq = 0
    for code in existing_codes:
        tail = code[len(prefix) :]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:03d}"


def _require_case(session: Session, case_id_or_code: str) -> m.InvestigationCase:
    key = case_id_or_code.strip()
    row = session.get(m.InvestigationCase, key)
    if row is None:
        row = session.scalar(
            select(m.InvestigationCase).where(func.upper(m.InvestigationCase.code) == key.upper())
        )
    if row is None:
        raise CivicIngestError(f"Caso no encontrado: {case_id_or_code}")
    return row


def create_case(
    session: Session,
    *,
    title: str,
    entity_slug: str | None = None,
    hypothesis: str = "",
    priority: str = "MEDIUM",
    notes: str | None = None,
) -> m.InvestigationCase:
    clean_title = title.strip()
    if not clean_title:
        raise CivicIngestError("El título del caso es obligatorio.")
    entity_id: str | None = None
    if entity_slug and entity_slug.strip():
        entity_id = require_watched_entity(session, entity_slug).id
    now = datetime.now(UTC)
    case = m.InvestigationCase(
        code=_next_case_code(session),
        watched_entity_id=entity_id,
        title=clean_title,
        hypothesis=hypothesis.strip(),
        status=e.CaseStatus.INVESTIGATING,
        priority=e.SignalSeverity(priority),
        notes=notes.strip() if notes and notes.strip() else None,
        created_at=now,
        updated_at=now,
    )
    session.add(case)
    session.flush()
    return case


def update_case(
    session: Session,
    case_id_or_code: str,
    *,
    title: str | None = None,
    hypothesis: str | None = None,
    status: str | None = None,
    priority: str | None = None,
    notes: str | None = None,
) -> m.InvestigationCase:
    case = _require_case(session, case_id_or_code)
    if title is not None and title.strip():
        case.title = title.strip()
    if hypothesis is not None:
        case.hypothesis = hypothesis.strip()
    if status is not None and status.strip():
        case.status = e.CaseStatus(status.strip())
    if priority is not None and priority.strip():
        case.priority = e.SignalSeverity(priority.strip())
    if notes is not None:
        case.notes = notes.strip() or None
    case.updated_at = datetime.now(UTC)
    session.flush()
    return case


def attach_signal_to_case(
    session: Session, case_id_or_code: str, signal_id: str
) -> tuple[m.CaseEvidenceItem, bool]:
    """Vincula una `IntegritySignal` al caso y la marca `PROMOTED_TO_CASE` (idempotente)."""
    case = _require_case(session, case_id_or_code)
    signal = session.get(m.IntegritySignal, signal_id.strip())
    if signal is None:
        raise CivicIngestError(f"Señal no encontrada: {signal_id}")

    existing = session.scalar(
        select(m.CaseEvidenceItem).where(
            m.CaseEvidenceItem.case_id == case.id,
            m.CaseEvidenceItem.signal_id == signal.id,
        )
    )
    now = datetime.now(UTC)
    signal.status = e.SignalStatus.PROMOTED_TO_CASE
    signal.updated_at = now
    if existing is not None:
        session.flush()
        return existing, False

    item = m.CaseEvidenceItem(
        case_id=case.id,
        kind=e.CaseEvidenceKind.SIGNAL,
        title=signal.title,
        summary=signal.summary,
        signal_id=signal.id,
        official_snapshot_id=signal.official_snapshot_id,
        event_date=signal.period_from,
        amount=signal.total_amount,
        currency=signal.currency,
        added_at=now,
    )
    case.updated_at = now
    session.add(item)
    session.flush()
    return item, True


def attach_procurement_to_case(
    session: Session, case_id_or_code: str, procurement_id: str
) -> tuple[m.CaseEvidenceItem, bool]:
    case = _require_case(session, case_id_or_code)
    rec = session.get(m.ProcurementRecord, procurement_id.strip())
    if rec is None:
        raise CivicIngestError(f"Registro de compra no encontrado: {procurement_id}")

    existing = session.scalar(
        select(m.CaseEvidenceItem).where(
            m.CaseEvidenceItem.case_id == case.id,
            m.CaseEvidenceItem.procurement_record_id == rec.id,
        )
    )
    if existing is not None:
        return existing, False

    now = datetime.now(UTC)
    label = rec.nomenclature or rec.external_key
    contractor = f"{rec.contractor_name} ({rec.contractor_ruc})" if rec.contractor_ruc else ""
    item = m.CaseEvidenceItem(
        case_id=case.id,
        kind=e.CaseEvidenceKind.PROCUREMENT,
        title=f"{rec.source_kind} · {label}",
        summary=f"{contractor} — {rec.description}".strip(" —"),
        procurement_record_id=rec.id,
        artifact_version_id=rec.artifact_version_id,
        source_url=rec.source_url,
        event_date=rec.issued_date,
        amount=rec.amount,
        currency=rec.currency,
        added_at=now,
    )
    case.updated_at = now
    session.add(item)
    session.flush()
    return item, True


def attach_official_to_case(
    session: Session, case_id_or_code: str, snapshot_id: str
) -> tuple[m.CaseEvidenceItem, bool]:
    """Vincula un funcionario `gob.pe` al caso (Regla 6: nunca copia su DNI)."""
    case = _require_case(session, case_id_or_code)
    snap = session.get(m.GobpeOfficialSnapshot, snapshot_id.strip())
    if snap is None:
        raise CivicIngestError(f"Funcionario no encontrado: {snapshot_id}")

    existing = session.scalar(
        select(m.CaseEvidenceItem).where(
            m.CaseEvidenceItem.case_id == case.id,
            m.CaseEvidenceItem.official_snapshot_id == snap.id,
        )
    )
    if existing is not None:
        return existing, False

    now = datetime.now(UTC)
    res_part = f" · Resolución: {snap.resolution_raw}" if snap.resolution_raw else ""
    item = m.CaseEvidenceItem(
        case_id=case.id,
        kind=e.CaseEvidenceKind.OFFICIAL,
        title=f"{snap.full_name} — {snap.role_title or 'Funcionario público'}",
        summary=f"Inicio: {snap.started_at or snap.started_at_raw or 'sin fecha'}{res_part}",
        official_snapshot_id=snap.id,
        artifact_version_id=snap.artifact_version_id,
        source_url=snap.profile_url,
        event_date=snap.started_at,
        added_at=now,
    )
    case.updated_at = now
    session.add(item)
    session.flush()
    return item, True


def attach_file_or_note_to_case(
    session: Session,
    store: ArtifactStore,
    case_id_or_code: str,
    *,
    title: str,
    summary: str = "",
    event_date: date | None = None,
    filename: str | None = None,
    content: bytes | None = None,
    source_url: str | None = None,
) -> m.CaseEvidenceItem:
    """Archiva un PDF/cargo en el CAS inmutable (con SHA-256) o añade una nota probatoria."""
    case = _require_case(session, case_id_or_code)
    clean_title = title.strip()
    if not clean_title:
        raise CivicIngestError("El título de la evidencia es obligatorio.")

    now = datetime.now(UTC)
    file_sha256: str | None = None
    clean_filename: str | None = None
    kind = e.CaseEvidenceKind.NOTE

    if content is not None and len(content) > 0:
        stored = store.put_immutable(content)
        file_sha256 = stored.sha256
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename or "adjunto.bin").name)
        clean_filename = safe_name or "adjunto.bin"
        kind = e.CaseEvidenceKind.FILE_ATTACHMENT

    item = m.CaseEvidenceItem(
        case_id=case.id,
        kind=kind,
        title=clean_title,
        summary=summary.strip(),
        file_name=clean_filename,
        file_sha256=file_sha256,
        source_url=source_url.strip() if source_url and source_url.strip() else None,
        event_date=event_date,
        added_at=now,
    )
    case.updated_at = now
    session.add(item)
    session.flush()
    return item


def register_filing(
    session: Session,
    case_id_or_code: str,
    *,
    channel: str,
    recipient_entity: str,
    subject: str,
    tracking_code: str | None = None,
    filed_date: date | None = None,
    legal_deadline_days: int | None = None,
    status: str | None = None,
) -> m.CaseFiling:
    """Registra una SAIP o denuncia y calcula su fecha límite en días hábiles."""
    case = _require_case(session, case_id_or_code)
    chan_enum = e.FilingChannel(channel)
    if not recipient_entity.strip() or not subject.strip():
        raise CivicIngestError("Entidad receptora y asunto son obligatorios.")

    days = (
        legal_deadline_days
        if legal_deadline_days is not None and legal_deadline_days > 0
        else default_deadline_days(chan_enum)
    )
    due = add_business_days(filed_date, days) if filed_date else None
    resolved_status = (
        e.FilingStatus(status)
        if status
        else (e.FilingStatus.FILED if filed_date else e.FilingStatus.DRAFT)
    )
    now = datetime.now(UTC)
    filing = m.CaseFiling(
        case_id=case.id,
        channel=chan_enum,
        recipient_entity=recipient_entity.strip(),
        tracking_code=tracking_code.strip() if tracking_code and tracking_code.strip() else None,
        subject=subject.strip(),
        status=resolved_status,
        filed_date=filed_date,
        legal_deadline_days=days,
        due_date=due,
        created_at=now,
        updated_at=now,
    )
    if filed_date and case.status in (
        e.CaseStatus.DRAFT,
        e.CaseStatus.INVESTIGATING,
        e.CaseStatus.READY_TO_FILE,
    ):
        case.status = e.CaseStatus.FILED
    case.updated_at = now
    session.add(filing)
    session.flush()
    return filing


def update_filing(
    session: Session,
    filing_id: str,
    *,
    status: str | None = None,
    tracking_code: str | None = None,
    filed_date: date | None = None,
    responded_date: date | None = None,
    response_summary: str | None = None,
) -> m.CaseFiling:
    filing = session.get(m.CaseFiling, filing_id.strip())
    if filing is None:
        raise CivicIngestError(f"Trámite no encontrado: {filing_id}")
    if status is not None and status.strip():
        filing.status = e.FilingStatus(status.strip())
    if tracking_code is not None:
        filing.tracking_code = tracking_code.strip() or None
    if filed_date is not None:
        filing.filed_date = filed_date
        filing.due_date = add_business_days(filed_date, filing.legal_deadline_days)
    if responded_date is not None:
        filing.responded_date = responded_date
    if response_summary is not None:
        filing.response_summary = response_summary.strip() or None
    filing.updated_at = datetime.now(UTC)
    session.flush()
    return filing


def _serialize_filing(f: m.CaseFiling, today: date) -> dict[str, Any]:
    active = f.status in (e.FilingStatus.FILED, e.FilingStatus.IN_REVIEW, e.FilingStatus.APPEALED)
    days_left = (
        business_days_remaining(f.due_date, today) if (f.due_date is not None and active) else None
    )
    return {
        "id": f.id,
        "case_id": f.case_id,
        "channel": str(f.channel),
        "recipient_entity": f.recipient_entity,
        "tracking_code": f.tracking_code,
        "subject": f.subject,
        "status": str(f.status),
        "filed_date": f.filed_date.isoformat() if f.filed_date else None,
        "legal_deadline_days": f.legal_deadline_days,
        "due_date": f.due_date.isoformat() if f.due_date else None,
        "days_remaining": days_left,
        "is_overdue": days_left is not None and days_left < 0,
        "responded_date": f.responded_date.isoformat() if f.responded_date else None,
        "response_summary": f.response_summary,
    }


def list_cases(
    session: Session,
    *,
    status: str | None = None,
    entity_slug: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    stmt = select(m.InvestigationCase)
    if status:
        stmt = stmt.where(m.InvestigationCase.status == e.CaseStatus(status))
    if entity_slug:
        ent = require_watched_entity(session, entity_slug)
        stmt = stmt.where(m.InvestigationCase.watched_entity_id == ent.id)
    stmt = stmt.order_by(m.InvestigationCase.updated_at.desc()).limit(limit)
    cases = session.scalars(stmt).all()
    today = civil_today()

    entities_by_id = {row.id: row for row in session.scalars(select(m.WatchedEntity)).all()}
    out: list[dict[str, Any]] = []
    for c in cases:
        ev_count = (
            session.scalar(
                select(func.count())
                .select_from(m.CaseEvidenceItem)
                .where(m.CaseEvidenceItem.case_id == c.id)
            )
            or 0
        )
        filings = session.scalars(select(m.CaseFiling).where(m.CaseFiling.case_id == c.id)).all()
        ser_filings = [_serialize_filing(f, today) for f in filings]
        overdue = sum(1 for sf in ser_filings if sf["is_overdue"])
        ent_row = entities_by_id.get(c.watched_entity_id or "")
        out.append(
            {
                "id": c.id,
                "code": c.code,
                "title": c.title,
                "hypothesis": c.hypothesis,
                "status": str(c.status),
                "priority": str(c.priority),
                "entity_slug": ent_row.slug if ent_row else None,
                "entity_name": ent_row.name if ent_row else None,
                "evidence_count": ev_count,
                "filings_count": len(ser_filings),
                "overdue_filings": overdue,
                "created_at": c.created_at.isoformat(),
                "updated_at": c.updated_at.isoformat(),
            }
        )
    return out


def get_case_detail(session: Session, case_id_or_code: str) -> dict[str, Any] | None:
    try:
        c = _require_case(session, case_id_or_code)
    except CivicIngestError:
        return None
    today = civil_today()
    ent = session.get(m.WatchedEntity, c.watched_entity_id) if c.watched_entity_id else None
    evidences = session.scalars(
        select(m.CaseEvidenceItem)
        .where(m.CaseEvidenceItem.case_id == c.id)
        .order_by(m.CaseEvidenceItem.event_date.asc(), m.CaseEvidenceItem.added_at.asc())
    ).all()
    filings = session.scalars(
        select(m.CaseFiling)
        .where(m.CaseFiling.case_id == c.id)
        .order_by(m.CaseFiling.filed_date.desc(), m.CaseFiling.created_at.desc())
    ).all()

    ev_list: list[dict[str, Any]] = []
    for item in evidences:
        av = (
            session.get(m.ArtifactVersion, item.artifact_version_id)
            if item.artifact_version_id
            else None
        )
        ev_list.append(
            {
                "id": item.id,
                "kind": str(item.kind),
                "title": item.title,
                "summary": item.summary,
                "signal_id": item.signal_id,
                "procurement_record_id": item.procurement_record_id,
                "official_snapshot_id": item.official_snapshot_id,
                "artifact_version_id": item.artifact_version_id,
                "artifact_sha256": av.sha256 if av else None,
                "file_name": item.file_name,
                "file_sha256": item.file_sha256,
                "source_url": item.source_url,
                "event_date": item.event_date.isoformat() if item.event_date else None,
                "amount": item.amount,
                "currency": item.currency,
                "added_at": item.added_at.isoformat(),
            }
        )

    return {
        "id": c.id,
        "code": c.code,
        "title": c.title,
        "hypothesis": c.hypothesis,
        "status": str(c.status),
        "priority": str(c.priority),
        "notes": c.notes,
        "entity_slug": ent.slug if ent else None,
        "entity_name": ent.name if ent else None,
        "entity_ruc": ent.ruc if ent else None,
        "evidence": ev_list,
        "filings": [_serialize_filing(f, today) for f in filings],
        "created_at": c.created_at.isoformat(),
        "updated_at": c.updated_at.isoformat(),
    }


def build_case_ai_context_markdown(session: Session, case_id_or_code: str) -> str:
    """Genera el paquete de contexto estructurado para análisis o redacción con agente IA."""
    detail = get_case_detail(session, case_id_or_code)
    if detail is None:
        raise CivicIngestError(f"Caso no encontrado: {case_id_or_code}")

    lines: list[str] = [
        f"# Expediente {detail['code']} — {detail['title']}",
        "",
        f"- **Estado:** `{detail['status']}` | **Prioridad:** `{detail['priority']}`",
        f"- **Entidad vigilada:** {detail['entity_name'] or 'No especificada'} "
        f"(RUC `{detail['entity_ruc'] or '-'}`)",
        f"- **Generado:** {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        "## 1. Hipótesis y notas de investigación",
        detail["hypothesis"] or "_Sin hipótesis registrada aún._",
    ]
    if detail["notes"]:
        lines.extend(["", "### Notas", detail["notes"]])

    lines.extend(["", "## 2. Cronología de evidencias verificadas"])
    if not detail["evidence"]:
        lines.append("_Sin evidencias vinculadas todavía._")
    else:
        lines.append("| Fecha | Tipo | Título | Monto | SHA-256 / Enlace |")
        lines.append("|---|---|---|---|---|")
        for ev in detail["evidence"]:
            amt = (
                f"{ev['currency'] or 'PEN'} {ev['amount']:,.2f}"
                if ev["amount"] is not None
                else "—"
            )
            sha = ev["file_sha256"] or ev["artifact_sha256"] or ""
            ref = f"`{sha[:16]}…`" if sha else (ev["source_url"] or "—")
            lines.append(
                f"| {ev['event_date'] or 's/f'} | `{ev['kind']}` | "
                f"{ev['title'].replace('|', '/')} | {amt} | {ref} |"
            )

        lines.extend(["", "### Detalle por evidencia"])
        for idx, ev in enumerate(detail["evidence"], start=1):
            lines.append(f"#### {idx}. [{ev['kind']}] {ev['title']}")
            if ev["summary"]:
                lines.append(ev["summary"])
            if ev["file_sha256"]:
                lines.append(
                    f"- **Archivo CAS:** `{ev['file_name']}` (SHA-256: `{ev['file_sha256']}`)"
                )
            if ev["artifact_sha256"]:
                lines.append(f"- **Captura oficial CAS:** SHA-256 `{ev['artifact_sha256']}`")
            if ev["source_url"]:
                lines.append(f"- **Fuente oficial:** {ev['source_url']}")
            if ev["signal_id"]:
                sig = session.get(m.IntegritySignal, ev["signal_id"])
                if sig is not None:
                    lines.append(
                        f"- **Regla determinista:** `{sig.rule_version}` (`{sig.severity}`)"
                    )
                    recs = (sig.evidence_json or {}).get("records") or []
                    if recs:
                        lines.append("- **Registros fuente de la señal:**")
                        for r in recs[:15]:
                            r_amt = (
                                f"{r.get('currency', 'PEN')} {r['amount']:,.2f}"
                                if r.get("amount") is not None
                                else "—"
                            )
                            lines.append(
                                f"  - `{r.get('issued_date') or 's/f'}` · "
                                f"`{r.get('nomenclature') or r.get('external_key')}` · "
                                f"{r.get('contractor_name') or '-'} "
                                f"(`{r.get('contractor_ruc') or '-'}`) · {r_amt} · "
                                f"{r.get('description', '')[:160]}"
                            )
            lines.append("")

    lines.extend(["## 3. Trámites y seguimiento (SAIP / Denuncias)"])
    if not detail["filings"]:
        lines.append("_Sin trámites registrados aún._")
    else:
        lines.append("| Canal | Entidad receptora | Código | Presentación | Vencimiento | Estado |")
        lines.append("|---|---|---|---|---|---|")
        for f in detail["filings"]:
            due_str = f["due_date"] or "—"
            if f["days_remaining"] is not None:
                tag = (
                    f"VENCIDO ({abs(f['days_remaining'])}d háb.)"
                    if f["days_remaining"] < 0
                    else f"{f['days_remaining']}d háb. rest."
                )
                due_str = f"{due_str} ({tag})"
            lines.append(
                f"| `{f['channel']}` | {f['recipient_entity']} | `{f['tracking_code'] or '—'}` | "
                f"{f['filed_date'] or '—'} | {due_str} | `{f['status']}` |"
            )

    lines.extend(
        [
            "",
            "---",
            "## Instrucciones para redacción asistida (regla de veracidad)",
            "- Redacta SAIP o denuncia citando **únicamente** hechos, montos, fechas, códigos y "
            "hashes SHA-256 presentes en este expediente.",
            "- No inventes fechas, normas, nombres ni vínculos no respaldados por las evidencias "
            "listadas. Si falta un documento (p. ej. TDR o contrato), formula primero una SAIP "
            "(Ley N.° 27806) precisa.",
        ]
    )
    return "\n".join(lines).strip() + "\n"


def build_evidence_package_zip(
    session: Session, store: ArtifactStore, case_id_or_code: str
) -> tuple[str, bytes, dict[str, Any]]:
    """Arma en memoria el paquete probatorio ZIP + manifiesto SHA-256."""
    detail = get_case_detail(session, case_id_or_code)
    if detail is None:
        raise CivicIngestError(f"Caso no encontrado: {case_id_or_code}")

    md_text = build_case_ai_context_markdown(session, case_id_or_code)
    md_bytes = md_text.encode("utf-8")

    manifest_files: list[dict[str, Any]] = [
        {
            "archive_path": "CONTEXTO_IA.md",
            "sha256": hashlib.sha256(md_bytes).hexdigest(),
            "byte_length": len(md_bytes),
            "kind": "context_markdown",
        }
    ]
    buf = io.BytesIO()
    seen_hashes: set[str] = set()
    attachments_count = 0

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("CONTEXTO_IA.md", md_bytes)

        for ev in detail["evidence"]:
            sha = ev["file_sha256"] or ev["artifact_sha256"]
            if not sha or sha in seen_hashes:
                continue
            obj_key = f"sha256/{sha[:2]}/{sha[2:4]}/{sha}"
            if not store.exists_by_hash(sha):
                continue
            raw_bytes = store.get(obj_key)
            if hashlib.sha256(raw_bytes).hexdigest() != sha:
                continue
            seen_hashes.add(sha)
            fname = ev["file_name"] or f"captura-{sha[:12]}.bin"
            arc_path = f"anexos/{sha[:12]}-{fname}"
            zf.writestr(arc_path, raw_bytes)
            attachments_count += 1
            manifest_files.append(
                {
                    "archive_path": arc_path,
                    "sha256": sha,
                    "byte_length": len(raw_bytes),
                    "kind": ev["kind"],
                    "title": ev["title"],
                }
            )

        manifest = {
            "case_code": detail["code"],
            "case_title": detail["title"],
            "entity_ruc": detail["entity_ruc"],
            "generated_at": datetime.now(UTC).isoformat(),
            "attachments_included": attachments_count,
            "files": manifest_files,
        }
        zf.writestr(
            "MANIFIESTO_SHA256.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    zip_name = f"{detail['code']}-paquete-probatorio.zip"
    return zip_name, buf.getvalue(), manifest


def export_case_package_to_dir(
    session: Session,
    store: ArtifactStore,
    case_id_or_code: str,
    base_dir: Path,
) -> ExportedPackage:
    """Escribe el contexto Markdown, el ZIP probatorio y el manifiesto en `base_dir/<CODE>/`."""
    detail = get_case_detail(session, case_id_or_code)
    if detail is None:
        raise CivicIngestError(f"Caso no encontrado: {case_id_or_code}")

    case_dir = Path(base_dir) / detail["code"]
    case_dir.mkdir(parents=True, exist_ok=True)

    md_text = build_case_ai_context_markdown(session, case_id_or_code)
    zip_name, zip_bytes, manifest = build_evidence_package_zip(session, store, case_id_or_code)

    md_path = case_dir / f"{detail['code']}-contexto-ia.md"
    zip_path = case_dir / zip_name
    manifest_path = case_dir / "MANIFIESTO_SHA256.json"

    md_path.write_text(md_text, encoding="utf-8")
    zip_path.write_bytes(zip_bytes)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return ExportedPackage(
        case_code=detail["code"],
        directory=case_dir,
        markdown_path=md_path,
        zip_path=zip_path,
        manifest_path=manifest_path,
        attachments_included=int(manifest["attachments_included"]),
    )


# ---------------------------------------------------------------------------
# Búsqueda unificada (separada por fuente: gob.pe funcionarios + SEACE contratistas)
# ---------------------------------------------------------------------------


def search_civic_actors(
    session: Session, query: str, *, limit: int = 25
) -> dict[str, list[dict[str, Any]]]:
    """Busca por nombre o RUC en `gob.pe` (funcionarios) y `SEACE/CONOSCE` (contratistas).

    Regla 1 y 6: nunca fusiona personas por nombre ni devuelve DNIs.
    """
    raw = query.strip()
    if not raw:
        return {"officials": [], "contractors": []}
    norm = strip_diacritics_upper(raw)
    pat_norm = f"%{norm}%"
    pat_raw = f"%{raw.lower()}%"

    entities_by_id = {row.id: row for row in session.scalars(select(m.WatchedEntity)).all()}

    off_rows = session.scalars(
        select(m.GobpeOfficialSnapshot)
        .where(
            or_(
                m.GobpeOfficialSnapshot.name_normalized.like(pat_norm),
                func.lower(m.GobpeOfficialSnapshot.role_title).like(pat_raw),
                func.lower(m.GobpeOfficialSnapshot.resolution_raw).like(pat_raw),
            )
        )
        .order_by(m.GobpeOfficialSnapshot.started_at.desc())
        .limit(limit)
    ).all()

    officials: list[dict[str, Any]] = []
    for o in off_rows:
        ent = entities_by_id.get(o.watched_entity_id)
        officials.append(
            {
                "id": o.id,
                "full_name": o.full_name,
                "role_title": o.role_title,
                "started_at": o.started_at.isoformat() if o.started_at else None,
                "resolution_raw": o.resolution_raw,
                "entity_slug": ent.slug if ent else None,
                "entity_name": ent.name if ent else None,
                "profile_url": o.profile_url,
                "person_id": o.person_id,
            }
        )

    con_rows = session.scalars(
        select(m.Contractor)
        .where(
            or_(
                m.Contractor.ruc.like(f"%{raw.upper()}%"),
                m.Contractor.name_normalized.like(pat_norm),
            )
        )
        .order_by(m.Contractor.name_canonical)
        .limit(limit)
    ).all()

    contractors: list[dict[str, Any]] = []
    for c in con_rows:
        agg = session.execute(
            select(
                func.count(m.ProcurementRecord.id),
                func.coalesce(func.sum(m.ProcurementRecord.amount), 0.0),
            ).where(
                m.ProcurementRecord.contractor_ruc == c.ruc,
                func.lower(func.coalesce(m.ProcurementRecord.status, "")) != "anulada",
                m.ProcurementRecord.currency == "PEN",
            )
        ).one()
        sig_cnt = (
            session.scalar(
                select(func.count())
                .select_from(m.IntegritySignal)
                .where(m.IntegritySignal.contractor_ruc == c.ruc)
            )
            or 0
        )
        contractors.append(
            {
                "ruc": c.ruc,
                "name_canonical": c.name_canonical,
                "kind": str(c.kind),
                "records_count": int(agg[0] or 0),
                "total_pen": round(float(agg[1] or 0.0), 2),
                "signals_count": int(sig_cnt),
            }
        )

    return {"officials": officials, "contractors": contractors}
