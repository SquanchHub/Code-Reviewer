"""``write_audit`` (V-6, workplan §4.2): one ``audit_log`` row per admin action, instructor
decision on a disputed score, and system model failure (F1, ``actor_id = None``).

It adds and flushes the row and leaves the commit to the caller, so the row lands in the same
transaction as the change it records: if the change rolls back, so does its audit row.

``detail`` holds what an admin needs to read the row (e.g. ``from_role``/``to_role``,
``from_band``/``to_band``). Never put a password, a token or a student's code or answer in it.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditLog

MAX_ACTION = 64
MAX_TARGET_TYPE = 32


def write_audit(
    db: Session,
    actor_id: int | None,
    action: str,
    target_type: str,
    target_id: int | None,
    detail: dict[str, Any] | None = None,
) -> AuditLog:
    if not action or len(action) > MAX_ACTION:
        raise ValueError(f"audit action must be 1-{MAX_ACTION} characters")
    if not target_type or len(target_type) > MAX_TARGET_TYPE:
        raise ValueError(f"audit target_type must be 1-{MAX_TARGET_TYPE} characters")
    row = AuditLog(
        actor_id=actor_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        detail_json=dict(detail or {}),
    )
    db.add(row)
    db.flush()
    return row
