"""Redacción de identificadores para la API pública (regla 6)."""

from __future__ import annotations

from kipu_knowledge.adapters.extraction.patterns import (
    IDENTIFIER_MASK,
    extract_person_identifiers,
    redact_person_identifiers,
)
from kipu_knowledge.interfaces.api.privacy import redact
from kipu_knowledge.interfaces.api.serializers import public_text


def test_labelled_dni_is_masked_and_the_label_kept():
    text = "Designar a JUAN PÉREZ, identificado con DNI N° 23952017, como Director"
    redacted, changed = redact_person_identifiers(text)
    assert changed
    assert "23952017" not in redacted
    assert f"DNI N° {IDENTIFIER_MASK}" in redacted
    assert redacted.startswith("Designar a JUAN PÉREZ")


def test_redaction_covers_exactly_what_the_extractor_recognises():
    text = "con D.N.I. 07926665 y Carné de Extranjería N° 001234567; correlativo 12345678"
    redacted, _ = redact_person_identifiers(text)
    for _scheme, value, _start, _end in extract_person_identifiers(text):
        assert value not in redacted
    # Un número suelto no es un identificador: no se toca (ni se inventa uno).
    assert "12345678" in redacted


def test_text_without_identifiers_is_unchanged():
    text = "Aceptar la renuncia formulada por la señora ANA LÓPEZ"
    assert redact_person_identifiers(text) == (text, False)


def test_table_values_are_masked_by_declared_value():
    """En un colectivo en tabla el DNI va en su columna, sin la etiqueta."""
    row = "MARÍA QUISPE | 41345673 | SUNAT"
    redacted, changed = public_text(row, ["41345673"])
    assert changed
    assert redacted == f"MARÍA QUISPE | {IDENTIFIER_MASK} | SUNAT"


def test_deep_redaction_reaches_nested_strings_only():
    payload = {
        "items": [{"quoted_text": "DNI N° 23952017", "count": 3}],
        "note": ("DNI 07926665",),
        "ok": True,
    }
    assert redact(payload) == {
        "items": [{"quoted_text": f"DNI N° {IDENTIFIER_MASK}", "count": 3}],
        "note": [f"DNI {IDENTIFIER_MASK}"],
        "ok": True,
    }
