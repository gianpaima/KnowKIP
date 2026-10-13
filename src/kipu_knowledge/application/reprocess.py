"""Re-extracción sin pérdida (regla 9).

`kipu reprocess` vuelve a leer un documento ya capturado con el extractor
actual. Lo que eso exige —y lo que este módulo concentra— es no perder nada que
no sea residuo mecánico de la extracción anterior:

- las afirmaciones previas pasan a SUPERSEDED, nunca se borran (regla 3);
- los `EvidenceSpan` se desanclan de las secciones que se reconstruyen: la cita
  y su sha256 siguen siendo verificables contra el artefacto;
- los `IdentityPrecedent` se reapuntan a la mención equivalente del documento
  nuevo, y si no la hay se abre tarea de revisión en vez de decidir solo;
- las publicaciones corroborantes que enlazó un operador se arrastran;
- las fichas, puestos y organizaciones que la extracción anterior creó y esta
  ya no sostiene se retiran, y solo ellas.

`IngestService` crea un `Supersession` por documento y lo consulta en el orden
que fija `_process_document`.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from kipu_knowledge import PARSER_VERSION
from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.adapters.resolution.resolver import SimpleEntityResolver
from kipu_knowledge.application.review_tasks import open_review_task
from kipu_knowledge.domain import enums as e


class Supersession:
    """Estado y pasos de la re-extracción de un documento."""

    def __init__(self, session: Session) -> None:
        self._session = session
        # (publication_item_id, rol, motivo) de las fuentes no autoritativas que
        # el documento nuevo debe heredar.
        self.carried_sources: list[tuple[str, e.DocumentSourceRole, str]] = []
        # (precedent_id, grafía normalizada, cargo normalizado o None).
        self._precedents_to_repoint: list[tuple[str, str, str | None]] = []
        self._persons_touched: set[str] = set()
        self._organizations_touched: set[str] = set()
        self._positions_touched: set[str] = set()

    def retire_previous(self, item: m.PublicationItem) -> None:
        """Reproceso: las afirmaciones anteriores se marcan SUPERSEDED (nunca se
        borran) y las filas derivadas deterministas se retiran para reconstruirse.
        La cadena de auditoría completa queda en `assertion` + `extraction_run`."""
        session = self._session
        now = datetime.now(UTC)
        doc = session.execute(
            select(m.LegalDocument).where(m.LegalDocument.publication_item_id == item.id)
        ).scalar_one_or_none()
        if doc is None:
            return
        runs_of_item = (
            select(m.ExtractionRun.id)
            .join(m.ArtifactVersion, m.ArtifactVersion.id == m.ExtractionRun.artifact_version_id)
            .join(m.Artifact, m.Artifact.id == m.ArtifactVersion.artifact_id)
            .where(m.Artifact.publication_item_id == item.id)
        )
        # Un solo UPDATE en vez de cargar cada afirmación: se marcan, no se borran
        # (regla 3), y lo que un humano rechazó conserva su estado.
        session.execute(
            update(m.Assertion)
            .where(
                m.Assertion.extraction_run_id.in_(runs_of_item),
                m.Assertion.review_status.not_in(
                    [e.ReviewStatus.SUPERSEDED, e.ReviewStatus.HUMAN_REJECTED]
                ),
            )
            .values(review_status=e.ReviewStatus.SUPERSEDED, superseded_at=now)
            .execution_options(synchronize_session="fetch")
        )

        # Filas derivadas (proyección determinista del documento): se reconstruyen.
        # El borrado va por fases con flush entre ellas. Los modelos no declaran
        # `relationship()`, así que la unit of work no deduce que role_assignment y
        # event_participant dependen de personnel_event —las FKs del metadata no
        # ordenan por sí solas— y emitía el DELETE del evento primero, violando la
        # FK. Las fases imponen ese orden explícitamente.
        event_ids = list(
            session.execute(
                select(m.PersonnelEvent.id).where(m.PersonnelEvent.legal_document_id == doc.id)
            ).scalars()
        )
        if event_ids:
            for row in session.execute(
                select(m.EventParticipant).where(m.EventParticipant.event_id.in_(event_ids))
            ).scalars():
                session.delete(row)
            for ra in session.execute(
                select(m.RoleAssignment).where(
                    m.RoleAssignment.start_event_id.in_(event_ids)
                    | m.RoleAssignment.end_event_id.in_(event_ids)
                )
            ).scalars():
                # Los puestos y organizaciones que estas asignaciones sostenían
                # pueden quedar sin nada tras re-extraer; ver
                # `drop_positions_without_holders` y
                # `drop_organizations_without_evidence`.
                if ra.position_id:
                    self._positions_touched.add(ra.position_id)
                if ra.organization_id:
                    self._organizations_touched.add(ra.organization_id)
                session.delete(ra)
            session.flush()
            for event in session.execute(
                select(m.PersonnelEvent).where(m.PersonnelEvent.id.in_(event_ids))
            ).scalars():
                # Igual que menciones, puestos y organizaciones: las tareas
                # PENDING sobre el evento retirado (LINK_AFFECTED_ASSIGNMENT,
                # EFFECTIVE_DATE_UNSTATED) son residuo de la extracción
                # reemplazada; la re-extracción abre las suyas.
                self._drop_pending_tasks_for(e.EntityKind.PERSONNEL_EVENT, event.id)
                session.delete(event)
            session.flush()
        self._detach_evidence_from_superseded_sections(doc)
        self._release_precedents_from_superseded_mentions(doc)
        # Personas a las que apuntaban las menciones que van a retirarse: si tras
        # re-extraer se quedan sin nada que las sostenga, son residuo de la
        # extracción anterior y no una ficha (ver `drop_persons_without_evidence`).
        self._persons_touched = {
            person_id
            for person_id in session.execute(
                select(m.PersonMention.canonical_person_id).where(
                    m.PersonMention.legal_document_id == doc.id
                )
            ).scalars()
            if person_id
        }

        # Los identificadores declarados (DNI, CE) cuelgan de la mención que los
        # declaró: son dato derivado del documento, igual que ella, y la
        # re-extracción los vuelve a escribir desde los mismos bytes con su
        # evidencia. Sin retirarlos antes, el DELETE de la mención viola la FK
        # en PostgreSQL y el reproceso de un colectivo con DNI no tenía arreglo.
        mentions_of_doc = select(m.PersonMention.id).where(
            m.PersonMention.legal_document_id == doc.id
        )
        session.execute(
            delete(m.PersonIdentifier)
            .where(m.PersonIdentifier.person_mention_id.in_(mentions_of_doc))
            .execution_options(synchronize_session="fetch")
        )

        table: type[m.Signatory] | type[m.PersonMention] | type[m.DocumentSection]
        for table in (m.Signatory, m.PersonMention, m.DocumentSection):
            for derived in session.execute(
                select(table).where(table.legal_document_id == doc.id)
            ).scalars():
                # Las tareas abiertas sobre la mención que se retira son residuo
                # de la extracción reemplazada: la re-extracción abre las suyas
                # sobre las menciones nuevas. Sin esto quedaban tareas PENDING
                # apuntando a filas inexistentes (igual que puestos y orgs).
                if isinstance(derived, m.PersonMention):
                    self._drop_pending_tasks_for(e.EntityKind.PERSON_MENTION, derived.id)
                session.delete(derived)
        # Las menciones de organización se rehacen como las de persona. El emisor
        # apunta a una de ellas desde el propio documento, así que ese puntero se
        # suelta antes: la fila que lo satisface está a punto de irse.
        doc.issuer_mention_id = None
        session.flush()
        for org_mention in session.execute(
            select(m.OrganizationMention).where(m.OrganizationMention.legal_document_id == doc.id)
        ).scalars():
            if org_mention.canonical_organization_id:
                self._organizations_touched.add(org_mention.canonical_organization_id)
            session.delete(org_mention)
        session.flush()
        for reference in session.execute(
            select(m.DocumentReference).where(m.DocumentReference.source_document_id == doc.id)
        ).scalars():
            session.delete(reference)

        # Dónde más está publicado el acto lo estableció un operador con su
        # motivo (`kipu link-source --matched-by`); no lo deduce nadie. Se
        # arrastra al documento nuevo en vez de perderse con el viejo. La fila
        # AUTHORITATIVE no viaja: la vuelve a escribir el propio reproceso.
        carried: list[tuple[str, e.DocumentSourceRole, str]] = []
        for source in session.execute(
            select(m.DocumentSource).where(m.DocumentSource.legal_document_id == doc.id)
        ).scalars():
            if source.role != e.DocumentSourceRole.AUTHORITATIVE:
                carried.append((source.publication_item_id, source.role, source.matched_by))
            session.delete(source)
        self.carried_sources = carried

        session.delete(doc)
        session.flush()

    def _detach_evidence_from_superseded_sections(self, doc: m.LegalDocument) -> None:
        """Desancla de sus secciones los spans de evidencia antes de retirarlas.

        Una afirmación supersedida conserva su evidencia: eso es lo que la hace
        auditable (regla 3). Pero la sección es solo el puntero cómodo a dónde
        estaba el texto según la versión del parser que la produjo, y esa
        versión es precisamente lo que el reproceso reemplaza. Lo verificable
        —la cita literal, su sha256, el artefacto y la etiqueta del artículo—
        vive en el propio span y no se toca; lo que se retira es el puntero.

        Sin esto, el DELETE de `document_section` violaba la FK de
        `evidence_span` y `kipu reprocess` fallaba entero contra PostgreSQL. En
        SQLite las FKs no se comprueban por defecto y las pruebas no lo veían.
        """
        session = self._session
        sections = {
            row.id: row
            for row in session.execute(
                select(m.DocumentSection).where(m.DocumentSection.legal_document_id == doc.id)
            ).scalars()
        }
        if not sections:
            return
        for span in session.execute(
            select(m.EvidenceSpan).where(m.EvidenceSpan.document_section_id.in_(list(sections)))
        ).scalars():
            section = sections[str(span.document_section_id)]
            # Dónde estuvo la sección se conserva como dato: quien lea una
            # afirmación supersedida tiene que poder situar la cita, aunque la
            # fila que la contenía ya no exista.
            locator = dict(span.locator_json or {})
            locator["superseded_section"] = {
                "order_index": section.order_index,
                "section_type": str(section.section_type),
                "label_raw": section.label_raw,
                "parser_version": PARSER_VERSION,
            }
            span.locator_json = locator
            span.document_section_id = None
        session.flush()

    def _release_precedents_from_superseded_mentions(self, doc: m.LegalDocument) -> None:
        """Suelta los precedentes que citan menciones a punto de retirarse.

        Un precedente de identidad cita la mención que motivó la decisión
        humana. Esa mención desaparece al re-extraer, pero la decisión sigue en
        pie: lo que el revisor afirmó —"esta grafía, con este cargo, es esta
        persona"— vive en las columnas del precedente y en su ReviewDecision,
        no en el puntero. Aquí se anota qué buscar para volver a apuntarlo
        (`_precedents_to_repoint`) y se suelta el puntero, que es lo único que
        impedía el DELETE. Si tras la extracción no reaparece una mención
        equivalente, el precedente queda sin origen y eso lo decide un humano.
        """
        session = self._session
        rows = session.execute(
            select(m.IdentityPrecedent, m.PersonMention)
            .join(
                m.PersonMention, m.PersonMention.id == m.IdentityPrecedent.source_person_mention_id
            )
            .where(m.PersonMention.legal_document_id == doc.id)
        ).all()
        for precedent, mention in rows:
            self._precedents_to_repoint.append(
                (precedent.id, mention.text_normalized, mention.role_context_normalized)
            )
            precedent.source_person_mention_id = None
        session.flush()

    def drop_persons_without_evidence(self) -> None:
        """Retira las fichas que la extracción reemplazada había creado y esta no.

        Una `Person` nace de una mención. Si al re-extraer el documento esa
        mención ya no aparece —cambió el parser, cambió el patrón— la ficha se
        queda sin nada que afirmar y, peor, la mención equivalente crea una
        ficha nueva: quedan dos donde hay una persona, una de ellas vacía. La
        ficha vacía no es un registro, es residuo.

        Solo se retira lo que no sostiene nada: sin menciones, sin asignaciones,
        sin precedentes que la citen, sin fusión de la que sea origen o destino.
        Cualquiera de esas cosas es una afirmación o una decisión humana, y
        entonces la ficha se queda aunque hoy esté callada.
        """
        session = self._session
        for person_id in self._persons_touched:
            person = session.get(m.Person, person_id)
            if person is None or person.merged_into_person_id is not None:
                continue
            holds = (
                select(m.PersonMention.id).where(m.PersonMention.canonical_person_id == person_id),
                select(m.RoleAssignment.id).where(m.RoleAssignment.person_id == person_id),
                select(m.IdentityPrecedent.id).where(m.IdentityPrecedent.person_id == person_id),
                select(m.Person.id).where(m.Person.merged_into_person_id == person_id),
            )
            if any(session.execute(stmt.limit(1)).first() for stmt in holds):
                continue
            session.delete(person)
        self._persons_touched.clear()
        session.flush()

    def _drop_pending_tasks_for(self, target_type: e.EntityKind, target_id: str) -> None:
        """Retira las tareas abiertas sobre una fila que va a borrarse.

        Solo las PENDING sin decisión: son residuo mecánico de la extracción
        reemplazada, igual que la fila a la que apuntan. Una tarea con decisión
        —resuelta o descartada— es trabajo humano y se conserva aunque su
        objetivo desaparezca; la UI ya tolera objetivos ausentes.
        """
        session = self._session
        for task in session.execute(
            select(m.ReviewTask).where(
                m.ReviewTask.target_type == target_type,
                m.ReviewTask.target_id == target_id,
                m.ReviewTask.status == e.ReviewTaskStatus.PENDING,
            )
        ).scalars():
            has_decision = session.execute(
                select(m.ReviewDecision.id)
                .where(m.ReviewDecision.review_task_id == task.id)
                .limit(1)
            ).first()
            if has_decision:
                continue
            session.delete(task)

    def drop_positions_without_holders(self) -> None:
        """Retira los puestos que la extracción reemplazada creó y esta ya no usa.

        Espejo de `drop_persons_without_evidence`: un Position nace de una
        asignación. Si tras re-extraer ninguna asignación lo referencia y ningún
        CAP lo declaró (PositionSlot), es residuo del patrón anterior —el caso
        típico: el puesto quedó colgado de una organización fabricada por una
        coletilla mal recortada— y conservarlo duplicaría el puesto real.
        """
        session = self._session
        for position_id in self._positions_touched:
            position = session.get(m.Position, position_id)
            if position is None:
                continue
            holds = (
                select(m.RoleAssignment.id).where(m.RoleAssignment.position_id == position_id),
                select(m.PositionSlot.id).where(m.PositionSlot.position_id == position_id),
            )
            if any(session.execute(stmt.limit(1)).first() for stmt in holds):
                continue
            self._drop_pending_tasks_for(e.EntityKind.POSITION, position_id)
            session.delete(position)
        self._positions_touched.clear()
        session.flush()

    def drop_organizations_without_evidence(self) -> None:
        """Retira las organizaciones que ya nada menciona ni usa.

        Una Organization nace de una mención. Si al re-extraer el documento la
        mención que la creó desaparece —el caso real: "Ministerio de Vivienda,
        Construcción y Saneamiento, bajo el régimen de la Ley N° 30057" tras
        corregir el recorte de coletillas— la ficha queda sin nada que afirmar,
        y peor: su nombre normalizado seguiría enlazando en silencio cualquier
        documento futuro con el mismo defecto.

        Solo se retira lo que no sostiene nada: sin menciones, sin puestos, sin
        asignaciones, sin unidades con puestos, y sin ser destino de una fusión
        humana. Las unidades vacías son filas derivadas y se van con ella.
        """
        session = self._session
        for org_id in self._organizations_touched:
            org = session.get(m.Organization, org_id)
            if org is None or org.merged_into_organization_id is not None:
                continue
            holds = (
                select(m.OrganizationMention.id).where(
                    m.OrganizationMention.canonical_organization_id == org_id
                ),
                select(m.Position.id).where(m.Position.organization_id == org_id),
                select(m.RoleAssignment.id).where(m.RoleAssignment.organization_id == org_id),
                select(m.Organization.id).where(
                    m.Organization.merged_into_organization_id == org_id
                ),
            )
            if any(session.execute(stmt.limit(1)).first() for stmt in holds):
                continue
            units = (
                session.execute(
                    select(m.OrganizationalUnit).where(
                        m.OrganizationalUnit.organization_id == org_id
                    )
                )
                .scalars()
                .all()
            )
            unit_ids = [unit.id for unit in units]
            if (
                unit_ids
                and session.execute(
                    select(m.Position.id)
                    .where(m.Position.organizational_unit_id.in_(unit_ids))
                    .limit(1)
                ).first()
            ):
                continue
            # Hijas antes que padres, o la FK autorreferente rechaza el borrado.
            remaining = {unit.id: unit for unit in units}
            while remaining:
                leaves = [
                    unit
                    for unit in remaining.values()
                    if not any(u.parent_unit_id == unit.id for u in remaining.values())
                ]
                for unit in leaves:
                    session.delete(remaining.pop(unit.id))
                session.flush()
            self._drop_pending_tasks_for(e.EntityKind.ORGANIZATION, org_id)
            session.delete(org)
        self._organizations_touched.clear()
        session.flush()

    def drop_variant_tasks_without_premise(self) -> None:
        """Cierra las ORG_VARIANT_CHECK abiertas cuya variante similar ya no existe.

        La tarea pregunta "¿es esta organización la misma que aquella parecida?".
        Cuando el reproceso retira la parecida —era una fabricación del extractor
        anterior—, la pregunta se queda sin segundo término: se re-evalúa con la
        misma heurística que la abrió (`similar_org_exists`) y, si ya no hay
        ninguna candidata, la tarea es residuo. Solo se retiran tareas PENDING y
        sin decisión: lo que un humano tocó se conserva.
        """
        session = self._session
        for task in session.execute(
            select(m.ReviewTask).where(
                m.ReviewTask.task_type == e.ReviewTaskType.ORG_VARIANT_CHECK,
                m.ReviewTask.target_type == e.EntityKind.ORGANIZATION,
                m.ReviewTask.status == e.ReviewTaskStatus.PENDING,
            )
        ).scalars():
            target = session.get(m.Organization, task.target_id)
            if (
                target is not None
                and target.merged_into_organization_id is None
                and SimpleEntityResolver.similar_org_exists(session, target.name_normalized)
                is not None
            ):
                continue
            has_decision = session.execute(
                select(m.ReviewDecision.id)
                .where(m.ReviewDecision.review_task_id == task.id)
                .limit(1)
            ).first()
            if has_decision:
                continue
            session.delete(task)
        session.flush()

    def repoint_precedents(self, doc: m.LegalDocument) -> list[str]:
        """Vuelve a apuntar cada precedente a su mención en el documento nuevo.

        La equivalencia es exacta —mismo documento, misma grafía normalizada,
        mismo cargo declarado— porque cualquier cosa más laxa sería decidir una
        identidad, que es justo lo que un precedente no puede hacerse a sí
        mismo. Devuelve las tareas abiertas para los que se quedaron sin origen.
        """
        session = self._session
        task_ids: list[str] = []
        for precedent_id, name_normalized, role_context in self._precedents_to_repoint:
            precedent = session.get(m.IdentityPrecedent, precedent_id)
            if precedent is None:
                continue
            replacement = (
                session.execute(
                    select(m.PersonMention).where(
                        m.PersonMention.legal_document_id == doc.id,
                        m.PersonMention.text_normalized == name_normalized,
                        m.PersonMention.role_context_normalized.is_(None)
                        if role_context is None
                        else m.PersonMention.role_context_normalized == role_context,
                    )
                )
                .scalars()
                .first()
            )
            if replacement is not None:
                precedent.source_person_mention_id = replacement.id
                continue
            task = open_review_task(
                session,
                task_type=e.ReviewTaskType.ENTITY_RESOLUTION,
                target_type=e.EntityKind.IDENTITY_PRECEDENT,
                target_id=precedent.id,
                reason=(
                    f"El precedente sobre '{name_normalized}' quedó sin la mención que lo "
                    f"originó: al re-extraer el documento esa mención ya no aparece. La "
                    f"decisión sigue vigente y se seguirá aplicando; confirmarla o revocarla "
                    f"es decisión humana."
                ),
                priority=2,
            )
            task_ids.append(task.id)
        self._precedents_to_repoint.clear()
        return task_ids
