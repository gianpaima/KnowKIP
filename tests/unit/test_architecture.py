"""Reglas de dependencia entre capas (AGENTS.md, "Convenciones arquitectónicas").

Se comprueban leyendo los imports con `ast`, sin ejecutar nada:

- `domain/` es puro: solo biblioteca estándar, pydantic y el propio dominio.
- `application/` depende de los adaptadores solo a través de una lista cerrada.
  Cada entrada es una excepción consciente; una dependencia nueva hace fallar
  esta prueba y obliga a decidir si va aquí, en un Protocol de
  `domain/contracts.py` o en `bootstrap.py`.
- Las afirmaciones y sus evidencias se construyen solo en `application/evidence.py`
  (regla 2: un único punto donde se exige la evidencia).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "kipu_knowledge"

# application/ -> adapters/: excepciones documentadas.
# - db.models: el ORM es el modelo de persistencia compartido (sin repositorios
#   a propósito: refactor conservador, ver docs/architecture.md).
# - Implementaciones por defecto que los servicios construyen si no se inyectan
#   (parser, extractor, resolver, fuente, fetcher, RDF).
# - Errores y helpers puros de parsing que la aplicación clasifica o reutiliza.
ALLOWED_APPLICATION_ADAPTER_IMPORTS = {
    "kipu_knowledge.adapters.db",
    "kipu_knowledge.adapters.db.models",
    "kipu_knowledge.adapters.extraction",
    "kipu_knowledge.adapters.extraction.deterministic",
    "kipu_knowledge.adapters.extraction.web_llm",
    "kipu_knowledge.adapters.parsing.html_parser",
    "kipu_knowledge.adapters.parsing.listing_parser",
    "kipu_knowledge.adapters.parsing.web_parser",
    "kipu_knowledge.adapters.rdf.projection",
    "kipu_knowledge.adapters.rdf.validation",
    "kipu_knowledge.adapters.resolution.resolver",
    "kipu_knowledge.adapters.sources.elperuano",
    "kipu_knowledge.adapters.sources.http_capture",
}


def _modules(layer: str) -> list[Path]:
    return sorted((PACKAGE / layer).rglob("*.py"))


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


@pytest.mark.parametrize("path", _modules("domain"), ids=lambda p: p.name)
def test_domain_is_pure(path: Path):
    stdlib = sys.stdlib_module_names
    for module in _imports(path):
        root = module.split(".")[0]
        assert (
            root in stdlib
            or root == "pydantic"
            or module == "__future__"
            or module.startswith("kipu_knowledge.domain")
        ), f"{path.name} importa {module}: el dominio no depende de infraestructura"


@pytest.mark.parametrize("path", _modules("application"), ids=lambda p: p.name)
def test_application_reaches_adapters_only_through_the_allowlist(path: Path):
    for module in _imports(path):
        if module.startswith("kipu_knowledge.adapters"):
            assert module in ALLOWED_APPLICATION_ADAPTER_IMPORTS, (
                f"{path.name} importa {module}: añade un Protocol o pasa por bootstrap"
            )
        assert not module.startswith("kipu_knowledge.interfaces"), (
            f"{path.name} importa {module}: la aplicación no conoce sus interfaces"
        )


def test_no_layer_below_interfaces_imports_fastapi_or_typer():
    for layer in ("domain", "application"):
        for path in _modules(layer):
            for module in _imports(path):
                root = module.split(".")[0]
                assert root not in {"fastapi", "starlette", "typer", "jinja2"}, (
                    f"{layer}/{path.name} importa {module}"
                )


def _constructs(path: Path, class_names: set[str]) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in class_names:
                hits.append(f"{path.name}:{node.lineno} {name}(...)")
    return hits


def test_assertions_and_evidence_are_built_in_one_place():
    allowed = {PACKAGE / "application" / "evidence.py"}
    offenders = [
        hit
        for path in PACKAGE.rglob("*.py")
        if path not in allowed
        for hit in _constructs(path, {"Assertion", "EvidenceSpan"})
    ]
    assert not offenders, "construcción directa fuera de application/evidence.py: " + ", ".join(
        offenders
    )


def test_review_tasks_are_opened_in_one_place():
    allowed = {PACKAGE / "application" / "review_tasks.py"}
    offenders = [
        hit
        for path in PACKAGE.rglob("*.py")
        if path not in allowed
        for hit in _constructs(path, {"ReviewTask"})
    ]
    assert not offenders, "ReviewTask fuera de application/review_tasks.py: " + ", ".join(
        offenders
    )
