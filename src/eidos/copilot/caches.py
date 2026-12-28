"""Copilot settings, cache keys and the two Q caches (package Q).

- `copilot_settings()`: code DEFAULTS < profile `copilot` block (the same defaults as config/seed/profiles.yaml).
- `ruleset_config(key, defaults)`: the `then` blocks of a ruleset merged over code defaults, plus its version.
- **Plan cache** (`copilot_query_plan_cache`), keyed exactly as the review's §8A: tenant, normalized description,
  unit, discipline, parent context, location, normalized attributes, schema version, ontology version, planner
  prompt version and model version (plus the remarks, which the planner also reads). A plan never holds a
  quantity, so a description match can never reuse a quantity.
- **Retrieval cache** (`copilot_retrieval_cache`), keyed as §8B: plan hash, corpus snapshot (version ids with
  their status / stage_status hash and object / TOC / table-row counts and last-update times), graph version,
  text-index version, visual (ColQwen) config hash and retrieval-config version. Any re-processing of a version
  changes the snapshot and so the key.

All DB access is best effort: a cache that cannot be read or written never fails the caller."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

log = logging.getLogger(__name__)

COPILOT_DEFAULTS: dict = {
    "enabled": True,
    "reasoning_provider": "default_llm",
    "vision_provider": "default_vlm",
    "gap_reasoning_provider": None,
    "census_provider": None,  # census spec + joint allocation (judgment calls); None = reasoning_provider  # the "nothing stated" computation planner (None = reasoning_provider)
    "concurrency": 8,
    "max_vlm_calls_per_requirement": 2,
    "max_candidates": 20,
    "sample_rows_for_llm": 25,
    "tenant_id": "default",
    # Execution budgets (spec Part 13; eidos.copilot.budget.Budget). Calls per kind (llm / vlm / retrieval, any
    # other kind is counted but unlimited unless listed) per scope: one requirement (= one row x column cell), one
    # workbook row, one target column, one workbook run. null = unlimited, so nothing changes until a limit is set;
    # the vlm limit per requirement falls back to max_vlm_calls_per_requirement when null.
    "budget": {
        "requirement": {"llm": None, "vlm": None, "retrieval": None},
        "row": {"llm": None, "vlm": None, "retrieval": None},
        "column": {"llm": None, "vlm": None, "retrieval": None},
        "workbook": {"llm": None, "vlm": None, "retrieval": None},
    },
}

SNAPSHOT_TTL_S = 20.0  # corpus snapshots are memoized briefly (one run asks for the same versions many times)
_SNAP_LOCK = threading.Lock()
_SNAP_MEMO: dict[tuple, tuple[float, dict]] = {}
_SNAP_FLIGHT: dict[tuple, threading.Lock] = {}  # one snapshot computation per version set at a time


# ---------------------------------------------------------------------------------------------- helpers
def stable_hash(obj: Any) -> str:
    """sha256 of the canonical JSON of obj (sorted keys, default=str)."""
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str,
                                     separators=(",", ":")).encode()).hexdigest()


_WS = re.compile(r"\s+")
_EDGE_PUNCT = re.compile(r"^[\s.,;:\-–]+|[\s.,;:\-–]+$")


def norm_text(value: Any) -> str:
    """Case/whitespace-insensitive text for cache keys: lower case, single spaces, no edge punctuation."""
    if value is None:
        return ""
    return _EDGE_PUNCT.sub("", _WS.sub(" ", str(value)).strip().lower())


def norm_attrs(attrs: dict | None) -> dict:
    """Attributes for cache keys: lower-case keys, normalized string values, empty values dropped, sorted."""
    out: dict = {}
    for k, v in (attrs or {}).items():
        if v in (None, "", [], {}) or str(k).startswith("_"):  # "_typed" etc. are derived from the raw columns
            continue
        if isinstance(v, dict):
            v = v.get("value", v)
        out[norm_text(k).replace(" ", "_")] = norm_text(v) if not isinstance(v, (int, float)) else v
    return dict(sorted(out.items()))


def _session():
    from eidos.db.session import session_scope

    return session_scope()


# Per-run settings (a run's options["settings"], e.g. {"reasoning_provider": "qwen38"}): set by the run worker for
# its own process only, so one run can use other models than the app's profile without changing it.
RUN_SETTING_KEYS = ("reasoning_provider", "vision_provider", "gap_reasoning_provider", "census_provider", "max_vlm_calls_per_requirement",
                    "max_candidates", "budget")
_RUN_OVERRIDES: dict = {}


def set_run_overrides(overrides: dict | None) -> None:
    _RUN_OVERRIDES.clear()
    _RUN_OVERRIDES.update({k: v for k, v in (overrides or {}).items() if k in RUN_SETTING_KEYS and v is not None})


def copilot_settings(s=None, overrides: dict | None = None) -> dict:
    """COPILOT_DEFAULTS < profile `copilot` block < the run's settings < overrides."""
    from eidos.index.config import DEFAULT_PROFILE, deep_merge

    cfg = copy.deepcopy(COPILOT_DEFAULTS)
    try:
        from eidos.registry import get_profile

        if s is not None:
            prof = get_profile(DEFAULT_PROFILE, s)
        else:
            prof = get_profile(DEFAULT_PROFILE)
        cfg = deep_merge(cfg, prof.get("copilot") or {})
    except Exception as e:  # noqa: BLE001 - no DB profile: code defaults
        log.debug("copilot profile unavailable: %s", e)
        if s is not None:
            s.rollback()
    return deep_merge(deep_merge(cfg, dict(_RUN_OVERRIDES)), overrides or {})


def ruleset_rules(key: str, s=None) -> tuple[list[dict], int | None]:
    """(rules, version) of the highest active version of a ruleset; ([], None) when missing."""
    from sqlalchemy import select

    from eidos.db.models import ConfigRuleSet

    def q(sess):
        rs = sess.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key, ConfigRuleSet.active.is_(True))
                         .order_by(ConfigRuleSet.version.desc()).limit(1))
        return (list(rs.rules or []), rs.version) if rs else ([], None)
    try:
        if s is not None:
            return q(s)
        with _session() as sess:
            return q(sess)
    except Exception as e:  # noqa: BLE001
        log.debug("ruleset %s unavailable: %s", key, e)
        if s is not None:
            s.rollback()
        return [], None


def ruleset_config(key: str, defaults: dict, s=None, *, kind: str | None = None) -> tuple[dict, list[dict], int | None]:
    """(defaults < merged `then` blocks [of rules whose then.kind == kind], all rules, version)."""
    from eidos.index.config import deep_merge

    rules, version = ruleset_rules(key, s)
    cfg = copy.deepcopy(defaults)
    for r in sorted(rules, key=lambda r: r.get("priority", 100)):
        t = dict(r.get("then") or {})
        if kind is not None:
            if t.get("kind") != kind:
                continue
            t.pop("kind", None)
        cfg = deep_merge(cfg, t)
    return cfg, rules, version


def provider_model(provider_key: str | None) -> str:
    """The model name behind a provider key ("none" when not configured)."""
    if not provider_key:
        return "none"
    try:
        from eidos.registry import get_provider

        p = get_provider(provider_key)
        return str(getattr(p, "model_name", None) or "none") if p is not None else "none"
    except Exception:  # noqa: BLE001
        return "none"


def prompt_version(prompt_key: str) -> int:
    """Version of the active prompt template (0 = code fallback prompt)."""
    try:
        from eidos.registry import get_prompt

        p = get_prompt(prompt_key, {})
        return int(p.version) if p is not None else 0
    except Exception:  # noqa: BLE001
        return 0


# ---------------------------------------------------------------------------------------------- plan cache
def plan_key(inputs: dict, versions: dict) -> str:
    """§8A decomposition key over the normalized inputs and the versions."""
    return stable_hash({"inputs": inputs, "versions": versions})


def get_plan(key: str) -> dict | None:
    """Cached plan body (hit counter + last_used_at updated) or None."""
    from eidos.db.models import QueryPlanCache

    try:
        with _session() as s:
            row = s.get(QueryPlanCache, key)
            if row is None:
                return None
            row.hits = (row.hits or 0) + 1
            row.last_used_at = datetime.now(UTC)
            return copy.deepcopy(row.plan)
    except Exception as e:  # noqa: BLE001
        log.warning("plan cache read failed: %s", e)
        return None


def put_plan(key: str, plan: dict, inputs: dict, versions: dict) -> None:
    from sqlalchemy.dialects.postgresql import insert

    from eidos.db.models import QueryPlanCache

    try:
        with _session() as s:
            stmt = insert(QueryPlanCache).values(key=key, plan=plan, inputs=inputs, versions=versions, hits=0)
            s.execute(stmt.on_conflict_do_update(index_elements=[QueryPlanCache.key],
                                                 set_={"plan": plan, "inputs": inputs, "versions": versions}))
    except Exception as e:  # noqa: BLE001
        log.warning("plan cache write failed: %s", e)


def plan_row(key: str) -> dict | None:
    """The cache row as a dict (API / debugging); None when absent."""
    from eidos.db.models import QueryPlanCache

    with _session() as s:
        row = s.get(QueryPlanCache, key)
        if row is None:
            return None
        return {"key": row.key, "plan": row.plan, "inputs": row.inputs, "versions": row.versions, "hits": row.hits,
                "approved": row.approved, "created_at": row.created_at, "last_used_at": row.last_used_at}


# ---------------------------------------------------------------------------------------------- corpus snapshot
def _uuids(version_ids) -> list[uuid.UUID]:
    out = []
    for v in version_ids or []:
        try:
            out.append(v if isinstance(v, uuid.UUID) else uuid.UUID(str(v)))
        except (TypeError, ValueError):
            continue
    return sorted(set(out), key=str)


def _ts(v) -> str | None:
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v is not None else None)


def corpus_snapshot(version_ids, *, fresh: bool = False) -> dict:
    """What retrieval results depend on in the corpus. Changes whenever a version is re-processed, its graph is
    rebuilt or its text / visual index changes. Memoized for SNAPSHOT_TTL_S seconds per version set."""
    ids = _uuids(version_ids)
    memo_key = tuple(str(i) for i in ids)
    now = time.monotonic()
    if not fresh:
        with _SNAP_LOCK:
            hit = _SNAP_MEMO.get(memo_key)
            if hit and now - hit[0] < SNAPSHOT_TTL_S:
                return copy.deepcopy(hit[1])
            flight = _SNAP_FLIGHT.setdefault(memo_key, threading.Lock())
        with flight:  # concurrent requirements wait for one computation instead of each running it
            with _SNAP_LOCK:
                hit = _SNAP_MEMO.get(memo_key)
                if hit and time.monotonic() - hit[0] < SNAPSHOT_TTL_S:
                    return copy.deepcopy(hit[1])
            return _compute_snapshot(ids, memo_key, now)
    return _compute_snapshot(ids, memo_key, now)


def _compute_snapshot(ids: list, memo_key: tuple, now: float) -> dict:
    snap: dict = {"versions": {}, "graph": None, "text_index": None, "visual": None}
    if not ids:
        return snap
    p = {"ids": ids}

    def q(s, sql: str):
        try:
            with s.begin_nested():
                return s.execute(text(sql), p).all()
        except Exception as e:  # noqa: BLE001 - table missing in an old schema: part stays None
            log.debug("snapshot query failed: %s", e)
            return None

    with _session() as s:
        for vid, status, stage_status in q(s, "SELECT id, status, stage_status FROM document_versions "
                                              "WHERE id = ANY(:ids)") or []:
            snap["versions"][str(vid)] = {"status": status, "stage_status": stable_hash(stage_status or {})}
        for vid, n, mx in q(s, "SELECT document_version_id, count(*), max(updated_at) FROM information_objects "
                               "WHERE document_version_id = ANY(:ids) GROUP BY 1") or []:
            snap["versions"].setdefault(str(vid), {})["objects"] = [n, _ts(mx)]
        for vid, n, mx in q(s, "SELECT document_version_id, count(*), max(updated_at) FROM toc_nodes "
                               "WHERE document_version_id = ANY(:ids) GROUP BY 1") or []:
            snap["versions"].setdefault(str(vid), {})["toc"] = [n, _ts(mx)]
        for vid, n in q(s, "SELECT p.document_version_id, count(r.id) FROM table_rows r "
                           "JOIN extracted_tables t ON t.id = r.table_id JOIN pages p ON p.id = t.page_id "
                           "WHERE p.document_version_id = ANY(:ids) GROUP BY 1") or []:
            snap["versions"].setdefault(str(vid), {})["rows"] = n
        for vid in (str(i) for i in ids):
            snap["versions"].setdefault(vid, {"missing": True})
        g = q(s, "SELECT count(*), max(updated_at) FROM graph_edges WHERE document_version_id = ANY(:ids)")
        if g:
            snap["graph"] = [g[0][0], _ts(g[0][1])]
        # text refs usually carry no document_version_id (only their object): a join, not `OR id IN (subquery)`,
        # which on a 10k-page pack (330k refs) made the planner sort-spill for minutes per call
        t = q(s, """WITH refs AS (
                        SELECT r.qdrant_collection, coalesce(r.updated_at, r.indexed_at) AS ts
                        FROM vector_index_references r WHERE r.vector_type = 'text'
                          AND r.document_version_id = ANY(:ids)
                        UNION ALL
                        SELECT r.qdrant_collection, coalesce(r.updated_at, r.indexed_at)
                        FROM vector_index_references r JOIN information_objects o ON o.id = r.information_object_id
                        WHERE r.vector_type = 'text' AND r.document_version_id IS NULL
                          AND o.document_version_id = ANY(:ids))
                    SELECT count(*), max(ts), (SELECT string_agg(c, ',' ORDER BY c)
                                               FROM (SELECT DISTINCT qdrant_collection AS c FROM refs) d) FROM refs""")
        if t:
            snap["text_index"] = [t[0][0], _ts(t[0][1]), t[0][2]]
        v = q(s, """SELECT count(*), max(coalesce(updated_at, indexed_at)), string_agg(DISTINCT config_hash, ',')
                    FROM vector_index_references WHERE unit_kind IS NOT NULL AND document_version_id = ANY(:ids)""")
        if v:
            snap["visual"] = [v[0][0], _ts(v[0][1]), v[0][2]]
    with _SNAP_LOCK:
        _SNAP_MEMO[memo_key] = (now, copy.deepcopy(snap))
    return snap


def clear_snapshot_memo() -> None:
    with _SNAP_LOCK:
        _SNAP_MEMO.clear()
        _SNAP_FLIGHT.clear()


# ---------------------------------------------------------------------------------------------- retrieval cache
def retrieval_key(plan_hash: str, corpus: dict, config_version: str) -> str:
    """§8B: plan hash + corpus snapshot (incl. graph / text index / visual parts) + retrieval-config version."""
    return stable_hash({"plan": plan_hash, "corpus": corpus.get("versions"), "graph": corpus.get("graph"),
                        "text_index": corpus.get("text_index"), "visual": corpus.get("visual"),
                        "config": config_version})


def get_retrieval(key: str) -> list[dict] | None:
    from eidos.db.models import RetrievalCache

    try:
        with _session() as s:
            row = s.get(RetrievalCache, key)
            return copy.deepcopy(row.results) if row is not None else None
    except Exception as e:  # noqa: BLE001
        log.warning("retrieval cache read failed: %s", e)
        return None


def put_retrieval(key: str, plan_key_: str, corpus: dict, results: list[dict]) -> None:
    from sqlalchemy.dialects.postgresql import insert

    from eidos.db.models import RetrievalCache

    try:
        with _session() as s:
            stmt = insert(RetrievalCache).values(key=key, plan_key=plan_key_, corpus=corpus, results=results)
            s.execute(stmt.on_conflict_do_update(index_elements=[RetrievalCache.key],
                                                 set_={"results": results, "corpus": corpus}))
    except Exception as e:  # noqa: BLE001
        log.warning("retrieval cache write failed: %s", e)


def retrieval_row(key: str) -> dict | None:
    from eidos.db.models import RetrievalCache

    with _session() as s:
        row = s.get(RetrievalCache, key)
        if row is None:
            return None
        return {"key": row.key, "plan_key": row.plan_key, "corpus": row.corpus, "results": row.results,
                "created_at": row.created_at}


__all__ = [
    "COPILOT_DEFAULTS", "clear_snapshot_memo", "copilot_settings", "corpus_snapshot", "get_plan", "get_retrieval",
    "norm_attrs", "norm_text", "plan_key", "plan_row", "prompt_version", "provider_model", "put_plan",
    "put_retrieval", "retrieval_key", "retrieval_row", "ruleset_config", "ruleset_rules", "stable_hash",
]
