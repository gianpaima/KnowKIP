"""Adaptador unificado del SEACE y Datos Abiertos OECE (OCDS, ≤ 8 UIT y CONOSCE).

- OCDS (`contratacionesabiertas.oece.gob.pe/api/v1`): procedimientos de selección.
- Menores ≤ 8 UIT (`prod6.seace.gob.pe/v1/s8uit-services`): con pausa de 0,4 s y
  enfriamiento de 120 s tras HTTP 403.
- CONOSCE (`conosce.osce.gob.pe`): lectura streaming de Excel mensual filtrando
  solo entidades vigiladas y/o RUCs de contratistas bajo investigación, además de
  importación directa desde un índice SQLite local existente (`ordenes.sqlite`).
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import zipfile
from collections.abc import Iterator
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import iterparse

from kipu_knowledge.adapters.sources.curl_http import CivicHttpError, download_file, fetch_bytes
from kipu_knowledge.config import Settings, get_settings
from kipu_knowledge.domain.civic_models import (
    ConosceOrderRecord,
    RawCaptureBlob,
    SeaceMinorBatch,
    SeaceMinorItem,
    SeaceMinorRecord,
    SeaceProcessBatch,
    SeaceProcessRecord,
    SeaceSupplierRef,
)
from kipu_knowledge.domain.text_repair import repair_entity_name, repair_order_description

OCDS_PORTAL = "https://contratacionesabiertas.oece.gob.pe"
OCDS_API = f"{OCDS_PORTAL}/api/v1"

SEACE_8UIT_PORTAL = "https://prod6.seace.gob.pe/buscador-publico/contrataciones"
SEACE_8UIT_API = "https://prod6.seace.gob.pe/v1/s8uit-services/buscadorpublico"
SEACE_8UIT_FILES = "https://prod6.seace.gob.pe/v1/s8uit-services/archivo"

CONOSCE_DOMAIN = "https://conosce.osce.gob.pe"
CONOSCE_DEFAULT_BASE = "/buscador/assets/67ae6c4a/reportes"
CONOSCE_PORTAL_JS = (
    "https://bi.seace.gob.pe/pentaho/plugin/pentaho-cdf-dd/api/resources/public/portal/js/"
    "renderhtmlv2.js?userid=public&password=key"
)
_MONTH_NAMES = (
    "ENERO",
    "FEBRERO",
    "MARZO",
    "ABRIL",
    "MAYO",
    "JUNIO",
    "JULIO",
    "AGOSTO",
    "SEPTIEMBRE",
    "OCTUBRE",
    "NOVIEMBRE",
    "DICIEMBRE",
)
_XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_MAX_UNCOMPRESSED_BYTES = 2 * 1024**3
_EXCEL_EPOCH = date(1899, 12, 30)

_CATEGORIES = {
    "goods": "Bienes",
    "services": "Servicios",
    "works": "Obras",
    "consultingServices": "Consultoría",
}
_SYSTEMS = {"seace_v3": "SEACE 3", "seace_v2": "SEACE 2", "seace_v1": "SEACE 1"}
_OBJECTS_8UIT = {"1": "Bien", "2": "Servicio", "3": "Obra", "4": "Consultoría de obra"}
_STATES_8UIT = {"2": "Vigente", "3": "En evaluación", "4": "Culminado"}
_CURRENCIES = {
    "NUEVOS SOLES": "PEN",
    "SOLES": "PEN",
    "PEN": "PEN",
    "DÓLAR NORTEAMERICANO": "USD",
    "DOLAR NORTEAMERICANO": "USD",
    "DOLARES": "USD",
    "USD": "USD",
    "EURO": "EUR",
    "EUR": "EUR",
}
_CONOSCE_COLUMNS = {
    "ENTIDAD": "entity_name",
    "RUC_ENTIDAD": "entity_ruc",
    "DEPARTAMENTO_ENTIDAD": "entity_department",
    "TIPOORDEN": "order_type",
    "NRO_DE_ORDEN": "order_number",
    "ORDEN": "order_code",
    "DESCRIPCION_ORDEN": "description",
    "OBJETOCONTRACTUAL": "object_type",
    "ESTADOCONTRATACION": "status",
    "TIPODECONTRATACION": "contracting_type",
    "MONTO_TOTAL_ORDEN_ORIGINAL": "amount",
    "MONEDA": "currency",
    "RUC_CONTRATISTA": "contractor_ruc",
    "NOMBRE_RAZON_CONTRATISTA": "contractor_name",
    "FECHA_REGISTRO": "registered_at",
    "FECHA_DE_EMISION": "issued_at",
    "FECHA_COMPROMISO_PRESUPUESTAL": "committed_at",
    "FECHA_DE_NOTIFICACION": "notified_at",
}

_8UIT_LOCK = threading.Lock()
_8UIT_LAST_CALL = 0.0
_8UIT_COOLDOWN_UNTIL = 0.0
_8UIT_SPACING_SECONDS = 0.4
_8UIT_COOLDOWN_SECONDS = 120.0


def _throttle_8uit() -> None:
    global _8UIT_LAST_CALL
    now = time.monotonic()
    if now < _8UIT_COOLDOWN_UNTIL:
        raise CivicHttpError(
            "El SEACE ≤ 8 UIT está en enfriamiento tras HTTP 403. Reintenta en unos minutos.",
            status_code=403,
        )
    with _8UIT_LOCK:
        wait = _8UIT_LAST_CALL + _8UIT_SPACING_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _8UIT_LAST_CALL = time.monotonic()


def _parse_iso_or_dmy_date(raw: str | None) -> date | None:
    text = (raw or "").strip()
    if not text:
        return None
    iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None
    dmy = re.match(r"^(\d{2})/(\d{2})/(\d{4})", text)
    if dmy:
        try:
            return date(int(dmy.group(3)), int(dmy.group(2)), int(dmy.group(1)))
        except ValueError:
            return None
    # Fechas en serie numérica de Excel (archivos CONOSCE 2018-2019)
    try:
        serial = float(text)
    except ValueError:
        return None
    if 30000 <= serial <= 65000:
        return _EXCEL_EPOCH + timedelta(days=int(serial))
    return None


def _parse_float(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _extract_ruc(identifier: str | None) -> str | None:
    if not identifier:
        return None
    if "PE-RUC-" in identifier:
        return identifier.split("PE-RUC-")[-1].strip() or None
    cleaned = identifier.strip()
    return cleaned if re.fullmatch(r"\d{11}|L\d+", cleaned) else None


def _normalize_currency(raw: str | None) -> str:
    key = (raw or "").strip().upper()
    return _CURRENCIES.get(key, key[:10] if key else "PEN")


def parse_ocds_compiled_release(cr: dict[str, Any]) -> SeaceProcessRecord:
    """Convierte un `compiledRelease` OCDS en `SeaceProcessRecord`."""
    tender = cr.get("tender") or {}
    buyer = cr.get("buyer") or {}
    period = tender.get("tenderPeriod") or {}
    value = tender.get("value") or {}
    sources = cr.get("sources") or [{}]
    source_id = sources[0].get("id") if isinstance(sources, list) and sources else None

    buyer_party: dict[str, Any] = next(
        (p for p in (cr.get("parties") or []) if "buyer" in (p.get("roles") or [])),
        {},
    )
    entity_ruc = next(
        (
            str(i.get("id")).strip()
            for i in (buyer_party.get("additionalIdentifiers") or [])
            if i.get("scheme") == "PE-RUC" and i.get("id")
        ),
        None,
    )

    suppliers: list[SeaceSupplierRef] = []
    seen_sup: set[tuple[str | None, str | None]] = set()
    for award in cr.get("awards") or []:
        for sup in award.get("suppliers") or []:
            ruc = _extract_ruc(sup.get("id"))
            name = (sup.get("name") or "").strip() or None
            key = (ruc, name)
            if key not in seen_sup and (ruc or name):
                seen_sup.add(key)
                suppliers.append(SeaceSupplierRef(ruc=ruc, name=name))

    contracts = cr.get("contracts") or []
    awards = cr.get("awards") or []
    stage = "Contrato" if contracts else ("Adjudicación" if awards else "Convocatoria")

    docs: list[dict[str, Any]] = [
        {
            "title": doc.get("title"),
            "type": doc.get("documentType"),
            "date": (doc.get("datePublished") or "")[:10] or None,
            "url": doc.get("url"),
        }
        for doc in tender.get("documents") or []
    ]
    docs.extend(
        {
            "title": doc.get("title"),
            "type": doc.get("documentType"),
            "date": (doc.get("datePublished") or "")[:10] or None,
            "url": doc.get("url"),
        }
        for contract in contracts
        for doc in contract.get("documents") or []
    )

    ocid = str(cr.get("ocid") or "").strip()
    cat_raw = tender.get("mainProcurementCategory")
    pub_raw = period.get("startDate") or tender.get("datePublished")
    return SeaceProcessRecord(
        ocid=ocid,
        nomenclature=(tender.get("title") or "").strip() or None,
        description=" ".join((tender.get("description") or "").split()),
        entity_name=(buyer.get("name") or "").strip() or None,
        entity_ocds_id=(buyer.get("id") or "").strip() or None,
        entity_ruc=entity_ruc,
        method=(tender.get("procurementMethodDetails") or "").strip() or None,
        category=_CATEGORIES.get(cat_raw, cat_raw) if isinstance(cat_raw, str) else None,
        amount=_parse_float(value.get("amount")),
        currency=_normalize_currency(value.get("currency")),
        reserved_amount=bool(tender.get("hasTenderInformationProtectedByLaw")),
        published_date=_parse_iso_or_dmy_date(pub_raw),
        tenderers_count=tender.get("numberOfTenderers"),
        stage=stage,
        system=_SYSTEMS.get(source_id, source_id) if isinstance(source_id, str) else None,
        portal_url=f"{OCDS_PORTAL}/proceso/{ocid}",
        suppliers=tuple(suppliers),
        documents=tuple(docs),
        details={
            "awards_count": len(awards),
            "contracts_count": len(contracts),
            "updated": (cr.get("date") or "")[:10] or None,
        },
    )


def parse_ocds_search(json_bytes: bytes) -> tuple[int, int, list[SeaceProcessRecord]]:
    """Parsea una página de `/api/v1/search` OCDS -> `(total, num_pages, records)`."""
    try:
        data: dict[str, Any] = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise CivicHttpError("La respuesta OCDS no es JSON válido") from exc
    pag = data.get("pagination") or {}
    total = int(pag.get("total_results") or 0)
    num_pages = int(pag.get("num_pages") or 1)
    records = [
        parse_ocds_compiled_release(row.get("compiledRelease") or {})
        for row in (data.get("results") or [])
        if (row.get("compiledRelease") or {}).get("ocid")
    ]
    return total, num_pages, records


def parse_minor_list(json_bytes: bytes) -> tuple[int, list[SeaceMinorRecord]]:
    """Parsea una página del buscador ≤ 8 UIT (`contrataciones/buscador`)."""
    try:
        data: dict[str, Any] = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise CivicHttpError("La respuesta SEACE ≤ 8 UIT no es JSON válido") from exc
    total = int((data.get("pageable") or {}).get("totalElements") or 0)
    records: list[SeaceMinorRecord] = []
    for row in data.get("data") or []:
        cid = row.get("idContrato")
        if cid is None:
            continue
        records.append(
            SeaceMinorRecord(
                contract_id=int(cid),
                nomenclature=(row.get("desContratacion") or "").strip() or None,
                description=" ".join((row.get("desObjetoContrato") or "").split()),
                entity_name=(row.get("nomEntidad") or "").strip() or None,
                entity_seace_id=str(row.get("idEntidad") or "").strip() or None,
                area_usuaria=None,
                object_type=_OBJECTS_8UIT.get(
                    str(row.get("idObjetoContrato")), row.get("nomObjetoContrato")
                ),
                status=_STATES_8UIT.get(
                    str(row.get("idEstadoContrato")), row.get("nomEstadoContrato")
                ),
                outcome=None,
                invitation_type=None,
                published_date=_parse_iso_or_dmy_date(row.get("fecPublica")),
                portal_url=f"{SEACE_8UIT_PORTAL}/{int(cid)}",
            )
        )
    return total, records


def parse_minor_detail(
    json_bytes: bytes, files_payload: list[dict[str, Any]] | None = None
) -> SeaceMinorRecord:
    """Parsea `contrataciones/listar-completo` (con ítems y proveedor adjudicado)."""
    try:
        data: dict[str, Any] = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise CivicHttpError("El detalle ≤ 8 UIT no es JSON válido") from exc
    c = data.get("uitContratoCompletoProjection")
    if not isinstance(c, dict) or c.get("idContrato") is None:
        raise CivicHttpError("El detalle ≤ 8 UIT no contiene uitContratoCompletoProjection")

    items: list[SeaceMinorItem] = []
    for raw in data.get("uitContratoItemProjectionList") or []:
        desc = " ".join((raw.get("descripcionItem") or raw.get("nomCubso") or "").split())
        state_item = (raw.get("nomEstadoCotiza") or "").strip().capitalize() or None
        items.append(
            SeaceMinorItem(
                description=desc,
                classification=raw.get("nomCubso"),
                quantity=_parse_float(raw.get("cantidad")),
                unit=(raw.get("nomUnidadMedida") or "").strip().capitalize() or None,
                supplier_ruc=(str(raw.get("codRuc") or "").strip() or None),
                supplier_name=(raw.get("nomRazonSocial") or "").strip() or None,
                amount=_parse_float(raw.get("precioTotal")),
                currency=_normalize_currency(raw.get("nomMoneda")),
                status=state_item,
            )
        )

    status = _STATES_8UIT.get(str(c.get("idEstadoContrato")), c.get("nomEstadoContrato"))
    outcomes = {i.status for i in items if i.status}
    outcome = next(iter(outcomes)) if status == "Culminado" and len(outcomes) == 1 else None
    inv_raw = re.sub(r"^invitaci[oó]n\s+", "", str(c.get("nomTipoInvitacion") or ""), flags=re.I)

    docs = tuple(
        {
            "title": a.get("nombre"),
            "type": a.get("nombreTipoArchivo"),
            "format": str(a.get("descripcionExtension") or "").lstrip(".").lower(),
            "url": (
                f"{SEACE_8UIT_FILES}/archivos-publico/descargar-archivo-contrato/"
                f"{a.get('idContratoArchivo')}"
            ),
        }
        for a in (files_payload or [])
        if a.get("idContratoArchivo")
    )

    cid = int(c["idContrato"])
    return SeaceMinorRecord(
        contract_id=cid,
        nomenclature=(c.get("nroDescripcion") or "").strip() or None,
        description=" ".join((c.get("desObjetoContrato") or "").split()),
        entity_name=(c.get("nomEntidad") or "").strip() or None,
        entity_seace_id=str(c.get("idEntidad") or "").strip() or None,
        area_usuaria=(c.get("nomAreaUsuaria") or "").strip() or None,
        object_type=_OBJECTS_8UIT.get(str(c.get("idObjetoContrato")), c.get("nomObjetoContrato")),
        status=status,
        outcome=outcome,
        invitation_type=inv_raw.strip().capitalize() or None,
        published_date=_parse_iso_or_dmy_date(c.get("fecPublica")),
        portal_url=f"{SEACE_8UIT_PORTAL}/{cid}",
        items=tuple(items),
        documents=docs,
    )


def _xlsx_col_index(cell_ref: str) -> int:
    num = 0
    for ch in cell_ref:
        if not ch.isalpha():
            break
        num = num * 26 + ord(ch.upper()) - 64
    return num - 1


def iter_conosce_xlsx_rows(
    path: Path,
    *,
    period: str,
    entity_rucs: set[str] | None = None,
    contractor_rucs: set[str] | None = None,
) -> Iterator[ConosceOrderRecord]:
    """Recorre en streaming un Excel CONOSCE filtrando por RUC de entidad y/o contratista."""
    ent_filter = {r.strip().upper() for r in entity_rucs if r.strip()} if entity_rucs else None
    con_filter = (
        {r.strip().upper() for r in contractor_rucs if r.strip()} if contractor_rucs else None
    )

    with zipfile.ZipFile(path) as zf:
        parts = {info.filename: info.file_size for info in zf.infolist()}
        sheet_name = "xl/worksheets/sheet1.xml"
        if sheet_name not in parts:
            raise CivicHttpError(f"{path.name} no contiene {sheet_name}")
        if sum(parts.values()) > _MAX_UNCOMPRESSED_BYTES:
            raise CivicHttpError(f"{path.name} excede el límite seguro descomprimido")

        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in parts:
            with zf.open("xl/sharedStrings.xml") as stream:
                for _, elem in iterparse(stream):
                    if elem.tag == f"{_XLSX_NS}si":
                        shared_strings.append(
                            "".join(t.text or "" for t in elem.iter(f"{_XLSX_NS}t"))
                        )
                        elem.clear()

        col_map: dict[int, str] | None = None
        with zf.open(sheet_name) as stream:
            for _, elem in iterparse(stream):
                if elem.tag != f"{_XLSX_NS}row":
                    continue
                cells: dict[int, str] = {}
                for cell in elem:
                    if cell.tag != f"{_XLSX_NS}c":
                        continue
                    idx = _xlsx_col_index(cell.get("r", "A1"))
                    ctype = cell.get("t")
                    val_text = ""
                    if ctype == "inlineStr":
                        val_text = "".join(t.text or "" for t in cell.iter(f"{_XLSX_NS}t"))
                    else:
                        v_node = cell.find(f"{_XLSX_NS}v")
                        if v_node is not None and v_node.text is not None:
                            if ctype == "s":
                                s_idx = int(v_node.text)
                                val_text = (
                                    shared_strings[s_idx]
                                    if 0 <= s_idx < len(shared_strings)
                                    else ""
                                )
                            else:
                                val_text = v_node.text
                    cells[idx] = val_text.strip()
                elem.clear()

                if col_map is None:
                    col_map = {
                        idx: _CONOSCE_COLUMNS[val.upper()]
                        for idx, val in cells.items()
                        if val.upper() in _CONOSCE_COLUMNS
                    }
                    continue

                row = {name: cells.get(idx, "") for idx, name in col_map.items()}
                entity_ruc = row.get("entity_ruc", "").strip().upper()
                contractor_ruc = row.get("contractor_ruc", "").strip().upper()
                if ent_filter is not None and con_filter is not None:
                    if entity_ruc not in ent_filter and contractor_ruc not in con_filter:
                        continue
                elif (ent_filter is not None and entity_ruc not in ent_filter) or (
                    con_filter is not None and contractor_ruc not in con_filter
                ):
                    continue

                if not entity_ruc or not contractor_ruc:
                    continue

                yield ConosceOrderRecord(
                    period=period,
                    entity_ruc=entity_ruc,
                    entity_name=repair_entity_name(row.get("entity_name", "")),
                    entity_department=row.get("entity_department", "").strip() or None,
                    order_type=row.get("order_type", "").strip() or None,
                    order_number=row.get("order_number", "").strip() or None,
                    order_code=row.get("order_code", "").strip() or None,
                    description=repair_order_description(row.get("description", "")),
                    object_type=row.get("object_type", "").strip() or None,
                    status=row.get("status", "").strip() or None,
                    contracting_type=row.get("contracting_type", "").strip() or None,
                    amount=_parse_float(row.get("amount")),
                    currency=_normalize_currency(row.get("currency")),
                    contractor_ruc=contractor_ruc,
                    contractor_name=repair_entity_name(row.get("contractor_name", "")),
                    registered_at=_parse_iso_or_dmy_date(row.get("registered_at")),
                    issued_at=_parse_iso_or_dmy_date(row.get("issued_at")),
                    committed_at=_parse_iso_or_dmy_date(row.get("committed_at")),
                    notified_at=_parse_iso_or_dmy_date(row.get("notified_at")),
                )


def iter_conosce_sqlite_rows(
    sqlite_path: Path,
    *,
    entity_rucs: set[str] | None = None,
    contractor_rucs: set[str] | None = None,
    period_from: str = "",
    period_to: str = "",
) -> Iterator[ConosceOrderRecord]:
    """Importa órdenes filtradas desde un índice local `ordenes.sqlite` (solo lectura)."""
    resolved = Path(sqlite_path).resolve()
    if not resolved.is_file():
        raise CivicHttpError(f"No existe el archivo SQLite CONOSCE: {resolved}")

    where_clauses: list[str] = []
    params: list[Any] = []

    ent_list = sorted({r.strip().upper() for r in (entity_rucs or set()) if r.strip()})
    con_list = sorted({r.strip().upper() for r in (contractor_rucs or set()) if r.strip()})
    if ent_list and con_list:
        ent_ph = ",".join("?" for _ in ent_list)
        con_ph = ",".join("?" for _ in con_list)
        where_clauses.append(f"(e.ruc IN ({ent_ph}) OR c.ruc IN ({con_ph}))")
        params.extend(ent_list)
        params.extend(con_list)
    elif ent_list:
        ent_ph = ",".join("?" for _ in ent_list)
        where_clauses.append(f"e.ruc IN ({ent_ph})")
        params.extend(ent_list)
    elif con_list:
        con_ph = ",".join("?" for _ in con_list)
        where_clauses.append(f"c.ruc IN ({con_ph})")
        params.extend(con_list)

    if period_from:
        where_clauses.append("o.periodo >= ?")
        params.append(period_from)
    if period_to:
        where_clauses.append("o.periodo <= ?")
        params.append(period_to)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    sql = f"""
        SELECT o.periodo,
               e.ruc, e.nombre, e.departamento,
               t_tipo.valor, o.nro, o.orden, o.descripcion,
               t_obj.valor, t_est.valor, t_cont.valor,
               o.monto, t_mon.valor,
               c.ruc, c.nombre,
               o.registro, o.emision, o.compromiso, o.notificacion
        FROM ordenes o
        JOIN entidades e ON e.id = o.entidad
        JOIN contratistas c ON c.id = o.contratista
        LEFT JOIN textos t_tipo ON t_tipo.id = o.tipo
        LEFT JOIN textos t_obj ON t_obj.id = o.objeto
        LEFT JOIN textos t_est ON t_est.id = o.estado
        LEFT JOIN textos t_cont ON t_cont.id = o.contratacion
        LEFT JOIN textos t_mon ON t_mon.id = o.moneda
        {where_sql}
        ORDER BY o.emision, o.id
    """
    uri = f"file:{resolved.as_posix()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30.0)) as conn:
        cursor = conn.execute(sql, params)
        for row in cursor:
            yield ConosceOrderRecord(
                period=str(row[0] or ""),
                entity_ruc=str(row[1] or "").strip().upper(),
                entity_name=repair_entity_name(str(row[2] or "")),
                entity_department=str(row[3]).strip() if row[3] else None,
                order_type=str(row[4]).strip() if row[4] else None,
                order_number=str(row[5]).strip() if row[5] else None,
                order_code=str(row[6]).strip() if row[6] else None,
                description=repair_order_description(str(row[7] or "")),
                object_type=str(row[8]).strip() if row[8] else None,
                status=str(row[9]).strip() if row[9] else None,
                contracting_type=str(row[10]).strip() if row[10] else None,
                amount=_parse_float(row[11]),
                currency=_normalize_currency(str(row[12] or "PEN")),
                contractor_ruc=str(row[13] or "").strip().upper(),
                contractor_name=repair_entity_name(str(row[14] or "")),
                registered_at=_parse_iso_or_dmy_date(row[15]),
                issued_at=_parse_iso_or_dmy_date(row[16]),
                committed_at=_parse_iso_or_dmy_date(row[17]),
                notified_at=_parse_iso_or_dmy_date(row[18]),
            )


class SeaceAdapter:
    """Adaptador vivo y local para SEACE OCDS, ≤ 8 UIT y CONOSCE (implementa `SeaceClient`)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._conosce_base = CONOSCE_DEFAULT_BASE

    def fetch_ocds_processes(
        self,
        *,
        entity_ocds_id: str = "",
        year: int | None = None,
        query: str = "",
        max_pages: int = 10,
        fetch_details: bool = False,
    ) -> SeaceProcessBatch:
        processes: list[SeaceProcessRecord] = []
        captures: list[RawCaptureBlob] = []
        total_declared = 0

        for page in range(1, max_pages + 1):
            params: dict[str, str] = {"format": "json", "page": str(page), "paginateBy": "50"}
            if entity_ocds_id.strip():
                params["entity"] = entity_ocds_id.strip()
            if year is not None:
                params["year"] = str(year)
            if query.strip():
                params["search"] = f'"{query.strip()}"'

            status, _, body, cap = fetch_bytes(
                f"{OCDS_API}/search",
                params=params,
                accept="application/json",
                settings=self._settings,
            )
            if status != 200:
                raise CivicHttpError(f"SEACE OCDS respondió HTTP {status}", status_code=status)
            captures.append(
                RawCaptureBlob(
                    url=cap.requested_url or f"{OCDS_API}/search",
                    content=body,
                    capture=cap,
                    representation="JSON",
                )
            )
            total_declared, num_pages, page_rows = parse_ocds_search(body)
            for proc in page_rows:
                if fetch_details:
                    d_status, _, d_body, d_cap = fetch_bytes(
                        f"{OCDS_API}/process",
                        params={"format": "json", "ocid": proc.ocid},
                        accept="application/json",
                        settings=self._settings,
                    )
                    if d_status == 200:
                        captures.append(
                            RawCaptureBlob(
                                url=d_cap.requested_url or f"{OCDS_API}/process",
                                content=d_body,
                                capture=d_cap,
                                representation="JSON",
                            )
                        )
                        detail_json = json.loads(d_body.decode("utf-8", errors="replace"))
                        cr = (detail_json.get("result") or {}).get("compiledRelease")
                        if isinstance(cr, dict):
                            proc = parse_ocds_compiled_release(cr)
                processes.append(proc)
            if page >= num_pages or not page_rows:
                break

        return SeaceProcessBatch(
            total_declared=total_declared,
            processes=tuple(processes),
            captures=tuple(captures),
        )

    def fetch_minor_contracts(
        self,
        *,
        entity_seace_id: str = "",
        query: str = "",
        max_pages: int = 10,
        fetch_details: bool = False,
    ) -> SeaceMinorBatch:
        global _8UIT_COOLDOWN_UNTIL
        contracts: list[SeaceMinorRecord] = []
        captures: list[RawCaptureBlob] = []
        total_declared = 0

        for page in range(1, max_pages + 1):
            _throttle_8uit()
            params: dict[str, str] = {
                "anio": str(time.localtime().tm_year),
                "campo_orden": "1",
                "orden": "2",
                "page": str(page),
                "page_size": "50",
            }
            if entity_seace_id.strip():
                params["codigo_entidad"] = entity_seace_id.strip()
            if query.strip():
                params["palabra_clave"] = query.strip()

            url = f"{SEACE_8UIT_API}/contrataciones/buscador"
            status, _, body, cap = fetch_bytes(
                url,
                params=params,
                accept="application/json",
                referer=SEACE_8UIT_PORTAL,
                settings=self._settings,
            )
            if status == 403:
                _8UIT_COOLDOWN_UNTIL = time.monotonic() + _8UIT_COOLDOWN_SECONDS
                raise CivicHttpError(
                    "El SEACE ≤ 8 UIT devolvió HTTP 403; pausa de enfriamiento activada.",
                    status_code=403,
                )
            if status != 200:
                raise CivicHttpError(f"SEACE ≤ 8 UIT respondió HTTP {status}", status_code=status)
            captures.append(
                RawCaptureBlob(
                    url=cap.requested_url or url,
                    content=body,
                    capture=cap,
                    representation="JSON",
                )
            )
            total_declared, page_rows = parse_minor_list(body)
            for rec in page_rows:
                if fetch_details:
                    _throttle_8uit()
                    d_url = f"{SEACE_8UIT_API}/contrataciones/listar-completo"
                    d_status, _, d_body, d_cap = fetch_bytes(
                        d_url,
                        params={"id_contrato": str(rec.contract_id)},
                        accept="application/json",
                        referer=SEACE_8UIT_PORTAL,
                        settings=self._settings,
                    )
                    if d_status == 403:
                        _8UIT_COOLDOWN_UNTIL = time.monotonic() + _8UIT_COOLDOWN_SECONDS
                        raise CivicHttpError(
                            "El SEACE ≤ 8 UIT devolvió HTTP 403 en detalle.",
                            status_code=403,
                        )
                    if d_status == 200:
                        captures.append(
                            RawCaptureBlob(
                                url=d_cap.requested_url or d_url,
                                content=d_body,
                                capture=d_cap,
                                representation="JSON",
                            )
                        )
                        rec = parse_minor_detail(d_body)
                contracts.append(rec)
            if len(contracts) >= total_declared or not page_rows:
                break

        return SeaceMinorBatch(
            total_declared=total_declared,
            contracts=tuple(contracts),
            captures=tuple(captures),
        )

    def _discover_conosce_base(self) -> str | None:
        status, _, body, _ = fetch_bytes(
            CONOSCE_PORTAL_JS, accept="application/javascript", settings=self._settings
        )
        if status != 200:
            return None
        match = re.search(
            r'const BASEPATH = "(/[\w/.\-]{5,120})"',
            body.decode("utf-8", errors="replace"),
        )
        return match.group(1) if match else None

    def download_conosce_month(self, period: str, dest_dir: Path) -> Path:
        if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", period):
            raise CivicHttpError(f"Periodo CONOSCE inválido (esperado AAAA-MM): {period}")
        year = period[:4]
        month_name = _MONTH_NAMES[int(period[5:]) - 1]
        filename = f"ORDENESCOMPRA{month_name}{year}_0.xlsx"
        dest_path = dest_dir / filename
        if dest_path.is_file() and zipfile.is_zipfile(dest_path):
            return dest_path

        url = f"{CONOSCE_DOMAIN}{self._conosce_base}/ordenes/{year}/{filename}"
        status = download_file(url, dest_path, settings=self._settings)
        if status == 404:
            refreshed = self._discover_conosce_base()
            if refreshed and refreshed != self._conosce_base:
                self._conosce_base = refreshed
                url = f"{CONOSCE_DOMAIN}{self._conosce_base}/ordenes/{year}/{filename}"
                status = download_file(url, dest_path, settings=self._settings)
        if status != 200 or not zipfile.is_zipfile(dest_path):
            dest_path.unlink(missing_ok=True)
            raise CivicHttpError(
                f"No se pudo descargar el Excel CONOSCE de {period} (HTTP {status})",
                status_code=status,
            )
        return dest_path

    def iter_conosce_xlsx(
        self,
        path: Path,
        *,
        period: str,
        entity_rucs: set[str] | None = None,
        contractor_rucs: set[str] | None = None,
    ) -> Iterator[ConosceOrderRecord]:
        return iter_conosce_xlsx_rows(
            path,
            period=period,
            entity_rucs=entity_rucs,
            contractor_rucs=contractor_rucs,
        )

    def iter_conosce_sqlite(
        self,
        sqlite_path: Path,
        *,
        entity_rucs: set[str] | None = None,
        contractor_rucs: set[str] | None = None,
        period_from: str = "",
        period_to: str = "",
    ) -> Iterator[ConosceOrderRecord]:
        return iter_conosce_sqlite_rows(
            sqlite_path,
            entity_rucs=entity_rucs,
            contractor_rucs=contractor_rucs,
            period_from=period_from,
            period_to=period_to,
        )
