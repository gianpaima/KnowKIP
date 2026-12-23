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


@app.command("entity-add")
def entity_add_cmd(
    slug: str = typer.Argument(..., help="Identificador corto (p. ej. serfor)"),
    name: str = typer.Option(..., "--name", help="Nombre oficial de la entidad"),
    ruc: str = typer.Option(..., "--ruc", help="RUC de la entidad (11 dígitos)"),
    gobpe_slug: str | None = typer.Option(None, "--gobpe-slug", help="Sigla en gob.pe"),
    seace_ocds_id: str | None = typer.Option(
        None, "--seace-ocds-id", help="ID OCDS (p. ej. PE-CONSUCODE-201186)"
    ),
    seace_8uit_id: str | None = typer.Option(
        None, "--seace-8uit-id", help="Código interno SEACE ≤ 8 UIT (p. ej. 23308)"
    ),
) -> None:
    """Registra o actualiza una entidad pública vigilada (ADR-0010)."""
    from kipu_knowledge.application.civic_ingest import CivicIngestError, register_watched_entity

    with session_scope() as session:
        try:
            entity, created = register_watched_entity(
                session,
                slug=slug,
                name=name,
                ruc=ruc,
                gobpe_slug=gobpe_slug,
                seace_ocds_id=seace_ocds_id,
                seace_8uit_id=seace_8uit_id,
            )
        except CivicIngestError as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        action = "registrada" if created else "actualizada"
        typer.secho(
            f"entidad {action}: {entity.slug} ({entity.ruc}) — {entity.name}", fg=typer.colors.GREEN
        )


@app.command("entity-list")
def entity_list_cmd() -> None:
    """Lista las entidades vigiladas y sus conteos de funcionarios, normas y compras."""
    from kipu_knowledge.application.civic_ingest import list_watched_entities

    with session_scope() as session:
        rows = list_watched_entities(session)
    if not rows:
        typer.echo("No hay entidades vigiladas registradas. Usa `kipu entity-add`.")
        return
    for row in rows:
        c = row["counts"]
        typer.echo(
            f"{row['slug']} | RUC {row['ruc']} | {row['name']} | "
            f"funcionarios={c['officials']} normas={c['norms']} compras={c['procurements']}"
        )


@app.command("sync-gobpe-officials")
def sync_gobpe_officials_cmd(
    slug: str = typer.Argument(..., help="Slug de la entidad vigilada"),
    max_pages: int = typer.Option(50, "--max-pages", help="Máximo de hojas del directorio"),
) -> None:
    """Descarga y archiva en CAS el directorio de funcionarios de gob.pe."""
    from kipu_knowledge.adapters.sources.curl_http import CivicHttpError
    from kipu_knowledge.application.civic_ingest import CivicIngestError, sync_gobpe_officials
    from kipu_knowledge.bootstrap import build_gobpe_client

    with session_scope() as session:
        try:
            summary = sync_gobpe_officials(
                session, build_store(), build_gobpe_client(), slug, max_pages=max_pages
            )
        except (CivicIngestError, CivicHttpError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(
        f"gob.pe funcionarios ({summary.entity_slug}): nuevos={summary.created} "
        f"actualizados={summary.updated} artefactos_cas={summary.artifacts_stored}",
        fg=typer.colors.GREEN,
    )


@app.command("sync-gobpe-norms")
def sync_gobpe_norms_cmd(
    slug: str = typer.Argument(..., help="Slug de la entidad vigilada"),
    term: str = typer.Option("", "--term", help="Palabra clave opcional"),
    date_from: str = typer.Option("", "--desde", help="Fecha inicial DD-MM-AAAA"),
    date_to: str = typer.Option("", "--hasta", help="Fecha final DD-MM-AAAA"),
    limit: int = typer.Option(100, "--limit", help="Límite de normas (máx. 500)"),
) -> None:
    """Descarga y archiva en CAS normas recientes de la entidad desde gob.pe."""
    from kipu_knowledge.adapters.sources.curl_http import CivicHttpError
    from kipu_knowledge.application.civic_ingest import CivicIngestError, sync_gobpe_norms
    from kipu_knowledge.bootstrap import build_gobpe_client

    with session_scope() as session:
        try:
            summary = sync_gobpe_norms(
                session,
                build_store(),
                build_gobpe_client(),
                slug,
                term=term,
                date_from=date_from,
                date_to=date_to,
                limit=limit,
            )
        except (CivicIngestError, CivicHttpError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(
        f"gob.pe normas ({summary.entity_slug}): nuevas={summary.created} "
        f"actualizadas={summary.updated} artefactos_cas={summary.artifacts_stored}",
        fg=typer.colors.GREEN,
    )


@app.command("sync-seace-ocds")
def sync_seace_ocds_cmd(
    slug: str = typer.Argument(..., help="Slug de la entidad vigilada"),
    year: int | None = typer.Option(None, "--year", help="Año de convocatoria"),
    query: str = typer.Option("", "--query", help="Texto exacto opcional"),
    max_pages: int = typer.Option(10, "--max-pages", help="Máximo de páginas (50 por página)"),
    details: bool = typer.Option(False, "--details", help="Descargar detalle completo por proceso"),
) -> None:
    """Descarga procedimientos de selección OCDS del OECE para una entidad vigilada."""
    from kipu_knowledge.adapters.sources.curl_http import CivicHttpError
    from kipu_knowledge.application.civic_ingest import CivicIngestError, sync_seace_ocds
    from kipu_knowledge.bootstrap import build_seace_client

    with session_scope() as session:
        try:
            summary = sync_seace_ocds(
                session,
                build_store(),
                build_seace_client(),
                slug,
                year=year,
                query=query,
                max_pages=max_pages,
                fetch_details=details,
            )
        except (CivicIngestError, CivicHttpError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(
        f"SEACE OCDS ({summary.entity_slug}): nuevos={summary.created} "
        f"actualizados={summary.updated} artefactos_cas={summary.artifacts_stored}",
        fg=typer.colors.GREEN,
    )


@app.command("sync-seace-8uit")
def sync_seace_8uit_cmd(
    slug: str = typer.Argument(..., help="Slug de la entidad vigilada"),
    query: str = typer.Option("", "--query", help="Palabra clave opcional"),
    max_pages: int = typer.Option(10, "--max-pages", help="Máximo de páginas (50 por página)"),
    details: bool = typer.Option(
        False, "--details", help="Consultar detalle de ítems y proveedor (espaciado 0,4 s)"
    ),
) -> None:
    """Descarga contrataciones menores ≤ 8 UIT del SEACE para una entidad vigilada."""
    from kipu_knowledge.adapters.sources.curl_http import CivicHttpError
    from kipu_knowledge.application.civic_ingest import (
        CivicIngestError,
        sync_seace_minor_contracts,
    )
    from kipu_knowledge.bootstrap import build_seace_client

    with session_scope() as session:
        try:
            summary = sync_seace_minor_contracts(
                session,
                build_store(),
                build_seace_client(),
                slug,
                query=query,
                max_pages=max_pages,
                fetch_details=details,
            )
        except (CivicIngestError, CivicHttpError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(
        f"SEACE ≤8 UIT ({summary.entity_slug}): nuevos={summary.created} "
        f"actualizados={summary.updated} artefactos_cas={summary.artifacts_stored}",
        fg=typer.colors.GREEN,
    )


@app.command("import-conosce")
def import_conosce_cmd(
    entity: str | None = typer.Option(None, "--entity", help="Slug de entidad vigilada"),
    contractor_ruc: list[str] = typer.Option(
        [], "--contractor-ruc", help="RUC de proveedor para cruce entre entidades (repetible)"
    ),
    xlsx: Path | None = typer.Option(None, "--xlsx", help="Archivo Excel CONOSCE local"),
    from_sqlite: Path | None = typer.Option(
        None, "--from-sqlite", help="Importar desde un ordenes.sqlite existente (solo lectura)"
    ),
    period: str = typer.Option("", "--period", help="Mes AAAA-MM (descarga online o --xlsx)"),
    period_from: str = typer.Option("", "--desde", help="Periodo inicial AAAA-MM (--from-sqlite)"),
    period_to: str = typer.Option("", "--hasta", help="Periodo final AAAA-MM (--from-sqlite)"),
) -> None:
    """Importa órdenes CONOSCE filtradas por entidad vigilada y/o RUC de proveedor."""
    from kipu_knowledge.adapters.sources.curl_http import CivicHttpError
    from kipu_knowledge.application.civic_ingest import (
        CivicIngestError,
        import_conosce_from_source,
    )
    from kipu_knowledge.bootstrap import build_seace_client

    with session_scope() as session:
        try:
            summary = import_conosce_from_source(
                session,
                build_seace_client(),
                entity_slug=entity,
                contractor_rucs=set(contractor_ruc) if contractor_ruc else None,
                xlsx_path=xlsx,
                sqlite_path=from_sqlite,
                period=period,
                period_from=period_from,
                period_to=period_to,
            )
        except (CivicIngestError, CivicHttpError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(
        f"CONOSCE ({summary.source}): nuevos={summary.created} actualizados={summary.updated}",
        fg=typer.colors.GREEN,
    )


@app.command("contractor")
def contractor_cmd(
    ruc: str = typer.Argument(..., help="RUC del contratista"),
    limit: int = typer.Option(20, "--limit", help="Máximo de registros recientes a mostrar"),
) -> None:
    """Muestra el historial consolidado de un contratista en todas las entidades cargadas."""
    from kipu_knowledge.application.civic_ingest import contractor_dossier

    with session_scope() as session:
        dossier = contractor_dossier(session, ruc, limit=limit)
    if dossier is None:
        typer.secho(f"No hay registros cargados para el contratista {ruc}.", fg=typer.colors.YELLOW)
        raise typer.Exit(code=1)
    typer.echo(f"{dossier['ruc']} — {dossier['name_canonical']} ({dossier['kind']})")
    for row in dossier["totals_by_entity"]:
        typer.echo(
            f"  entidad={row['entity_name']} ({row['entity_ruc']}) | "
            f"registros={row['records_count']} | total={row['currency']} {row['total_amount']:,.2f}"
        )
    typer.echo(f"últimos {len(dossier['records'])} registros:")
    for rec in dossier["records"]:
        amt = f"{rec['currency']} {rec['amount']:,.2f}" if rec["amount"] is not None else "—"
        typer.echo(
            f"  [{rec['issued_date'] or 's/f'}] {rec['source_kind']} | "
            f"{rec['nomenclature'] or '-'} | {amt} | {rec['description'][:90]}"
        )


@app.command("detect-signals")
def detect_signals_cmd(
    slug: str = typer.Argument(..., help="Slug de la entidad vigilada"),
    date_from: str | None = typer.Option(None, "--desde", help="Fecha inicial AAAA-MM-DD"),
    date_to: str | None = typer.Option(None, "--hasta", help="Fecha final AAAA-MM-DD"),
) -> None:
    """Ejecuta el motor determinista de señales Autoridad ↔ Dinero (Fase 3)."""
    from kipu_knowledge.application.civic_ingest import CivicIngestError
    from kipu_knowledge.application.civic_signals import run_entity_signals

    parsed_from = date.fromisoformat(date_from) if date_from else None
    parsed_to = date.fromisoformat(date_to) if date_to else None
    with session_scope() as session:
        try:
            summary = run_entity_signals(session, slug, date_from=parsed_from, date_to=parsed_to)
        except CivicIngestError as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(
        f"señales ({summary.entity_slug}): detectadas={summary.total_detected} "
        f"nuevas={summary.created} actualizadas={summary.updated}",
        fg=typer.colors.GREEN,
    )
    if summary.counts_by_severity:
        sev_str = " ".join(f"{k}={v}" for k, v in sorted(summary.counts_by_severity.items()))
        typer.echo(f"por_severidad: {sev_str}")
    if summary.counts_by_code:
        code_str = " ".join(f"{k}={v}" for k, v in sorted(summary.counts_by_code.items()))
        typer.echo(f"por_regla: {code_str}")


@app.command("signals")
def signals_cmd(
    slug: str = typer.Argument(..., help="Slug de la entidad vigilada"),
    code: str | None = typer.Option(None, "--code", help="Filtrar por código de señal"),
    severity: str | None = typer.Option(None, "--severity", help="HIGH | MEDIUM | LOW"),
    status: str | None = typer.Option(
        None, "--status", help="NEW | REVIEWING | PROMOTED_TO_CASE | DISMISSED"
    ),
    contractor_ruc: str | None = typer.Option(None, "--contractor-ruc", help="Filtrar por RUC"),
    limit: int = typer.Option(25, "--limit", help="Máximo de señales a mostrar"),
) -> None:
    """Lista las señales de integridad detectadas para una entidad vigilada."""
    from kipu_knowledge.application.civic_ingest import CivicIngestError
    from kipu_knowledge.application.civic_signals import list_entity_signals

    with session_scope() as session:
        try:
            rows = list_entity_signals(
                session,
                slug,
                signal_code=code,
                severity=severity,
                status=status,
                contractor_ruc=contractor_ruc,
                limit=limit,
            )
        except (CivicIngestError, ValueError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    if not rows:
        typer.echo("No hay señales que coincidan con el filtro.")
        return
    for row in rows:
        amt = (
            f"{row['currency']} {row['total_amount']:,.2f}"
            if row["total_amount"] is not None
            else "—"
        )
        typer.echo(
            f"[{row['severity']}][{row['status']}] {row['id'][:10]} | {row['signal_code']} | "
            f"{amt} ({row['records_count']} reg.) | {row['title']}"
        )


@app.command("signal-show")
def signal_show_cmd(signal_id: str = typer.Argument(..., help="ID de la señal")) -> None:
    """Muestra el detalle completo y la evidencia trazable de una señal."""
    from kipu_knowledge.application.civic_signals import get_signal_detail

    with session_scope() as session:
        detail = get_signal_detail(session, signal_id)
    if detail is None:
        typer.secho(f"Señal no encontrada: {signal_id}", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    typer.echo(f"ID: {detail['id']} | {detail['signal_code']} ({detail['rule_version']})")
    typer.echo(f"Severidad: {detail['severity']} | Estado: {detail['status']}")
    typer.echo(f"Título: {detail['title']}")
    typer.echo(f"Resumen: {detail['summary']}")
    records = detail.get("evidence", {}).get("records") or []
    typer.echo(f"Evidencias ({len(records)}):")
    for rec in records:
        amt = (
            f"{rec.get('currency', 'PEN')} {rec['amount']:,.2f}"
            if rec.get("amount") is not None
            else "—"
        )
        ref = rec.get("nomenclature") or rec.get("external_key")
        typer.echo(
            f"  - [{rec.get('issued_date') or 's/f'}] {ref} | "
            f"{amt} | {rec.get('contractor_name') or '-'} | {rec.get('description', '')[:85]}"
        )


@app.command("signal-status")
def signal_status_cmd(
    signal_id: str = typer.Argument(..., help="ID de la señal"),
    status: str = typer.Argument(..., help="NEW | REVIEWING | PROMOTED_TO_CASE | DISMISSED"),
) -> None:
    """Actualiza el estado de revisión humana de una señal."""
    from kipu_knowledge.application.civic_ingest import CivicIngestError
    from kipu_knowledge.application.civic_signals import update_signal_status

    with session_scope() as session:
        try:
            updated = update_signal_status(session, signal_id, status)
        except (CivicIngestError, ValueError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(f"señal {updated['id']} -> {updated['status']}", fg=typer.colors.GREEN)


@app.command("case-create")
def case_create_cmd(
    title: str = typer.Argument(..., help="Título del expediente de investigación"),
    entity: str | None = typer.Option(None, "--entity", help="Slug de entidad vigilada"),
    priority: str = typer.Option("MEDIUM", "--priority", help="HIGH | MEDIUM | LOW"),
    hypothesis: str = typer.Option("", "--hypothesis", help="Hipótesis inicial"),
) -> None:
    """Crea un expediente de investigación (Fase 4 / ADR-0010)."""
    from kipu_knowledge.application.civic_cases import create_case
    from kipu_knowledge.application.civic_ingest import CivicIngestError

    with session_scope() as session:
        try:
            case = create_case(
                session,
                title=title,
                entity_slug=entity,
                priority=priority,
                hypothesis=hypothesis,
            )
        except (CivicIngestError, ValueError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        typer.secho(f"caso creado: {case.code} ({case.id}) — {case.title}", fg=typer.colors.GREEN)


@app.command("case-list")
def case_list_cmd() -> None:
    """Lista los expedientes de investigación y sus trámites."""
    from kipu_knowledge.application.civic_cases import list_cases

    with session_scope() as session:
        rows = list_cases(session)
    if not rows:
        typer.echo("No hay casos registrados. Usa `kipu case-create`.")
        return
    for row in rows:
        overdue = f" VENCIDOS={row['overdue_filings']}" if row["overdue_filings"] else ""
        typer.echo(
            f"{row['code']} [{row['priority']}][{row['status']}] | {row['title']} | "
            f"evidencias={row['evidence_count']} trámites={row['filings_count']}{overdue}"
        )


@app.command("case-add-signal")
def case_add_signal_cmd(
    case_ref: str = typer.Argument(..., help="Código (CASO-2026-001) o ID del caso"),
    signal_id: str = typer.Argument(..., help="ID de la señal"),
) -> None:
    """Vincula una señal a un caso y la promueve a `PROMOTED_TO_CASE`."""
    from kipu_knowledge.application.civic_cases import attach_signal_to_case
    from kipu_knowledge.application.civic_ingest import CivicIngestError

    with session_scope() as session:
        try:
            item, created = attach_signal_to_case(session, case_ref, signal_id)
        except CivicIngestError as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        label = "vinculada" if created else "ya estaba vinculada"
        typer.secho(f"señal {label}: {item.title}", fg=typer.colors.GREEN)


@app.command("case-add-filing")
def case_add_filing_cmd(
    case_ref: str = typer.Argument(..., help="Código o ID del caso"),
    channel: str = typer.Option(
        ...,
        "--channel",
        help="SAIP_TRANSPARENCIA | CONTRALORIA_SINAD | PCM_DENUNCIAS | OCI_ENTIDAD | FISCALIA",
    ),
    recipient: str = typer.Option(..., "--recipient", help="Entidad receptora"),
    subject: str = typer.Option(..., "--subject", help="Asunto del trámite"),
    tracking_code: str | None = typer.Option(None, "--code", help="Código expediente / SINAD"),
    filed_date: str | None = typer.Option(None, "--filed-date", help="Fecha AAAA-MM-DD"),
    deadline_days: int | None = typer.Option(None, "--days", help="Plazo en días hábiles"),
) -> None:
    """Registra una SAIP o denuncia en un caso y calcula su vencimiento legal."""
    from kipu_knowledge.application.civic_cases import register_filing
    from kipu_knowledge.application.civic_ingest import CivicIngestError

    parsed_dt = date.fromisoformat(filed_date) if filed_date else None
    with session_scope() as session:
        try:
            filing = register_filing(
                session,
                case_ref,
                channel=channel,
                recipient_entity=recipient,
                subject=subject,
                tracking_code=tracking_code,
                filed_date=parsed_dt,
                legal_deadline_days=deadline_days,
            )
        except (CivicIngestError, ValueError) as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        typer.secho(
            f"trámite registrado: {filing.channel} -> {filing.recipient_entity} "
            f"(vence={filing.due_date or 's/f'})",
            fg=typer.colors.GREEN,
        )


@app.command("case-export")
def case_export_cmd(
    case_ref: str = typer.Argument(..., help="Código (CASO-2026-001) o ID del caso"),
    out: Path | None = typer.Option(
        None, "--out", help="Directorio destino (por defecto CASES_DIR)"
    ),
) -> None:
    """Exporta el contexto IA (.md), manifiesto SHA-256 y paquete probatorio (.zip)."""
    from kipu_knowledge.application.civic_cases import export_case_package_to_dir
    from kipu_knowledge.application.civic_ingest import CivicIngestError
    from kipu_knowledge.config import get_settings

    target_dir = out or get_settings().cases_dir
    with session_scope() as session:
        try:
            exported = export_case_package_to_dir(session, build_store(), case_ref, target_dir)
        except CivicIngestError as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    typer.secho(f"paquete exportado: {exported.directory}", fg=typer.colors.GREEN)
    typer.echo(f"contexto_ia={exported.markdown_path}")
    typer.echo(f"paquete_zip={exported.zip_path} (anexos={exported.attachments_included})")
    typer.echo(f"manifiesto={exported.manifest_path}")


@app.command("serve")
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """Arranca la API + UI de revisión."""
    import uvicorn

    uvicorn.run("kipu_knowledge.interfaces.api.main:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()
