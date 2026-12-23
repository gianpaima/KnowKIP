"""Pruebas deterministas del motor de señales Autoridad ↔ Dinero (Fase 3 / ADR-0010)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from fastapi.testclient import TestClient

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.application.civic_ingest import register_watched_entity
from kipu_knowledge.application.civic_signals import (
    get_signal_detail,
    list_entity_signals,
    run_entity_signals,
    update_signal_status,
)
from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.signals import threshold_8uit
from kipu_knowledge.interfaces.api.deps import get_db, get_store
from kipu_knowledge.interfaces.api.main import app


def _seed_signal_scenario(session) -> m.WatchedEntity:
    entity, _ = register_watched_entity(
        session,
        slug="serfor",
        name="SERFOR",
        ruc="20562836927",
        gobpe_slug="serfor",
        seace_ocds_id="PE-CONSUCODE-201186",
        seace_8uit_id="23308",
    )
    now = datetime(2026, 12, 23, 20, 0, 0, tzinfo=UTC)

    # Funcionario sensible designado el 2026-08-01 (con DNI interno que nunca debe salir en /v1)
    official = m.GobpeOfficialSnapshot(
        watched_entity_id=entity.id,
        entry_key="off-abast-2026",
        full_name="OSCAR GARCIA ADRIANZEN",
        name_normalized="OSCAR GARCIA ADRIANZEN",
        identifier_value="40998877",
        role_title="Director de la Oficina de Abastecimiento",
        started_at_raw="2026-08-01",
        started_at=date(2026, 8, 1),
        resolution_raw="RDE 167-2026-MIDAGRI-SERFOR-DE",
        first_seen_at=now,
        last_seen_at=now,
    )
    session.add(official)

    # Contratistas
    c_locador = m.Contractor(
        ruc="10421463439",
        name_canonical="LOCADOR RECURRENTE UNO",
        name_normalized="LOCADOR RECURRENTE UNO",
        kind=e.ContractorKind.RUC_10,
        first_seen_at=now,
        last_seen_at=now,
    )
    c_nuevo = m.Contractor(
        ruc="20601234567",
        name_canonical="PROVEEDOR NUEVO POST DESIGNACION SAC",
        name_normalized="PROVEEDOR NUEVO POST DESIGNACION SAC",
        kind=e.ContractorKind.RUC_20,
        first_seen_at=now,
        last_seen_at=now,
    )
    c_cons1 = m.Contractor(
        ruc="1745094",
        name_canonical="CONSORCIO ALFA",
        name_normalized="CONSORCIO ALFA",
        kind=e.ContractorKind.OTHER,
        first_seen_at=now,
        last_seen_at=now,
    )
    c_cons2 = m.Contractor(
        ruc="1735100",
        name_canonical="CONSORCIO BETA",
        name_normalized="CONSORCIO BETA",
        kind=e.ContractorKind.OTHER,
        first_seen_at=now,
        last_seen_at=now,
    )
    session.add_all([c_locador, c_nuevo, c_cons1, c_cons2])
    session.flush()

    # 1) Locador con 5 órdenes <= 8 UIT en 2026 (5 * 36,000 = 180,000 > 8 UIT = 44,000)
    #    Dispara SPLITTING_8UIT (HIGH) + CONTRACTOR_CONCENTRATION (HIGH)
    for idx, day in enumerate([10, 40, 70, 100, 130], start=1):
        month = 1 + (day // 30)
        session.add(
            m.ProcurementRecord(
                source_kind=e.ProcurementKind.CONOSCE_ORDER,
                external_key=f"conosce:loc:{idx}",
                watched_entity_id=entity.id,
                entity_ruc=entity.ruc,
                entity_name=entity.name,
                contractor_id=c_locador.id,
                contractor_ruc=c_locador.ruc,
                contractor_name=c_locador.name_canonical,
                nomenclature=f"O/S-{idx}-2026",
                order_type="Orden de Servicio",
                description="Servicio de asistencia técnica especializada",
                status="Devengada",
                amount=36000.0,
                currency="PEN",
                issued_date=date(2026, month, 10),
                period=f"2026-{month:02d}",
                captured_at=now,
            )
        )

    # Orden anulada del mismo locador: NO debe contar ni sumar
    session.add(
        m.ProcurementRecord(
            source_kind=e.ProcurementKind.CONOSCE_ORDER,
            external_key="conosce:loc:anulada",
            watched_entity_id=entity.id,
            entity_ruc=entity.ruc,
            entity_name=entity.name,
            contractor_id=c_locador.id,
            contractor_ruc=c_locador.ruc,
            contractor_name=c_locador.name_canonical,
            nomenclature="O/S-999-2026",
            description="Orden anulada",
            status="Anulada",
            amount=40000.0,
            currency="PEN",
            issued_date=date(2026, 6, 15),
            period="2026-06",
            captured_at=now,
        )
    )

    # 2) Proveedor nuevo tras ingreso del Director de Abastecimiento (+14 días, S/ 41,000)
    #    Dispara POST_APPOINTMENT_SURGE (HIGH)
    session.add(
        m.ProcurementRecord(
            source_kind=e.ProcurementKind.CONOSCE_ORDER,
            external_key="conosce:post:1",
            watched_entity_id=entity.id,
            entity_ruc=entity.ruc,
            entity_name=entity.name,
            contractor_id=c_nuevo.id,
            contractor_ruc=c_nuevo.ruc,
            contractor_name=c_nuevo.name_canonical,
            nomenclature="O/S-500-2026",
            description="Servicio de logística integral",
            status="Comprometida",
            amount=41000.0,
            currency="PEN",
            issued_date=date(2026, 8, 15),
            period="2026-08",
            captured_at=now,
        )
    )

    # 3) Contratación Directa OCDS con 1 solo postor -> SINGLE_BIDDER_PROCESS (HIGH)
    session.add(
        m.ProcurementRecord(
            source_kind=e.ProcurementKind.OCDS_PROCESS,
            external_key="ocds-directa-1",
            watched_entity_id=entity.id,
            entity_ruc=entity.ruc,
            entity_name=entity.name,
            contractor_id=c_nuevo.id,
            contractor_ruc=c_nuevo.ruc,
            contractor_name=c_nuevo.name_canonical,
            nomenclature="DIRECTA-1-2026-SERFOR-1",
            description="Alquiler directo",
            method="Contratación Directa",
            status="Adjudicación",
            amount=216000.0,
            currency="PEN",
            issued_date=date(2026, 9, 5),
            period="2026-09",
            tenderers_count=1,
            captured_at=now,
        )
    )

    # 4) Dos consorcios con monto idéntico al céntimo -> IDENTICAL_AMOUNT_CLUSTER (HIGH)
    for idx, cons in enumerate([c_cons1, c_cons2], start=1):
        session.add(
            m.ProcurementRecord(
                source_kind=e.ProcurementKind.OCDS_PROCESS,
                external_key=f"ocds-cons-{idx}",
                watched_entity_id=entity.id,
                entity_ruc=entity.ruc,
                entity_name=entity.name,
                contractor_id=cons.id,
                contractor_ruc=cons.ruc,
                contractor_name=cons.name_canonical,
                nomenclature=f"LP-{idx}-2026-SERFOR-1",
                description="Obra forestal",
                method="Licitación Pública",
                status="Contrato",
                amount=1893935.65,
                currency="PEN",
                issued_date=date(2026, 7, idx + 5),
                period="2026-07",
                tenderers_count=3,
                captured_at=now,
            )
        )

    session.commit()
    return entity


def test_uit_thresholds():
    assert threshold_8uit(2024) == 41200.0
    assert threshold_8uit(2025) == 42800.0
    assert threshold_8uit(2026) == 44000.0


def test_all_five_signals_idempotency_status_preservation_and_privacy(session, store):
    _seed_signal_scenario(session)

    run1 = run_entity_signals(session, "serfor", date_from=date(2026, 1, 1))
    session.commit()

    assert run1.created == run1.total_detected
    assert run1.updated == 0
    codes = set(run1.counts_by_code.keys())
    assert {
        "SPLITTING_8UIT",
        "CONTRACTOR_CONCENTRATION",
        "SINGLE_BIDDER_PROCESS",
        "IDENTICAL_AMOUNT_CLUSTER",
        "POST_APPOINTMENT_SURGE",
    }.issubset(codes)

    # Verificar que la orden anulada de 40k NO infló el SPLITTING_8UIT del locador (5 * 36k = 180k)
    splitting = list_entity_signals(
        session, "serfor", signal_code="SPLITTING_8UIT", contractor_ruc="10421463439"
    )
    assert len(splitting) == 1
    assert splitting[0]["total_amount"] == 180000.0
    assert splitting[0]["records_count"] == 5
    assert splitting[0]["severity"] == "HIGH"

    # Marcar una señal como PROMOTED_TO_CASE y re-ejecutar: el estado humano debe sobrevivir
    sig_id = splitting[0]["id"]
    update_signal_status(session, sig_id, "PROMOTED_TO_CASE")
    session.commit()

    run2 = run_entity_signals(session, "serfor", date_from=date(2026, 1, 1))
    session.commit()
    assert run2.created == 0
    assert run2.updated == run1.total_detected

    detail = get_signal_detail(session, sig_id)
    assert detail is not None
    assert detail["status"] == "PROMOTED_TO_CASE"
    assert len(detail["evidence"]["records"]) == 5

    # API /v1: devolver señales y JAMÁS exponer el DNI del funcionario (Regla 6)
    app.dependency_overrides[get_db] = lambda: (yield session)
    app.dependency_overrides[get_store] = lambda: store
    try:
        with TestClient(app) as client:
            r_list = client.get("/v1/entities/serfor/signals?severity=HIGH")
            assert r_list.status_code == 200
            assert r_list.json()["count"] >= 4
            assert "40998877" not in r_list.text

            r_det = client.get(f"/v1/signals/{sig_id}")
            assert r_det.status_code == 200
            assert r_det.json()["status"] == "PROMOTED_TO_CASE"
            assert "40998877" not in r_det.text
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_store, None)
