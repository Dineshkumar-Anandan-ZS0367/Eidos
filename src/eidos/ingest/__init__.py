"""Ingest: document registration + page stages (register_pages, render, triage).

`register_document` is imported lazily so worker processes importing `eidos.ingest.workers` stay light.
"""

from __future__ import annotations

import uuid
from pathlib import Path


def register_document(path: str | Path, page_offset: int = 0, profile_key: str = "generic",
                      title: str | None = None) -> uuid.UUID:
    from eidos.ingest.register import register_document as _register

    return _register(path, page_offset=page_offset, profile_key=profile_key, title=title)


__all__ = ["register_document"]
