"""Upload handling: size/extension checks, images -> PDF (PyMuPDF), storage under uploads/<yyyymmdd>/, registration.

Images become PDF pages with PyMuPDF (`pymupdf.open(img).convert_to_pdf()`), one page per TIFF frame. With
combine_images all images of one request become ONE PDF (upload order); PDFs always stay separate documents.
The output is written deterministically (no new /ID, empty metadata dates) so the same images give the same
checksum and a re-upload is recognised as a duplicate."""

from __future__ import annotations

import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, UploadFile

from eidos.api.settings import IMAGE_EXTENSIONS, UPLOAD_EXTENSIONS, get_api_settings

_CHUNK = 1024 * 1024


@dataclass
class Incoming:
    filename: str
    ext: str
    path: Path  # temp copy of the upload


def safe_name(name: str, default: str = "document") -> str:
    stem = re.sub(r"[^\w.-]+", "_", Path(name or "").stem).strip("._")[:120]
    return stem or default


def ext_of(name: str) -> str:
    return Path(name or "").suffix.lower()


def check_extensions(files: list[UploadFile]) -> None:
    if not files:
        raise HTTPException(422, "no files uploaded")
    bad = [f.filename for f in files if ext_of(f.filename or "") not in UPLOAD_EXTENSIONS]
    if bad:
        raise HTTPException(415, f"unsupported file type: {', '.join(map(str, bad))}; "
                                 f"accepted: {', '.join(UPLOAD_EXTENSIONS)}")


def receive(files: list[UploadFile], tmp: Path) -> list[Incoming]:
    """Copy the uploads to tmp, enforcing the per-file size limit (413)."""
    max_bytes = int(get_api_settings().api_max_upload_mb) * 1024 * 1024
    out = []
    for i, f in enumerate(files):
        dst = tmp / f"{i:04d}{ext_of(f.filename)}"
        n = 0
        with open(dst, "wb") as fh:
            while chunk := f.file.read(_CHUNK):
                n += len(chunk)
                if n > max_bytes:
                    raise HTTPException(413, f"{f.filename} is larger than {get_api_settings().api_max_upload_mb} MB")
                fh.write(chunk)
        if n == 0:
            raise HTTPException(422, f"{f.filename} is empty")
        out.append(Incoming(f.filename or dst.name, ext_of(f.filename), dst))
    return out


def images_to_pdf(images: list[Incoming]) -> bytes:
    import pymupdf

    out = pymupdf.open()
    for im in images:
        try:
            src = pymupdf.open(str(im.path))
            pdf = pymupdf.open("pdf", src.convert_to_pdf())  # every frame of a multi-page TIFF
        except Exception as e:  # noqa: BLE001
            raise HTTPException(422, f"cannot read image {im.filename}: {e}") from None
        out.insert_pdf(pdf)
        pdf.close()
        src.close()
    data = out.tobytes(garbage=3, deflate=True, no_new_id=True)
    out.close()
    return data


def check_pdf(item: Incoming) -> None:
    from eidos.ingest.register import count_pages

    try:
        count_pages(item.path)
    except ValueError:
        raise HTTPException(422, f"{item.filename} is not a readable PDF") from None


def upload_dir() -> Path:
    from eidos.storage import get_storage

    d = get_storage().root / "uploads" / datetime.now().strftime("%Y%m%d")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _target(name: str) -> Path:
    d = upload_dir()
    p = d / f"{name}.pdf"
    if p.exists():
        p = d / f"{name}_{uuid.uuid4().hex[:6]}.pdf"
    return p


def plan_documents(items: list[Incoming], combine_images: bool) -> list[tuple[str, list[Incoming]]]:
    """[(output name, sources)] in upload order. PDFs: one each; images: one each, or one for all when combined."""
    plan: list[tuple[str, list[Incoming]]] = []
    images = [i for i in items if i.ext in IMAGE_EXTENSIONS]
    combined_at = None
    for it in items:
        if it.ext in IMAGE_EXTENSIONS and combine_images and len(images) > 1:
            if combined_at is None:
                combined_at = len(plan)
                plan.append((f"{safe_name(images[0].filename)}_combined", images))
            continue
        plan.append((safe_name(it.filename), [it]))
    return plan


def store(name: str, sources: list[Incoming]) -> Path:
    """Write one output PDF under uploads/<yyyymmdd>/ and return its path."""
    dst = _target(name)
    if len(sources) == 1 and sources[0].ext == ".pdf":
        check_pdf(sources[0])
        shutil.copyfile(sources[0].path, dst)
    else:
        dst.write_bytes(images_to_pdf(sources))
    return dst


def existing_version(checksum: str) -> str | None:
    from eidos.ui_data.read import _scalar

    v = _scalar("SELECT id FROM document_versions WHERE checksum = :c ORDER BY created_at LIMIT 1", c=checksum)
    return str(v) if v else None


def register(path: Path, title: str | None, page_offset: int) -> tuple[str, bool]:
    """(version_id, duplicate). register_document returns the existing version for a known checksum; we look the
    checksum up first to report duplicate: true (and drop the redundant upload copy)."""
    from eidos.ingest import register_document
    from eidos.ingest.register import sha256_file

    dup = existing_version(sha256_file(path))
    try:
        vid = register_document(path, page_offset=page_offset, title=title)
    except FileNotFoundError:
        raise HTTPException(500, "upload was not stored") from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if dup:
        path.unlink(missing_ok=True)  # the stored source (hard link / copy) of the version is kept
    return str(vid), bool(dup)


def tmp_dir() -> Path:
    from eidos.storage import get_storage

    base = get_storage().root / "uploads" / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=base))
