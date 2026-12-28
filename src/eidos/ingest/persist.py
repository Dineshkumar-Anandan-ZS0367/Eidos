"""Batched persistence helpers for the ingest stages (10k+ pages: no per-page transactions)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from eidos.db.models import Page, PageAsset, ProcessingJob
from eidos.ids import stable_id

BATCH = 1000


def _batches(rows: list, n: int = BATCH):
    for i in range(0, len(rows), n):
        yield rows[i:i + n]


def upsert_pages(s: Session, rows: list[dict]) -> dict[int, uuid.UUID]:
    """Insert or update pages by (document_version_id, page_number). triage/stage_status are merged (||)
    so re-running register_pages keeps what later stages wrote. Returns {page_number: page_id}."""
    ids: dict[int, uuid.UUID] = {}
    t = Page.__table__
    for part in _batches(rows):
        for r in part:
            r.setdefault("id", stable_id("page", r["document_version_id"], r["page_number"]))
        stmt = pg_insert(t).values(part)
        stmt = stmt.on_conflict_do_update(
            index_elements=[t.c.document_version_id, t.c.page_number],
            set_={
                "pdf_page_index": stmt.excluded.pdf_page_index,
                "pack_page_number": stmt.excluded.pack_page_number,
                "printed_label": stmt.excluded.printed_label,
                "width": stmt.excluded.width,
                "height": stmt.excluded.height,
                "rotation": stmt.excluded.rotation,
                "processing_status": stmt.excluded.processing_status,
                "triage": t.c.triage.op("||")(stmt.excluded.triage),
                "stage_status": t.c.stage_status.op("||")(stmt.excluded.stage_status),
            },
        ).returning(t.c.id, t.c.page_number)
        for pid, pn in s.execute(stmt):
            ids[pn] = pid
    return ids


def update_pages(s: Session, rows: list[dict]) -> None:
    """Bulk UPDATE by primary key; each row is {"id": ..., <Page attribute>: value, ...}."""
    for part in _batches(rows):
        s.execute(update(Page), part)


def upsert_assets(s: Session, rows: list[dict]) -> None:
    t = PageAsset.__table__
    for part in _batches(rows):
        for r in part:
            r.setdefault("id", uuid.uuid4())
            r.setdefault("transformation_metadata", {})
        stmt = pg_insert(t).values(part)
        stmt = stmt.on_conflict_do_update(
            index_elements=[t.c.page_id, t.c.asset_type],
            set_={c: getattr(stmt.excluded, c) for c in
                  ("storage_uri", "mime_type", "width", "height", "dpi", "transformation_metadata")},
        )
        s.execute(stmt)


def insert_jobs(s: Session, *, document_id, version_id, stage: str, results: list[dict],
                page_ids: dict[int, uuid.UUID], started: datetime) -> None:
    """One processing_jobs row per page outcome (done / failed), written in batches."""
    now = datetime.now(UTC)
    rows = []
    for r in results:
        pid = page_ids.get(r["page_number"])
        if pid is None:
            continue
        rows.append({
            "id": uuid.uuid4(), "document_id": document_id, "document_version_id": version_id, "page_id": pid,
            "stage": stage, "status": "done" if r.get("ok") else "failed", "attempt_count": 1, "priority": 100,
            "input_reference": {"page_number": r["page_number"], "pdf_page_index": r.get("index")},
            "output_reference": {}, "error_details": None if r.get("ok") else {"error": r.get("error")},
            "started_at": started, "completed_at": now,
        })
    t = ProcessingJob.__table__
    for part in _batches(rows):
        s.execute(t.insert(), part)

