"""Cabeceras de seguridad y defensa CSRF de la mesa de revisión (/review).

- **CSP estricta** en las páginas propias: solo scripts, estilos y marcos del
  mismo origen, sin nada en línea ni `eval`. Las plantillas no llevan `style=`
  ni `<script>` en línea y htmx se configura con `allowEval: false`.
- **Capturas crudas** (`/review/artifacts/{id}/raw`): se dejan intactas. Ese
  endpoint fija su propia CSP `sandbox` (regla 6) y debe poder mostrarse dentro
  del iframe de la página de tarea, así que no recibe `frame-ancestors 'none'`.
- **CSRF sin sesiones**: no hay cookies que robar, pero un formulario de otro
  sitio podría hacer que el navegador de un revisor registre decisiones. Se
  rechaza cualquier POST que el navegador declare de otro sitio (`Sec-Fetch-Site`)
  o cuyo `Origin` no sea este host. Sin ninguna de las dos cabeceras —clientes
  que no son navegadores: pruebas, curl— no hay navegador del que abusar.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from fastapi.responses import PlainTextResponse

REVIEW_PREFIX = "/review"
RAW_PREFIX = "/review/artifacts/"

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        # Las capturas (HTML y PDF) se previsualizan desde /review/artifacts.
        "frame-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SAME_SITE_FETCH = frozenset({"same-origin", "none"})


def _in_review(path: str) -> bool:
    return path == REVIEW_PREFIX or path.startswith(REVIEW_PREFIX + "/")


def is_same_origin(request: Request) -> bool:
    """¿El navegador declara que la petición nace de esta misma aplicación?"""
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site in _SAME_SITE_FETCH
    origin = request.headers.get("origin")
    if origin is not None:
        host = request.headers.get("host", "")
        return origin in (f"http://{host}", f"https://{host}")
    return True


async def review_security_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    path = request.url.path
    if not _in_review(path):
        return await call_next(request)

    if request.method in _UNSAFE_METHODS and not is_same_origin(request):
        return PlainTextResponse(
            "Solicitud rechazada: las decisiones solo se registran desde la propia mesa "
            "de revisión.",
            status_code=403,
        )

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if path.startswith(RAW_PREFIX):
        return response
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"
    )
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        response.headers.setdefault("X-Frame-Options", "DENY")
    return response
