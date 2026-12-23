"""Mesa de revisión humana (server-rendered: Jinja2 + htmx, bajo /review)."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles


def install(app: FastAPI) -> None:
    """Monta la mesa de revisión en la app: rutas, estáticos y cabeceras."""
    from kipu_knowledge.interfaces.review_ui.civic_routes import civic_router
    from kipu_knowledge.interfaces.review_ui.rendering import STATIC_DIR, STATIC_PREFIX
    from kipu_knowledge.interfaces.review_ui.routes import router
    from kipu_knowledge.interfaces.review_ui.security import review_security_middleware

    app.mount(STATIC_PREFIX, StaticFiles(directory=STATIC_DIR), name="review-static")
    app.include_router(router)
    app.include_router(civic_router)
    app.middleware("http")(review_security_middleware)
