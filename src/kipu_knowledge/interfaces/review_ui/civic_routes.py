"""Rutas web de integridad cívica bajo `/review`: Señales, Contratistas y Casos (Fase 4)."""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from kipu_knowledge.application.civic_cases import (
    attach_file_or_note_to_case,
    attach_signal_to_case,
    build_case_ai_context_markdown,
    build_evidence_package_zip,
    create_case,
    export_case_package_to_dir,
    get_case_detail,
    list_cases,
    register_filing,
    update_case,
    update_filing,
)
from kipu_knowledge.application.civic_ingest import (
    CivicIngestError,
    contractor_dossier,
    list_watched_entities,
)
from kipu_knowledge.application.civic_signals import (
    get_signal_detail,
    list_entity_signals,
    run_entity_signals,
    update_signal_status,
)
from kipu_knowledge.config import get_settings
from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.contracts import ArtifactStore
from kipu_knowledge.interfaces.api.deps import get_db, get_store
from kipu_knowledge.interfaces.review_ui.rendering import render

civic_router = APIRouter(prefix="/review", tags=["review-ui-civic"])


def _parse_date(raw: str) -> date | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise HTTPException(422, f"Fecha inválida: {text}") from exc


# ---------------------------------------------------------------------------
# Señales
# ---------------------------------------------------------------------------


@civic_router.get("/signals", response_class=HTMLResponse)
def signals_page(
    request: Request,
    db: Session = Depends(get_db),
    entity: str = "",
    code: str = "",
    severity: str = "",
    status: str = "",
    contractor_ruc: str = "",
    msg: str = "",
    limit: int = Query(100, le=300),
) -> HTMLResponse:
    entities = list_watched_entities(db)
    selected = entity.strip().lower() or (entities[0]["slug"] if entities else "")
    signals = []
    if selected:
        try:
            signals = list_entity_signals(
                db,
                selected,
                signal_code=code or None,
                severity=severity or None,
                status=status or None,
                contractor_ruc=contractor_ruc or None,
                limit=limit,
            )
        except (CivicIngestError, ValueError):
            signals = []
    return render(
        "signals.html",
        request=request,
        nav="signals",
        entities=entities,
        selected_entity=selected,
        signals=signals,
        code=code,
        severity=severity,
        status=status,
        contractor_ruc=contractor_ruc,
        message=msg,
        signal_codes=[str(x) for x in e.SignalCode],
        severities=[str(x) for x in e.SignalSeverity],
        statuses=[str(x) for x in e.SignalStatus],
    )


@civic_router.post("/signals/run")
def signals_run_action(
    entity: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        summary = run_entity_signals(db, entity)
    except CivicIngestError as exc:
        raise HTTPException(404, str(exc)) from exc
    msg = quote(
        f"Motor ejecutado: {summary.total_detected} señales "
        f"({summary.created} nuevas, {summary.updated} actualizadas)."
    )
    return RedirectResponse(
        url=f"/review/signals?entity={quote(entity)}&msg={msg}", status_code=303
    )


@civic_router.get("/signals/{signal_id}", response_class=HTMLResponse)
def signal_detail_page(
    signal_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    detail = get_signal_detail(db, signal_id)
    if detail is None:
        raise HTTPException(404, "Señal no encontrada")
    cases = list_cases(db, limit=100)
    records = (detail.get("evidence") or {}).get("records") or []
    return render(
        "signal_detail.html",
        request=request,
        nav="signals",
        s=detail,
        records=records,
        cases=cases,
        statuses=[str(x) for x in e.SignalStatus],
    )


@civic_router.post("/signals/{signal_id}/status")
def signal_status_action(
    signal_id: str,
    status: str = Form(...),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        update_signal_status(db, signal_id, status)
    except (CivicIngestError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return RedirectResponse(url=f"/review/signals/{signal_id}", status_code=303)


@civic_router.post("/signals/{signal_id}/promote")
def signal_promote_action(
    signal_id: str,
    case_id: str = Form(""),
    title: str = Form(""),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    detail = get_signal_detail(db, signal_id)
    if detail is None:
        raise HTTPException(404, "Señal no encontrada")
    target_case_id = case_id.strip()
    if not target_case_id:
        entities = list_watched_entities(db)
        ent_slug = entities[0]["slug"] if entities else None
        created = create_case(
            db,
            title=title.strip() or detail["title"],
            entity_slug=ent_slug,
            hypothesis=detail["summary"],
            priority=detail["severity"],
        )
        target_case_id = created.id
    attach_signal_to_case(db, target_case_id, signal_id)
    return RedirectResponse(url=f"/review/cases/{target_case_id}", status_code=303)


# ---------------------------------------------------------------------------
# Contratistas
# ---------------------------------------------------------------------------


@civic_router.get("/contractors/{ruc}", response_class=HTMLResponse)
def contractor_detail_page(
    ruc: str,
    request: Request,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    dossier = contractor_dossier(db, ruc, limit=150)
    if dossier is None:
        raise HTTPException(404, f"Contratista no encontrado: {ruc}")
    entities = list_watched_entities(db)
    related_signals = []
    for ent in entities:
        related_signals.extend(list_entity_signals(db, ent["slug"], contractor_ruc=ruc, limit=30))
    return render(
        "contractor_detail.html",
        request=request,
        nav="persons",
        d=dossier,
        signals=related_signals,
    )


# ---------------------------------------------------------------------------
# Casos, evidencias, exportación y seguimiento de trámites
# ---------------------------------------------------------------------------


@civic_router.get("/cases", response_class=HTMLResponse)
def cases_list_page(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    return render(
        "cases.html",
        request=request,
        nav="cases",
        cases=list_cases(db, limit=100),
        entities=list_watched_entities(db),
    )


@civic_router.post("/cases")
def cases_create_action(
    title: str = Form(...),
    entity_slug: str = Form(""),
    priority: str = Form("MEDIUM"),
    hypothesis: str = Form(""),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        case = create_case(
            db,
            title=title,
            entity_slug=entity_slug or None,
            priority=priority,
            hypothesis=hypothesis,
        )
    except (CivicIngestError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return RedirectResponse(url=f"/review/cases/{case.id}", status_code=303)


@civic_router.get("/cases/{case_id}", response_class=HTMLResponse)
def case_detail_page(
    case_id: str,
    request: Request,
    db: Session = Depends(get_db),
    msg: str = "",
) -> HTMLResponse:
    detail = get_case_detail(db, case_id)
    if detail is None:
        raise HTTPException(404, "Caso no encontrado")
    return render(
        "case_detail.html",
        request=request,
        nav="cases",
        c=detail,
        message=msg,
        case_statuses=[str(x) for x in e.CaseStatus],
        priorities=[str(x) for x in e.SignalSeverity],
        filing_channels=[str(x) for x in e.FilingChannel],
        filing_statuses=[str(x) for x in e.FilingStatus],
    )


@civic_router.post("/cases/{case_id}/update")
def case_update_action(
    case_id: str,
    status: str = Form(...),
    priority: str = Form(...),
    hypothesis: str = Form(""),
    notes: str = Form(""),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        update_case(
            db,
            case_id,
            status=status,
            priority=priority,
            hypothesis=hypothesis,
            notes=notes,
        )
    except (CivicIngestError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return RedirectResponse(
        url=f"/review/cases/{case_id}?msg={quote('Expediente actualizado.')}", status_code=303
    )


@civic_router.post("/cases/{case_id}/evidence")
async def case_add_evidence_action(
    case_id: str,
    title: str = Form(...),
    summary: str = Form(""),
    event_date: str = Form(""),
    source_url: str = Form(""),
    file: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    store: ArtifactStore = Depends(get_store),
) -> RedirectResponse:
    content: bytes | None = None
    filename: str | None = None
    if file is not None and file.filename:
        content = await file.read()
        filename = file.filename
    try:
        attach_file_or_note_to_case(
            db,
            store,
            case_id,
            title=title,
            summary=summary,
            event_date=_parse_date(event_date),
            filename=filename,
            content=content,
            source_url=source_url or None,
        )
    except CivicIngestError as exc:
        raise HTTPException(422, str(exc)) from exc
    return RedirectResponse(
        url=f"/review/cases/{case_id}?msg={quote('Evidencia agregada al expediente.')}",
        status_code=303,
    )


@civic_router.post("/cases/{case_id}/filings")
def case_add_filing_action(
    case_id: str,
    channel: str = Form(...),
    recipient_entity: str = Form(...),
    subject: str = Form(...),
    tracking_code: str = Form(""),
    filed_date: str = Form(""),
    legal_deadline_days: str = Form(""),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    days = int(legal_deadline_days) if legal_deadline_days.strip().isdigit() else None
    try:
        register_filing(
            db,
            case_id,
            channel=channel,
            recipient_entity=recipient_entity,
            subject=subject,
            tracking_code=tracking_code or None,
            filed_date=_parse_date(filed_date),
            legal_deadline_days=days,
        )
    except (CivicIngestError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return RedirectResponse(
        url=f"/review/cases/{case_id}?msg={quote('Trámite registrado.')}", status_code=303
    )


@civic_router.post("/filings/{filing_id}/update")
def filing_update_action(
    filing_id: str,
    case_id: str = Form(...),
    status: str = Form(...),
    tracking_code: str = Form(""),
    response_summary: str = Form(""),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        update_filing(
            db,
            filing_id,
            status=status,
            tracking_code=tracking_code,
            response_summary=response_summary,
        )
    except (CivicIngestError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return RedirectResponse(
        url=f"/review/cases/{case_id}?msg={quote('Trámite actualizado.')}", status_code=303
    )


@civic_router.get("/cases/{case_id}/context.md")
def case_context_download(case_id: str, db: Session = Depends(get_db)) -> Response:
    detail = get_case_detail(db, case_id)
    if detail is None:
        raise HTTPException(404, "Caso no encontrado")
    md = build_case_ai_context_markdown(db, case_id)
    return Response(
        md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{detail["code"]}-contexto-ia.md"'},
    )


@civic_router.get("/cases/{case_id}/package.zip")
def case_package_download(
    case_id: str,
    db: Session = Depends(get_db),
    store: ArtifactStore = Depends(get_store),
) -> Response:
    try:
        zip_name, zip_bytes, _ = build_evidence_package_zip(db, store, case_id)
    except CivicIngestError as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(
        zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{zip_name}"'},
    )


@civic_router.post("/cases/{case_id}/export-drive")
def case_export_drive_action(
    case_id: str,
    db: Session = Depends(get_db),
    store: ArtifactStore = Depends(get_store),
) -> RedirectResponse:
    settings = get_settings()
    try:
        exported = export_case_package_to_dir(db, store, case_id, settings.cases_dir)
    except CivicIngestError as exc:
        raise HTTPException(404, str(exc)) from exc
    msg = quote(
        f"Paquete guardado en {exported.directory} ({exported.attachments_included} anexos)."
    )
    return RedirectResponse(url=f"/review/cases/{case_id}?msg={msg}", status_code=303)
