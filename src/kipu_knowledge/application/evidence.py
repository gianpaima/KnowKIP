"""Único punto de construcción de evidencia y afirmaciones (regla 2).

Toda afirmación lleva un `EvidenceSpan`: una cita literal, su sha256 y su
localización en una `ArtifactVersion`. Antes cada caso de uso armaba el span y
la afirmación a mano; aquí se concentra para que la regla tenga un solo sitio
donde cumplirse y donde auditarla. `record_assertion` exige el id del span como
argumento obligatorio y no nulo: una afirmación sin evidencia no se puede ni
escribir. La restricción `ck_assertion_requires_evidence` de la BD lo respalda.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy.orm import Session

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.domain import enums as e


def quote_sha256(quoted_text: str) -> str:
    """Huella de la cita: sha256 de su texto en UTF-8 (re-verificable contra el CAS)."""
    return hashlib.sha256(quoted_text.encode("utf-8")).hexdigest()


def new_span(
    session: Session,
    *,
    artifact_version_id: str,
    quoted_text: str,
    locator: dict[str, Any],
    document_section_id: str | None = None,
    article_label: str | None = None,
    char_start: int | None = None,
    char_end: int | None = None,
) -> m.EvidenceSpan:
    """Registra una cita literal anclada a una versión capturada."""
    span = m.EvidenceSpan(
        document_section_id=document_section_id,
        artifact_version_id=artifact_version_id,
        article_label=article_label,
        char_start=char_start,
        char_end=char_end,
        quoted_text=quoted_text,
        quoted_text_sha256=quote_sha256(quoted_text),
        locator_json=locator,
    )
    session.add(span)
    session.flush()
    return span


def record_assertion(
    session: Session,
    *,
    extraction_run_id: str,
    evidence_span_id: str,
    subject_type: e.EntityKind,
    subject_id: str | None,
    predicate: str,
    confidence: float,
    review_status: e.ReviewStatus,
    object_type: e.EntityKind | None = None,
    object_id: str | None = None,
    object_value: dict[str, Any] | None = None,
) -> m.Assertion:
    """Registra una afirmación; la evidencia es obligatoria por firma."""
    if not evidence_span_id:
        raise ValueError(f"Afirmación '{predicate}' sin evidencia: la regla 2 lo prohíbe")
    row = m.Assertion(
        extraction_run_id=extraction_run_id,
        subject_type=subject_type,
        subject_id=subject_id,
        predicate=predicate,
        object_type=object_type,
        object_id=object_id,
        object_value_json=object_value,
        confidence=confidence,
        evidence_span_id=evidence_span_id,
        review_status=review_status,
    )
    session.add(row)
    session.flush()
    return row
