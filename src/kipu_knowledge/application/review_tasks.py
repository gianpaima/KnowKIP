"""Apertura de tareas de revisión humana.

Las extracciones de identidad, las fechas no expresadas y los conflictos no se
resuelven solos: abren una `ReviewTask`. Este es el único constructor, para que
toda tarea nazca con tipo, objetivo, motivo legible y prioridad.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from kipu_knowledge.adapters.db import models as m
from kipu_knowledge.domain import enums as e

DEFAULT_PRIORITY = 3  # 1 = máxima


def open_review_task(
    session: Session,
    *,
    task_type: e.ReviewTaskType,
    target_type: e.EntityKind,
    target_id: str,
    reason: str,
    priority: int = DEFAULT_PRIORITY,
) -> m.ReviewTask:
    task = m.ReviewTask(
        task_type=task_type,
        target_type=target_type,
        target_id=target_id,
        reason=reason,
        priority=priority,
    )
    session.add(task)
    session.flush()
    return task
