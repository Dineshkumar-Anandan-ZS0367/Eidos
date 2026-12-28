"""Offline benchmark and optimisation loop of the BOQ agent (spec §13).

    bench(workbook_id, key_path, ...)       one optimisation round:
        1. baseline   run the key's dev rows through the agent WITHOUT persisting (writer.dry_answers), judge them
                      against the key (metrics.custom) -> metrics + failure groups
        2. candidate  a config patch: given (--patch) or proposed from the failure groups (propose); staged as NEW
                      INACTIVE versions of the agent / query / validation rulesets (nothing changes for real runs)
        3. compare    the dev rows again with the staged rulesets (config.candidate) -> gate: no headline metric worse,
                      at least one better; when dev passes, the held-out rows run with both configs and must not
                      regress
        4. record     the result is written to the audit log (action boq_bench.result) under a bench id
    promote(bench_id, approve_by=...)       activates the staged versions - only when the round passed its gate, an
                                            approver is named, and every key row is verified by an engineer
    rollback(bench_id=None, actor=...)      re-activates the versions that were active before the last (or the given)
                                            promotion

The benchmark never writes answers: the workbook's current answers, provenance and statuses stay as they are.
Every model call is real (the configured providers); --limit bounds the rows per split.
"""

from __future__ import annotations

import copy
import logging
import re
import time
import uuid
from collections import defaultdict
from pathlib import Path

from eidos.copilot.boq_agent import config as bcfg

log = logging.getLogger(__name__)

# headline metric -> direction that is better (the gate)
GATE = {"answerable_accuracy": "up", "abstention_correctness": "up", "unsupported_rate": "down",
        "abstained_without_proof": "down", "attribution_accuracy": "up", "calculation_accuracy": "up"}
EPS = 1e-9
BENCH_PRIORITY = 900  # staged rules merge after the ruleset's own rules


class BenchBlocked(RuntimeError):
    """Promotion refused (gate failed, key unverified, no approver, unknown bench)."""


def ruleset_keys(discipline: str | None = None) -> list[str]:
    d = bcfg._discipline(discipline)
    return [bcfg.AGENT_RULESET, bcfg.QUERIES_RULESET.format(discipline=d),
            bcfg.VALIDATION_RULESET.format(discipline=d)]


# ---------------------------------------------------------------------------------------------- running a split
def _key(key_path: str | Path, split: str | None) -> list[tuple]:
    from eidos.copilot.boq_agent.metrics import custom

    key = custom.load_boq_key(key_path)
    return [(k, x) for k, x in key if not split or (x.get("split") or "") == split]


def _version_ids(workbook_id: str) -> list[str]:
    from eidos.db.models import Workbook
    from eidos.db.session import session_scope

    with session_scope() as s:
        wb = s.get(Workbook, uuid.UUID(str(workbook_id)))
        return [str(v) for v in (wb.evidence_version_ids or [])] if wb is not None else []


def _key_row(k) -> int | None:
    """The sheet row of a key cell: its row column, else the digits of its address."""
    if k.row is not None:
        return int(k.row)
    m = re.fullmatch(r"\$?[A-Za-z]{1,3}\$?(\d+)", str(k.cell or "").strip())
    return int(m.group(1)) if m else None


def _rows_for(workbook_id: str, key: list[tuple], limit: int | None) -> list[tuple]:
    """[(BoqRow, fields)] for the key's rows (fields = the key's fields of the row that the row has)."""
    from eidos.copilot.boq_agent.rows import load_rows

    want: dict[tuple, set[str]] = defaultdict(set)
    for k, x in key:
        n = _key_row(k)
        if n is not None:
            want[(k.sheet, n)]
            if x.get("field"):
                want[(k.sheet, n)].add(x["field"])
    rows = load_rows(workbook_id, rows=sorted({r for _s, r in want}))
    out = []
    for r in rows:
        if (r.sheet_name, r.row) not in want and (None, r.row) not in want:
            continue
        keyed = want.get((r.sheet_name, r.row)) or want.get((None, r.row)) or set()
        fields = [f for f in r.target_fields if f in keyed] if keyed else r.target_fields
        if fields:
            out.append((r, fields))
    return out[:limit] if limit else out


def _overlay(cells: list[dict], dry: dict[str, dict]) -> tuple[list[dict], dict[str, dict]]:
    """The workbook cells with the dry answers in place of the current ones + the agent blocks of the dry answers."""
    from eidos.copilot import status as status_mod

    scfg = status_mod.status_config()
    out, blocks = [], {}
    for c in cells:
        d = dry.get(c["requirement_id"])
        if d is None:
            out.append(c)
            continue
        c = dict(c)
        if d.get("not_applicable"):
            app = {"action": "not_applicable", "reason": d["not_applicable"], "rule": "boq_agent"}
            c.update(answer_id=None, status=None, value=None, unit=None, basis=None, applicability=app,
                     spec_status="NOT_APPLICABLE", evidence={})
            out.append(c)
            continue
        ans = d["answer"]
        v = ans.value if isinstance(ans.value, dict) else {}
        calc = ans.calculation or {}
        req = {"status": "answered", "attributes": {"_applicability": c.get("applicability")}
               if c.get("applicability") else {}}
        c.update(answer_id="dry", status=ans.status, value=v.get("value"), unit=v.get("unit"), basis=ans.basis,
                 confidence=ans.confidence, req_status="answered",
                 spec_status=status_mod.spec_status(ans, req, cfg=scfg),
                 calculated=bool(calc.get("inputs") or calc.get("operation") or calc.get("formula")),
                 evidence={"support": len(ans.evidence or [])})
        out.append(c)
        blocks[c["requirement_id"]] = {
            "agent": (ans.validation or {}).get("boq_agent"), "models": {"workflow": "boq_agent"}, "status": ans.status,
            "evidence": [{"page": e.page_number, "doc": e.doc_number, "source_type": e.source_type,
                          "text": e.source_text, "role": "support",
                          "version": str(e.document_version_id) if e.document_version_id else None}
                         for e in ans.evidence or []]}
    return out, blocks


def run_split(workbook_id: str, key_path: str | Path, *, split: str | None = "dev", limit: int | None = None,
              options: dict | None = None, version_ids: list[str] | None = None,
              rulesets: dict[str, tuple[list[dict], int | None]] | None = None, label: str = "baseline",
              concurrency: int = 1) -> dict:
    """Run the key rows of one split (dry) and judge them -> {metrics, costs, cells, failures, rows}."""
    from eidos import usage as _usage
    from eidos.copilot import evaluation
    from eidos.copilot.boq_agent import graph, writer
    from eidos.copilot.boq_agent.metrics import custom

    key = _key(key_path, split)
    items = _rows_for(workbook_id, key, limit)
    run_rows = {(r.sheet_name, r.row) for r, _f in items}
    run_nums = {n for _s, n in run_rows}
    key = [(k, x) for k, x in key if _key_row(k) is not None and ((k.sheet, _key_row(k)) in run_rows
                                                                    or (not k.sheet and _key_row(k) in run_nums))]
    vids = version_ids if version_ids is not None else _version_ids(workbook_id)
    opts = {**(options or {}), "persist": False}
    dry: dict[str, dict] = {}
    t0 = time.monotonic()
    tag = f"bench-{label}-{uuid.uuid4().hex[:8]}"
    def one(item):
        r, fields = item
        with _usage.context(source="copilot_bench", run_id=tag):
            return writer.dry_answers(graph.run_row(r, vids, options={**opts, "fields": fields}, run_id=None))

    with bcfg.candidate(rulesets or {}):
        if concurrency > 1 and len(items) > 1:
            import contextvars
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=concurrency) as ex:
                futs = [ex.submit(contextvars.copy_context().run, one, it) for it in items]
                for f in futs:
                    dry.update(f.result())
        else:
            for it in items:
                dry.update(one(it))
    cells, blocks = _overlay(evaluation.load_cells(workbook_id), dry)
    cfg = evaluation.eval_config()
    judged = custom.judge_cells(key, cells, blocks, cfg)
    return {"label": label, "split": split, "rows": len(items), "key_cells": len(key),
            "seconds": round(time.monotonic() - t0, 1), "metrics": custom._metrics(judged),
            "costs": custom._row_costs(judged), "failures": failure_groups(judged), "cells": judged}


# ---------------------------------------------------------------------------------------------- failures -> patch
def failure_kind(r: dict) -> str | None:
    ks = r["key"]["status"]
    if r.get("outcome") == "unmatched" or r.get("problem"):
        return "unmatched"
    if ks == "value":
        if r.get("correct_tol"):
            return None
        if r.get("filled"):
            return "wrong_value"
        return "missed_with_evidence" if (r.get("coverage") or {}).get("usable") else "missed_no_evidence"
    if r.get("filled"):
        return "unsupported"
    if ks == "not_in_evidence" and not (r.get("agent_status") == "NOT_FOUND" and r.get("proof_valid")):
        return "abstained_without_proof"
    return None


def failure_groups(cells: list[dict], samples: int = 5) -> list[dict]:
    """Failing key cells grouped by (kind, field, section), largest first."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in cells:
        k = failure_kind(r)
        if k:
            groups[(k, r.get("field") or "", r.get("section") or "")].append(r)
    out = [{"kind": k, "field": f, "section": s, "n": len(rs),
            "agent_statuses": dict(sorted(_count(r.get("agent_status") or "none" for r in rs).items())),
            "cells": [r.get("cell") or r["key"].get("cell") for r in rs[:samples]]}
           for (k, f, s), rs in groups.items()]
    return sorted(out, key=lambda g: (-g["n"], g["kind"], g["field"], g["section"]))


def _count(xs) -> dict:
    d: dict = defaultdict(int)
    for x in xs:
        d[x] += 1
    return d


def _set(patch: dict, path: str, value) -> None:
    cur = patch
    parts = path.split(".")
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value


def _get(cfg: dict, path: str, default=None):
    cur = cfg
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return default
        cur = cur[p]
    return cur


def propose(groups: list[dict], *, discipline: str | None = None) -> tuple[dict[str, dict], list[str]]:
    """A deterministic config patch from the failure groups -> ({ruleset_key: then-patch}, reasons).
    Only search breadth, loop bounds and identity strictness move (never a value, never a gate off)."""
    agent_key, _q, val_key = ruleset_keys(discipline)
    acfg, _ = bcfg.agent_settings()
    vcfg, _ = bcfg.validation_settings(discipline)
    n = defaultdict(int)
    for g in groups:
        n[g["kind"]] += g["n"]
    patches: dict[str, dict] = {}
    reasons: list[str] = []

    def bump(key: str, cfg: dict, path: str, step: int, cap: int, why: str) -> None:
        cur = _get(cfg, path)
        if not isinstance(cur, int) or cur >= cap:
            return
        _set(patches.setdefault(key, {}), path, min(cap, cur + step))
        reasons.append(f"{path} {cur} -> {min(cap, cur + step)}: {why}")

    if n["missed_no_evidence"]:
        bump(agent_key, acfg, "retrieval.per_query_top_k", 4, 20,
             f"{n['missed_no_evidence']} answerable cell(s) had no usable evidence - search wider")
        bump(agent_key, acfg, "budgets.max_retrieval_rounds", 1, 3, "one more targeted retrieval round")
    if n["missed_with_evidence"]:
        bump(agent_key, acfg, "budgets.max_recompute_per_field", 1, 3,
             f"{n['missed_with_evidence']} answerable cell(s) had evidence but no accepted answer")
        if not _get(acfg, "answer.investigate", True):
            _set(patches.setdefault(agent_key, {}), "answer.investigate", True)
            reasons.append("answer.investigate on: read drawings when the text gives no value")
    if n["wrong_value"] or n["unsupported"]:
        bump(val_key, vcfg, "identity.min_subject_hits", 1, 3,
             f"{n['wrong_value']} wrong / {n['unsupported']} unsupported value(s) - stricter item identity")
        if not _get(acfg, "critic.enabled", True):
            _set(patches.setdefault(agent_key, {}), "critic.enabled", True)
            reasons.append("critic on: an independent check before accepting a value")
    if n["abstained_without_proof"]:
        if not _get(acfg, "absence_probe.enabled", True):
            _set(patches.setdefault(agent_key, {}), "absence_probe.enabled", True)
            reasons.append("absence_probe on: a blank needs a proof")
        bump(agent_key, acfg, "budgets.max_retrieval_rounds", 1, 3,
             f"{n['abstained_without_proof']} blank(s) without a valid absence proof - one more round to settle")
    return patches, reasons


# ---------------------------------------------------------------------------------------------- staging
def _active(key: str, s) -> tuple[list[dict], int | None]:
    from eidos.copilot import caches

    rules, version = caches.ruleset_rules(key, s)
    if rules:
        return rules, version
    defaults = {k: d for k, _desc, d in bcfg.SEED_RULESETS}.get(key)
    return ([{"id": "defaults", "then": copy.deepcopy(defaults)}] if defaults is not None else []), None


def _ensure_seeded(s, key: str, actor: str) -> None:
    """A ruleset with no version in the DB gets its seed (= the code defaults) as active v1 first, so a staged
    candidate never takes the version number the seed loader would write (behaviour unchanged: same values)."""
    from sqlalchemy import func, select

    from eidos.audit import record
    from eidos.db.models import ConfigRuleSet

    if s.scalar(select(func.count()).select_from(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key)):
        return
    seed = {k: (desc, d) for k, desc, d in bcfg.SEED_RULESETS}.get(key)
    if seed is None:
        return
    row = ConfigRuleSet(ruleset_key=key, version=1, active=True, description=seed[0],
                        rules=[{"id": "defaults", "then": copy.deepcopy(seed[1])}])
    s.add(row)
    s.flush()
    record(s, "boq_bench.seed", "config_ruleset", row.id, f"seeded {key} v1 before staging a candidate",
           {"ruleset_key": key, "version": 1}, actor=actor)


def stage(patches: dict[str, dict], *, bench_id: str, actor: str = "boq-bench", note: str = "") -> dict[str, dict]:
    """New INACTIVE version per patched ruleset (its active rules + one bench rule) -> {key: {version, rules}}."""
    from sqlalchemy import func, select

    from eidos.audit import record
    from eidos.db.models import ConfigRuleSet
    from eidos.db.session import session_scope

    out: dict[str, dict] = {}
    with session_scope() as s:
        for key, patch in patches.items():
            if not patch:
                continue
            _ensure_seeded(s, key, actor)
            base, base_ver = _active(key, s)
            rules = [*copy.deepcopy(base), {"id": f"bench-{bench_id}", "priority": BENCH_PRIORITY, "then": patch}]
            ver = int(s.scalar(select(func.max(ConfigRuleSet.version)).where(
                ConfigRuleSet.ruleset_key == key)) or 0) + 1
            row = ConfigRuleSet(ruleset_key=key, version=ver, rules=rules, active=False,
                                description=f"BOQ bench {bench_id} candidate (inactive until promoted)"
                                            + (f": {note}" if note else "")[:900])
            s.add(row)
            s.flush()
            out[key] = {"version": ver, "base_version": base_ver, "rules": rules, "patch": patch}
            record(s, "boq_bench.stage", "config_ruleset", row.id, f"staged {key} v{ver} (inactive)",
                   {"bench_id": bench_id, "ruleset_key": key, "version": ver, "base_version": base_ver,
                    "patch": patch}, actor=actor)
    return out


# ---------------------------------------------------------------------------------------------- comparing
def compare(base: dict, cand: dict, *, require_gain: bool = True, noise: dict | None = None) -> dict:
    """Gate over the headline metrics: no regression and (require_gain) at least one gain. With `noise` (metric ->
    the spread of two baseline runs of the same configuration) a gain counts only when it is larger than that
    spread - model variance alone never passes the gate; a regression counts at any size."""
    deltas, worse, better, within = {}, [], [], []
    for m, way in GATE.items():
        b, c = base.get(m), cand.get(m)
        band = float((noise or {}).get(m) or 0.0)
        if b is None or c is None:
            deltas[m] = {"base": b, "candidate": c, "delta": None, "noise": band if noise else None}
            if b is not None and c is None:
                worse.append(f"{m} no longer measurable")
            continue
        d = c - b
        deltas[m] = {"base": round(b, 4), "candidate": round(c, 4), "delta": round(d, 4),
                     "noise": round(band, 4) if noise else None}
        if (way == "up" and d < -EPS) or (way == "down" and d > EPS):
            worse.append(m)
        elif abs(d) > band + EPS:
            better.append(m)
        elif abs(d) > EPS:
            within.append(m)
    passed = not worse and (bool(better) or not require_gain)
    return {"passed": passed, "regressions": worse, "improvements": better, "within_noise": within,
            "deltas": deltas}


def noise_band(a: dict, b: dict) -> dict:
    """Per headline metric: |run a - run b| of the same configuration (None-safe)."""
    return {m: abs(a[m] - b[m]) if a.get(m) is not None and b.get(m) is not None else 0.0 for m in GATE}


def flips(a: list[dict], b: list[dict]) -> list[dict]:
    """Key cells whose failure kind differs between two runs (variance of the models / retrieval)."""
    kb = {(r.get("cell"), r.get("field")): failure_kind(r) for r in b}
    out = []
    for r in a:
        k = (r.get("cell"), r.get("field"))
        if k in kb and failure_kind(r) != kb[k]:
            out.append({"cell": k[0], "field": k[1], "first": failure_kind(r) or "ok", "second": kb[k] or "ok"})
    return out


def _summary(res: dict) -> dict:
    c = res.get("costs") or {}
    return {"rows": res.get("rows"), "key_cells": res.get("key_cells"), "seconds": res.get("seconds"),
            "metrics": {k: v for k, v in (res.get("metrics") or {}).items()},
            "mean_queries": (c.get("queries") or {}).get("mean"),
            "mean_llm_calls": (c.get("llm_calls") or {}).get("mean")}


def _unverified(key_path: str | Path) -> int:
    return sum(1 for _k, x in _key(key_path, None)
               if str(x.get("verified") or "").strip().lower() not in ("true", "yes", "1", "y"))


def bench(workbook_id: str, key_path: str | Path, *, patch: dict[str, dict] | None = None, auto: bool = True,
          limit: int | None = None, options: dict | None = None, discipline: str | None = None,
          actor: str = "boq-bench", note: str = "", concurrency: int = 4, noise_check: bool = True) -> dict:
    """One optimisation round (module docstring) -> the result (also recorded as audit boq_bench.result)."""
    from eidos.audit import record
    from eidos.db.session import session_scope

    bench_id = uuid.uuid4().hex[:12]
    vids = _version_ids(workbook_id)
    common = {"limit": limit, "options": options, "version_ids": vids, "concurrency": concurrency}
    base_dev = run_split(workbook_id, key_path, split="dev", label="baseline", **common)
    noise, base_flips = None, []
    if noise_check:  # the same configuration twice: what model / retrieval variance alone moves
        again = run_split(workbook_id, key_path, split="dev", label="baseline-repeat", **common)
        noise, base_flips = noise_band(base_dev["metrics"], again["metrics"]), flips(base_dev["cells"], again["cells"])
    if patch is not None:
        patches, reasons = patch, ["given patch"]
    elif auto:
        patches, reasons = propose(base_dev["failures"], discipline=discipline)
    else:
        patches, reasons = {}, []
    result: dict = {"bench_id": bench_id, "workbook_id": str(workbook_id), "key": str(key_path),
                    "key_unverified_cells": _unverified(key_path), "baseline_versions": bcfg.versions(discipline),
                    "baseline": {"dev": base_dev}, "failures": base_dev["failures"], "patch": patches,
                    "reasons": reasons, "staged": {}, "candidate": {}, "gate": None, "passed": False,
                    "noise": noise, "baseline_flips": base_flips}
    if patches:
        staged = stage(patches, bench_id=bench_id, actor=actor, note=note or "; ".join(reasons))
        result["staged"] = {k: {"version": v["version"], "base_version": v["base_version"], "patch": v["patch"]}
                            for k, v in staged.items()}
        rulesets = {k: (v["rules"], v["version"]) for k, v in staged.items()}
        cand_dev = run_split(workbook_id, key_path, split="dev", label="candidate", rulesets=rulesets, **common)
        result["candidate"]["dev"] = cand_dev
        gate = {"dev": compare(base_dev["metrics"], cand_dev["metrics"], noise=noise)}
        result["candidate_flips"] = flips(base_dev["cells"], cand_dev["cells"])
        if gate["dev"]["passed"]:
            base_ho = run_split(workbook_id, key_path, split="heldout", label="baseline", **common)
            cand_ho = run_split(workbook_id, key_path, split="heldout", label="candidate", rulesets=rulesets,
                                **common)
            result["baseline"]["heldout"], result["candidate"]["heldout"] = base_ho, cand_ho
            gate["heldout"] = compare(base_ho["metrics"], cand_ho["metrics"], require_gain=False)
        result["gate"] = gate
        result["passed"] = bool(gate["dev"]["passed"] and (gate.get("heldout") or {}).get("passed"))
    with session_scope() as s:
        record(s, "boq_bench.result", "workbook", workbook_id,
               f"BOQ bench {bench_id}: {'passed' if result['passed'] else 'not passed'}"
               f"{' (no candidate)' if not patches else ''}",
               {"bench_id": bench_id, "key": str(key_path), "key_unverified_cells": result["key_unverified_cells"],
                "baseline_versions": result["baseline_versions"], "staged": result["staged"],
                "reasons": reasons, "gate": result["gate"], "passed": result["passed"], "noise": noise,
                "baseline_flips": base_flips, "candidate_flips": result.get("candidate_flips") or [],
                "baseline": {k: _summary(v) for k, v in result["baseline"].items()},
                "candidate": {k: _summary(v) for k, v in result["candidate"].items()}}, actor=actor)
    return result


# ---------------------------------------------------------------------------------------------- promote / rollback
def _audit(s, action: str, bench_id: str | None = None):
    from sqlalchemy import select

    from eidos.db.models import AuditLog

    q = select(AuditLog).where(AuditLog.action == action)
    if bench_id:
        q = q.where(AuditLog.details["bench_id"].astext == str(bench_id))
    return s.scalar(q.order_by(AuditLog.at.desc(), AuditLog.id.desc()).limit(1))


def _activate(s, key: str, version: int | None) -> None:
    """Make `version` the only active version of the ruleset (None: no active version -> code defaults)."""
    from sqlalchemy import select

    from eidos.db.models import ConfigRuleSet

    found = False
    for row in s.scalars(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key)):
        row.active = version is not None and row.version == version
        found = found or row.active
    if version is not None and not found:
        raise BenchBlocked(f"{key} v{version} does not exist")


def promote(bench_id: str, *, approve_by: str, key_path: str | Path | None = None) -> dict:
    """Activate a passed bench round's staged versions (approver named, key fully verified)."""
    from eidos.audit import record
    from eidos.db.session import session_scope

    if not str(approve_by or "").strip():
        raise BenchBlocked("promotion needs --approve-by (the engineer approving the change)")
    with session_scope() as s:
        res = _audit(s, "boq_bench.result", bench_id)
        if res is None:
            raise BenchBlocked(f"no bench result {bench_id}")
        d = dict(res.details or {})
        if not d.get("staged"):
            raise BenchBlocked(f"bench {bench_id} staged no candidate")
        if not d.get("passed"):
            raise BenchBlocked(f"bench {bench_id} did not pass its gate: {d.get('gate')}")
        kp = key_path or d.get("key")
        unverified = _unverified(kp) if kp and Path(kp).exists() else d.get("key_unverified_cells")
        if unverified is None or unverified > 0:
            raise BenchBlocked(f"the key has {unverified} cell(s) not verified by an engineer: results on an "
                               "unverified key cannot promote a configuration")
        from sqlalchemy import select

        from eidos.copilot import caches
        from eidos.db.models import ConfigRuleSet

        for k, v in d["staged"].items():  # the staged version must still be this round's candidate
            row = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == k,
                                                       ConfigRuleSet.version == int(v["version"])))
            if row is None or not any(r.get("id") == f"bench-{bench_id}" for r in row.rules or []):
                raise BenchBlocked(f"{k} v{v['version']} is no longer the candidate of bench {bench_id}")
        previous = {k: caches.ruleset_rules(k, s)[1] for k in d["staged"]}
        for k, v in d["staged"].items():
            _activate(s, k, int(v["version"]))
        promoted = {k: int(v["version"]) for k, v in d["staged"].items()}
        record(s, "boq_bench.promote", "workbook", d.get("workbook_id") or res.target_id,
               f"BOQ bench {bench_id} promoted by {approve_by}",
               {"bench_id": bench_id, "previous": previous, "promoted": promoted}, actor=approve_by)
    return {"bench_id": bench_id, "previous": previous, "promoted": promoted}


def rollback(bench_id: str | None = None, *, actor: str = "engineer") -> dict:
    """Re-activate what was active before the last promotion (or the promotion of `bench_id`)."""
    from eidos.audit import record
    from eidos.db.session import session_scope

    with session_scope() as s:
        p = _audit(s, "boq_bench.promote", bench_id)
        if p is None:
            raise BenchBlocked("no promotion to roll back" + (f" for bench {bench_id}" if bench_id else ""))
        d = dict(p.details or {})
        restored = {}
        for k, ver in (d.get("previous") or {}).items():
            _activate(s, k, int(ver) if ver is not None else None)
            restored[k] = ver
        record(s, "boq_bench.rollback", "workbook", p.target_id,
               f"BOQ bench {d.get('bench_id')} rolled back by {actor}",
               {"bench_id": d.get("bench_id"), "restored": restored, "undone": d.get("promoted")}, actor=actor)
    return {"bench_id": d.get("bench_id"), "restored": restored, "undone": d.get("promoted")}


def markdown(res: dict) -> str:
    """A short report of one bench round."""
    lines = [f"# BOQ bench {res['bench_id']}", "", f"- workbook `{res['workbook_id']}`, key `{res['key']}`",
             f"- baseline ruleset versions {res['baseline_versions']}"]
    if res.get("key_unverified_cells"):
        lines.append(f"- **{res['key_unverified_cells']} key cells are not verified: this round cannot be promoted.**")
    lines += ["", "## Failure groups (dev baseline)", "", "| kind | field | section | n | agent statuses |",
              "|---|---|---|---|---|"]
    lines += [f"| {g['kind']} | {g['field']} | {g['section']} | {g['n']} | {g['agent_statuses']} |"
              for g in res.get("failures") or []] or ["| (none) | | | | |"]
    lines += ["", "## Candidate", ""]
    if not res.get("staged"):
        lines.append("No candidate (no patch proposed or given).")
    else:
        lines += [f"- staged {k} v{v['version']} (inactive; base v{v['base_version']}): `{v['patch']}`"
                  for k, v in res["staged"].items()]
        lines += [f"- {r}" for r in res.get("reasons") or []]
        for split, g in (res.get("gate") or {}).items():
            lines += ["", f"### {split}: {'passed' if g['passed'] else 'not passed'}", "",
                      "| metric | baseline | candidate | delta | noise (2 baseline runs) |", "|---|---|---|---|---|"]
            lines += [f"| {m} | {x['base']} | {x['candidate']} | {x['delta']} | {x.get('noise')} |"
                      for m, x in g["deltas"].items()]
            if g["regressions"]:
                lines.append(f"\nregressions: {', '.join(g['regressions'])}")
            if g.get("within_noise"):
                lines.append(f"\nchanges within the noise of two baseline runs (not counted): "
                             f"{', '.join(g['within_noise'])}")
        for name, fl in (("baseline vs baseline repeat", res.get("baseline_flips")),
                         ("baseline vs candidate (dev)", res.get("candidate_flips"))):
            if fl:
                lines += ["", f"cells that changed outcome, {name}: "
                          + ", ".join(f"{f['cell']} {f['field']} {f['first']}->{f['second']}" for f in fl)]
    lines += ["", f"**Result: {'passed - promote with `eidos copilot-boq-promote ' + res['bench_id'] + ' --approve-by NAME`' if res.get('passed') else 'not passed'}**"]
    return "\n".join(lines) + "\n"


__all__ = ["GATE", "BenchBlocked", "bench", "compare", "failure_groups", "failure_kind", "flips", "markdown",
           "noise_band", "promote",
           "propose", "rollback", "ruleset_keys", "run_split", "stage"]
