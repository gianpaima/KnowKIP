"""Motor puro y determinista de señales de integridad pública (Autoridad ↔ Dinero).

Principio rector (Regla 1 y ADR-0010):
- Ninguna regla acusa ni infiere culpabilidad: produce **indicios objetivos y
  reproducibles** con la versión de regla, los umbrales exactos y los registros
  fuente que sostienen el cálculo.
- Cero dependencias externas (solo stdlib) para pruebas rápidas y auditables.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.text_repair import strip_diacritics_upper

# Valor oficial de la UIT en soles (DS anuales del MEF).
UIT_BY_YEAR: dict[int, float] = {
    2017: 4050.0,
    2018: 4150.0,
    2019: 4200.0,
    2020: 4300.0,
    2021: 4400.0,
    2022: 4600.0,
    2023: 4950.0,
    2024: 5150.0,
    2025: 5350.0,
    2026: 5500.0,
    2027: 5500.0,
}

_SENSITIVE_ROLE_TOKENS: tuple[str, ...] = (
    "ABASTECIMIENTO",
    "LOGISTICA",
    "ADMINISTRACION",
    "EJECUTIV",
    "GENERAL",
    "DIRECTOR",
    "JEFE",
    "JEFA",
    "GERENT",
    "COORDINADOR",
    "ADMINISTRADOR TECNICO",
    "PRESUPUESTO",
)


def uit_for_year(year: int) -> float:
    """Devuelve la UIT oficial del año (o la más reciente conocida si es posterior)."""
    if year in UIT_BY_YEAR:
        return UIT_BY_YEAR[year]
    if year < min(UIT_BY_YEAR):
        return UIT_BY_YEAR[min(UIT_BY_YEAR)]
    return UIT_BY_YEAR[max(UIT_BY_YEAR)]


def threshold_8uit(year: int) -> float:
    return round(8.0 * uit_for_year(year), 2)


@dataclass(frozen=True, slots=True)
class ProcurementFact:
    """Hecho inmutable de contratación proyectado para el motor de señales."""

    record_id: str
    source_kind: str
    external_key: str
    entity_ruc: str
    contractor_ruc: str | None
    contractor_name: str | None
    contractor_kind: str | None
    nomenclature: str | None
    order_type: str | None
    description: str
    method: str | None
    status: str | None
    amount: float | None
    currency: str
    issued_date: date | None
    tenderers_count: int | None
    source_url: str | None
    artifact_version_id: str | None

    @property
    def is_cancelled(self) -> bool:
        return (self.status or "").strip().lower() == "anulada"

    def to_evidence_item(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "source_kind": self.source_kind,
            "external_key": self.external_key,
            "nomenclature": self.nomenclature,
            "issued_date": self.issued_date.isoformat() if self.issued_date else None,
            "amount": self.amount,
            "currency": self.currency,
            "method": self.method,
            "status": self.status,
            "contractor_ruc": self.contractor_ruc,
            "contractor_name": self.contractor_name,
            "description": self.description[:240],
            "source_url": self.source_url,
            "artifact_version_id": self.artifact_version_id,
        }


@dataclass(frozen=True, slots=True)
class OfficialFact:
    """Hecho inmutable de inicio de cargo de un funcionario (sin DNI)."""

    official_snapshot_id: str | None
    full_name: str
    role_title: str
    started_at: date
    resolution_raw: str | None
    source_label: str  # "gob.pe" | "El Peruano"


@dataclass(frozen=True, slots=True)
class DetectedSignal:
    """Indicio objetivo emitido por una regla determinista."""

    signal_code: e.SignalCode
    rule_version: str
    fingerprint: str
    severity: e.SignalSeverity
    title: str
    summary: str
    period_from: date | None
    period_to: date | None
    total_amount: float | None
    currency: str
    records_count: int
    contractor_ruc: str | None = None
    contractor_name: str | None = None
    official_snapshot_id: str | None = None
    official_name: str | None = None
    official_role: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _valid_pen_facts(
    facts: Sequence[ProcurementFact],
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[ProcurementFact]:
    out: list[ProcurementFact] = []
    for f in facts:
        if f.is_cancelled:
            continue
        if f.issued_date is None:
            continue
        if date_from and f.issued_date < date_from:
            continue
        if date_to and f.issued_date > date_to:
            continue
        out.append(f)
    return out


# ---------------------------------------------------------------------------
# Regla 1: Posible fraccionamiento / encadenamiento ≤ 8 UIT en el mismo año
# ---------------------------------------------------------------------------


def detect_splitting_8uit(
    facts: Sequence[ProcurementFact],
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    min_orders: int = 2,
) -> list[DetectedSignal]:
    """Órdenes individuales ≤ 8 UIT al mismo proveedor cuya suma anual supera 8 UIT."""
    rule_version = "signals/splitting-8uit/1.0"
    eligible = _valid_pen_facts(facts, date_from=date_from, date_to=date_to)
    grouped: dict[tuple[str, int], list[ProcurementFact]] = defaultdict(list)

    for f in eligible:
        if f.source_kind not in (e.ProcurementKind.CONOSCE_ORDER, e.ProcurementKind.MINOR_8UIT):
            continue
        if not f.contractor_ruc or f.currency != "PEN" or f.amount is None or f.amount <= 0:
            continue
        assert f.issued_date is not None
        limit_8 = threshold_8uit(f.issued_date.year)
        if f.amount <= limit_8:
            grouped[(f.contractor_ruc, f.issued_date.year)].append(f)

    signals: list[DetectedSignal] = []
    for (ruc, year), items in grouped.items():
        if len(items) < min_orders:
            continue
        limit_8 = threshold_8uit(year)
        total = round(sum(i.amount or 0.0 for i in items), 2)
        if total <= limit_8:
            continue
        ordered = sorted(items, key=lambda x: (x.issued_date or date.min, x.record_id))
        multiple = round(total / limit_8, 2)
        name = ordered[-1].contractor_name or ruc
        kind = ordered[-1].contractor_kind or "OTHER"
        severity = (
            e.SignalSeverity.HIGH
            if (total >= 2.0 * limit_8 or len(ordered) >= 4)
            else e.SignalSeverity.MEDIUM
        )
        signals.append(
            DetectedSignal(
                signal_code=e.SignalCode.SPLITTING_8UIT,
                rule_version=rule_version,
                fingerprint=_fingerprint(e.SignalCode.SPLITTING_8UIT, ruc, str(year)),
                severity=severity,
                title=(
                    f"Encadenamiento ≤8 UIT ({year}): {name} "
                    f"({len(ordered)} órdenes, S/ {total:,.2f})"
                ),
                summary=(
                    f"El contratista {name} (RUC {ruc}, {kind}) registró {len(ordered)} órdenes "
                    f"individuales ≤ 8 UIT (techo S/ {limit_8:,.2f} en {year}) que acumulan "
                    f"S/ {total:,.2f} ({multiple:.2f}× 8 UIT) entre {ordered[0].issued_date} y "
                    f"{ordered[-1].issued_date}. Verificar si corresponden a una misma necesidad "
                    f"o servicio continuo."
                ),
                period_from=ordered[0].issued_date,
                period_to=ordered[-1].issued_date,
                total_amount=total,
                currency="PEN",
                records_count=len(ordered),
                contractor_ruc=ruc,
                contractor_name=name,
                evidence={
                    "year": year,
                    "uit_value": uit_for_year(year),
                    "threshold_8uit": limit_8,
                    "multiple_of_8uit": multiple,
                    "contractor_kind": kind,
                    "records": [i.to_evidence_item() for i in ordered[:25]],
                },
            )
        )
    return sorted(signals, key=lambda s: s.total_amount or 0.0, reverse=True)


# ---------------------------------------------------------------------------
# Regla 2: Concentración / alta recurrencia de contratista
# ---------------------------------------------------------------------------


def detect_contractor_concentration(
    facts: Sequence[ProcurementFact],
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    min_orders: int = 5,
    min_share_pct: float = 2.0,
) -> list[DetectedSignal]:
    """Contratistas con alta recurrencia (≥ 5 registros) o alta participación del gasto."""
    rule_version = "signals/contractor-concentration/1.0"
    eligible = [
        f
        for f in _valid_pen_facts(facts, date_from=date_from, date_to=date_to)
        if f.currency == "PEN" and f.contractor_ruc and (f.amount or 0.0) > 0
    ]
    total_spend = sum(f.amount or 0.0 for f in eligible)
    if total_spend <= 0:
        return []

    by_ruc: dict[str, list[ProcurementFact]] = defaultdict(list)
    for f in eligible:
        assert f.contractor_ruc is not None
        by_ruc[f.contractor_ruc].append(f)

    signals: list[DetectedSignal] = []
    from_tag = date_from.isoformat() if date_from else "all"
    to_tag = date_to.isoformat() if date_to else "all"
    window_tag = f"{from_tag}:{to_tag}"
    for ruc, items in by_ruc.items():
        total = round(sum(i.amount or 0.0 for i in items), 2)
        share_pct = round((total / total_spend) * 100.0, 2)
        ordered = sorted(items, key=lambda x: (x.issued_date or date.min, x.record_id))
        kind = ordered[-1].contractor_kind or "OTHER"
        name = ordered[-1].contractor_name or ruc

        triggers: list[str] = []
        if len(ordered) >= min_orders:
            triggers.append(f"recurrencia ({len(ordered)} registros)")
        if share_pct >= min_share_pct:
            triggers.append(f"cuota del gasto ({share_pct:.2f} %)")
        if kind == e.ContractorKind.RUC_10 and total >= 150_000.0:
            triggers.append("locador RUC 10 acumulado ≥ S/ 150 000")
        if not triggers:
            continue

        severity = (
            e.SignalSeverity.HIGH
            if (
                share_pct >= 5.0
                or len(ordered) >= 8
                or (kind == e.ContractorKind.RUC_10 and total >= 200_000.0)
            )
            else e.SignalSeverity.MEDIUM
        )
        signals.append(
            DetectedSignal(
                signal_code=e.SignalCode.CONTRACTOR_CONCENTRATION,
                rule_version=rule_version,
                fingerprint=_fingerprint(e.SignalCode.CONTRACTOR_CONCENTRATION, ruc, window_tag),
                severity=severity,
                title=f"Concentración ({kind}): {name} ({len(ordered)} reg., S/ {total:,.2f})",
                summary=(
                    f"{name} (RUC {ruc}, {kind}) acumula {len(ordered)} contrataciones por "
                    f"S/ {total:,.2f} ({share_pct:.2f} % del gasto analizado de "
                    f"S/ {total_spend:,.2f}) entre {ordered[0].issued_date} y "
                    f"{ordered[-1].issued_date}. Criterios activados: {', '.join(triggers)}."
                ),
                period_from=ordered[0].issued_date,
                period_to=ordered[-1].issued_date,
                total_amount=total,
                currency="PEN",
                records_count=len(ordered),
                contractor_ruc=ruc,
                contractor_name=name,
                evidence={
                    "contractor_kind": kind,
                    "share_pct": share_pct,
                    "entity_total_spend": round(total_spend, 2),
                    "triggers": triggers,
                    "records": [i.to_evidence_item() for i in ordered[-20:]],
                },
            )
        )
    return sorted(signals, key=lambda s: s.total_amount or 0.0, reverse=True)


# ---------------------------------------------------------------------------
# Regla 3: Procesos de selección con 1 solo postor o Contratación Directa
# ---------------------------------------------------------------------------


def detect_single_bidder_processes(
    facts: Sequence[ProcurementFact],
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[DetectedSignal]:
    """Procedimientos OCDS con postor único (`tenderers_count == 1`) o Contratación Directa."""
    rule_version = "signals/single-bidder/1.0"
    eligible = _valid_pen_facts(facts, date_from=date_from, date_to=date_to)
    signals: list[DetectedSignal] = []

    for f in eligible:
        if f.source_kind != e.ProcurementKind.OCDS_PROCESS:
            continue
        method_norm = strip_diacritics_upper(f.method or "")
        is_direct = "CONTRATACION DIRECTA" in method_norm
        is_single = f.tenderers_count == 1
        if not is_direct and not is_single:
            continue
        amount = f.amount or 0.0
        if amount <= 0 and not is_direct:
            continue

        reason = (
            "Contratación Directa"
            if is_direct and not is_single
            else (
                "Contratación Directa con 1 postor"
                if is_direct and is_single
                else "Procedimiento competitivo con 1 solo postor"
            )
        )
        severity = (
            e.SignalSeverity.HIGH
            if (amount >= 100_000.0 or (is_direct and f.contractor_kind == e.ContractorKind.RUC_10))
            else e.SignalSeverity.MEDIUM
        )
        label_sup = f.contractor_name or "sin adjudicatario registrado"
        signals.append(
            DetectedSignal(
                signal_code=e.SignalCode.SINGLE_BIDDER_PROCESS,
                rule_version=rule_version,
                fingerprint=_fingerprint(e.SignalCode.SINGLE_BIDDER_PROCESS, f.external_key),
                severity=severity,
                title=f"{reason}: {f.nomenclature or f.external_key} (S/ {amount:,.2f})",
                summary=(
                    f"Proceso {f.nomenclature or f.external_key} ({f.method or 'sin método'}, "
                    f"{f.issued_date}) por {f.currency} {amount:,.2f} con "
                    f"postores={f.tenderers_count} y adjudicatario {label_sup}. "
                    f"Verificar causal legal, bases y estudio de mercado."
                ),
                period_from=f.issued_date,
                period_to=f.issued_date,
                total_amount=round(amount, 2),
                currency=f.currency,
                records_count=1,
                contractor_ruc=f.contractor_ruc,
                contractor_name=f.contractor_name,
                evidence={
                    "reason": reason,
                    "tenderers_count": f.tenderers_count,
                    "method": f.method,
                    "records": [f.to_evidence_item()],
                },
            )
        )
    return sorted(signals, key=lambda s: s.total_amount or 0.0, reverse=True)


# ---------------------------------------------------------------------------
# Regla 4: Clúster de montos idénticos al céntimo
# ---------------------------------------------------------------------------


def detect_identical_amount_clusters(
    facts: Sequence[ProcurementFact],
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    min_amount: float = 30_000.0,
    min_cluster_size: int = 2,
) -> list[DetectedSignal]:
    """Registros distintos con monto alto idéntico al céntimo en la misma fuente."""
    rule_version = "signals/identical-amounts/1.0"
    eligible = [
        f
        for f in _valid_pen_facts(facts, date_from=date_from, date_to=date_to)
        if f.currency == "PEN" and f.amount is not None and f.amount >= min_amount
    ]
    by_amount: dict[tuple[str, float], list[ProcurementFact]] = defaultdict(list)
    for f in eligible:
        assert f.amount is not None
        by_amount[(f.source_kind, round(f.amount, 2))].append(f)

    signals: list[DetectedSignal] = []
    for (src_kind, amt), items in by_amount.items():
        # Un mismo proceso OCDS adjudicado a varios consorcios/lotes comparte `tender.value`:
        # desduplicar por OCID base para no generar falsos positivos sobre un único proceso.
        if src_kind == e.ProcurementKind.OCDS_PROCESS:
            by_base: dict[str, ProcurementFact] = {}
            for item in items:
                base_id = item.external_key.split("::sup:", 1)[0]
                by_base.setdefault(base_id, item)
            items = list(by_base.values())
        if len(items) < min_cluster_size:
            continue
        # Exigir al menos 2 contratistas distintos o >= 3 órdenes del mismo monto exacto
        distinct_rucs = {i.contractor_ruc for i in items if i.contractor_ruc}
        if len(distinct_rucs) < 2 and len(items) < 3:
            continue
        # Ignorar montos redondos típicos en órdenes menores (p. ej. S/ 30,000.00 exactos) salvo
        # en OCDS o cuando sean ≥ 4 ocurrencias o montos con decimales no nulos.
        has_cents = round(amt % 1.0, 2) != 0.0
        is_round_thousand = amt % 1000.0 == 0.0
        if src_kind != e.ProcurementKind.OCDS_PROCESS and is_round_thousand and len(items) < 4:
            continue

        ordered = sorted(items, key=lambda x: (x.issued_date or date.min, x.record_id))
        total = round(amt * len(ordered), 2)
        severity = (
            e.SignalSeverity.HIGH
            if (has_cents and amt >= 100_000.0) or len(ordered) >= 4
            else e.SignalSeverity.MEDIUM
        )
        signals.append(
            DetectedSignal(
                signal_code=e.SignalCode.IDENTICAL_AMOUNT_CLUSTER,
                rule_version=rule_version,
                fingerprint=_fingerprint(
                    e.SignalCode.IDENTICAL_AMOUNT_CLUSTER,
                    src_kind,
                    f"{amt:.2f}",
                    str(ordered[0].issued_date.year if ordered[0].issued_date else 0),
                ),
                severity=severity,
                title=(
                    f"Montos idénticos ({src_kind}): {len(ordered)} registros por S/ {amt:,.2f} c/u"
                ),
                summary=(
                    f"Se hallaron {len(ordered)} registros en {src_kind} con el monto exacto de "
                    f"S/ {amt:,.2f} (total acumulado S/ {total:,.2f}, {len(distinct_rucs)} "
                    f"contratista(s) distinto(s)) entre {ordered[0].issued_date} y "
                    f"{ordered[-1].issued_date}. Verificar posibles lotes paralelos, "
                    f"consorcios vinculados o valores referenciales repetidos."
                ),
                period_from=ordered[0].issued_date,
                period_to=ordered[-1].issued_date,
                total_amount=total,
                currency="PEN",
                records_count=len(ordered),
                evidence={
                    "unit_amount": amt,
                    "has_cents": has_cents,
                    "distinct_contractors": len(distinct_rucs),
                    "records": [i.to_evidence_item() for i in ordered[:25]],
                },
            )
        )
    return sorted(signals, key=lambda s: s.total_amount or 0.0, reverse=True)


# ---------------------------------------------------------------------------
# Regla 5: Cruce Autoridad ↔ Dinero (proveedor nuevo/disparado tras designación)
# ---------------------------------------------------------------------------


def _is_sensitive_role(role_title: str) -> bool:
    norm = strip_diacritics_upper(role_title)
    return any(tok in norm for tok in _SENSITIVE_ROLE_TOKENS)


def detect_post_appointment_surges(
    facts: Sequence[ProcurementFact],
    officials: Sequence[OfficialFact],
    *,
    lookback_days: int = 180,
    post_days: int = 90,
    min_post_amount: float = 30_000.0,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[DetectedSignal]:
    """Cruza fechas de inicio de funcionarios con proveedores nuevos/disparados tras su ingreso."""
    rule_version = "signals/post-appointment-surge/1.0"
    valid_facts = [
        f
        for f in facts
        if not f.is_cancelled
        and f.issued_date is not None
        and f.contractor_ruc
        and f.currency == "PEN"
        and (f.amount or 0.0) > 0
    ]
    if not valid_facts or not officials:
        return []

    by_ruc: dict[str, list[ProcurementFact]] = defaultdict(list)
    for f in valid_facts:
        assert f.contractor_ruc is not None
        by_ruc[f.contractor_ruc].append(f)

    signals: list[DetectedSignal] = []
    for off in officials:
        if date_from and off.started_at < date_from:
            continue
        if date_to and off.started_at > date_to:
            continue
        if not _is_sensitive_role(off.role_title):
            continue

        pre_start = off.started_at - timedelta(days=lookback_days)
        post_end = off.started_at + timedelta(days=post_days)

        for ruc, items in by_ruc.items():
            post_items = [
                i
                for i in items
                if i.issued_date is not None and off.started_at <= i.issued_date <= post_end
            ]
            if not post_items:
                continue
            post_total = round(sum(i.amount or 0.0 for i in post_items), 2)
            if post_total < min_post_amount:
                continue

            pre_items = [
                i
                for i in items
                if i.issued_date is not None and pre_start <= i.issued_date < off.started_at
            ]
            pre_total = round(sum(i.amount or 0.0 for i in pre_items), 2)
            is_new = pre_total == 0.0
            is_surge = pre_total > 0.0 and post_total >= 3.0 * pre_total
            if not is_new and not is_surge:
                continue

            ordered_post = sorted(
                post_items, key=lambda x: (x.issued_date or date.min, x.record_id)
            )
            first_post_date = ordered_post[0].issued_date
            assert first_post_date is not None
            days_after = (first_post_date - off.started_at).days
            name = ordered_post[-1].contractor_name or ruc

            role_norm = strip_diacritics_upper(off.role_title)
            is_procurement_role = any(
                k in role_norm
                for k in ("ABASTECIMIENTO", "LOGISTICA", "ADMINISTRACION", "EJECUTIV")
            )
            severity = (
                e.SignalSeverity.HIGH
                if (is_procurement_role and (is_new or post_total >= 80_000.0))
                else e.SignalSeverity.MEDIUM
            )
            pattern_label = "Proveedor nuevo" if is_new else "Salto ≥3× de facturación"
            signals.append(
                DetectedSignal(
                    signal_code=e.SignalCode.POST_APPOINTMENT_SURGE,
                    rule_version=rule_version,
                    fingerprint=_fingerprint(
                        e.SignalCode.POST_APPOINTMENT_SURGE,
                        strip_diacritics_upper(off.full_name),
                        off.started_at.isoformat(),
                        ruc,
                    ),
                    severity=severity,
                    title=(
                        f"Autoridad↔Dinero ({pattern_label} +{days_after}d): "
                        f"{name} tras ingreso de {off.full_name}"
                    ),
                    summary=(
                        f"Coincidencia temporal objetiva: {off.full_name} asumió "
                        f"«{off.role_title}» el {off.started_at} "
                        f"({off.resolution_raw or off.source_label}). En los {post_days} días "
                        f"siguientes (primera compra a +{days_after} días), "
                        f"{name} (RUC {ruc}) registró {len(ordered_post)} contratación(es) por "
                        f"S/ {post_total:,.2f} frente a S/ {pre_total:,.2f} en los {lookback_days} "
                        f"días previos. Requiere verificación de área usuaria y vínculos."
                    ),
                    period_from=off.started_at,
                    period_to=ordered_post[-1].issued_date,
                    total_amount=post_total,
                    currency="PEN",
                    records_count=len(ordered_post),
                    contractor_ruc=ruc,
                    contractor_name=name,
                    official_snapshot_id=off.official_snapshot_id,
                    official_name=off.full_name,
                    official_role=off.role_title,
                    evidence={
                        "pattern": pattern_label,
                        "days_after_start": days_after,
                        "lookback_days": lookback_days,
                        "post_days": post_days,
                        "pre_amount": pre_total,
                        "post_amount": post_total,
                        "official_started_at": off.started_at.isoformat(),
                        "official_resolution": off.resolution_raw,
                        "official_source": off.source_label,
                        "records": [i.to_evidence_item() for i in ordered_post[:15]],
                    },
                )
            )
    return sorted(signals, key=lambda s: s.total_amount or 0.0, reverse=True)


def detect_all_signals(
    facts: Sequence[ProcurementFact],
    officials: Sequence[OfficialFact],
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[DetectedSignal]:
    """Ejecuta el catálogo completo de reglas deterministas y ordena por severidad/monto."""
    results: list[DetectedSignal] = []
    results.extend(detect_splitting_8uit(facts, date_from=date_from, date_to=date_to))
    results.extend(detect_contractor_concentration(facts, date_from=date_from, date_to=date_to))
    results.extend(detect_single_bidder_processes(facts, date_from=date_from, date_to=date_to))
    results.extend(detect_identical_amount_clusters(facts, date_from=date_from, date_to=date_to))
    results.extend(
        detect_post_appointment_surges(facts, officials, date_from=date_from, date_to=date_to)
    )
    rank = {e.SignalSeverity.HIGH: 0, e.SignalSeverity.MEDIUM: 1, e.SignalSeverity.LOW: 2}
    return sorted(
        results,
        key=lambda s: (rank.get(s.severity, 9), -(s.total_amount or 0.0), s.fingerprint),
    )
