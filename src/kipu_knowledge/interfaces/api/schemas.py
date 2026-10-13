"""Modelos de petición de la API pública.

Describen en el esquema OpenAPI lo que cada endpoint de escritura acepta. Las
respuestas siguen construyéndose en `serializers.py` y pasan por la redacción
de identificadores (`privacy.py`, regla 6).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DecisionRequest(BaseModel):
    """Decisión humana sobre una tarea de revisión."""

    model_config = ConfigDict(extra="ignore")

    action: str = Field(
        "",
        description="Una de DecisionAction (LINK_ENTITY, CREATE_ENTITY, ACCEPT, REJECT, ...).",
        examples=["LINK_ENTITY"],
    )
    reviewer: str | None = Field(None, description="Quién decide; queda en ReviewDecision.")
    payload: dict[str, Any] | None = Field(
        None,
        description=(
            "Datos de la acción: entity_id, organization_id, preferred_name, scope "
            "(office|global), create_precedent, legal_effect_from (AAAA-MM-DD)."
        ),
        examples=[{"entity_id": "9fd25b5b280a41c483921d4778cebd50", "scope": "office"}],
    )
    notes: str | None = Field(None, description="Motivo auditable de la decisión.")
