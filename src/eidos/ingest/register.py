"""Document registration: checksum, storage (hard link when possible), Document + DocumentVersion rows."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import uuid
from pathlib import Path

from sqlalchemy import select

from eidos.db.models import Document, DocumentVersion
from eidos.db.session import session_scope
from eidos.registry import get_profile
from eidos.storage import get_storage, keys

log = logging.getLogger("eidos.ingest")

_HASH_CHUNK = 4 * 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_HASH_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def count_pages(path: Path) -> tuple[int, str]:
    """(page_count, opener). PyMuPDF first, pikepdf (qpdf) as fallback for files MuPDF cannot open."""
    err = None
    try:
        import pymupdf

        with pymupdf.open(path) as d:
            return d.page_count, "pymupdf"
    except Exception as e:  # noqa: BLE001
        err = e
    try:
        import pikepdf

        with pikepdf.open(path) as pdf:
            return len(pdf.pages), "pikepdf"
    except Exception as e:
        raise ValueError(f"cannot open PDF {path}: pymupdf: {err!r}; pikepdf: {e!r}") from e


def _store_source(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        shutil.copyfile(src, tmp)
        tmp.replace(dst)
        return "copy"


def register_document(path: str | Path, page_offset: int = 0, profile_key: str = "generic",
                      title: str | None = None) -> uuid.UUID:
    """Register a PDF and return its DocumentVersion id. Same file (sha256) -> existing version id."""
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(src)
    checksum = sha256_file(src)
    with session_scope() as s:
        existing = s.scalar(select(DocumentVersion).where(DocumentVersion.checksum == checksum)
                            .order_by(DocumentVersion.created_at).limit(1))
        if existing is not None:
            storage = get_storage()
            if not storage.exists(existing.source_uri):  # storage wiped/moved: restore the source file
                _store_source(src, storage.local_path(existing.source_uri))
            log.info("already registered: %s -> version %s", src.name, existing.id)
            return existing.id
        prof = get_profile(profile_key, s)
        if not prof:
            raise ValueError(f"processing profile {profile_key!r} not found - run `eidos seed`")

    n_pages, opener = count_pages(src)
    vid = uuid.uuid4()
    storage = get_storage()
    key = keys(vid)["source"]
    how = _store_source(src, storage.local_path(key))
    uri = storage.scheme + key
    with session_scope() as s:
        doc = Document(filename=src.name, title=title or src.stem, checksum_sha256=checksum, storage_uri=uri,
                       mime_type="application/pdf", size_bytes=src.stat().st_size, total_pages=n_pages,
                       status="registered",
                       metadata_={"original_path": str(src), "stored_as": how, "opened_with": opener})
        s.add(doc)
        s.flush()
        s.add(DocumentVersion(id=vid, document_id=doc.id, checksum=checksum, source_uri=uri,
                              page_offset=int(page_offset or 0), processing_profile_id=uuid.UUID(prof["id"]),
                              status="registered",
                              metadata_={"page_count": n_pages, "profile_key": profile_key}))
    log.info("registered %s (%d pages, %s) -> version %s", src.name, n_pages, how, vid)
    return vid
