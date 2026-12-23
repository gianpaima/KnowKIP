"""Pruebas de Casos, Paquete Probatorio SHA-256, Plazos SAIP y UI unificada (Fase 4)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from lxml import html as lxml_html

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.application.civic_cases import (
    attach_file_or_note_to_case,
    attach_official_to_case,
    attach_signal_to_case,
    build_case_ai_context_markdown,
    build_evidence_package_zip,
    create_case,
    export_case_package_to_dir,
    get_case_detail,
    register_filing,
    search_civic_actors,
)
from kipu_knowledge.application.civic_ingest import register_watched_entity
from kipu_knowledge.application.civic_signals import list_entity_signals, run_entity_signals
from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.deadlines import add_business_days, business_days_remaining
from kipu_knowledge.interfaces.api.deps import get_db, get_store
from kipu_knowledge.interfaces.api.main import app
from kipu_knowledge.interfaces.review_ui.security import CONTENT_SECURITY_POLICY


def test_business_day_deadlines():
    # Viernes 2026-12-18 + 10 días hábiles = Viernes 2027-01-01 (salta 2 fines de semana)
    due = add_business_days(date(2026, 12, 18), 10)
    assert due == date(2027, 1, 1)
    assert business_days_remaining(due, date(2026, 12, 18)) == 10
    assert business_days_remaining(date(2026, 12, 18), date(2026, 12, 22)) == -2
    assert business_days_remaining(date(2026, 12, 18), date(2026, 12, 18)) == 0


def test_case_lifecycle_package_export_and_strict_ui_security(session, store, tmp_path: Path):
    entity, _ = register_watched_entity(
        session,
        slug="serfor",
        name="SERFOR",
        ruc="20562836927",
        gobpe_slug="serfor",
        seace_ocds_id="PE-CONSUCODE-201186",
        seace_8uit_id="23308",
    )
    now = datetime(2026, 12, 23, 21, 0, 0, tzinfo=UTC)
    off = m.GobpeOfficialSnapshot(
        watched_entity_id=entity.id,
        entry_key="off-test-1",
        full_name="OSCAR GARCIA ADRIANZEN",
        name_normalized="OSCAR GARCIA ADRIANZEN",
        identifier_value="44556677",
        role_title="Director de la Oficina de Abastecimiento",
        started_at=date(2026, 8, 13),
        resolution_raw="RDE 167-2026",
        first_seen_at=now,
        last_seen_at=now,
    )
    con = m.Contractor(
        ruc="10421463439",
        name_canonical="TAPIA CALLALLI KELLY DAYANNA",
        name_normalized="TAPIA CALLALLI KELLY DAYANNA",
        kind=e.ContractorKind.RUC_10,
        first_seen_at=now,
        last_seen_at=now,
    )
    session.add_all([off, con])
    session.flush()

    for idx in range(1, 5):
        session.add(
            m.ProcurementRecord(
                source_kind=e.ProcurementKind.CONOSCE_ORDER,
                external_key=f"conosce:c4:{idx}",
                watched_entity_id=entity.id,
                entity_ruc=entity.ruc,
                entity_name=entity.name,
                contractor_id=con.id,
                contractor_ruc=con.ruc,
                contractor_name=con.name_canonical,
                nomenclature=f"O/S-{idx}-2026",
                description="Servicio técnico repetido",
                status="Devengada",
                amount=36000.0,
                currency="PEN",
                issued_date=date(2026, idx + 4, 15),
                period=f"2026-0{idx + 4}",
                captured_at=now,
            )
        )
    session.commit()

    run_entity_signals(session, "serfor", date_from=date(2026, 1, 1))
    session.commit()
    signals = list_entity_signals(session, "serfor", signal_code="SPLITTING_8UIT")
    assert len(signals) == 1
    sig_id = signals[0]["id"]

    # Crear caso, promover señal, adjuntar funcionario y PDF al CAS, registrar SAIP
    case = create_case(
        session,
        title="Posible fraccionamiento en servicios técnicos 2026",
        entity_slug="serfor",
        priority="HIGH",
        hypothesis="4 órdenes consecutivas por S/ 36,000 suman S/ 144,000 (> 3× 8 UIT).",
    )
    assert case.code.startswith("CASO-")

    _, created_sig = attach_signal_to_case(session, case.id, sig_id)
    assert created_sig is True
    attach_official_to_case(session, case.id, off.id)

    pdf_bytes = b"%PDF-1.4\n%evidencia de prueba inmutable\n%%EOF\n"
    ev_pdf = attach_file_or_note_to_case(
        session,
        store,
        case.id,
        title="Cargo SAIP TDR 2026",
        summary="Cargo descargado del portal de transparencia",
        event_date=date(2026, 12, 20),
        filename="cargo_saip.pdf",
        content=pdf_bytes,
    )
    expected_sha = hashlib.sha256(pdf_bytes).hexdigest()
    assert ev_pdf.file_sha256 == expected_sha

    filing = register_filing(
        session,
        case.id,
        channel="SAIP_TRANSPARENCIA",
        recipient_entity="SERFOR - Transparencia",
        subject="Solicito TDR y conformidades de las 4 órdenes de servicio",
        tracking_code="SAIP-2026-0091",
        filed_date=date(2026, 12, 18),
    )
    assert filing.due_date == date(2027, 1, 1)
    session.commit()

    # Contexto IA y paquete probatorio ZIP + export a directorio
    md = build_case_ai_context_markdown(session, case.code)
    assert case.code in md
    assert expected_sha in md
    assert "44556677" not in md  # Regla 6: cero DNI

    zip_name, zip_bytes, manifest = build_evidence_package_zip(session, store, case.id)
    assert zip_name.endswith(".zip")
    assert manifest["attachments_included"] == 1
    with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
        names = set(zf.namelist())
        assert "CONTEXTO_IA.md" in names
        assert "MANIFIESTO_SHA256.json" in names
        parsed_manifest = json.loads(zf.read("MANIFIESTO_SHA256.json").decode("utf-8"))
        assert parsed_manifest["attachments_included"] == 1
        anexo = [n for n in names if n.startswith("anexos/")]
        assert len(anexo) == 1
        assert zf.read(anexo[0]) == pdf_bytes

    exported = export_case_package_to_dir(session, store, case.id, tmp_path / "casos")
    assert exported.markdown_path.is_file()
    assert exported.zip_path.is_file()
    assert exported.manifest_path.is_file()

    # Búsqueda cívica unificada encuentra funcionario gob.pe y contratista SEACE sin DNI
    actors_off = search_civic_actors(session, "garcia")
    assert len(actors_off["officials"]) == 1
    assert "44556677" not in json.dumps(actors_off)
    actors_con = search_civic_actors(session, "tapia")
    assert len(actors_con["contractors"]) == 1
    assert actors_con["contractors"][0]["total_pen"] == 144000.0

    # UI web completa: verificar HTTP 200, CSP estricta, 0 inline style/script y labels accesibles
    app.dependency_overrides[get_db] = lambda: (yield session)
    app.dependency_overrides[get_store] = lambda: store
    try:
        with TestClient(app) as client:
            pages = [
                "/review/persons?q=garcia",
                "/review/persons?q=tapia",
                "/review/signals",
                f"/review/signals/{sig_id}",
                "/review/contractors/10421463439",
                "/review/cases",
                f"/review/cases/{case.id}",
            ]
            for url in pages:
                resp = client.get(url)
                assert resp.status_code == 200, url
                assert resp.headers["content-security-policy"] == CONTENT_SECURITY_POLICY, url
                assert "44556677" not in resp.text, f"{url} expuso DNI"

                tree = lxml_html.fromstring(resp.text)
                assert not tree.xpath("//style"), f"{url}: <style> en línea"
                assert not tree.xpath("//*[@style]"), f"{url}: style= en línea"
                assert not tree.xpath("//script[not(@src)]"), f"{url}: <script> en línea"

                labelled = set(tree.xpath("//label/@for"))
                for ctrl in tree.xpath("//input | //select | //textarea"):
                    if ctrl.get("type") in ("hidden", "submit", "button"):
                        continue
                    named = (
                        ctrl.get("id") in labelled
                        or ctrl.get("aria-label")
                        or ctrl.get("aria-labelledby")
                        or ctrl.xpath("ancestor::label")
                    )
                    assert named, f"{url}: control sin label: {lxml_html.tostring(ctrl)!r}"

            # Descargas web de contexto IA y paquete ZIP
            r_md = client.get(f"/review/cases/{case.id}/context.md")
            assert r_md.status_code == 200
            assert case.code in r_md.text

            r_zip = client.get(f"/review/cases/{case.id}/package.zip")
            assert r_zip.status_code == 200
            assert r_zip.headers["content-type"] == "application/zip"

            # API /v1/cases
            r_api = client.get("/v1/cases")
            assert r_api.status_code == 200
            assert r_api.json()["count"] == 1
            assert "44556677" not in r_api.text

            r_api_det = client.get(f"/v1/cases/{case.id}")
            assert r_api_det.status_code == 200
            assert r_api_det.json()["code"] == case.code
            assert get_case_detail(session, case.code) is not None
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_store, None)
