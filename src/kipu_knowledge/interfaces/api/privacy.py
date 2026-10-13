"""Regla 6 en la API pública: ningún identificador personal sale por /v1.

El DNI sirve para resolver identidad y vive en `person_identifier`; nunca se
proyecta a RDF ni se expone por la API. Pero también aparece *dentro del texto*
de las resoluciones ("…identificado con DNI N° 12345678…"), y las respuestas de
hechos citan ese texto. Aquí se redacta toda cadena de una respuesta JSON antes
de serializarla: es la última barrera, independiente de qué campo la lleve.

La cita íntegra sigue siendo verificable —su sha256 se publica tal cual—
contra la captura, que solo se sirve en la mesa de revisión interna (/review).
"""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from kipu_knowledge.adapters.extraction.patterns import redact_person_identifiers


def redact(value: Any) -> Any:
    """Copia de `value` con los identificadores de cualquier cadena enmascarados."""
    if isinstance(value, str):
        return redact_person_identifiers(value)[0]
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [redact(item) for item in value]
    return value


class RedactingJSONResponse(JSONResponse):
    """JSONResponse por defecto de la app: redacta antes de serializar."""

    def render(self, content: Any) -> bytes:
        return super().render(redact(content))
