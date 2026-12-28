"""Audit trail helper: one call per user action, written in the caller's transaction.

    from eidos.audit import record
    record(s, "chat.delete", "chat", chat.id, f"Deleted chat “{chat.title}”", {"messages": 4}, request=request)

Never pass secrets in details. Reading: list_entries(...) (Admin → Audit, GET /api/admin/audit)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from eidos.db.models import AuditLog

_SECRET_KEYS = ("api_key", "secret", "password", "token")


def _scrub(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: ("***" if any(x in k.lower() for x in _SECRET_KEYS) else _scrub(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [_scrub(x) for x in v]
    if isinstance(v, (uuid.UUID, datetime)):
        return str(v)
    return v


def client_info(request) -> dict:
    if request is None:
        return {}
    try:
        ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
            request.client.host if request.client else None)
        return {"ip": ip, "user_agent": (request.headers.get("user-agent") or "")[:300]}
    except Exception:  # noqa: BLE001 - auditing must never break the action
        return {}


def record(s: Session, action: str, target_kind: str | None, target_id: Any, summary: str,
           details: dict | None = None, *, request=None, actor: str = "user") -> AuditLog:
    row = AuditLog(actor=actor, action=action, target_kind=target_kind,
                   target_id=str(target_id) if target_id is not None else None, summary=summary[:2000],
                   details=_scrub(details or {}), client=client_info(request))
    s.add(row)
    s.flush()
    return row


def list_entries(s: Session, *, action: str | None = None, q: str | None = None, target_id: str | None = None,
                 limit: int = 100, before: datetime | None = None) -> list[dict]:
    stmt = select(AuditLog).order_by(AuditLog.at.desc(), AuditLog.id.desc())
    if action:
        stmt = stmt.where(AuditLog.action.like(action.rstrip("*") + "%") if action.endswith("*")
                          else AuditLog.action == action)
    if target_id:
        stmt = stmt.where(AuditLog.target_id == target_id)
    if q:
        stmt = stmt.where(or_(AuditLog.summary.ilike(f"%{q}%"), AuditLog.action.ilike(f"%{q}%")))
    if before:
        stmt = stmt.where(AuditLog.at < before)
    rows = s.scalars(stmt.limit(max(1, min(limit, 500)))).all()
    return [{"id": str(r.id), "at": r.at.isoformat() if r.at else None, "actor": r.actor, "action": r.action,
             "target_kind": r.target_kind, "target_id": r.target_id, "summary": r.summary, "details": r.details,
             "client": r.client} for r in rows]
