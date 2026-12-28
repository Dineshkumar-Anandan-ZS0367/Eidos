"""Deterministic identifiers (re-running a stage reproduces the same ids, so graph edges survive re-runs).

    stable_id(kind, *parts) -> uuid5(NAMESPACE, "kind|part|part|...")

Parts are normalised: UUIDs/ints/strings as text, floats rounded (bbox_key), dicts as sorted JSON, None as "".
Callers build a *natural key* from what identifies the thing in its source - never from row order alone:

    page          (version_id, page_number)
    region        (page_id, stage, region_type, subtype, bbox_key, label)
    object        (page_id, stage, object_type, subtype, source_ref | bbox_key, text_key, parent)
    entity        (version_id, entity_type_group, canonical_identifier)     digits preserved: P-101A != P-101B
    edge          (rel_type, src_kind, src_id, tgt_kind, tgt_id, qualifier)

Two genuinely different things can share a natural key (two identical "NOTE" labels at the same rounded box).
`IdScope` disambiguates them by an ordinal in emission order ("...#2"), which is deterministic because every
stage emits in a deterministic order (reading order / sorted geometry).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from typing import Any

NAMESPACE = uuid.UUID("6f1c2b9e-5d0a-4e8f-9a51-0e1d5c7b2a33")


def _norm(p: Any) -> str:
    if p is None:
        return ""
    if isinstance(p, float):
        return f"{p:.4f}"
    if isinstance(p, dict):
        return json.dumps(p, sort_keys=True, default=str, separators=(",", ":"))
    if isinstance(p, (list, tuple)):
        return "[" + ",".join(_norm(x) for x in p) + "]"
    return str(p)


def stable_id(kind: str, *parts: Any) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, kind + "|" + "|".join(_norm(p) for p in parts))


def bbox_key(b: dict | Iterable[float] | None, nd: int = 3) -> str:
    """Rounded bbox as text ('' when missing). Accepts {x0,y0,x1,y1} or a 4-sequence."""
    if not b:
        return ""
    vals = [b.get(k) for k in ("x0", "y0", "x1", "y1")] if isinstance(b, dict) else list(b)[:4]
    try:
        return ",".join(f"{float(v):.{nd}f}" for v in vals)
    except (TypeError, ValueError):
        return ""


def text_key(t: str | None, n: int = 2000) -> str:
    """Short hash of whitespace-collapsed, case-folded text (first n chars)."""
    if not t:
        return ""
    s = " ".join(t.split()).casefold()[:n]
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


class IdScope:
    """Per-(page, stage) allocator: same natural key twice -> '#2', '#3' ... in emission order."""

    def __init__(self) -> None:
        self._seen: dict[uuid.UUID, int] = {}

    def alloc(self, kind: str, *parts: Any) -> uuid.UUID:
        base = stable_id(kind, *parts)
        n = self._seen.get(base, 0) + 1
        self._seen[base] = n
        return base if n == 1 else stable_id(kind, *parts, f"#{n}")

    def reset(self) -> None:
        self._seen.clear()


def session_scope_ids(session, scope_key: Any) -> IdScope:
    """IdScope kept in session.info, one per scope key (e.g. (page_id, stage)). Reset by clear_stage_outputs."""
    scopes = session.info.setdefault("eidos_id_scopes", {})
    sc = scopes.get(scope_key)
    if sc is None:
        sc = scopes[scope_key] = IdScope()
    return sc


def reset_session_scopes(session, page_ids: Iterable[Any] | None = None, stage: str | None = None) -> None:
    scopes = session.info.get("eidos_id_scopes") or {}
    if page_ids is None:
        scopes.clear()
        return
    pids = {str(p) for p in page_ids}
    for k in list(scopes):
        if isinstance(k, tuple) and k and str(k[0]) in pids and (stage is None or (len(k) > 1 and k[1] == stage)):
            del scopes[k]
