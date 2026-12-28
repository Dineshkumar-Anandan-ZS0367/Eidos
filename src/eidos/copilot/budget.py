"""Execution budgets for a Copilot run (spec Part 13: "a configurable execution budget per row, per column and per
workbook"; Phase 6 of docs/Accuracy-Enrich).

    from eidos.copilot.budget import Budget
    b = Budget.for_run(copilot_settings(), workbook_id=wid, requirement_id=rid)
    if b.charge("llm"):          # False when any scope has no llm calls left: skip the call, nothing is charged
        ...call the model...
    b.remaining("vlm")           # calls left (min over the limited scopes), None = unlimited

Limits come from the copilot settings (`caches.copilot_settings()`: code defaults < profile `copilot` block < the
run's settings), key `budget`:

    budget:
      requirement: {llm: N, vlm: N, retrieval: N}   # one requirement = one row x target-column cell
      row:         {...}                            # all cells of one workbook row (optional: needs row=)
      column:      {...}                            # all cells of one target column (optional: needs column=)
      workbook:    {...}                            # one workbook run, all requirements together

`null` (the default) = unlimited, so nothing changes until a limit is configured. The vlm limit of a requirement
falls back to the existing `max_vlm_calls_per_requirement` setting when it is null. Kinds are free strings; at
least `llm`, `vlm` and `retrieval` are configurable (a kind without a limit anywhere is counted but never refused).

Counters live in this process (thread-safe, one lock): a run worker processes its requirements in threads of one
process, so a workbook-run budget is shared by them. `charge` is all-or-nothing over the scopes: it either charges
every scope or none. `Budget.reset(workbook_id)` clears the counters of a workbook (call it when a run starts; the
workbook scope is also keyed by `settings["run_id"]` when the run passes one, so two runs never share counters).

Usage stages: `stage_of(node)` maps a graph / orchestrator step to the spec's measurement stages (query_generation,
retrieval, llm_reasoning, vision, calculation; ruleset copilot_status `usage_stage_of_node`) and `stage(name)` wraps
`eidos.usage.stage`: every usage event recorded inside it (model calls, retrieval channels) carries `extra.stage`.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from typing import Any

KINDS = ("llm", "vlm", "retrieval")
SCOPES = ("requirement", "row", "column", "workbook")

STAGES = ("query_generation", "retrieval", "llm_reasoning", "vision", "calculation")

_LOCK = threading.Lock()
_USED: dict[tuple[str, str, str], int] = {}  # (scope, scope id, kind) -> calls charged


def _limit(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return max(0, n)


class Budget:
    """Call budget of one requirement within its row, column and workbook run. See the module docstring."""

    def __init__(self, limits: dict[tuple[str, str], dict[str, int | None]]):
        # {(scope, scope id): {kind: limit or None}}
        self._limits = limits

    # ------------------------------------------------------------------------------------------- construction
    @classmethod
    def for_run(cls, settings: dict, *, workbook_id=None, requirement_id=None, row=None, column=None) -> Budget:
        """Budget of one requirement. `settings` = copilot settings (needs only the `budget` block; missing =
        unlimited). `row` / `column` (optional) identify the workbook row / target column for those scopes, e.g.
        row=("COT", 12), column=("COT", "AQ")."""
        settings = settings or {}
        cfg = settings.get("budget") if isinstance(settings.get("budget"), dict) else {}
        wb = str(workbook_id) if workbook_id is not None else None
        run = settings.get("run_id")
        ids = {
            "requirement": str(requirement_id) if requirement_id is not None else None,
            "row": f"{wb}|{_key(row)}" if row is not None else None,
            "column": f"{wb}|{_key(column)}" if column is not None else None,
            "workbook": (f"{wb}|{run}" if run else wb) if wb is not None else None,
        }
        limits: dict[tuple[str, str], dict[str, int | None]] = {}
        for scope in SCOPES:
            sid = ids[scope]
            if sid is None:
                continue
            block = cfg.get(scope) if isinstance(cfg.get(scope), dict) else {}
            lim = {str(k): _limit(v) for k, v in block.items()}
            if scope == "requirement" and lim.get("vlm") is None:
                lim["vlm"] = _limit(settings.get("max_vlm_calls_per_requirement"))
            limits[(scope, sid)] = lim
        return cls(limits)

    @staticmethod
    def reset(workbook_id=None) -> None:
        """Clear the counters of one workbook (all its scopes), or all counters when workbook_id is None."""
        with _LOCK:
            if workbook_id is None:
                _USED.clear()
                return
            wb = str(workbook_id)
            for k in [k for k in _USED if k[1] == wb or k[1].startswith(wb + "|")]:
                del _USED[k]

    # ------------------------------------------------------------------------------------------- accounting
    def charge(self, kind: str, n: int = 1) -> bool:
        """Charge n calls of `kind` to every scope; False (and nothing charged) when any limited scope would go
        over its limit."""
        kind = str(kind)
        n = max(0, int(n))
        with _LOCK:
            for (scope, sid), lim in self._limits.items():
                cap = lim.get(kind)
                if cap is not None and _USED.get((scope, sid, kind), 0) + n > cap:
                    return False
            for scope, sid in self._limits:
                _USED[(scope, sid, kind)] = _USED.get((scope, sid, kind), 0) + n
        return True

    def remaining(self, kind: str) -> int | None:
        """Calls of `kind` left: the minimum over the limited scopes; None = unlimited."""
        kind = str(kind)
        left: int | None = None
        with _LOCK:
            for (scope, sid), lim in self._limits.items():
                cap = lim.get(kind)
                if cap is None:
                    continue
                r = max(0, cap - _USED.get((scope, sid, kind), 0))
                left = r if left is None else min(left, r)
        return left

    def used(self, kind: str, scope: str = "requirement") -> int:
        """Calls of `kind` charged so far in one scope of this budget (0 when the scope is not part of it)."""
        with _LOCK:
            for (sc, sid) in self._limits:
                if sc == scope:
                    return _USED.get((sc, sid, str(kind)), 0)
        return 0

    def snapshot(self) -> dict:
        """{scope: {kind: {used, limit}}} for diagnostics / run events."""
        out: dict[str, dict] = {}
        with _LOCK:
            for (scope, sid), lim in self._limits.items():
                kinds = set(lim) | {k for (sc, s, k) in _USED if sc == scope and s == sid}
                out[scope] = {k: {"used": _USED.get((scope, sid, k), 0), "limit": lim.get(k)} for k in sorted(kinds)}
        return out


def _key(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        return "|".join(str(x) for x in v)
    return str(v)


# ---------------------------------------------------------------------------------------------- usage stages
def stage_of(node: str | None) -> str | None:
    """Usage stage of a graph / orchestrator step (ruleset copilot_status `usage_stage_of_node`; None when
    unknown)."""
    from eidos.copilot.status import status_config

    try:
        table = status_config().get("usage_stage_of_node") or {}
    except Exception:  # noqa: BLE001
        from eidos.copilot.status import STATUS_DEFAULTS

        table = STATUS_DEFAULTS["usage_stage_of_node"]
    return table.get(str(node or ""))


@contextlib.contextmanager
def stage(name: str | None) -> Iterator[None]:
    """Tag every usage event recorded inside the block with extra.stage = name (a node name is mapped through
    `stage_of` first). Never raises; a missing usage module is a no-op."""
    st = stage_of(name) or name
    try:
        from eidos import usage

        cm = usage.stage(st)
    except Exception:  # noqa: BLE001
        cm = contextlib.nullcontext()
    with cm:
        yield


__all__ = ["KINDS", "SCOPES", "STAGES", "Budget", "stage", "stage_of"]
