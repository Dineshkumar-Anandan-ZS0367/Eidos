"""Version filter of the query layer: one version id, a list of version ids (chat / project scope over several
documents), or None (all documents). Helpers build the matching SQLAlchemy / SQL conditions."""

from __future__ import annotations

import uuid


def is_multi(v) -> bool:
    return isinstance(v, (list, tuple, set, frozenset))


def as_uuid(v) -> uuid.UUID:
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


def normalize(version_id=None, version_ids=None):
    """(filter, single): filter = None | UUID | [UUID, ...] (2+ ids); single = the one version id or None.
    An explicit version_id wins; a one-element version_ids behaves exactly like version_id."""
    if version_id is not None:
        v = as_uuid(version_id)
        return v, v
    ids = list(dict.fromkeys(as_uuid(x) for x in version_ids or []))
    if not ids:
        return None, None
    if len(ids) == 1:
        return ids[0], ids[0]
    return ids, None


def veq(col, v):
    """SQLAlchemy condition col = v / col IN (v...)."""
    return col.in_(list(v)) if is_multi(v) else col == v


def vsql(col: str, v, params: dict, name: str = "v") -> str:
    """Raw SQL condition for col and the version filter; sets params[name]."""
    if is_multi(v):
        params[name] = list(v)
        return f"{col} = ANY(:{name})"
    params[name] = v
    return f"{col} = :{name}"


def contains(v, vid) -> bool:
    """Whether version vid (any form) passes the filter v."""
    if v is None:
        return True
    try:
        u = as_uuid(vid)
    except (TypeError, ValueError):
        return False
    return u in set(v) if is_multi(v) else u == v
