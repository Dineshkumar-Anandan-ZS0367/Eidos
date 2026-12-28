"""BOQ agent metrics (spec §12) over a key, computed from what the run persisted (answers + validation.boq_agent).

Cell correctness comes from eidos.copilot.evaluation (load_key / match / judge: tolerance, units, statuses); this
module adds the agent's view:

| metric | definition |
|---|---|
| answerable_accuracy | key `value` cells judged correct (within tolerance; text fields: every `;`-separated key term present) / key value cells - reported apart from abstention |
| abstention_correctness | key `not_in_evidence` cells left blank WITH a valid absence proof / such cells (blank without proof is not correct) |
| abstained_without_proof | key `not_in_evidence` cells left blank but NEEDS_REVIEW / no proof |
| unsupported_rate | key `not_in_evidence` / `not_applicable` cells that got a value / such cells |
| not_found_precision / recall | agent NOT_FOUND on key not_in_evidence cells / all agent NOT_FOUND on key cells; / key not_in_evidence cells |
| evidence_coverage | key value cells whose field had usable evidence in the row's bundle / key value cells |
| attribution_accuracy | correct value cells citing a key page (key `pages`) / correct value cells with key pages |
| calculation_accuracy | CALCULATED answers on key value cells that are correct / such answers |
| retry_success | fields that went through a retry / recompute and ended correct / fields with retries (key cells) |
| query_plan_completeness | rows whose plan had 5-10 queries and a reason for every category not asked / rows |
| worker_selection_accuracy | correct value cells whose cited evidence was found by a worker routed for the field / correct value cells |
| review_rate | key cells left NEEDS_REVIEW / AMBIGUOUS / CONFLICTING / key cells |
| cost per description | queries, model calls, tokens, seconds per row (mean, max) |

Breakdowns: by field, section, document type (source_type of the cited evidence), modality (key column), complexity
(key column). Every ratio is None when its denominator is 0 ("not measurable on this key"), never 0.
"""

from __future__ import annotations

import csv
import statistics
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

FIELD_WORKERS = {"qty": {"table", "exact", "visual", "tag_ref", "semantic"},
                 "scope_of_supply": {"semantic", "table", "parent"}, "remarks": {"semantic", "parent"},
                 "unit_rate": {"commercial"}, "unit_rate_words": {"commercial"}, "total_amount": {"commercial"},
                 "contingency": {"commercial"}}
TEXT_FIELDS = ("scope_of_supply", "remarks")
EXTRA_COLUMNS = ("field", "section", "modality", "complexity", "verified", "split", "boq_item")


def ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def load_boq_key(path: str | Path, *, cfg: dict | None = None) -> list[tuple[Any, dict]]:
    """[(KeyCell, extras)] - the evaluation key loader per CSV record plus the BOQ columns (field, section, modality,
    complexity, verified, split)."""
    from eidos.copilot import evaluation

    cfg = cfg or evaluation.eval_config()
    p = Path(path)
    if p.suffix.lower() != ".csv":
        return [(k, {}) for k in evaluation.load_key(p, cfg=cfg)]
    out = []
    with p.open(newline="", encoding="utf-8-sig") as f:
        for rec in csv.DictReader(f):
            rec = {str(k).strip().lower(): v for k, v in rec.items() if k is not None}
            if not any(v not in (None, "") for v in rec.values()):
                continue
            k = evaluation._from_records([rec], cfg)
            if not k:
                continue
            out.append((k[0], {c: (rec.get(c) or "").strip() or None for c in EXTRA_COLUMNS}))
    return out


def load_agent_blocks(workbook_id: str, *, run_id: str | None = None) -> dict[str, dict]:
    """requirement id -> {agent: validation.boq_agent, models, evidence: [{page, doc, source_type, text}]}."""
    from sqlalchemy import select

    from eidos.db.models import AnswerEvidence, EngineeringAnswer, EngineeringRequirement
    from eidos.db.session import session_scope

    out: dict[str, dict] = {}
    with session_scope() as s:
        ids = list(s.scalars(select(EngineeringRequirement.id).where(
            EngineeringRequirement.workbook_id == uuid.UUID(str(workbook_id)))))
        if not ids:
            return out
        q = select(EngineeringAnswer).where(EngineeringAnswer.requirement_id.in_(ids))
        q = q.where(EngineeringAnswer.validation["run_id"].astext == str(run_id)) if run_id else \
            q.where(EngineeringAnswer.superseded.is_(False))
        answers = {}
        for a in s.scalars(q.order_by(EngineeringAnswer.created_at)):
            answers[a.requirement_id] = a
        ev: dict = defaultdict(list)
        aids = [a.id for a in answers.values()]
        for i in range(0, len(aids), 2000):
            for e in s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id.in_(aids[i:i + 2000]))):
                if e.role == "rejected":
                    continue
                ev[e.answer_id].append({"page": e.page_number, "doc": e.doc_number, "source_type": e.source_type,
                                        "text": e.source_text, "role": e.role,
                                        "version": str(e.document_version_id) if e.document_version_id else None})
        for rid, a in answers.items():
            block = (a.validation or {}).get("boq_agent")
            out[str(rid)] = {"agent": block or None, "models": a.models or {}, "evidence": ev.get(a.id, []),
                             "status": a.status}
    return out


def _pages(spec: str | None) -> set[int]:
    out: set[int] = set()
    for part in str(spec or "").replace(";", ",").split(","):
        part = part.strip().lower().lstrip("p").strip(". ")
        if "-" in part:
            a, _, b = part.partition("-")
            if a.strip().isdigit() and b.strip().isdigit():
                out.update(range(int(a), int(b) + 1))
        elif part.isdigit():
            out.add(int(part))
    return out


def judge_cells(key: list[tuple[Any, dict]], cells: list[dict], blocks: dict[str, dict], cfg: dict) -> list[dict]:
    """One judged row per key cell: evaluation.judge + agent status, proof, field, section, cited evidence."""
    from eidos.copilot import evaluation

    keys = [k for k, _x in key]
    extras = {id(k): x for k, x in key}
    out = []
    for k, c, problem in evaluation.match(keys, cells):
        j = evaluation.judge(k, c, cfg)
        x = extras.get(id(k)) or {}
        if (x.get("field") in TEXT_FIELDS and k.status == "value" and j.get("filled")
                and isinstance(k.expected, str)):  # text: every ';'-separated key term is in the answer
            terms = [t.strip().lower() for t in k.expected.split(";") if t.strip()]
            got = " ".join(str(j.get("value") or "").lower().split())
            ok = bool(terms) and all(" ".join(t.split()) in got for t in terms)
            j.update(correct_tol=ok, correct_exact=ok, outcome="terms_present" if ok else "terms_missing")
        b = blocks.get(str(j.get("requirement_id"))) or {}
        agent = b.get("agent") or {}
        proof = agent.get("absence_proof") or {}
        j.update(problem=problem, field=x.get("field") or agent.get("field"), section=x.get("section") or
                 (agent.get("queries") or {}).get("section"), modality=x.get("modality"),
                 complexity=x.get("complexity"), verified=x.get("verified"), split=x.get("split"),
                 agent_status=agent.get("status"), proof_valid=bool(proof.get("valid")), proof_kind=proof.get("kind"),
                 attempts=agent.get("attempts"), feedback=len(agent.get("feedback") or []),
                 cited=agent.get("cited") or [], coverage=(agent.get("coverage") or {}).get(
                     x.get("field") or agent.get("field") or "", {}),
                 evidence=b.get("evidence") or [], boq_item_id=agent.get("boq_item_id"),
                 row_queries=agent.get("queries") or {}, usage=agent.get("usage") or {},
                 seconds=agent.get("execution_time_s"))
        out.append(j)
    return out


def _metrics(rows: list[dict]) -> dict:
    value = [r for r in rows if r["key"]["status"] == "value"]
    nie = [r for r in rows if r["key"]["status"] == "not_in_evidence"]
    na = [r for r in rows if r["key"]["status"] == "not_applicable"]
    correct = [r for r in value if r.get("correct_tol")]
    abst_ok = [r for r in nie if not r.get("filled") and r.get("agent_status") == "NOT_FOUND" and r.get("proof_valid")]
    abst_np = [r for r in nie if not r.get("filled") and not (r.get("agent_status") == "NOT_FOUND"
                                                              and r.get("proof_valid"))]
    agent_nf = [r for r in rows if r.get("agent_status") == "NOT_FOUND" and r["key"]["status"] in
                ("value", "not_in_evidence")]
    with_pages = [r for r in correct if _pages(r["key"].get("pages"))]
    attributed = [r for r in with_pages if _pages(r["key"].get("pages")) & {e.get("page") for e in r.get("evidence")
                                                                              or [] if e.get("page")}]
    calc = [r for r in value if r.get("agent_status") == "CALCULATED"]
    retried = [r for r in rows if int(r.get("attempts") or 0) > 1 or int(r.get("feedback") or 0) > 0]
    retried_ok = [r for r in retried if r.get("correct_tol") and r["key"]["status"] == "value"]
    covered = [r for r in value if (r.get("coverage") or {}).get("usable")]
    routed = [r for r in correct if r.get("field") in FIELD_WORKERS and any(
        set(c.get("workers") or []) & FIELD_WORKERS[r["field"]] for c in r.get("cited") or [])]
    review = [r for r in rows if r.get("agent_status") in ("NEEDS_REVIEW", "AMBIGUOUS", "CONFLICTING")]
    unsupported = [r for r in nie + na if r.get("filled")]
    return {
        "key_cells": len(rows), "value_cells": len(value), "not_in_evidence_cells": len(nie),
        "not_applicable_cells": len(na), "unmatched": sum(1 for r in rows if r.get("outcome") == "unmatched"),
        "answerable_accuracy": ratio(len(correct), len(value)),
        "answerable_exact": ratio(sum(1 for r in value if r.get("correct_exact")), len(value)),
        "abstention_correctness": ratio(len(abst_ok), len(nie)),
        "abstained_without_proof": ratio(len(abst_np), len(nie)),
        "unsupported_rate": ratio(len(unsupported), len(nie) + len(na)),
        "not_found_precision": ratio(sum(1 for r in agent_nf if r["key"]["status"] == "not_in_evidence"),
                                     len(agent_nf)),
        "not_found_recall": ratio(sum(1 for r in nie if r.get("agent_status") == "NOT_FOUND"), len(nie)),
        "evidence_coverage": ratio(len(covered), len(value)),
        "attribution_accuracy": ratio(len(attributed), len(with_pages)),
        "calculation_accuracy": ratio(sum(1 for r in calc if r.get("correct_tol")), len(calc)),
        "retry_success": ratio(len(retried_ok), len([r for r in retried if r["key"]["status"] == "value"])),
        "worker_selection_accuracy": ratio(len(routed), len(correct)),
        "review_rate": ratio(len(review), len(rows)),
    }


def _row_costs(rows: list[dict]) -> dict:
    per_row: dict[str, dict] = {}
    for r in rows:
        if r.get("boq_item_id") and r["boq_item_id"] not in per_row:
            q = r.get("row_queries") or {}
            u = r.get("usage") or {}
            per_row[r["boq_item_id"]] = {
                "queries": int(q.get("planned") or 0) + int(q.get("targeted") or 0),
                "llm_calls": int(u.get("llm_calls") or 0), "vlm_calls": int(u.get("vlm_calls") or 0),
                "critic_calls": int(u.get("critic_calls") or 0), "tokens": int(u.get("tokens") or 0),
                "seconds": float(r.get("seconds") or 0.0), "complete_plan": 5 <= int(q.get("planned") or 0) <= 10}

    def agg(k: str) -> dict:
        xs = [v[k] for v in per_row.values()]
        return {"mean": round(statistics.mean(xs), 2), "max": max(xs)} if xs else {"mean": None, "max": None}
    return {"rows": len(per_row), **{k: agg(k) for k in ("queries", "llm_calls", "vlm_calls", "critic_calls",
                                                          "tokens", "seconds")},
            "query_plan_completeness": ratio(sum(1 for v in per_row.values() if v["complete_plan"]), len(per_row))}


def breakdown(rows: list[dict], by: str) -> dict[str, dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if by == "doc_type":
            kinds = {e.get("source_type") for e in r.get("evidence") or [] if e.get("source_type")} or {"(none)"}
            for k in kinds:
                groups[k].append(r)
        else:
            groups[str(r.get(by) or "(unset)")].append(r)
    return {g: _metrics(rs) for g, rs in sorted(groups.items())}


def evaluate(workbook_id: str, key_path: str | Path, *, run_id: str | None = None, split: str | None = None,
             cfg: dict | None = None) -> dict:
    from eidos.copilot import evaluation

    cfg = cfg or evaluation.eval_config()
    key = load_boq_key(key_path, cfg=cfg)
    if split:
        key = [(k, x) for k, x in key if (x.get("split") or "") == split]
    cells = evaluation.load_cells(workbook_id, run_id=run_id)
    blocks = load_agent_blocks(workbook_id, run_id=run_id)
    rows = judge_cells(key, cells, blocks, cfg)
    unverified = sum(1 for k, x in key if str(x.get("verified") or "").lower() not in ("true", "yes", "1", "y"))
    return {"workbook_id": str(workbook_id), "run_id": run_id, "key": str(key_path), "split": split,
            "key_unverified_rows": unverified, "overall": _metrics(rows), "costs": _row_costs(rows),
            "by_field": breakdown(rows, "field"), "by_section": breakdown(rows, "section"),
            "by_doc_type": breakdown(rows, "doc_type"), "by_modality": breakdown(rows, "modality"),
            "by_complexity": breakdown(rows, "complexity"), "cells": rows}


__all__ = ["FIELD_WORKERS", "breakdown", "evaluate", "judge_cells", "load_agent_blocks", "load_boq_key", "ratio"]
