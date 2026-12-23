"""CLI `kipu` (Typer). Comandos portables Windows/POSIX."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from kipu_knowledge.adapters.db.session import session_scope
from kipu_knowledge.bootstrap import build_source_adapter, build_store
from kipu_knowledge.logging_config import configure_logging

if TYPE_CHECKING:
    from kipu_knowledge.application.capture import CaptureOutcome
    from kipu_knowledge.application.daily_ingest import DailyRunResult, ItemResult
    from kipu_knowledge.application.ingest import IngestOutcome

app = typer.Typer(
    name="kipu",
    help="Kipu Knowledge: captura, extracción y consulta verificable de normas publicadas.",
    no_args_is_help=True,
)


@app.callback()
def _main() -> None:
    # Sin docstring: Typer la usaría como ayuda en vez del `help` de la app.
    configure_logging()


def _fixtures_dir() -> Path:
    for base in (Path.cwd(), Path(__file__).resolve().parents[4]):
        candidate = base / "fixtures"
        if candidate.exists():
            return candidate
    raise typer.BadParameter("No se encontró el directorio fixtures/")


def _print_outcome(outcome: IngestOutcome) -> None:
    typer.echo(
        f"publicación={outcome.publication_item_id} documento={outcome.legal_document_id} "
        f"nuevo={outcome.created}"
    )
    typer.echo(
        f"eventos={len(outcome.event_ids)} asignaciones={len(outcome.assignment_ids)} "
        f"tareas_revisión={len(outcome.review_task_ids)}"
    )
    for warning in outcome.warnings:
        typer.secho(f"aviso: {warning}", fg=typer.colors.YELLOW)


def _print_item(item: ItemResult) -> None:
    from kipu_knowledge.domain.enums import CrawlItemStatus

    color = {
        CrawlItemStatus.INGESTED: typer.colors.GREEN,
        CrawlItemStatus.ALREADY_PRESENT: typer.colors.BLUE,
        CrawlItemStatus.SKIPPED_NOT_RELEVANT: typer.colors.WHITE,
        CrawlItemStatus.DISCOVERED: typer.colors.CYAN,
        CrawlItemStatus.INGESTED_PDF_PENDING: typer.colors.YELLOW,
        CrawlItemStatus.RETRY_PENDING: typer.colors.YELLOW,
        CrawlItemStatus.FAILED: typer.colors.RED,
    }.get(item.status, typer.colors.WHITE)
    typer.secho(f"[{item.status}] {item.publication_code} — {item.detail}", fg=color)


def _print_daily(result: DailyRunResult) -> None:
    typer.echo(
        f"corrida={result.crawl_run_id or '(dry-run)'} fecha={result.publication_date} "
        f"edición={result.issue_code} páginas_índice={result.listing_pages} "
        f"declarados={result.total_declared}"
    )
    for item in result.items:
        _print_item(item)
    tally = " ".join(f"{k}={v}" for k, v in sorted(result.counts().items()))
    typer.echo(f"estado={result.status} {tally}")
    empty = result.relevant_but_empty
    if empty:
        # Ni error ni éxito: el documento está capturado y su texto íntegro, pero
        # el extractor no reconoció el acto. Es un hueco de cobertura y se dice.
        typer.secho(
            f"{len(empty)} dispositivo(s) que el filtro llamó de personal no produjeron "
            f"ningún evento (hueco del extractor, no fallo de captura): "
            + ", ".join(item.publication_code for item in empty),
            fg=typer.colors.YELLOW,
        )
    if result.error_summary:
        typer.secho(f"corrida fallida: {result.error_summary}", fg=typer.colors.RED)


@app.command("ingest-device")
def ingest_device(url: str) -> None:
    """Ingiere un dispositivo desde su URL (requiere LIVE_SOURCE_ENABLED=true)."""
    from kipu_knowledge.application.ingest import IngestService

    with session_scope() as session:
        service = IngestService(session, build_store())
        _print_outcome(service.ingest_url(url))


@app.command("ingest-file")
def ingest_file(
    path: Path,
    publication_code: str = typer.Option(None, help="Código si el nombre del archivo no lo es"),
) -> None:
    """Ingiere un HTML local previamente capturado."""
    from kipu_knowledge.application.ingest import IngestService

    with session_scope() as session:
        service = IngestService(session, build_store())
        _print_outcome(service.ingest_file(path, publication_code))


@app.command("ingest-fixture")
def ingest_fixture(fixture_name: str) -> None:
    """Ingiere un fixture del repositorio (p.ej. 2540861-1)."""
    from kipu_knowledge.application.ingest import IngestService

    with session_scope() as session:
        service = IngestService(session, build_store())
        _print_outcome(service.ingest_fixture(fixture_name, _fixtures_dir()))


@app.command("reprocess")
def reprocess(publication_code: str = typer.Option(..., "--publication-code")) -> None:
    """Re-extrae una publicación ya capturada (supersede las afirmaciones previas)."""
    from kipu_knowledge.application.ingest import IngestService

    with session_scope() as session:
        service = IngestService(session, build_store())
        _print_outcome(service.reprocess(publication_code))


@app.command("sync-org-catalog")
def sync_org_catalog_cmd(dry_run: bool = typer.Option(False, "--dry-run")) -> None:
    """Sincroniza las fichas de organización con el catálogo curado.

    Tres pasadas declarativas (application/org_catalog_sync.py): enriquecer
    sigla y tipo, fusionar las grafías que el catálogo declara de la misma
    entidad, y tender la cadena de sucesión entre las fichas de los nombres de
    una misma cartera (MIDAGRI → MINAGRI → Ministerio de Agricultura). Es
    idempotente y cada cambio se imprime, que es su auditoría.
    """
    from kipu_knowledge.application.org_catalog_sync import sync_org_catalog

    with session_scope() as session:
        report = sync_org_catalog(session, dry_run=dry_run)
    for line in report.enriched:
        typer.echo(line)
    for line in report.merged:
        typer.echo(f"fusión declarada: {line}")
    for line in report.succession:
        typer.echo(f"sucesión: {line}")
    typer.echo(
        f"{'(dry-run) ' if dry_run else ''}organizaciones actualizadas={len(report.enriched)} "
        f"fusionadas={len(report.merged)} eslabones de sucesión={len(report.succession)}"
    )


@app.command("validate")
def validate(publication_code: str = typer.Option(..., "--publication-code")) -> None:
    """Valida la proyección RDF de una publicación con SHACL."""
    from kipu_knowledge.application.export import validate_publication

    with session_scope() as session:
        report = validate_publication(session, publication_code)
    if report.conforms:
        typer.secho(f"SHACL OK: {publication_code} conforma", fg=typer.colors.GREEN)
    else:
        typer.secho(f"SHACL FALLA: {publication_code}", fg=typer.colors.RED)
        typer.echo(report.report_text)
        raise typer.Exit(code=1)


@app.command("export-rdf")
def export_rdf(
    publication_code: str = typer.Option(..., "--publication-code"),
    out: Path = typer.Option(Path("var/exports"), help="Directorio de salida"),
) -> None:
    """Exporta TTL y JSON-LD de una publicación."""
    from kipu_knowledge.application.export import export_document_jsonld, export_document_rdf

    with session_scope() as session:
        ttl_path = out / f"{publication_code}.ttl"
        jsonld_path = out / f"{publication_code}.jsonld"
        export_document_rdf(session, publication_code, ttl_path)
        export_document_jsonld(session, publication_code, jsonld_path)
    typer.echo(f"escrito: {ttl_path}")
    typer.echo(f"escrito: {jsonld_path}")


@app.command("rebuild-projections")
def rebuild_projections(
    out: Path = typer.Option(Path("var/exports"), help="Directorio de salida"),
) -> None:
    """Regenera todas las exportaciones RDF/JSON-LD y el dataset TriG completo."""
    from kipu_knowledge.application.export import rebuild_projections as _rebuild

    with session_scope() as session:
        written = _rebuild(session, out)
    for path in written:
        typer.echo(f"escrito: {path}")


@app.command("discover")
def discover(
    for_date: str = typer.Option(..., "--date", help="YYYY-MM-DD"),
    series: str = typer.Option("NL", "--series", help="Serie del diario (NL = Normas Legales)"),
) -> None:
    """Lista los dispositivos que la fuente publicó en una fecha (no ingiere nada)."""
    from kipu_knowledge.domain.enums import Relevance
    from kipu_knowledge.domain.relevance import classify_summary

    entries = build_source_adapter().discover_entries(date.fromisoformat(for_date), series)
    for entry in entries:
        verdict = classify_summary(entry.summary_raw)
        color = {
            Relevance.RELEVANT: typer.colors.GREEN,
            Relevance.UNDECIDED: typer.colors.YELLOW,
            Relevance.NOT_RELEVANT: typer.colors.WHITE,
        }[verdict.relevance]
        typer.secho(
            f"[{verdict.relevance}] {entry.reference.publication_code} "
            f"{entry.issuer_raw or '?'} — {entry.summary_raw or '(sin sumilla)'}",
            fg=color,
        )
    typer.echo(f"total: {len(entries)} dispositivos en {for_date} ({series})")


@app.command("ingest-date")
def ingest_date(
    for_date: str = typer.Option(..., "--date", help="YYYY-MM-DD"),
    series: str = typer.Option("NL", "--series"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Descubre y clasifica sin escribir nada"),
    limit: int = typer.Option(None, "--limit", help="Tope de dispositivos a ingerir en la corrida"),
    include_not_relevant: bool = typer.Option(
        False, "--include-not-relevant", help="Ingiere también lo que el filtro descarta"
    ),
    no_pdf: bool = typer.Option(False, "--no-pdf", help="No respalda el PDF de cada dispositivo"),
) -> None:
    """Descubre el índice de una fecha e ingiere los actos de personal que trae."""
    from kipu_knowledge.application.daily_ingest import DailyIngestService

    with session_scope() as session:
        service = DailyIngestService(session, build_store())
        result = service.run(
            date.fromisoformat(for_date),
            series,
            dry_run=dry_run,
            limit=limit,
            include_not_relevant=include_not_relevant,
            capture_pdf=not no_pdf,
        )
    _print_daily(result)
    if result.error_summary:
        raise typer.Exit(code=1)


@app.command("retry-pending")
def retry_pending(
    limit: int = typer.Option(None, "--limit"),
    no_pdf: bool = typer.Option(False, "--no-pdf"),
    include_failed: bool = typer.Option(
        False,
        "--include-failed",
        help="Reintenta también lo FAILED (tras corregir el parser); reevalúa la "
        "relevancia con las reglas vigentes antes de pedir nada",
    ),
) -> None:
    """Reintenta los dispositivos que quedaron con un fallo transitorio.

    Va aparte de la corrida diaria a propósito: un 404 pasajero se reintenta
    cuando alguien lo decide, no en el acto contra el mismo servidor.
    """
    from kipu_knowledge.application.daily_ingest import DailyIngestService

    with session_scope() as session:
        service = DailyIngestService(session, build_store())
        results = service.retry_pending(
            limit=limit, capture_pdf=not no_pdf, include_failed=include_failed
        )
    if not results:
        typer.echo("No hay dispositivos pendientes de reintento.")
        return
    for item in results:
        _print_item(item)


@app.command("backfill-crawl-outcomes")
def backfill_crawl_outcomes(
    dry_run: bool = typer.Option(False, "--dry-run", help="Solo evalúa; no modifica nada"),
) -> None:
    """Cuenta los eventos extraídos en las filas de bitácora anteriores a esa columna.

    Determinista y sin red: la cuenta sale de los `personnel_event` ya
    persistidos. Sirve para poder consultar qué dispositivos relevantes no
    produjeron ningún evento.
    """
    from kipu_knowledge.application.daily_ingest import backfill_event_counts

    with session_scope() as session:
        results = backfill_event_counts(session, dry_run=dry_run)
    if not results:
        typer.echo("No hay filas de bitácora sin cuenta de eventos.")
        return
    for row in results:
        color = typer.colors.YELLOW if row.events_extracted == 0 else typer.colors.GREEN
        typer.secho(f"{row.publication_code}: eventos={row.events_extracted}", fg=color)
    typer.echo(f"actualizadas: {len(results)}" + (" (dry-run)" if dry_run else ""))


@app.command("backfill-issue-links")
def backfill_issue_links_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Solo evalúa; no modifica nada"),
) -> None:
    """Ata a su edición las publicaciones ingeridas antes del recolector diario.

    Usa la fecha de publicación que declara cada captura; no crea ediciones ni
    toca la red.
    """
    from kipu_knowledge.application.daily_ingest import backfill_issue_links

    with session_scope() as session:
        results = backfill_issue_links(session, dry_run=dry_run)
    if not results:
        typer.echo("Todas las publicaciones del diario oficial ya tienen edición.")
        return
    for row in results:
        color = typer.colors.GREEN if row.issue_code else typer.colors.YELLOW
        typer.secho(
            f"{row.publication_code} -> {row.issue_code or 'sin edición'} — {row.detail}", fg=color
        )


@app.command("crawl-report")
def crawl_report(
    for_date: str = typer.Option(None, "--date", help="YYYY-MM-DD; por defecto, la última corrida"),
) -> None:
    """Qué se vio y qué se hizo en una corrida de descubrimiento."""
    from sqlalchemy import select

    from kipu_knowledge.adapters.db import models as m

    with session_scope() as session:
        query = select(m.CrawlRun).order_by(m.CrawlRun.started_at.desc())
        runs = session.execute(query).scalars().all()
        if for_date:
            runs = [r for r in runs if (r.parameters or {}).get("publication_date") == for_date]
        if not runs:
            typer.echo("No hay corridas registradas para ese criterio.")
            return
        run = runs[0]
        params = run.parameters or {}
        typer.echo(
            f"corrida {run.id} fecha={params.get('publication_date')} "
            f"serie={params.get('series')} estado={run.status}"
        )
        rows = (
            session.execute(
                select(m.CrawlItem)
                .where(m.CrawlItem.crawl_run_id == run.id)
                .order_by(m.CrawlItem.publication_code)
            )
            .scalars()
            .all()
        )
        from kipu_knowledge.domain.enums import Relevance

        tally: dict[str, int] = {}
        empty: list[str] = []
        for row in rows:
            tally[str(row.status)] = tally.get(str(row.status), 0) + 1
            typer.echo(
                f"  [{row.status}] [{row.relevance}] {row.publication_code} — "
                f"{(row.summary_raw or '')[:80]}"
            )
            if row.outcome_detail:
                typer.echo(f"      {row.outcome_detail}")
            if row.last_error:
                typer.secho(f"      error: {row.last_error}", fg=typer.colors.RED)
            if row.relevance is Relevance.RELEVANT and row.events_extracted == 0:
                empty.append(row.publication_code)
        typer.echo(f"total={len(rows)} " + " ".join(f"{k}={v}" for k, v in sorted(tally.items())))
        if empty:
            # `events_extracted` es lo que sacó AQUELLA corrida y se queda como
            # está: la bitácora es un registro histórico, no un estado. Lo que
            # importa hoy es si el documento sigue sin eventos, y eso se cuenta
            # de los datos vivos. Repetir la cifra vieja como si fuera actual
            # haría parecer sin arreglar lo que ya se arregló re-extrayendo.
            still_empty = sorted(
                set(empty)
                & set(
                    session.execute(
                        select(m.PublicationItem.publication_code)
                        .join(
                            m.LegalDocument,
                            m.LegalDocument.publication_item_id == m.PublicationItem.id,
                        )
                        .where(
                            m.PublicationItem.publication_code.in_(empty),
                            ~select(m.PersonnelEvent.id)
                            .where(m.PersonnelEvent.legal_document_id == m.LegalDocument.id)
                            .exists(),
                        )
                    ).scalars()
                )
            )
            typer.secho(
                f"la corrida no extrajo eventos de {len(empty)} relevantes: " + ", ".join(empty),
                fg=typer.colors.YELLOW,
            )
            if still_empty:
                typer.secho(
                    f"y hoy siguen sin ningún evento ({len(still_empty)}): "
                    + ", ".join(still_empty),
                    fg=typer.colors.RED,
                )
            else:
                typer.secho(
                    "todos tienen eventos hoy (re-extraídos con un extractor posterior)",
                    fg=typer.colors.GREEN,
                )

        # El mismo vacío, visto desde las personas: fichas que algún documento
        # nombra y de las que no se proyectó ni un puesto, ni una firma, ni una
        # participación. Se cuenta sobre los datos vivos del corpus entero.
        from kipu_knowledge.application.person_dossier import persons_without_projected_facts

        silent_persons = persons_without_projected_facts(session)
        if silent_persons:
            typer.secho(
                f"personas mencionadas sin ningún hecho proyectado ({len(silent_persons)}): "
                + ", ".join(p["preferred_name"] for p in silent_persons),
                fg=typer.colors.YELLOW,
            )
        else:
            typer.secho(
                "toda persona mencionada tiene al menos un hecho proyectado",
                fg=typer.colors.GREEN,
            )


@app.command("resolve-affected")
def resolve_affected(
    dry_run: bool = typer.Option(False, "--dry-run", help="Solo evalúa; no modifica nada"),
) -> None:
    """Re-evalúa tareas LINK_AFFECTED_ASSIGNMENT pendientes con la señal de
    corroboración por recital. Solo resuelve las corroboradas; deja rastro
    completo (assertion supersedida + ReviewDecision del sistema)."""
    from kipu_knowledge.application.corroboration import RecitalOutcome, resolve_pending_affected

    with session_scope() as session:
        results = resolve_pending_affected(session, dry_run=dry_run)
    if not results:
        typer.echo("No hay tareas LINK_AFFECTED_ASSIGNMENT pendientes.")
        return
    for row in results:
        color = (
            typer.colors.GREEN
            if row.outcome == RecitalOutcome.CORROBORATED
            else typer.colors.YELLOW
        )
        typer.secho(
            f"[{row.outcome}] tarea={row.task_id} doc={row.document_number or '?'} — {row.detail}",
            fg=color,
        )


@app.command("resolve-positions-by-issuer")
def resolve_positions_by_issuer(
    dry_run: bool = typer.Option(False, "--dry-run", help="Solo evalúa; no modifica nada"),
) -> None:
    """Resuelve puestos sin órgano cuando la resolución es del propio organismo.

    Condición estrecha (ver application/position_org.py): emisora declarada por
    el índice, resuelta a un organismo del catálogo —nunca un ministerio ni la
    PCM— y tipo documental que no sea RS ni RM, porque un pliego designa con
    frecuencia en entidades adscritas. Todo lo demás queda para el revisor."""
    from kipu_knowledge.application.position_org import (
        IssuerResolutionOutcome,
        resolve_pending_position_orgs,
    )

    with session_scope() as session:
        results = resolve_pending_position_orgs(session, dry_run=dry_run)
    if not results:
        typer.echo("No hay tareas POSITION_ORG_UNRESOLVED pendientes.")
        return
    colors = {
        IssuerResolutionOutcome.RESOLVED: typer.colors.GREEN,
        IssuerResolutionOutcome.ALREADY_RESOLVED: typer.colors.WHITE,
        IssuerResolutionOutcome.NO_DOCUMENT: typer.colors.WHITE,
    }
    for row in results:
        typer.secho(
            f"[{row.outcome}] tarea={row.task_id[:8]} — {row.detail}",
            fg=colors.get(row.outcome, typer.colors.YELLOW),
        )
    resolved = sum(1 for r in results if r.outcome == IssuerResolutionOutcome.RESOLVED)
    typer.echo(
        f"{resolved} de {len(results)} {'a resolver' if dry_run else 'resueltas'} por emisora"
    )


@app.command("backfill-source-links")
def backfill_source_links(
    dry_run: bool = typer.Option(False, "--dry-run", help="Solo evalúa; no modifica nada"),
) -> None:
    """Rellena el PDF declarado de cada publicación releyendo las capturas del CAS.

    No toca la red: la captura es la fuente de verdad, así que el resultado es
    reproducible y no depende de que la fuente siga en pie."""
    from kipu_knowledge.application.source_links import LinkOutcome, backfill_pdf_urls

    store = build_store()
    with session_scope() as session:
        results = backfill_pdf_urls(session, store, dry_run=dry_run)
    if not results:
        typer.echo("No hay publicaciones registradas.")
        return
    colors = {
        LinkOutcome.UPDATED: typer.colors.GREEN,
        LinkOutcome.UNCHANGED: typer.colors.WHITE,
        LinkOutcome.NOT_DECLARED: typer.colors.YELLOW,
        LinkOutcome.NO_CAPTURE: typer.colors.RED,
    }
    for row in results:
        typer.secho(
            f"[{row.outcome}] {row.publication_code} — {row.pdf_url or 'sin PDF'} ({row.detail})",
            fg=colors[row.outcome],
        )
    updated = sum(1 for r in results if r.outcome == LinkOutcome.UPDATED)
    typer.echo(f"{updated} de {len(results)} {'a actualizar' if dry_run else 'actualizadas'}")


@app.command("backfill-issuers")
def backfill_issuers_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Solo evalúa; no modifica nada"),
) -> None:
    """Registra el organismo emisor que el índice diario declaró para cada documento.

    El dispositivo no nombra a su emisor; el índice del diario oficial sí, y sus
    bytes están archivados. Relee esas capturas del CAS (verificando su sha256),
    cita el encabezado literal y registra la mención de organización. Sin red;
    los documentos que ningún índice declaró quedan como están, dicho por qué."""
    from kipu_knowledge.application.issuer import IssuerOutcome, backfill_issuers

    store = build_store()
    with session_scope() as session:
        results = backfill_issuers(session, store, dry_run=dry_run)
    if not results:
        typer.echo("Todos los documentos tienen ya emisor registrado.")
        return
    colors = {
        IssuerOutcome.LINKED: typer.colors.GREEN,
        IssuerOutcome.ALREADY_SET: typer.colors.WHITE,
        IssuerOutcome.NOT_DECLARED: typer.colors.YELLOW,
        IssuerOutcome.NO_CAPTURE: typer.colors.RED,
        IssuerOutcome.NO_EVIDENCE: typer.colors.RED,
    }
    for row in results:
        typer.secho(
            f"[{row.outcome}] {row.publication_code or '?'} {row.document_number or ''} — "
            f"{row.issuer_raw or 'sin emisor declarado'} ({row.detail})",
            fg=colors[row.outcome],
        )
    linked = sum(1 for r in results if r.outcome == IssuerOutcome.LINKED)
    typer.echo(f"{linked} de {len(results)} {'a registrar' if dry_run else 'registrados'}")


@app.command("apply-legal-effect-dates")
def apply_legal_effect_dates(
    dry_run: bool = typer.Option(False, "--dry-run", help="Solo evalúa; no modifica nada"),
) -> None:
    """Determina la fecha de inicio de efectos que fija la norma.

    Para los actos que el catálogo cubre (designación, nombramiento y término),
    publicados en el diario oficial y sin cláusula que postergue la vigencia, la
    fecha es el día de la publicación (Ley N.º 27594 art. 6 y concordantes).
    Escribe `legal_effect_from` con su fundamento, cita la frase de la captura
    que declara la fecha —releyendo los bytes del CAS, sin red— y cierra las
    tareas EFFECTIVE_DATE_UNSTATED correspondientes. `effective_from` no se toca:
    sigue diciendo lo que el documento dice."""
    from kipu_knowledge.application.legal_effect import (
        BackfillOutcome,
        backfill_legal_effect_dates,
    )

    store = build_store()
    with session_scope() as session:
        results = backfill_legal_effect_dates(session, store, dry_run=dry_run)
    if not results:
        typer.echo("No hay eventos con fecha de inicio sin expresar pendientes de determinar.")
        return
    colors = {
        BackfillOutcome.DETERMINED: typer.colors.GREEN,
        BackfillOutcome.VETOED: typer.colors.YELLOW,
        BackfillOutcome.NOT_APPLICABLE: typer.colors.WHITE,
        BackfillOutcome.NO_EVIDENCE: typer.colors.RED,
    }
    for row in results:
        typer.secho(
            f"[{row.outcome}] doc={row.document_number or '?'} "
            f"evento={row.event_id[:8]} {row.value or '—'} — {row.detail}",
            fg=colors[row.outcome],
        )
    determined = sum(1 for r in results if r.outcome == BackfillOutcome.DETERMINED)
    typer.echo(
        f"{determined} de {len(results)} {'a determinar' if dry_run else 'determinadas'} por norma"
    )


def _echo_capture(outcome: CaptureOutcome) -> None:
    color = typer.colors.GREEN if outcome.created else typer.colors.WHITE
    typer.secho(
        f"[{outcome.representation}] {outcome.url}\n"
        f"  sha256={outcome.sha256[:16]} {outcome.byte_length} bytes · {outcome.detail}",
        fg=color,
    )


@app.command("capture-pdf")
def capture_pdf(
    publication_code: str = typer.Option(..., "--publication-code"),
) -> None:
    """Descarga el PDF del dispositivo y lo respalda en el CAS.

    Requiere LIVE_SOURCE_ENABLED=true: guardar los bytes es lo único que
    sobrevive a que la fuente reorganice su sitio."""
    from kipu_knowledge.application.capture import capture_device_pdf

    store = build_store()
    with session_scope() as session:
        outcome = capture_device_pdf(session, store, publication_code)
    _echo_capture(outcome)


@app.command("recapture")
def recapture(
    publication_code: str = typer.Option(..., "--publication-code"),
) -> None:
    """Re-captura el HTML y abre versión nueva solo si los bytes cambiaron."""
    from kipu_knowledge.application.capture import recapture_html

    store = build_store()
    with session_scope() as session:
        outcome = recapture_html(session, store, publication_code)
    _echo_capture(outcome)


@app.command("capture-issue")
def capture_issue_cmd(
    issue_code: str = typer.Option(..., "--issue-code", help="p. ej. NL20260806"),
) -> None:
    """Captura el cuadernillo de una edición y lo registra como PublicationIssue."""
    from kipu_knowledge.application.capture import capture_issue

    store = build_store()
    with session_scope() as session:
        issue, outcome = capture_issue(session, store, issue_code)
        typer.echo(f"edición {issue.issue_code} · fecha {issue.publication_date or 'no expresada'}")
    _echo_capture(outcome)


@app.command("link-source")
def link_source(
    publication_code: str = typer.Option(..., "--publication-code", help="código en El Peruano"),
    url: str = typer.Option(..., "--url", help="página del acto en la otra fuente"),
    pdf_url: str = typer.Option("", "--pdf-url", help="PDF en la otra fuente"),
    name: str = typer.Option(..., "--name", help="nombre del sistema fuente"),
    external_code: str = typer.Option(..., "--external-code", help="identificador en esa fuente"),
    authority: str = typer.Option(
        "ISSUING_ENTITY", "--authority", help="OFFICIAL_GAZETTE | ISSUING_ENTITY | MIRROR"
    ),
    matched_by: str = typer.Option(
        ..., "--matched-by", help="en qué te basas para afirmar que es el mismo acto"
    ),
    no_capture: bool = typer.Option(False, "--no-capture", help="solo registrar el enlace"),
) -> None:
    """Vincula otra publicación del mismo acto y la respalda.

    Nunca se marca como autoritativa: esa es la publicación de la que se extrajo
    el documento, y solo puede haber una. Las demás sirven de respaldo y
    contraste, y no producen afirmaciones por sí solas."""
    from urllib.parse import urlsplit

    from kipu_knowledge.application.capture import link_external_source
    from kipu_knowledge.domain import enums as e

    parts = urlsplit(url)
    store = build_store()
    with session_scope() as session:
        item, outcomes = link_external_source(
            session,
            store,
            publication_code=publication_code,
            system_name=name,
            system_base_url=f"{parts.scheme}://{parts.netloc}",
            authority=e.SourceAuthority(authority),
            external_code=external_code,
            landing_url=url,
            pdf_url=pdf_url or None,
            matched_by=matched_by,
            capture=not no_capture,
        )
        typer.echo(f"publicación {item.publication_code} vinculada a {publication_code}")
    for outcome in outcomes:
        _echo_capture(outcome)


@app.command("enrich-person")
def enrich_person_cmd(
    person_id: str,
    url: list[str] = typer.Option([], "--url", help="URL de un artículo admitido (repetible)"),
    queries: bool = typer.Option(
        False, "--queries", help="Solo imprime consultas sugeridas para buscar cobertura"
    ),
) -> None:
    """Enriquece una ficha con contexto web (docs/web-context-design.md).

    Las URLs las trae el operador: los robots.txt de los medios admitidos
    prohíben usar sus buscadores. Con --queries imprime qué buscar afuera.
    """
    from kipu_knowledge.application.web_enrich import (
        EnrichmentError,
        UrlOutcome,
        enrich_person,
        suggested_queries,
    )

    with session_scope() as session:
        try:
            if queries:
                for query in suggested_queries(session, person_id):
                    typer.echo(query)
                return
            report = enrich_person(session, build_store(), person_id, list(url))
        except EnrichmentError as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        typer.echo(f"persona: {report.person_name} — corrida {report.crawl_run_id}")
        color = {
            UrlOutcome.INGESTED: typer.colors.GREEN,
            UrlOutcome.ALREADY_PRESENT: typer.colors.BLUE,
            UrlOutcome.RETRY_PENDING: typer.colors.YELLOW,
        }
        for result in report.results:
            typer.secho(
                f"[{result.outcome}] {result.url} — {result.detail}",
                fg=color.get(result.outcome, typer.colors.RED),
            )


@app.command("classify-web-context")
def classify_web_context_cmd(web_document_id: str) -> None:
    """Clasifica afirmaciones de contexto de un documento web ya capturado (LLM).

    Requiere LLM_EXTRACTOR_ENABLED=true, LLM_PROVIDER=anthropic, LLM_MODEL y
    ANTHROPIC_API_KEY. Cada cita propuesta se verifica byte a byte contra la
    captura; lo que no aparece literal, se descarta.
    """
    from kipu_knowledge.adapters.extraction.web_llm import (
        AnthropicWebContextClassifier,
        WebClassifierNotConfigured,
    )
    from kipu_knowledge.application.web_claims import ClassificationError, classify_web_document

    try:
        classifier = AnthropicWebContextClassifier()
    except WebClassifierNotConfigured as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    with session_scope() as session:
        try:
            report = classify_web_document(session, build_store(), classifier, web_document_id)
        except ClassificationError as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        typer.echo(
            f"aceptadas={report.accepted} rechazadas={report.rejected} "
            f"reemplazadas={report.superseded} corrida={report.extraction_run_id}"
        )
        for outcome in report.outcomes:
            color = typer.colors.GREEN if outcome.accepted else typer.colors.YELLOW
            typer.secho(
                f"[{'OK' if outcome.accepted else 'NO'}] {outcome.predicate}: "
                f"«{outcome.quote_preview}» — {outcome.reason}",
                fg=color,
            )


@app.command("web-sources")
def web_sources_cmd() -> None:
    """Lista los publicadores de contexto admitidos y su inspección."""
    from kipu_knowledge.domain.web_sources import WEB_SOURCES

    for spec in WEB_SOURCES:
        typer.echo(
            f"{spec.name} ({spec.source_family}) — {spec.authority} — "
            f"inspeccionado {spec.inspected_on.isoformat()}"
        )
        typer.echo(f"  {spec.inspection_notes}")


@app.command("db-status")
def db_status_cmd() -> None:
    """Muestra el motor de BD activo, rutas de almacenamiento y conteos base."""
    from sqlalchemy import func, select, text

    from kipu_knowledge.adapters.db.models import (
        LegalDocument,
        Person,
        PublicationItem,
        ReviewTask,
    )
    from kipu_knowledge.adapters.db.session import sqlite_db_path
    from kipu_knowledge.config import get_settings
    from kipu_knowledge.domain.enums import ReviewTaskStatus

    settings = get_settings()
    db_file = sqlite_db_path(settings.database_url)
    with session_scope() as session:
        dialect = session.get_bind().dialect.name
        typer.echo(f"motor={dialect}")
        if db_file is not None:
            size_mb = db_file.stat().st_size / (1024 * 1024) if db_file.exists() else 0.0
            fk_on = session.execute(text("PRAGMA foreign_keys")).scalar()
            journal = session.execute(text("PRAGMA journal_mode")).scalar()
            typer.echo(
                f"sqlite={db_file.resolve()} ({size_mb:.2f} MB) "
                f"foreign_keys={fk_on} journal_mode={journal}"
            )
        typer.echo(
            f"artifact_store={settings.artifact_store} "
            f"artifact_fs_root={settings.artifact_fs_root} "
            f"backup_dir={settings.backup_dir}"
        )
        pubs = session.scalar(select(func.count()).select_from(PublicationItem)) or 0
        docs = session.scalar(select(func.count()).select_from(LegalDocument)) or 0
        persons = session.scalar(select(func.count()).select_from(Person)) or 0
        open_tasks = (
            session.scalar(
                select(func.count())
                .select_from(ReviewTask)
                .where(ReviewTask.status == ReviewTaskStatus.PENDING)
            )
            or 0
        )
        typer.echo(
            f"publicaciones={pubs} documentos={docs} personas={persons} "
            f"tareas_abiertas={open_tasks}"
        )


@app.command("backup-db")
def backup_db_cmd(
    out: Path | None = typer.Option(
        None, "--out", help="Directorio destino (por defecto BACKUP_DIR del entorno)"
    ),
) -> None:
    """Genera un respaldo online verificado de la BD SQLite con archivo .sha256."""
    from kipu_knowledge.adapters.db.session import sqlite_db_path
    from kipu_knowledge.adapters.db.sqlite_backup import SqliteBackupError, backup_sqlite_database
    from kipu_knowledge.config import get_settings

    settings = get_settings()
    db_file = sqlite_db_path(settings.database_url)
    if db_file is None:
        typer.secho(
            "backup-db solo aplica cuando DATABASE_URL apunta a un archivo SQLite local.",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)

    target_dir = out or settings.backup_dir
    try:
        result = backup_sqlite_database(db_file, target_dir)
    except SqliteBackupError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    size_mb = result.byte_length / (1024 * 1024)
    typer.secho(f"respaldo OK: {result.backup_path} ({size_mb:.2f} MB)", fg=typer.colors.GREEN)
    typer.echo(f"sha256={result.sha256}")
    typer.echo(f"manifiesto={result.checksum_path}")


@app.command("serve")
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """Arranca la API + UI de revisión."""
    import uvicorn

    uvicorn.run("kipu_knowledge.interfaces.api.main:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()
