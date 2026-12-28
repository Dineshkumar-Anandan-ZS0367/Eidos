"""JSON Schemas of the exported JSONL record types (src/eidos/export/schemas/*.schema.json)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"

# exported file -> schema name
FILE_SCHEMAS: dict[str, str] = {
    "page_manifest.jsonl": "page_manifest",
    "extraction_records.jsonl": "extraction_record",
    "nodes.jsonl": "node",
    "edges.jsonl": "edge",
    "evidence_ledger.jsonl": "evidence",
    "review_queue.jsonl": "review_item",
}


@lru_cache
def schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text())


@lru_cache
def validator(name: str) -> Draft202012Validator:
    s = schema(name)
    Draft202012Validator.check_schema(s)
    return Draft202012Validator(s)


def errors(name: str, record: dict, limit: int = 5) -> list[str]:
    """Readable schema errors for one record (empty when valid)."""
    out = []
    for e in validator(name).iter_errors(record):
        out.append(f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"[:300])
        if len(out) >= limit:
            break
    return out
