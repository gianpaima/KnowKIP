"""Regla 6 sobre la API pública: los identificadores personales no salen por /v1.

El DNI sirve para resolver identidad y vive en `person_identifier`; la API no lo
expone en ninguna respuesta, ni como campo ni dentro de una cita. Se recorren
los endpoints de lectura sobre documentos que declaran identificadores (casos N
y P: colectivo en tabla con DNI por fila y DNI pegado al nombre) y se busca el
valor de cada identificador declarado en el JSON devuelto.
"""

from __future__ import annotations

from sqlalchemy import select
from tests.conftest import FIXTURES_DIR

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.application.ingest import IngestService

CODES_WITH_IDENTIFIERS = ["2540891-1", "2540969-1"]


def _responses(api_client, session) -> dict[str, str]:
    bodies: dict[str, str] = {}

    def get(url: str) -> None:
        response = api_client.get(url)
        assert response.status_code == 200, url
        bodies[url] = response.text

    get("/v1/documents?limit=200")
    get("/v1/events?limit=200")
    get("/v1/review-tasks?limit=500")
    get("/v1/identity-precedents")
    for (document_id,) in session.execute(select(m.LegalDocument.id)).all():
        get(f"/v1/documents/{document_id}")
    for (event_id,) in session.execute(select(m.PersonnelEvent.id)).all():
        get(f"/v1/events/{event_id}")
    for person_id, name in session.execute(select(m.Person.id, m.Person.preferred_name)).all():
        get(f"/v1/persons/{person_id}")
        get(f"/v1/persons/{person_id}/assignments")
        get(f"/v1/persons?name={name}")
    for (assertion_id,) in session.execute(select(m.Assertion.id).limit(300)).all():
        get(f"/v1/assertions/{assertion_id}")
    return bodies


def test_declared_identifiers_never_leave_through_the_public_api(
    api_client, ingested_session, store
):
    service = IngestService(ingested_session, store)
    for code in CODES_WITH_IDENTIFIERS:
        service.ingest_fixture(code, FIXTURES_DIR)
    ingested_session.commit()

    identifiers = ingested_session.execute(select(m.PersonIdentifier)).scalars().all()
    assert identifiers, "los casos N y P declaran identificadores: la prueba debe tener qué buscar"

    leaks = [
        (url, identifier.scheme, identifier.value_normalized)
        for url, body in _responses(api_client, ingested_session).items()
        for identifier in identifiers
        if identifier.value_normalized in body
    ]
    assert not leaks, f"identificadores expuestos por /v1: {leaks[:5]}"
