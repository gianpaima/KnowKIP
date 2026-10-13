"""Reloj civil del sistema.

Un único punto para "hoy": la fecha local del servidor, que es la que el
revisor tiene en mente cuando pregunta qué cargo ejerce alguien. Nunca es una
fecha efectiva de nada (regla 1): solo sirve para leer períodos ya afirmados.
"""

from __future__ import annotations

from datetime import date


def civil_today() -> date:
    """Fecha civil local del servidor (no UTC: un revisor en Lima a las 20:00
    no espera ver el día siguiente)."""
    return date.today()  # noqa: DTZ011 - deliberadamente local, ver docstring
