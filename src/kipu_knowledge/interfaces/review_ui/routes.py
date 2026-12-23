"""Rutas de la mesa de revisión (server-rendered, Jinja2 + htmx).

Permite: listar tareas, ver documento/evidencia/texto original vs normalizado,
aceptar/rechazar, vincular mención a entidad, crear entidad, separar fusión,
marcar fecha no expresada, resolver puesto, despachar identidades en lote,
consultar el expediente de una persona, la bitácora de ingestas y el historial.

Todo funciona sin JavaScript; htmx solo evita recargar la página entera donde
aporta (búsqueda de personas, despacho en lote). El contexto de la página de
tarea vive en `task_context.py`; el vocabulario, en `labels.py`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.adapters.resolution.resolver import SimpleEntityResolver
from kipu_knowledge.application.person_dossier import build_dossier, search_persons
from kipu_knowledge.application.review import ReviewError, ReviewService
from kipu_knowledge.domain import enums as e
from kipu_knowledge.domain.clock import civil_today
from kipu_knowledge.domain.contracts import ArtifactStore
from kipu_knowledge.interfaces.api.deps import get_db, get_store
from kipu_knowledge.interfaces.review_ui.rendering import is_htmx, render
from kipu_knowledge.interfaces.review_ui.task_context import (
    _ACTIONS_BY_TARGET,
    _applicable_actions,
    task_context,
)

__all__ = ["_applicable_actions", "router"]

router = APIRouter(prefix="/review", tags=["review-ui"])

PAGE_SIZE = 50


@dataclass(frozen=True)
class Page:
    """Una página de resultados y cómo enlazar las vecinas sin perder filtros."""

    number: int
    size: int
    total: int
    base_url: str
    params: tuple[tuple[str, str], ...] = ()

    @property
    def offset(self) -> int:
        return (self.number - 1) * self.size

    @property
    def last(self) -> int:
        return max(1, -(-self.total // self.size))

    @property
    def first_item(self) -> int:
        return 0 if self.total == 0 else self.offset + 1

    @property
    def last_item(self) -> int:
        return min(self.total, self.offset + self.size)

    def url(self, number: int) -> str:
        query = [(k, v) for k, v in self.params if v]
        if number > 1:
            query.append(("page", str(number)))
        return f"{self.base_url}?{urlencode(query)}" if query else self.base_url

    @property
    def prev_url(self) -> str | None:
        return self.url(self.number - 1) if self.number > 1 else None

    @property
    def next_url(self) -> str | None:
        return self.url(self.number + 1) if self.number < self.last else None


def _page(
    number: int, total: int, base_url: str, params: dict[str, str], size: int = PAGE_SIZE
) -> Page:
    last = max(1, -(-total // size))
    return Page(min(max(1, number), last), size, total, base_url, tuple(params.items()))


# ---------------------------------------------------------------------------
# Tareas
# ---------------------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
def task_list(
    request: Request,
    db: Session = Depends(get_db),
    status: str = "PENDING",
    task_type: str = "",
    page: int = Query(1, ge=1),
) -> HTMLResponse:
    by_status: dict[str, int] = {
        str(task_status): int(n)
        for task_status, n in db.execute(
            select(m.ReviewTask.status, func.count()).group_by(m.ReviewTask.status)
        ).all()
    }
    status_counts = {str(s): by_status.get(str(s), 0) for s in e.ReviewTaskStatus}

    filters: list[ColumnElement[bool]] = [m.ReviewTask.status == status]
    if task_type:
        filters.append(m.ReviewTask.task_type == task_type)
    type_counts = {
        str(t): int(n)
        for t, n in db.execute(
            select(m.ReviewTask.task_type, func.count())
            .where(m.ReviewTask.status == status)
            .group_by(m.ReviewTask.task_type)
        ).all()
    }
    total = db.execute(select(func.count()).select_from(m.ReviewTask).where(*filters)).scalar_one()
    pager = _page(page, total, "/review", {"status": status, "task_type": task_type})
    tasks = (
        db.execute(
            select(m.ReviewTask)
            .where(*filters)
            .order_by(m.ReviewTask.priority, m.ReviewTask.created_at)
            .limit(pager.size)
            .offset(pager.offset)
        )
        .scalars()
        .all()
    )
    return render(
        "tasks.html",
        request=request,
        nav="tasks",
        tasks=tasks,
        status=status,
        task_type=task_type,
        status_counts=status_counts,
        type_counts=type_counts,
        page=pager,
        decided=request.query_params.get("decided"),
    )


@router.get("/tasks/{task_id}", response_class=HTMLResponse)
def task_detail(request: Request, task_id: str, db: Session = Depends(get_db)) -> HTMLResponse:
    return render("task_detail.html", request=request, nav="tasks", **task_context(task_id, db))


@router.post("/tasks/{task_id}/decide")
def submit_decision(
    request: Request,
    task_id: str,
    db: Session = Depends(get_db),
    action: str = Form(...),
    reviewer: str = Form(""),
    entity_id: str = Form(""),
    entity_id_other: str = Form(""),
    organization_id: str = Form(""),
    preferred_name: str = Form(""),
    precedent_scope: str = Form("office"),
    legal_effect_from: str = Form(""),
    notes: str = Form(""),
) -> Response:
    task = db.get(m.ReviewTask, task_id)
    if task is None:
        raise HTTPException(404, "Tarea no encontrada")

    submitted = {
        "action": action,
        "reviewer": reviewer,
        "entity_id": entity_id,
        "entity_id_other": entity_id_other,
        "organization_id": organization_id,
        "preferred_name": preferred_name,
        "precedent_scope": precedent_scope,
        "legal_effect_from": legal_effect_from,
        "notes": notes,
    }

    def rejected(message: str) -> HTMLResponse:
        # 422 sigue siendo la respuesta correcta —el envío no se aceptó—, pero
        # devolviendo la página con el motivo a la vista y con lo que el revisor
        # escribió, en lugar de obligarle a volver atrás y reescribirlo todo.
        return render(
            "task_detail.html",
            request=request,
            nav="tasks",
            status_code=422,
            **task_context(task_id, db, error=message, submitted=submitted),
        )

    # El formulario ya solo ofrece las acciones aplicables; validarlas aquí evita
    # que un envío construido a mano llegue a un manejador que no le corresponde.
    allowed = {value for value, _ in _ACTIONS_BY_TARGET.get(task.target_type, [])}
    if action not in allowed:
        return rejected(
            f"La acción {action} no aplica a una tarea sobre {task.target_type} "
            f"(admitidas: {', '.join(sorted(allowed)) or 'ninguna'})"
        )

    payload: dict[str, Any] = {}
    if legal_effect_from.strip():
        payload["legal_effect_from"] = legal_effect_from.strip()
    # El identificador escrito a mano gana sobre la ficha marcada en la lista: si
    # el revisor se tomó el trabajo de escribirlo es porque la correcta no estaba.
    chosen_entity = entity_id_other.strip() or entity_id
    if chosen_entity:
        payload["entity_id"] = chosen_entity
    if organization_id:
        payload["organization_id"] = organization_id
    if preferred_name:
        payload["preferred_name"] = preferred_name
    # Un solo control para las tres posturas posibles sobre el precedente: atarlo
    # al cargo declarado, declararlo alias de la grafía, o no sentar ninguno.
    if precedent_scope == "none":
        payload["create_precedent"] = False
    elif precedent_scope:
        payload["scope"] = precedent_scope
    # La decisión se intenta dentro de un savepoint: `decide` inserta el
    # ReviewDecision antes de ejecutar el manejador, así que un rechazo a mitad
    # dejaría registrada una decisión que nunca se aplicó. Se deshace solo el
    # intento, no lo que la sesión tuviera pendiente por otras razones.
    savepoint = db.begin_nested()
    try:
        ReviewService(db).decide(
            task_id,
            e.DecisionAction(action),
            reviewer=reviewer or None,
            payload=payload or None,
            notes=notes or None,
        )
    except (ReviewError, ValueError) as exc:
        savepoint.rollback()
        return rejected(str(exc))
    # Post/Redirect/Get: volver a la cola, con constancia de lo que se decidió.
    return RedirectResponse(url=f"/review?{urlencode({'decided': task_id})}", status_code=303)


# ---------------------------------------------------------------------------
# Despacho en lote de identidades
# ---------------------------------------------------------------------------


def _dispatch_rows(db: Session) -> tuple[list[dict[str, Any]], int]:
    """Tareas de resolución de identidad despachables en lote.

    Solo entran las menciones con exactamente UNA ficha candidata por nombre:
    el lote acelera la confirmación humana, no la reemplaza (regla 13) — cada
    fila marcada es una decisión LINK_ENTITY del revisor, con su firma y su
    precedente. Las de candidatos múltiples siguen en la revisión una a una,
    donde está el contexto completo. Devuelve (filas, cuántas quedaron fuera
    por tener más de un candidato).
    """
    tasks = (
        db.execute(
            select(m.ReviewTask)
            .where(
                m.ReviewTask.task_type == e.ReviewTaskType.ENTITY_RESOLUTION,
                m.ReviewTask.status == e.ReviewTaskStatus.PENDING,
            )
            .order_by(m.ReviewTask.created_at)
        )
        .scalars()
        .all()
    )
    resolver = SimpleEntityResolver(db)
    rows: list[dict[str, Any]] = []
    multi = 0
    for task in tasks:
        mention = db.get(m.PersonMention, task.target_id)
        if mention is None:
            continue
        proposals = resolver.propose_matches(mention.text_normalized, {"kind": "person"})
        if len(proposals) != 1:
            multi += 1
            continue
        person = db.get(m.Person, proposals[0].entity_id)
        if person is None or person.merged_into_person_id is not None:
            multi += 1
            continue
        doc = db.get(m.LegalDocument, mention.legal_document_id)
        item = db.get(m.PublicationItem, doc.publication_item_id) if doc is not None else None
        # El cargo vigente conocido de la ficha: es el contexto mínimo con que
        # el revisor juzga si la mención habla de la misma persona.
        last = (
            db.execute(
                select(m.RoleAssignment)
                .where(
                    m.RoleAssignment.person_id == person.id,
                    m.RoleAssignment.superseded_at.is_(None),
                )
                .order_by(m.RoleAssignment.recorded_at.desc())
            )
            .scalars()
            .first()
        )
        known_role = last.position_label_raw if last is not None else None
        if known_role is None and last is not None and last.position_id is not None:
            position = db.get(m.Position, last.position_id)
            known_role = position.preferred_label if position is not None else None
        rows.append(
            {
                "task": task,
                "mention": mention,
                "person": person,
                "known_role": known_role,
                "document_number": doc.number_raw if doc is not None else None,
                "publication_code": item.publication_code if item is not None else None,
            }
        )
    return rows, multi


def _render_dispatch(
    request: Request,
    db: Session,
    *,
    message: str | None = None,
    error: str | None = None,
    reviewer: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    rows, multi = _dispatch_rows(db)
    return render(
        "partials/dispatch_region.html" if is_htmx(request) else "dispatch.html",
        request=request,
        nav="dispatch",
        status_code=status_code,
        rows=rows,
        multi_candidate_count=multi,
        message=message,
        error=error,
        reviewer=reviewer,
    )


@router.get("/dispatch", response_class=HTMLResponse)
def dispatch_view(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    return _render_dispatch(request, db)


@router.post("/dispatch")
def dispatch_submit(
    request: Request,
    db: Session = Depends(get_db),
    reviewer: str = Form(""),
    task_id: list[str] = Form([]),
) -> Response:
    if not reviewer.strip():
        return _render_dispatch(
            request,
            db,
            error="Indica quién revisa: cada vinculación queda firmada.",
            status_code=422,
        )
    if not task_id:
        return _render_dispatch(
            request, db, error="No se marcó ninguna fila.", reviewer=reviewer, status_code=422
        )

    resolver = SimpleEntityResolver(db)
    service = ReviewService(db)
    linked = 0
    already = 0
    failed: list[str] = []
    for tid in task_id:
        task = db.get(m.ReviewTask, tid)
        if (
            task is None
            or task.task_type != e.ReviewTaskType.ENTITY_RESOLUTION
            or task.status != e.ReviewTaskStatus.PENDING
        ):
            # El precedente sembrado por una fila anterior del propio lote pudo
            # resolverla ya: no es un fallo, es el lote trabajando en cadena.
            already += 1
            continue
        mention = db.get(m.PersonMention, task.target_id)
        proposals = (
            resolver.propose_matches(mention.text_normalized, {"kind": "person"})
            if mention is not None
            else []
        )
        if len(proposals) != 1:
            failed.append(tid)
            continue
        savepoint = db.begin_nested()
        try:
            service.decide(
                task.id,
                e.DecisionAction.LINK_ENTITY,
                reviewer=reviewer.strip(),
                payload={"entity_id": proposals[0].entity_id},
                notes="despacho en lote: coincidencia única de nombre confirmada por el revisor",
            )
        except (ReviewError, ValueError) as exc:
            savepoint.rollback()
            failed.append(f"{tid}: {exc}")
            continue
        linked += 1
    parts = [f"{linked} mención(es) vinculada(s)"]
    if already:
        parts.append(f"{already} ya estaban resueltas (precedentes del propio lote)")
    if failed:
        parts.append(f"{len(failed)} no despachadas: {'; '.join(failed[:5])}")
    return _render_dispatch(request, db, message="; ".join(parts), reviewer=reviewer)


# ---------------------------------------------------------------------------
# Bitácora de ingestas
# ---------------------------------------------------------------------------


@router.get("/crawls", response_class=HTMLResponse)
def crawl_runs(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    """Bitácora operativa de las recolecciones diarias.

    La página se apoya exclusivamente en ``crawl_run``/``crawl_item``: muestra
    lo que la aplicación alcanzó a registrar y no pretende inferir el historial
    del Programador de tareas de Windows.
    """
    runs = (
        db.execute(select(m.CrawlRun).order_by(m.CrawlRun.started_at.desc()).limit(50))
        .scalars()
        .all()
    )
    items_by_run: dict[str, list[m.CrawlItem]] = {run.id: [] for run in runs}
    if runs:
        for item in db.execute(
            select(m.CrawlItem)
            .where(m.CrawlItem.crawl_run_id.in_(list(items_by_run)))
            .order_by(m.CrawlItem.publication_code)
        ).scalars():
            items_by_run[item.crawl_run_id].append(item)
    rows: list[dict[str, Any]] = []
    for run in runs:
        items = items_by_run[run.id]
        counts: dict[str, int] = {}
        for item in items:
            counts[item.status.value] = counts.get(item.status.value, 0) + 1
        empty_relevant = sum(
            item.relevance == e.Relevance.RELEVANT and item.events_extracted == 0 for item in items
        )
        rows.append(
            {
                "run": run,
                "items": items,
                "counts": counts,
                "total": len(items),
                "pending": counts.get("RETRY_PENDING", 0) + counts.get("INGESTED_PDF_PENDING", 0),
                "empty_relevant": empty_relevant,
            }
        )
    return render("crawls.html", request=request, nav="crawls", rows=rows)


# ---------------------------------------------------------------------------
# Capturas crudas (regla 6)
# ---------------------------------------------------------------------------


@router.get("/artifacts/{version_id}/raw")
def artifact_raw(
    version_id: str,
    request: Request,
    db: Session = Depends(get_db),
    store: ArtifactStore = Depends(get_store),
) -> Response:
    """Sirve los bytes capturados de una versión de artefacto, sin transformar.

    Solo existe bajo /review (herramienta interna): las capturas crudas pueden
    contener datos personales (p. ej. DNI) que el API público y la proyección
    RDF excluyen deliberadamente. La respuesta HTML viaja con CSP `sandbox`
    porque es contenido de terceros: nunca debe ejecutar scripts ni cargar
    recursos remotos dentro del origin de la aplicación.
    """
    version = db.get(m.ArtifactVersion, version_id)
    if version is None:
        raise HTTPException(404, "Versión de artefacto no encontrada")

    etag = f'"{version.sha256}"'
    headers = {
        # El CAS es inmutable: el mismo id sirve los mismos bytes para siempre.
        "ETag": etag,
        "Cache-Control": "private, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)

    if not store.exists_by_hash(version.sha256):
        raise HTTPException(404, f"Bytes no disponibles en el CAS ({version.object_key})")
    content = store.get(version.object_key)
    if hashlib.sha256(content).hexdigest() != version.sha256:
        raise HTTPException(500, "Los bytes del CAS no coinciden con el sha256 registrado")

    artifact = db.get(m.Artifact, version.artifact_id)
    media_type = "application/octet-stream"
    if artifact is not None and artifact.media_type:
        media_type = artifact.media_type
    if media_type.split(";")[0].strip().lower() == "text/html":
        headers["Content-Security-Policy"] = (
            "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
        )
    return Response(content, media_type=media_type, headers=headers)


# ---------------------------------------------------------------------------
# Historial de decisiones
# ---------------------------------------------------------------------------


@router.get("/history", response_class=HTMLResponse)
def decision_history(
    request: Request,
    db: Session = Depends(get_db),
    reviewer: str = "",
    action: str = "",
    page: int = Query(1, ge=1),
) -> HTMLResponse:
    filters: list[ColumnElement[bool]] = []
    if reviewer.strip():
        filters.append(m.ReviewDecision.reviewer.ilike(f"%{reviewer.strip()}%"))
    if action:
        filters.append(m.ReviewDecision.action == action)
    total = db.execute(
        select(func.count()).select_from(m.ReviewDecision).where(*filters)
    ).scalar_one()
    pager = _page(page, total, "/review/history", {"reviewer": reviewer, "action": action})
    rows = db.execute(
        select(m.ReviewDecision, m.ReviewTask)
        .join(m.ReviewTask, m.ReviewTask.id == m.ReviewDecision.review_task_id)
        .where(*filters)
        .order_by(m.ReviewDecision.decided_at.desc())
        .limit(pager.size)
        .offset(pager.offset)
    ).all()
    return render(
        "history.html",
        request=request,
        nav="history",
        rows=rows,
        reviewer=reviewer,
        action=action,
        actions=list(e.DecisionAction),
        page=pager,
    )


# ---------------------------------------------------------------------------
# Expediente de una persona
# ---------------------------------------------------------------------------
#
# Vive bajo /review y no en el API público por la regla 6: aquí se cita
# evidencia literal y se enlaza la captura original, que puede contener
# documentos de identidad. Lo que esta superficie muestra no sale de /review.


@router.get("/persons", response_class=HTMLResponse)
def person_search(request: Request, db: Session = Depends(get_db), q: str = "") -> HTMLResponse:
    """Busca por nombre o RUC en El Peruano, directorio gob.pe y contratistas SEACE.

    Que un resultado aparezca no afirma que sea la misma persona entre fuentes;
    cada fuente se presenta separada (Regla 1).
    """
    from kipu_knowledge.application.civic_cases import search_civic_actors

    hits = search_persons(db, q) if q.strip() else []
    civic = search_civic_actors(db, q) if q.strip() else {"officials": [], "contractors": []}
    template = "partials/person_results.html" if is_htmx(request) else "persons.html"
    return render(
        template,
        request=request,
        nav="persons",
        query=q,
        hits=hits,
        officials=civic["officials"],
        contractors=civic["contractors"],
    )


@router.get("/persons/{person_id}", response_class=HTMLResponse)
def person_dossier(request: Request, person_id: str, db: Session = Depends(get_db)) -> HTMLResponse:
    dossier = build_dossier(db, person_id)
    if dossier is None:
        raise HTTPException(404, "Persona no encontrada")
    return render(
        "person_detail.html", request=request, nav="persons", d=dossier, today=civil_today()
    )
