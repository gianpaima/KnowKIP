"""Render de la mesa de revisión: entorno Jinja, recursos estáticos y parciales.

Las páginas se renderizan en el servidor y funcionan sin JavaScript. Cuando la
petición viene de htmx (cabecera `HX-Request`) se devuelve solo el fragmento que
se va a sustituir; el mismo template sirve para la página completa.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from kipu_knowledge.interfaces.review_ui import labels

UI_DIR = Path(__file__).parent
STATIC_DIR = UI_DIR / "static"
STATIC_PREFIX = "/review/static"

# Navegación principal: (clave, url, texto). La clave marca `aria-current`.
NAV: tuple[tuple[str, str, str], ...] = (
    ("tasks", "/review", "Tareas"),
    ("dispatch", "/review/dispatch", "Despacho en lote"),
    ("persons", "/review/persons", "Personas"),
    ("signals", "/review/signals", "Señales"),
    ("cases", "/review/cases", "Casos"),
    ("crawls", "/review/crawls", "Ingestas"),
    ("history", "/review/history", "Historial"),
)


@lru_cache(maxsize=64)
def _fingerprint(relative: str) -> str:
    """Huella corta del contenido: invalida la caché del navegador al cambiar."""
    data = (STATIC_DIR / relative).read_bytes()
    return hashlib.sha256(data).hexdigest()[:12]


def static_url(relative: str) -> str:
    return f"{STATIC_PREFIX}/{relative}?v={_fingerprint(relative)}"


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return singular if count == 1 else (plural or f"{singular}s")


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(UI_DIR / "templates"),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals.update(static_url=static_url, nav_items=NAV)
    env.filters.update(
        label=labels.label,
        tone=labels.tone,
        code=labels.code,
        plural=_plural,
    )
    return env


ENV = _env()


def is_htmx(request: Request | None) -> bool:
    return request is not None and request.headers.get("hx-request") == "true"


def render(
    template: str,
    *,
    request: Request | None = None,
    nav: str | None = None,
    status_code: int = 200,
    **context: Any,
) -> HTMLResponse:
    html = ENV.get_template(template).render(nav=nav, request=request, **context)
    response = HTMLResponse(html, status_code=status_code)
    if request is not None:
        # La misma URL responde página completa o fragmento según la cabecera:
        # las cachés intermedias no deben confundirlas.
        response.headers["Vary"] = "HX-Request"
    return response
