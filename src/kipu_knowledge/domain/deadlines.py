"""Cálculo puro de plazos legales en días hábiles para SAIP y denuncias (Perú)."""

from __future__ import annotations

from datetime import date, timedelta

from kipu_knowledge.domain import enums as e

DEFAULT_DEADLINE_DAYS: dict[e.FilingChannel, int] = {
    e.FilingChannel.SAIP_TRANSPARENCIA: 10,  # Ley 27806 (TUO DS 021-2019-JUS)
    e.FilingChannel.CONTRALORIA_SINAD: 30,
    e.FilingChannel.PCM_DENUNCIAS: 30,
    e.FilingChannel.OCI_ENTIDAD: 30,
    e.FilingChannel.FISCALIA: 30,
    e.FilingChannel.OTRO: 15,
}


def default_deadline_days(channel: e.FilingChannel) -> int:
    return DEFAULT_DEADLINE_DAYS.get(channel, 15)


def add_business_days(start: date, business_days: int) -> date:
    """Suma `business_days` días hábiles (lunes a viernes) a partir de `start`."""
    if business_days <= 0:
        return start
    current = start
    added = 0
    while added < business_days:
        current += timedelta(days=1)
        if current.weekday() < 5:
            added += 1
    return current


def business_days_remaining(due_date: date, today: date) -> int:
    """Días hábiles entre `today` y `due_date` (negativo si ya venció)."""
    if due_date == today:
        return 0
    step = 1 if due_date > today else -1
    current = today
    count = 0
    while current != due_date:
        current += timedelta(days=step)
        if current.weekday() < 5:
            count += step
    return count
