"""Vocabulario de la mesa de revisión: cómo se le dice al revisor cada código.

Los enums del dominio son contratos (BD, API, RDF) y no cambian por la UI. Aquí
se traducen a castellano llano y se asigna un tono visual. El código original
no se esconde: viaja en el atributo `title` de la insignia, para quien necesite
cruzarlo con la API o los registros.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from kipu_knowledge.domain import enums as e

Tone = Literal["ok", "pending", "danger", "info", "accent", "neutral"]

_LABELS: dict[str, str] = {
    # Tareas de revisión
    e.ReviewTaskType.ENTITY_RESOLUTION: "Resolución de identidad",
    e.ReviewTaskType.EFFECTIVE_DATE_UNSTATED: "Fecha efectiva no expresada",
    e.ReviewTaskType.LINK_AFFECTED_ASSIGNMENT: "Vincular la asignación afectada",
    e.ReviewTaskType.POSITION_ORG_UNRESOLVED: "Puesto sin organización",
    e.ReviewTaskType.ORG_VARIANT_CHECK: "Posible organización duplicada",
    e.ReviewTaskType.PERSON_VARIANT_CHECK: "Posible persona duplicada",
    e.ReviewTaskType.ONTOLOGY_CANDIDATE: "Candidato a la ontología",
    e.ReviewTaskType.EXTRACTION_CONFLICT: "Conflicto de extracción",
    e.ReviewTaskType.SOURCE_DISCREPANCY: "Discrepancia entre fuentes",
    e.ReviewTaskType.WEB_MENTION_RESOLUTION: "Mención web sin corroborar",
    e.ReviewTaskType.WEB_DISCREPANCY: "Discrepancia en contexto web",
    e.ReviewTaskStatus.PENDING: "Pendiente",
    e.ReviewTaskStatus.RESOLVED: "Resuelta",
    e.ReviewTaskStatus.DISMISSED: "Descartada",
    # Decisiones
    e.DecisionAction.ACCEPT: "Aceptada",
    e.DecisionAction.REJECT: "Rechazada",
    e.DecisionAction.LINK_ENTITY: "Vinculada a ficha existente",
    e.DecisionAction.CREATE_ENTITY: "Ficha nueva creada",
    e.DecisionAction.SPLIT_ENTITY: "Fusión separada",
    e.DecisionAction.MARK_DATE_NOT_STATED: "Fecha no expresada",
    e.DecisionAction.APPLY_LEGAL_EFFECT_DATE: "Fecha por norma aplicada",
    e.DecisionAction.SET_LEGAL_EFFECT_DATE: "Fecha fijada a mano",
    e.DecisionAction.RESOLVE_POSITION: "Puesto asignado a organización",
    e.DecisionAction.DISMISS: "Descartada sin decidir",
    # Eventos de personal
    e.EventType.DESIGNATION: "Designación",
    e.EventType.APPOINTMENT: "Nombramiento",
    e.EventType.ACTING_ASSIGNMENT: "Encargatura",
    e.EventType.ADDITIONAL_RESPONSIBILITY: "Encargo adicional",
    e.EventType.ACCEPT_RESIGNATION: "Aceptación de renuncia",
    e.EventType.END_DESIGNATION: "Conclusión de designación",
    e.EventType.END_ACTING_ASSIGNMENT: "Fin de encargatura",
    e.EventType.TERMINATION: "Cese",
    e.EventType.DELEGATION: "Delegación",
    e.EventType.OTHER_PERSONNEL_ACTION: "Otra acción de personal",
    e.AssignmentKind.TITULAR: "Titular",
    e.AssignmentKind.ACTING: "Encargado",
    e.AssignmentKind.TEMPORARY: "Temporal",
    e.AssignmentKind.BOARD_MEMBERSHIP: "Miembro de directorio",
    e.AssignmentKind.UNKNOWN: "Modalidad no expresada",
    e.AssignmentEffect.START: "inicio",
    e.AssignmentEffect.END: "término",
    e.AssignmentEffect.MODIFY: "modificación",
    e.AssignmentEffect.NONE: "sin efecto",
    e.ParticipantRole.APPOINTEE: "Designada/o",
    e.ParticipantRole.RESIGNING_PERSON: "Renunciante",
    e.ParticipantRole.AFFECTED_PERSON: "Persona afectada",
    e.ParticipantRole.AFFECTED_PERSON_RECITAL_CANDIDATE: (
        "Afectada según considerandos (sin confirmar)"
    ),
    e.ParticipantRole.AFFECTED_PERSON_RECITAL_CORROBORATED: (
        "Afectada según considerandos (corroborada)"
    ),
    e.ParticipantRole.RETURNING_HOLDER: "Titular que retorna",
    e.ParticipantRole.ISSUING_ORGANIZATION: "Organización emisora",
    e.DateStatus.EXPLICIT: "expresada",
    e.DateStatus.DERIVED: "derivada por norma",
    e.DateStatus.INFERRED: "inferida",
    e.DateStatus.NOT_STATED: "no expresada",
    e.DateStatus.CONDITIONAL: "condicional",
    # Identidad
    e.ResolutionStatus.UNRESOLVED: "Sin resolver",
    e.ResolutionStatus.CANDIDATE_MATCH: "Candidata por nombre",
    e.ResolutionStatus.AUTO_LINKED: "Vinculada automáticamente",
    e.ResolutionStatus.IDENTIFIER_LINKED: "Vinculada por identificador",
    e.ResolutionStatus.PRECEDENT_LINKED: "Vinculada por precedente",
    e.ResolutionStatus.OFFICE_CORROBORATED: "Corroborada por oficio",
    e.ResolutionStatus.HUMAN_CONFIRMED: "Confirmada por revisor",
    e.ResolutionStatus.HUMAN_REJECTED: "Rechazada por revisor",
    e.ResolutionStatus.MERGED: "Fusionada",
    e.ResolutionStatus.SPLIT: "Separada",
    # Afirmaciones
    e.ReviewStatus.CANDIDATE: "Candidata",
    e.ReviewStatus.AUTO_ACCEPTED: "Aceptada automáticamente",
    e.ReviewStatus.HUMAN_ACCEPTED: "Aceptada por revisor",
    e.ReviewStatus.HUMAN_REJECTED: "Rechazada por revisor",
    e.ReviewStatus.SUPERSEDED: "Reemplazada",
    # Recolección
    e.CrawlRunStatus.RUNNING: "En curso",
    e.CrawlRunStatus.COMPLETED: "Completa",
    e.CrawlRunStatus.PARTIAL: "Parcial",
    e.CrawlRunStatus.FAILED: "Con fallo",
    e.CrawlItemStatus.DISCOVERED: "Descubierto",
    e.CrawlItemStatus.SKIPPED_NOT_RELEVANT: "Excluido",
    e.CrawlItemStatus.ALREADY_PRESENT: "Ya existente",
    e.CrawlItemStatus.INGESTED: "Ingerido",
    e.CrawlItemStatus.INGESTED_PDF_PENDING: "Ingerido · PDF pendiente",
    e.CrawlItemStatus.RETRY_PENDING: "Por reintentar",
    e.CrawlItemStatus.FAILED: "Con fallo",
    e.Relevance.RELEVANT: "Personal",
    e.Relevance.NOT_RELEVANT: "No es de personal",
    e.Relevance.UNDECIDED: "Sin catalogar",
    # Contexto web
    e.WebDocumentKind.NEWS_ARTICLE: "Nota de prensa",
    e.WebDocumentKind.SOCIAL_POST: "Publicación en red social",
    e.WebDocumentKind.SOCIAL_PROFILE: "Perfil en red social",
    e.WebDocumentKind.INSTITUTIONAL_NEWS: "Nota institucional",
    e.WebDocumentKind.OTHER: "Otro documento web",
    e.WebBodyScope.FULL: "Texto completo",
    e.WebBodyScope.PARTIAL_PAYWALL: "Texto parcial (muro de pago)",
    e.WebBodyScope.METADATA_ONLY: "Solo metadatos",
}

_TONES: dict[str, Tone] = {
    e.ReviewTaskStatus.PENDING: "pending",
    e.ReviewTaskStatus.RESOLVED: "ok",
    e.ReviewTaskStatus.DISMISSED: "neutral",
    e.ReviewTaskType.EXTRACTION_CONFLICT: "danger",
    e.ReviewTaskType.SOURCE_DISCREPANCY: "danger",
    e.ReviewTaskType.WEB_DISCREPANCY: "danger",
    e.CrawlRunStatus.RUNNING: "info",
    e.CrawlRunStatus.COMPLETED: "ok",
    e.CrawlRunStatus.PARTIAL: "pending",
    e.CrawlRunStatus.FAILED: "danger",
    e.CrawlItemStatus.INGESTED: "ok",
    e.CrawlItemStatus.ALREADY_PRESENT: "info",
    e.CrawlItemStatus.INGESTED_PDF_PENDING: "pending",
    e.CrawlItemStatus.RETRY_PENDING: "pending",
    e.CrawlItemStatus.FAILED: "danger",
    e.Relevance.RELEVANT: "accent",
    e.Relevance.UNDECIDED: "pending",
    e.ResolutionStatus.UNRESOLVED: "pending",
    e.ResolutionStatus.CANDIDATE_MATCH: "pending",
    e.ResolutionStatus.HUMAN_CONFIRMED: "ok",
    e.ResolutionStatus.IDENTIFIER_LINKED: "ok",
    e.ResolutionStatus.PRECEDENT_LINKED: "ok",
    e.ResolutionStatus.OFFICE_CORROBORATED: "ok",
    e.ResolutionStatus.AUTO_LINKED: "info",
    e.ResolutionStatus.HUMAN_REJECTED: "danger",
    e.ReviewStatus.CANDIDATE: "pending",
    e.ReviewStatus.AUTO_ACCEPTED: "info",
    e.ReviewStatus.HUMAN_ACCEPTED: "ok",
    e.ReviewStatus.HUMAN_REJECTED: "danger",
    e.ParticipantRole.AFFECTED_PERSON_RECITAL_CANDIDATE: "pending",
    e.ParticipantRole.AFFECTED_PERSON_RECITAL_CORROBORATED: "ok",
}

# Nombre legible de cada tipo de sección, para cuando la evidencia no lleva
# etiqueta de artículo. Decir "bloque de firma" explica por sí solo por qué la
# cita es únicamente un nombre; "sin etiqueta de artículo" no explicaba nada.
SECTION_TYPE_LABEL: dict[e.SectionType, str] = {
    e.SectionType.SUMMARY: "sumilla",
    e.SectionType.DOC_TYPE: "tipo de documento",
    e.SectionType.DOC_NUMBER: "número del documento",
    e.SectionType.ISSUE_LINE: "línea de fecha y lugar",
    e.SectionType.VISTOS: "sección de vistos",
    e.SectionType.CONSIDERANDO: "considerando",
    e.SectionType.RESOLVE_HEADER: "encabezado resolutivo",
    e.SectionType.ARTICLE: "artículo",
    e.SectionType.ARTICLE_BODY: "cuerpo de artículo",
    e.SectionType.ARTICLE_LIST_ITEM: "ítem de artículo colectivo",
    e.SectionType.ARTICLE_TABLE_HEADER: "cabecera de tabla",
    e.SectionType.ARTICLE_TABLE_ROW: "fila de tabla de artículo",
    e.SectionType.CLOSING: "fórmula de cierre",
    e.SectionType.SIGNATURE: "bloque de firma",
    e.SectionType.PUBLICATION_CODE: "código de publicación",
    e.SectionType.ANNEX: "anexo",
}

AUTHORITY_LABEL: dict[e.SourceAuthority, str] = {
    e.SourceAuthority.OFFICIAL_GAZETTE: "diario oficial",
    e.SourceAuthority.ISSUING_ENTITY: "entidad emisora",
    e.SourceAuthority.MIRROR: "copia de terceros",
    e.SourceAuthority.PRESS: "prensa (contexto)",
    e.SourceAuthority.SOCIAL_MEDIA: "red social (contexto)",
    e.SourceAuthority.OTHER_WEB: "web (contexto)",
}


def _code(value: object) -> str:
    if value is None:
        return ""
    return str(value.value) if isinstance(value, StrEnum) else str(value)


def label(value: object) -> str:
    """Texto para el revisor; si el código no está catalogado, el código tal cual."""
    code = _code(value)
    return _LABELS.get(code, code.replace("_", " ").capitalize() if code.isupper() else code)


def tone(value: object) -> Tone:
    return _TONES.get(_code(value), "neutral")


def code(value: object) -> str:
    return _code(value)
