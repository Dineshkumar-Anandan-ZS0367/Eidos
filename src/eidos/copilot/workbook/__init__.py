"""Workbook intelligence (package W): parse -> deterministic profile -> schema proposal -> HITL #1 approval.

    parser.parse_workbook(path)            exact cell model (values, formulas, display text, merges, styles)
    profiler.profile_workbook(workbook_id) deterministic, ruleset-driven profile (kind=profile)
    schema_agent.propose_schema(...)       LLM proposal on the compact profile, validated, deterministic fallback
    schema_agent.approve_schema(...)       approved schema + sheet profiles + HITL record (template for reuse)

Configuration comes from DB rulesets seeded from `config/seed/copilot/workbook.yaml` (copilot_profiling,
copilot_units, copilot_location_aliases) and the `copilot` block of the processing profile. When a ruleset is
not in the database yet, the same YAML file is read directly, so the defaults live in exactly one place.
"""

from __future__ import annotations

import logging
import threading
import time
from functools import lru_cache
from pathlib import Path

SEED_FILE = Path(__file__).resolve().parents[4] / "config" / "seed" / "copilot" / "workbook.yaml"

COPILOT_DEFAULTS = {
    "enabled": True,
    "reasoning_provider": "default_llm",
    "vision_provider": "default_vlm",
    "concurrency": 8,
    "max_vlm_calls_per_requirement": 2,
    "max_candidates": 20,
    "sample_rows_for_llm": 25,
    "tenant_id": "default",
}

_TTL_S = 30.0
_cache: dict[str, tuple[float, list]] = {}
_lock = threading.Lock()


@lru_cache(maxsize=1)
def _seed_rulesets() -> dict[str, list]:
    import yaml

    doc = yaml.safe_load(SEED_FILE.read_text()) or {}
    return {r["ruleset_key"]: list(r.get("rules") or []) for r in doc.get("rulesets") or []}


def load_rules(key: str) -> list:
    """Rules of the active DB ruleset `key`, else the seed file's copy (cached briefly)."""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _TTL_S:
            return hit[1]
    rules: list = []
    try:
        from eidos.registry import get_ruleset

        rules = get_ruleset(key)
    except Exception:  # noqa: BLE001 - no database: fall back to the seed file
        rules = []
    if not rules:
        rules = _seed_rulesets().get(key, [])
    with _lock:
        _cache[key] = (now, rules)
    return rules


def rule_block(key: str, block_id: str) -> dict:
    """One `{id: block_id, ...}` entry of a ruleset (empty dict when absent)."""
    for r in load_rules(key):
        if isinstance(r, dict) and r.get("id") == block_id:
            return r
    for r in _seed_rulesets().get(key, []):  # a DB ruleset missing a block falls back per block
        if isinstance(r, dict) and r.get("id") == block_id:
            return r
    return {}


def reset_rules_cache() -> None:
    with _lock:
        _cache.clear()
    _seed_rulesets.cache_clear()


def copilot_settings() -> dict:
    """The `copilot` block of the generic processing profile merged over the code defaults, then the run overrides."""
    out = dict(COPILOT_DEFAULTS)
    try:
        from eidos.registry import get_profile

        out.update((get_profile("generic") or {}).get("copilot") or {})
    except Exception as e:  # noqa: BLE001 - defaults without a database
        logging.getLogger("eidos.copilot").debug("copilot settings: defaults (%s)", e)
    try:  # this process's run settings (CLI --reasoning, a run's options.settings) win, as in caches.copilot_settings
        from eidos.copilot.caches import _RUN_OVERRIDES

        out.update(_RUN_OVERRIDES)
    except ImportError:  # pragma: no cover - caches is part of the package
        pass
    return out


_LAZY = {"store_workbook": "parser", "parse_workbook": "parser", "profile_workbook": "profiler",
         "propose_schema": "schema_agent", "approve_schema": "schema_agent"}


def __getattr__(name: str):
    """Convenience re-exports (lazy, so importing this package stays light)."""
    if name in _LAZY:
        import importlib

        return getattr(importlib.import_module(f"{__name__}.{_LAZY[name]}"), name)
    raise AttributeError(name)


__all__ = ["COPILOT_DEFAULTS", "SEED_FILE", "approve_schema", "copilot_settings", "load_rules", "parse_workbook",
           "profile_workbook", "propose_schema", "reset_rules_cache", "rule_block", "store_workbook"]
