"""Pruebas sin red de los conectores cívicos (gob.pe, SEACE OCDS/8 UIT, CONOSCE)."""

from __future__ import annotations

import json
import sqlite3
import zipfile
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.adapters.sources.curl_http import LiveSourceRequiredError, require_live_source
from kipu_knowledge.adapters.sources.gobpe import parse_norms_search, parse_officials_page
from kipu_knowledge.adapters.sources.seace import (
    SeaceAdapter,
    iter_conosce_sqlite_rows,
    iter_conosce_xlsx_rows,
    parse_minor_detail,
    parse_minor_list,
    parse_ocds_search,
)
from kipu_knowledge.application.civic_ingest import (
    CivicIngestError,
    contractor_dossier,
    import_conosce_from_source,
    list_entity_officials,
    list_entity_procurements,
    register_watched_entity,
    sync_gobpe_norms,
    sync_gobpe_officials,
    sync_seace_minor_contracts,
    sync_seace_ocds,
)
from kipu_knowledge.config import Settings
from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.civic_models import (
    GobpeNormsBatch,
    GobpeOfficialsBatch,
    RawCaptureBlob,
    SeaceMinorBatch,
    SeaceProcessBatch,
)
from kipu_knowledge.domain.contracts import CaptureRecord
from kipu_knowledge.domain.text_repair import (
    classify_contractor_ruc,
    repair_entity_name,
    repair_order_description,
)
from kipu_knowledge.interfaces.api.deps import get_db, get_store
from kipu_knowledge.interfaces.api.main import app


def _dummy_capture(url: str, size: int) -> CaptureRecord:
    return CaptureRecord(
        requested_url=url,
        final_url=url,
        http_status=200,
        content_type="application/json",
        byte_length=size,
        captured_at=datetime(2026, 12, 23, 19, 0, 0, tzinfo=UTC),
        crawler_version="test/1.0",
    )


def _write_mini_conosce_xlsx(path: Path) -> None:
    """Construye un .xlsx mínimo válido con 2 filas (SERFOR + otra entidad)."""
    headers = [
        "ENTIDAD",
        "RUC_ENTIDAD",
        "DEPARTAMENTO_ENTIDAD",
        "TIPOORDEN",
        "NRO_DE_ORDEN",
        "ORDEN",
        "DESCRIPCION_ORDEN",
        "OBJETOCONTRACTUAL",
        "ESTADOCONTRATACION",
        "TIPODECONTRATACION",
        "MONTO_TOTAL_ORDEN_ORIGINAL",
        "MONEDA",
        "RUC_CONTRATISTA",
        "NOMBRE_RAZON_CONTRATISTA",
        "FECHA_REGISTRO",
        "FECHA_DE_EMISION",
        "FECHA_COMPROMISO_PRESUPUESTAL",
        "FECHA_DE_NOTIFICACION",
    ]
    rows = [
        [
            "SERVICIO NACIONAL FORESTAL Y DE FAUNA SILVESTRE",
            "20562836927",
            "LIMA",
            "Orden de Servicio",
            "101",
            "O/S-101-2026",
            "ADQUISICI¿N DE SERVICIO T¿CNICO",
            "Servicio",
            "Comprometida",
            "Contrataciones hasta 8 UIT",
            "35000.50",
            "Nuevos Soles",
            "10445566778",
            "QUI¿ONES PACHECO JUAN",
            "2026-06-16",
            "2026-06-15",
            "2026-06-15",
            "2026-06-16",
        ],
        [
            "MINISTERIO DE SALUD",
            "20131373237",
            "LIMA",
            "Orden de Servicio",
            "202",
            "O/S-202-2026",
            'ATENCIÃ"N DE SOPORTE',
            "Servicio",
            "Devengada",
            "Contrataciones hasta 8 UIT",
            "12000.00",
            "Nuevos Soles",
            "10445566778",
            "QUIÑONES PACHECO JUAN",
            "43500",
            "2026-06-20",
            "2026-06-20",
            "2026-06-21",
        ],
        [
            "OTRA ENTIDAD",
            "20999999999",
            "CUSCO",
            "Orden de Compra",
            "303",
            "O/C-303-2026",
            "COMPRA ANULADA",
            "Bien",
            "Anulada",
            "Contrataciones hasta 8 UIT",
            "99999.00",
            "Nuevos Soles",
            "20111111111",
            "EMPRESA AJENA SAC",
            "2026-06-22",
            "2026-06-22",
            "",
            "",
        ],
    ]

    def _cell_xml(col_idx: int, row_idx: int, val: str) -> str:
        col_letter = chr(ord("A") + col_idx)
        escaped = (
            val.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )
        return f'<c r="{col_letter}{row_idx}" t="inlineStr"><is><t>{escaped}</t></is></c>'

    xml_rows = []
    for r_idx, row in enumerate([headers, *rows], start=1):
        cells = "".join(_cell_xml(c_idx, r_idx, v) for c_idx, v in enumerate(row))
        xml_rows.append(f'<row r="{r_idx}">{cells}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(xml_rows)}</sheetData>"
        "</worksheet>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _write_mini_conosce_sqlite(path: Path) -> None:
    with closing(sqlite3.connect(str(path))) as conn:
        conn.executescript(
            """
            CREATE TABLE textos (id INTEGER PRIMARY KEY, valor TEXT);
            CREATE TABLE entidades (
                id INTEGER PRIMARY KEY, ruc TEXT, nombre TEXT, departamento TEXT
            );
            CREATE TABLE contratistas (id INTEGER PRIMARY KEY, ruc TEXT, nombre TEXT);
            CREATE TABLE ordenes (
                id INTEGER PRIMARY KEY, periodo TEXT, entidad INTEGER,
                tipo INTEGER, nro TEXT, orden TEXT, descripcion TEXT,
                objeto INTEGER, estado INTEGER, contratacion INTEGER,
                monto REAL, moneda INTEGER, contratista INTEGER,
                registro TEXT, emision TEXT, compromiso TEXT, notificacion TEXT
            );
            INSERT INTO textos VALUES (1, 'Orden de Servicio'), (2, 'Servicio'),
                                      (3, 'Devengada'), (4, 'Hasta 8 UIT'), (5, 'PEN'),
                                      (6, 'Anulada');
            INSERT INTO entidades VALUES (1, '20562836927', 'SERFOR', 'LIMA');
            INSERT INTO contratistas VALUES (1, '10445566778', 'QUI¿ONES PACHECO JUAN');
            INSERT INTO ordenes VALUES
                (1, '2026-07', 1, 1, '55', 'O/S-55-2026', 'SERVICIO T¿CNICO', 2, 3, 4,
                 18000.0, 5, 1, '2026-07-02', '2026-07-01', '2026-07-01', '2026-07-02'),
                (2, '2026-07', 1, 1, '56', 'O/S-56-2026', 'SERVICIO ANULADO', 2, 6, 4,
                 50000.0, 5, 1, '2026-07-03', '2026-07-03', '', '');
            """
        )
        conn.commit()


def test_text_repair_and_ruc_classification():
    assert repair_entity_name("QUI¿ONES PACHECO") == "QUIÑONES PACHECO"
    assert repair_order_description("ADQUISICI¿N DE VEH¿CULO T¿CNICO") == (
        "ADQUISICIÓN DE VEHÍCULO TÉCNICO"
    )
    assert repair_order_description('ATENCIÃ"N N¿ 005') == "ATENCIÓN N° 005"
    assert classify_contractor_ruc("10445566778") == "RUC_10"
    assert classify_contractor_ruc("20562836927") == "RUC_20"
    assert classify_contractor_ruc("L0000000030") == "FOREIGN"
    assert classify_contractor_ruc("999") == "OTHER"


def test_live_source_guard_blocks_when_disabled():
    cfg = Settings(live_source_enabled=False)
    with pytest.raises(LiveSourceRequiredError):
        require_live_source(cfg)


def test_gobpe_officials_dni_corroboration_and_v1_privacy(ingested_session, store):
    from sqlalchemy import select

    session = ingested_session
    register_watched_entity(
        session,
        slug="serfor",
        name="SERFOR",
        ruc="20562836927",
        gobpe_slug="serfor",
        seace_ocds_id="PE-CONSUCODE-201186",
        seace_8uit_id="23308",
    )

    # Anclamos un DNI a una mención vinculada existente (Regla 1 y 2).
    mention = session.scalars(
        select(m.PersonMention).where(m.PersonMention.canonical_person_id.is_not(None))
    ).first()
    assert mention is not None and mention.canonical_person_id is not None
    linked_person_id = mention.canonical_person_id
    session.add(
        m.PersonIdentifier(
            person_mention_id=mention.id,
            scheme=e.IdentifierScheme.DNI,
            value_raw="41223344",
            value_normalized="41223344",
            evidence_span_id=mention.evidence_span_id,
        )
    )
    # Otra persona sin DNI pero con mismo nombre: NO debe vincularse por nombre solo.
    person_homonym = m.Person(preferred_name="CARLOS PEREZ DIAZ")
    session.add(person_homonym)
    session.flush()

    json_bytes = json.dumps(
        {
            "officials": [
                {
                    "name": "ANA MARIA LOPEZ",
                    "num_document": "41223344",
                    "started_at": "15/03/2026",
                    "resolution": "RDE N° D000045-2026-MIDAGRI-SERFOR-DE",
                    "email": "alopez@serfor.gob.pe",
                },
                {
                    "name": "CARLOS PEREZ DIAZ",
                    "num_document": "48998877",
                    "started_at": "2026-04-01",
                    "resolution": "RDE N° D000050-2026-MIDAGRI-SERFOR-DE",
                },
            ]
        }
    ).encode()
    html_bytes = (
        "<div class='officials-index'>"
        "<div><a href='/institucion/serfor/funcionarios/1-ana'>ANA MARÍA LÓPEZ</a>"
        "<p>Directora de Administración</p></div>"
        "<div><a href='/institucion/serfor/funcionarios/2-carlos'>CARLOS PÉREZ DÍAZ</a>"
        "<p>Jefe de Logística</p></div>"
        "</div>"
    ).encode("utf-8")
    parsed_off = parse_officials_page(json_bytes, html_bytes)
    assert len(parsed_off) == 2
    assert parsed_off[0].role_title == "Directora de Administración"
    assert parsed_off[1].role_title == "Jefe de Logística"
    assert parsed_off[0].started_at == date(2026, 3, 15)

    norms_bytes = json.dumps(
        {
            "data": {
                "attributes": {
                    "total_count": 1,
                    "results": [
                        {
                            "id": "6716493",
                            "name_with_parent": "D000089-2026-MIDAGRI-SERFOR-DE",
                            "url": (
                                "<a href='/institucion/serfor/normas-legales/6716493'>"
                                "Resolución D000089</a>"
                            ),
                            "document_type": "Resolución de Dirección Ejecutiva",
                            "publication": "10 de mayo de 2026",
                            "content_sub_title_card": "SERFOR",
                            "content": "Designan director de logística.",
                            "action_url": "https://cdn.www.gob.pe/uploads/document/file/1/doc.pdf",
                        }
                    ],
                }
            }
        }
    ).encode()
    total_norms, parsed_norms = parse_norms_search(norms_bytes)
    assert total_norms == 1
    assert parsed_norms[0].published_date == date(2026, 5, 10)

    class FakeGobpe:
        def fetch_officials(self, slug: str, *, max_pages: int = 50) -> GobpeOfficialsBatch:
            return GobpeOfficialsBatch(
                institution_slug=slug,
                officials=tuple(parsed_off),
                captures=(
                    RawCaptureBlob(
                        url="https://www.gob.pe/institucion/serfor/funcionarios",
                        content=json_bytes,
                        capture=_dummy_capture(
                            "https://www.gob.pe/institucion/serfor/funcionarios", len(json_bytes)
                        ),
                        representation="JSON",
                    ),
                ),
            )

        def fetch_norms(
            self,
            slug: str,
            *,
            term: str = "",
            date_from: str = "",
            date_to: str = "",
            limit: int = 100,
        ) -> GobpeNormsBatch:
            return GobpeNormsBatch(
                institution_slug=slug,
                total_declared=total_norms,
                norms=tuple(parsed_norms),
                captures=(
                    RawCaptureBlob(
                        url="https://www.gob.pe/busquedas.json",
                        content=norms_bytes,
                        capture=_dummy_capture(
                            "https://www.gob.pe/busquedas.json", len(norms_bytes)
                        ),
                        representation="JSON",
                    ),
                ),
            )

    summary_off = sync_gobpe_officials(session, store, FakeGobpe(), "serfor")
    assert summary_off.created == 2
    assert summary_off.artifacts_stored == 1

    # Idempotencia en segunda corrida: 0 nuevos, 2 actualizados, 0 artefactos nuevos.
    summary_off_2 = sync_gobpe_officials(session, store, FakeGobpe(), "serfor")
    assert summary_off_2.created == 0
    assert summary_off_2.updated == 2
    assert summary_off_2.artifacts_stored == 0

    summary_norms = sync_gobpe_norms(session, store, FakeGobpe(), "serfor")
    assert summary_norms.created == 1
    session.commit()

    officials_api = list_entity_officials(session, "serfor")
    by_name = {o["full_name"]: o for o in officials_api}
    # Regla 1: Ana sí vincula por DNI; Carlos NO vincula aunque el nombre coincida.
    assert by_name["ANA MARIA LOPEZ"]["person_id"] == linked_person_id
    assert by_name["CARLOS PEREZ DIAZ"]["person_id"] is None

    # Regla 6: ningún DNI sale por /v1/entities/serfor/officials.
    app.dependency_overrides[get_db] = lambda: (yield session)
    app.dependency_overrides[get_store] = lambda: store
    try:
        with TestClient(app) as client:
            resp = client.get("/v1/entities/serfor/officials")
            assert resp.status_code == 200
            raw_text = resp.text
            assert "41223344" not in raw_text
            assert "48998877" not in raw_text
            assert resp.json()["count"] == 2
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_store, None)


def test_seace_ocds_8uit_conosce_and_contractor_cross_entity(session, store, tmp_path: Path):
    register_watched_entity(
        session,
        slug="serfor",
        name="SERFOR",
        ruc="20562836927",
        gobpe_slug="serfor",
        seace_ocds_id="PE-CONSUCODE-201186",
        seace_8uit_id="23308",
    )

    ocds_bytes = json.dumps(
        {
            "pagination": {"total_results": 1, "num_pages": 1, "page": 1},
            "results": [
                {
                    "compiledRelease": {
                        "ocid": "ocds-dgv273-seacev3-2026-1001",
                        "buyer": {"id": "PE-CONSUCODE-201186", "name": "SERFOR"},
                        "parties": [
                            {
                                "roles": ["buyer"],
                                "additionalIdentifiers": [
                                    {"scheme": "PE-RUC", "id": "20562836927"}
                                ],
                            }
                        ],
                        "tender": {
                            "title": "AS-SM-10-2026-SERFOR-1",
                            "description": "Servicio de consultoría forestal",
                            "procurementMethodDetails": "Adjudicación Simplificada",
                            "mainProcurementCategory": "services",
                            "value": {"amount": 180000.0, "currency": "PEN"},
                            "numberOfTenderers": 1,
                            "tenderPeriod": {"startDate": "2026-05-01T00:00:00Z"},
                        },
                        "awards": [
                            {
                                "id": "aw-1",
                                "suppliers": [
                                    {"id": "PE-RUC-10445566778", "name": "QUIÑONES PACHECO JUAN"}
                                ],
                            }
                        ],
                        "sources": [{"id": "seace_v3"}],
                    }
                }
            ],
        }
    ).encode()
    total_ocds, _, ocds_rows = parse_ocds_search(ocds_bytes)
    assert total_ocds == 1
    assert ocds_rows[0].tenderers_count == 1

    minor_list_bytes = json.dumps(
        {
            "pageable": {"totalElements": 1},
            "data": [
                {
                    "idContrato": 98765,
                    "desContratacion": "CM-170-2026-SERFOR",
                    "desObjetoContrato": "Soporte de sistemas",
                    "nomEntidad": "SERFOR",
                    "idEntidad": 23308,
                    "idObjetoContrato": 2,
                    "idEstadoContrato": 4,
                    "fecPublica": "10/06/2026 11:00:00",
                }
            ],
        }
    ).encode()
    assert parse_minor_list(minor_list_bytes)[0] == 1

    minor_detail_bytes = json.dumps(
        {
            "uitContratoCompletoProjection": {
                "idContrato": 98765,
                "nroDescripcion": "CM-170-2026-SERFOR",
                "desObjetoContrato": "Soporte de sistemas",
                "nomEntidad": "SERFOR",
                "idEntidad": 23308,
                "nomAreaUsuaria": "OTI",
                "idObjetoContrato": 2,
                "idEstadoContrato": 4,
                "nomTipoInvitacion": "INVITACIÓN ABIERTA",
                "fecPublica": "10/06/2026 11:00:00",
            },
            "uitContratoItemProjectionList": [
                {
                    "descripcionItem": "Soporte técnico trimestral",
                    "nomCubso": "SERVICIOS TI",
                    "cantidad": 1,
                    "nomUnidadMedida": "SERVICIO",
                    "codRuc": "10445566778",
                    "nomRazonSocial": "QUIÑONES PACHECO JUAN",
                    "precioTotal": 42000.0,
                    "nomMoneda": "SOLES",
                    "nomEstadoCotiza": "ADJUDICADO",
                }
            ],
        }
    ).encode()
    minor_detail = parse_minor_detail(minor_detail_bytes)
    assert minor_detail.outcome == "Adjudicado"
    assert minor_detail.items[0].supplier_ruc == "10445566778"

    class FakeSeace(SeaceAdapter):
        def fetch_ocds_processes(self, **_kwargs) -> SeaceProcessBatch:
            return SeaceProcessBatch(
                total_declared=1,
                processes=tuple(ocds_rows),
                captures=(
                    RawCaptureBlob(
                        url="https://contratacionesabiertas.oece.gob.pe/api/v1/search",
                        content=ocds_bytes,
                        capture=_dummy_capture(
                            "https://contratacionesabiertas.oece.gob.pe/api/v1/search",
                            len(ocds_bytes),
                        ),
                    ),
                ),
            )

        def fetch_minor_contracts(self, **_kwargs) -> SeaceMinorBatch:
            return SeaceMinorBatch(
                total_declared=1,
                contracts=(minor_detail,),
                captures=(
                    RawCaptureBlob(
                        url="https://prod6.seace.gob.pe/v1/s8uit-services/buscadorpublico",
                        content=minor_detail_bytes,
                        capture=_dummy_capture(
                            "https://prod6.seace.gob.pe/v1/s8uit-services/buscadorpublico",
                            len(minor_detail_bytes),
                        ),
                    ),
                ),
            )

    fake_seace = FakeSeace()
    assert sync_seace_ocds(session, store, fake_seace, "serfor").created == 1
    assert sync_seace_minor_contracts(session, store, fake_seace, "serfor").created == 1

    # Excel CONOSCE: filtramos SERFOR + también historial del RUC sospechoso en otras entidades.
    xlsx_path = tmp_path / "ORDENESCOMPRAJUNIO2026_0.xlsx"
    _write_mini_conosce_xlsx(xlsx_path)

    rows_only_serfor = list(
        iter_conosce_xlsx_rows(xlsx_path, period="2026-06", entity_rucs={"20562836927"})
    )
    assert len(rows_only_serfor) == 1
    assert rows_only_serfor[0].contractor_name == "QUIÑONES PACHECO JUAN"
    assert "ADQUISICIÓN" in rows_only_serfor[0].description

    summary_xlsx = import_conosce_from_source(
        session,
        fake_seace,
        entity_slug="serfor",
        contractor_rucs={"10445566778"},
        xlsx_path=xlsx_path,
        period="2026-06",
    )
    assert summary_xlsx.created == 2  # SERFOR + MINSA (mismo RUC), ignora entidad ajena

    # Importación desde ordenes.sqlite local (incluye 1 válida + 1 anulada)
    mini_sqlite = tmp_path / "ordenes.sqlite"
    _write_mini_conosce_sqlite(mini_sqlite)
    sqlite_rows = list(iter_conosce_sqlite_rows(mini_sqlite, entity_rucs={"20562836927"}))
    assert len(sqlite_rows) == 2
    summary_sq = import_conosce_from_source(
        session,
        fake_seace,
        entity_slug="serfor",
        sqlite_path=mini_sqlite,
    )
    assert summary_sq.created == 2
    session.commit()

    # Verificar que sin filtro se rechaza para proteger laptop 8 GB
    with pytest.raises(CivicIngestError, match="--entity"):
        import_conosce_from_source(session, fake_seace, xlsx_path=xlsx_path, period="2026-06")

    # Consultas consolidadas: SERFOR tiene 5 registros (1 OCDS + 1 8UIT + 1 xlsx + 2 sqlite)
    serfor_procs = list_entity_procurements(session, "serfor")
    assert len(serfor_procs) == 5

    # Dossier del contratista 10445566778 cruza SERFOR + MINSA y excluye la orden Anulada de 50k!
    dossier = contractor_dossier(session, "10445566778")
    assert dossier is not None
    assert len(dossier["totals_by_entity"]) == 2
    totals_map = {t["entity_ruc"]: t["total_amount"] for t in dossier["totals_by_entity"]}
    # SERFOR: 180k + 42k + 35000.50 + 18k = 275000.50 (sin 50k anulada)
    assert totals_map["20562836927"] == pytest.approx(275000.50)
    assert totals_map["20131373237"] == pytest.approx(12000.00)

    # API /v1 endpoints
    app.dependency_overrides[get_db] = lambda: (yield session)
    app.dependency_overrides[get_store] = lambda: store
    try:
        with TestClient(app) as client:
            r_ent = client.get("/v1/entities")
            assert r_ent.status_code == 200
            assert r_ent.json()["count"] == 1

            r_proc = client.get("/v1/entities/serfor/procurements?source_kind=MINOR_8UIT")
            assert r_proc.status_code == 200
            assert r_proc.json()["count"] == 1

            r_con = client.get("/v1/contractors/10445566778")
            assert r_con.status_code == 200
            assert len(r_con.json()["totals_by_entity"]) == 2
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_store, None)
