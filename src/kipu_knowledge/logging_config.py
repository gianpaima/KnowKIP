"""Configuración de logging de los puntos de entrada (CLI y API).

Los módulos solo piden `logging.getLogger(__name__)`; aquí se decide adónde va y
con qué formato. Las bibliotecas no configuran logging: lo hacen los ejecutables.
El nivel sale de `KIPU_LOG_LEVEL` (INFO por defecto).
"""

from __future__ import annotations

import logging
import os

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def configure_logging(level: str | None = None) -> None:
    """Idempotente, y no pisa una configuración previa (uvicorn, pytest)."""
    resolved = (level or os.environ.get("KIPU_LOG_LEVEL") or "INFO").upper()
    if not logging.getLogger().handlers:
        logging.basicConfig(format=_FORMAT)
    logging.getLogger("kipu_knowledge").setLevel(resolved)
