"""Pluggable object storage. URIs look like  file://<relative key>  (an S3/MinIO adapter can implement the
same interface later). Keys are deterministic so re-processing overwrites instead of duplicating."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from eidos.settings import get_settings


class Storage(Protocol):
    def put_bytes(self, key: str, data: bytes) -> str: ...
    def get_bytes(self, uri: str) -> bytes: ...
    def exists(self, uri: str) -> bool: ...
    def local_path(self, uri: str) -> Path: ...


class FileStorage:
    scheme = "file://"

    def __init__(self, root: Path | None = None):
        self.root = Path(root or get_settings().storage_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, uri_or_key: str) -> Path:
        key = uri_or_key.removeprefix(self.scheme)
        p = (self.root / key).resolve()
        if self.root not in p.parents and p != self.root:
            raise ValueError(f"key escapes storage root: {uri_or_key}")
        return p

    def put_bytes(self, key: str, data: bytes) -> str:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)
        return self.scheme + key

    def put_json(self, key: str, obj) -> str:
        return self.put_bytes(key, json.dumps(obj, ensure_ascii=False, default=str).encode())

    def get_bytes(self, uri: str) -> bytes:
        return self._path(uri).read_bytes()

    def get_json(self, uri: str):
        return json.loads(self.get_bytes(uri))

    def exists(self, uri: str) -> bool:
        return self._path(uri).exists()

    def local_path(self, uri: str) -> Path:
        return self._path(uri)


def keys(version_id) -> dict[str, str]:
    """Canonical key layout (use these so every stage agrees)."""
    v = f"versions/{version_id}"
    return {
        "source": f"{v}/source.pdf",
        "page_render": f"{v}/pages/{{page:05d}}/render.png",
        "page_thumb": f"{v}/pages/{{page:05d}}/thumb.png",
        "page_words": f"{v}/pages/{{page:05d}}/words.json",
        "page_pdf": f"{v}/pages/{{page:05d}}/page.pdf",
        "region_crop": f"{v}/pages/{{page:05d}}/regions/{{region_id}}.png",
        "docling_raw": f"{v}/docling/{{name}}.json",
        "run_raw": f"{v}/runs/{{run_id}}/raw.json",
        "run_validated": f"{v}/runs/{{run_id}}/validated.json",
        "validate_report": f"{v}/reports/validate.json",
        # Evidence RAG: optional float16 copy of a ColQwen multivector (profile visual.cache_vectors)
        "visual_vectors": f"{v}/visual/{{content_hash}}.npy",
    }


_default: FileStorage | None = None


def get_storage() -> FileStorage:
    global _default
    if _default is None:
        _default = FileStorage()
    return _default
