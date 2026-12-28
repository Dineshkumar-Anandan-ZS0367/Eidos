"""BOQ agent evaluation report: run custom metrics (+ RAGAS) for a workbook against a key -> dict / markdown."""

from __future__ import annotations

import json
from pathlib import Path

HEADLINE = ("answerable_accuracy", "abstention_correctness", "abstained_without_proof", "unsupported_rate",
            "not_found_precision", "not_found_recall", "evidence_coverage", "attribution_accuracy",
            "calculation_accuracy", "retry_success", "worker_selection_accuracy", "review_rate")


def run(workbook_id: str, key_path: str | Path, *, run_id: str | None = None, split: str | None = None,
        ragas: bool = True, ragas_metrics: list[str] | None = None) -> dict:
    from eidos.copilot.boq_agent.metrics import custom

    res = custom.evaluate(workbook_id, key_path, run_id=run_id, split=split)
    if ragas:
        from eidos.copilot.boq_agent.metrics import ragas_adapter

        res["ragas"] = ragas_adapter.evaluate(res["cells"], metrics=ragas_metrics)
    else:
        res["ragas"] = {"metrics": {}, "skipped": "--no-ragas"}
    return res


def _pct(v) -> str:
    return "n/a" if v is None else f"{100 * v:.1f}%"


def _n(m: dict, k: str) -> str:
    return {"answerable_accuracy": f"{m['value_cells']}", "abstention_correctness": f"{m['not_in_evidence_cells']}",
            "abstained_without_proof": f"{m['not_in_evidence_cells']}"}.get(k, "")


def markdown(res: dict, *, title: str = "BOQ agent evaluation", max_cells: int = 200) -> str:
    o = res["overall"]
    lines = [f"# {title}", "", f"- workbook `{res['workbook_id']}`, run `{res.get('run_id') or 'current answers'}`, "
             f"key `{res['key']}`" + (f", split `{res['split']}`" if res.get("split") else ""),
             (f"- key cells {o['key_cells']} (value {o['value_cells']}, not in evidence {o['not_in_evidence_cells']}, "
             f"not applicable {o['not_applicable_cells']}, unmatched {o['unmatched']})")]
    if res.get("key_unverified_rows"):
        lines.append(f"- **{res['key_unverified_rows']} key rows are not verified by an engineer: these numbers are "
                     "provisional and cannot support a target claim.**")
    lines += ["", ("Answerable-cell accuracy and abstention correctness are separate: an abstention counts as correct "
              "only with a valid absence proof."), "", "| metric | value | n |", "|---|---|---|"]
    lines += [f"| {k} | {_pct(o.get(k))} | {_n(o, k)} |" for k in HEADLINE]
    c = res.get("costs") or {}
    lines += ["", "## Cost per description", "", (f"rows {c.get('rows')}, query plan completeness "
              f"{_pct(c.get('query_plan_completeness'))}"), "", "| | mean | max |", "|---|---|---|"]
    lines += [f"| {k} | {(c.get(k) or {}).get('mean')} | {(c.get(k) or {}).get('max')} |"
              for k in ("queries", "llm_calls", "vlm_calls", "critic_calls", "tokens", "seconds")]
    rg = res.get("ragas") or {}
    lines += ["", "## RAGAS", ""]
    j = rg.get("judge") or {}
    if j:
        lines.append(f"judge: provider `{j.get('provider')}` model `{j.get('model')}`"
                     + (" **(fallback: not the independent verifier)**" if j.get("fallback") else ""))
    lines += ["", "| metric | value | n | note |", "|---|---|---|---|"]
    for k, m in (rg.get("metrics") or {}).items():
        lines.append(f"| {k} | {m.get('mean') if m.get('computed') else 'not computed'} | {m.get('n', '')} | "
                     f"{m.get('reason') or ''} |")
    for by in ("by_field", "by_section", "by_doc_type", "by_modality", "by_complexity"):
        groups = res.get(by) or {}
        if not groups:
            continue
        lines += ["", f"## {by.replace('_', ' ')}", "", ("| group | cells | answerable | abstention | unsupported | "
                  "review |"), "|---|---|---|---|---|---|"]
        for g, m in groups.items():
            lines.append(f"| {g} | {m['key_cells']} | {_pct(m['answerable_accuracy'])} | "
                         f"{_pct(m['abstention_correctness'])} | {_pct(m['unsupported_rate'])} | "
                         f"{_pct(m['review_rate'])} |")
    wrong = [r for r in res.get("cells") or [] if not r.get("correct_tol")][:max_cells]
    if wrong:
        lines += ["", "## Cells not judged correct", "", ("| cell | field | key | expected | got | agent status | "
                  "outcome | proof |"), "|---|---|---|---|---|---|---|---|"]
        for r in wrong:
            k = r["key"]
            lines.append(f"| {r.get('cell') or k.get('cell')} | {r.get('field')} | {k['status']} | "
                         f"{k.get('expected')} | {r.get('value')} | {r.get('agent_status')} | {r.get('outcome')} | "
                         f"{'valid' if r.get('proof_valid') else ''} |")
    return "\n".join(lines) + "\n"


def to_json(res: dict) -> str:
    return json.dumps(res, indent=2, default=str)


__all__ = ["HEADLINE", "markdown", "run", "to_json"]
