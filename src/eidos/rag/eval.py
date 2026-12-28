"""Evidence RAG evaluation harness (Phase E): compare retrieval modes and the agent on a gold question set.

Gold set (YAML; docs/DOMAIN_KB.md):

    questions:
      - id: q1
        question: "Which transmitter measures the level of the crude charge drum?"
        gold_pages: [3]                         # 1-based page numbers inside the version file
        gold_regions: [{page: 3, bbox: {x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.5}}]   # norm_tl, optional
        gold_objects: ["<information_object uuid>"]                              # optional
        expect_insufficient: false              # true = the documents cannot answer (abstention expected)
        domains: [instrumentation]              # optional tags, metrics are also broken down per domain

Modes: lexical, text, visual, graph, combined (eidos.rag.retrieval_service.RetrievalService channels) and agent
(eidos.rag.agent.answer_question with the profile's rag.pipeline), agent_v2 (the same with pipeline v2,
eidos.rag.pipeline_v2). Modules are imported lazily; a missing one makes that mode
"not available" instead of failing the run.

Metrics per mode: Recall@k, MRR, nDCG@k (binary page relevance over distinct pages in rank order),
source-region recall (a gold region counts as found when a top-k result on the same page has IoU >= 0.5),
object recall, citation correctness (all cited pages within the gold pages) and citation precision,
unsupported-claim rate (answer sentences without a citation marker), abstention accuracy (agent:
abstained == expect_insufficient), latency (mean / p50 / p95 ms) and model-call counts. Questions with
expect_insufficient are excluded from the ranking metrics.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from pathlib import Path

import yaml

ALL_MODES = ("lexical", "text", "visual", "graph", "combined", "agent", "agent_v2")
IOU_THRESHOLD = 0.5
GRAPH_SEEDS = 5

Runner = Callable[[dict, int], dict]
# A runner gets (question dict, k) and returns
#   {"items": [{page_number, page_id, bbox, kind, id}], "answer": str | None, "citations": list | None,
#    "abstained": bool | None, "model_calls": int}


class ModeUnavailable(Exception):
    pass


# ------------------------------------------------------------------------------------------------ gold set
def load_gold(path: str | Path) -> list[dict]:
    doc = yaml.safe_load(Path(path).read_text()) or {}
    return normalize_gold(doc)


def normalize_gold(doc: dict | list) -> list[dict]:
    items = doc.get("questions", []) if isinstance(doc, dict) else list(doc)
    out = []
    for i, q in enumerate(items, 1):
        if not isinstance(q, dict) or not str(q.get("question") or "").strip():
            raise ValueError(f"gold question #{i} has no 'question'")
        out.append({"id": str(q.get("id") or f"q{i}"), "question": str(q["question"]).strip(),
                    "gold_pages": [int(p) for p in q.get("gold_pages") or []],
                    "gold_regions": [{"page": int(r["page"]), "bbox": _bbox(r.get("bbox"))}
                                     for r in q.get("gold_regions") or [] if r.get("page") is not None],
                    "gold_objects": [str(o) for o in q.get("gold_objects") or []],
                    "expect_insufficient": bool(q.get("expect_insufficient", False)),
                    "domains": [str(d) for d in q.get("domains") or []]})
    return out


# ------------------------------------------------------------------------------------------------ metrics
def _bbox(b) -> dict | None:
    if not b:
        return None
    if isinstance(b, dict):
        try:
            return {k: float(b[k]) for k in ("x0", "y0", "x1", "y1")}
        except (KeyError, TypeError, ValueError):
            return None
    try:
        x0, y0, x1, y1 = (float(v) for v in list(b)[:4])
    except (TypeError, ValueError):
        return None
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def iou(a, b) -> float:
    a, b = _bbox(a), _bbox(b)
    if not a or not b:
        return 0.0
    ix = max(0.0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]))
    iy = max(0.0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))
    inter = ix * iy
    area = lambda r: max(0.0, r["x1"] - r["x0"]) * max(0.0, r["y1"] - r["y0"])
    union = area(a) + area(b) - inter
    return inter / union if union > 0 else 0.0


def ranked_pages(items: list[dict]) -> list[int]:
    out: list[int] = []
    for it in items:
        p = it.get("page_number")
        if p is not None and int(p) not in out:
            out.append(int(p))
    return out


def page_metrics(pages: list[int], gold: list[int], k: int) -> dict:
    gold_set = set(gold)
    top = pages[:k]
    hits = [1 if p in gold_set else 0 for p in top]
    recall = sum(hits) / len(gold_set) if gold_set else 0.0
    rr = next((1.0 / (i + 1) for i, h in enumerate(hits) if h), 0.0)
    dcg = sum(h / math.log2(i + 2) for i, h in enumerate(hits))
    idcg = sum(1.0 / math.log2(i + 2) for i in range(min(len(gold_set), k)))
    return {"recall": recall, "mrr": rr, "ndcg": dcg / idcg if idcg else 0.0}


def region_recall(items: list[dict], gold_regions: list[dict], k: int, threshold: float = IOU_THRESHOLD) -> float:
    if not gold_regions:
        return 0.0
    top = items[:k]
    found = 0
    for g in gold_regions:
        if any(it.get("page_number") is not None and int(it["page_number"]) == g["page"]
               and iou(it.get("bbox"), g["bbox"]) >= threshold for it in top):
            found += 1
    return found / len(gold_regions)


def object_recall(items: list[dict], gold_objects: list[str], k: int) -> float:
    if not gold_objects:
        return 0.0
    ids = {str(it.get("id")) for it in items[:k] if it.get("id")} | {str(it.get("object_id")) for it in items[:k]
                                                                     if it.get("object_id")}
    return sum(1 for o in gold_objects if o in ids) / len(gold_objects)


def citation_metrics(citations: list[dict], gold_pages: list[int]) -> dict | None:
    pages = {int(c["page_number"]) for c in citations or [] if c.get("page_number") is not None}
    if not pages or not gold_pages:
        return None
    inside = pages & set(gold_pages)
    return {"correct": pages <= set(gold_pages), "precision": len(inside) / len(pages)}


_SENT = re.compile(r"(?<=[.!?])\s+|\n+")
_MARK = re.compile(r"\[(?:E)?\d+(?:\s*[,;]\s*(?:E)?\d+)*\]")


def unsupported_rate(answer: str | None, min_words: int = 4) -> float | None:
    """Share of claim-like answer sentences (>= min_words words) that carry no citation marker [n] / [En]."""
    if not answer:
        return None
    claims = [s for s in (x.strip() for x in _SENT.split(answer)) if len(s.split()) >= min_words]
    if not claims:
        return None
    return sum(1 for s in claims if not _MARK.search(s)) / len(claims)


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    v = sorted(vals)
    i = min(len(v) - 1, max(0, math.ceil(q * len(v)) - 1))
    return v[i]


def _mean(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 4) if vals else None


# ------------------------------------------------------------------------------------------------ runners
def _items_from_candidates(cands) -> list[dict]:
    out = []
    for c in cands or []:
        ref = getattr(c, "ref", None)
        out.append({"page_number": getattr(c, "page_number", None), "page_id": getattr(c, "page_id", None),
                    "bbox": getattr(c, "bbox", None), "kind": getattr(ref, "kind", None),
                    "id": str(getattr(ref, "id", "")) or None})
    return out


def _retrieval_runner(svc, mode: str) -> Runner:
    def run(q: dict, k: int) -> dict:
        text = q["question"]
        if mode == "lexical":
            cands, _ = svc.hybrid(text, top_k=k, channels=("lexical",))
        elif mode == "text":
            cands = svc.search_text(text, top_k=k)
        elif mode == "visual":
            cands = svc.search_visual(text, top_k=k)
        elif mode == "combined":
            cands, _ = svc.hybrid(text, top_k=k)
        elif mode == "graph":
            seeds, _ = svc.hybrid(text, top_k=k, channels=("lexical", "text", "identifier"))
            cands, seen = list(seeds), {c.key() for c in seeds}
            for c in seeds[:GRAPH_SEEDS]:
                for n in (svc.get_graph_neighbors(c.ref, depth=1) or {}).get("nodes") or []:
                    if n.key() not in seen:
                        seen.add(n.key())
                        cands.append(n)
        else:
            raise ModeUnavailable(f"unknown mode {mode}")
        return {"items": _items_from_candidates(cands), "answer": None, "citations": None, "abstained": None,
                "model_calls": 0}

    return run


def _agent_runner(version_id: str, pipeline: str | None = None) -> Runner:
    """The Evidence agent; pipeline "v2" = eidos.rag.pipeline_v2 (mode agent_v2), None = the profile's rag.pipeline."""
    from eidos.rag.agent import answer_question

    def run(q: dict, k: int) -> dict:
        res = answer_question(q["question"], version_id, options={"pipeline": pipeline} if pipeline else None)
        cits = res.get("citations") or []
        plan = res.get("plan") or {}
        items = [{"page_number": c.get("page_number"), "page_id": c.get("page_id"), "bbox": c.get("bbox"),
                  "kind": "object" if c.get("object_id") else None, "id": c.get("object_id")} for c in cits]
        insufficient = plan.get("insufficient_evidence")
        calls = plan.get("model_calls", plan.get("turns", 0))
        return {"items": items, "answer": res.get("answer"), "citations": cits,
                "abstained": bool(insufficient) or not cits, "model_calls": int(calls or 0)}

    return run


def default_runners(version_id: str, modes: list[str]) -> dict[str, Runner | str]:
    """mode -> runner, or a reason string when the mode is not available."""
    out: dict[str, Runner | str] = {}
    svc, svc_err = None, None
    if any(m not in ("agent", "agent_v2") for m in modes):
        try:
            from eidos.rag.retrieval_service import RetrievalService

            svc = RetrievalService([version_id])
        except ImportError as e:
            svc_err = f"not available: retrieval service missing ({e.name or e})"
        except Exception as e:  # noqa: BLE001
            svc_err = f"not available: {e!r}"
    for m in modes:
        if m in ("agent", "agent_v2"):
            try:
                out[m] = _agent_runner(version_id, "v2" if m == "agent_v2" else None)
            except ImportError as e:
                out[m] = f"not available: agent missing ({e.name or e})"
            continue
        if svc is None:
            out[m] = svc_err or "not available"
            continue
        if m == "visual":
            try:
                from eidos.rag.visual_store import visual_available

                if not visual_available([version_id]):
                    out[m] = "not available: no visual index for this version"
                    continue
            except ImportError as e:
                out[m] = f"not available: visual store missing ({e.name or e})"
                continue
        out[m] = _retrieval_runner(svc, m)
    return out


# ------------------------------------------------------------------------------------------------ evaluate
def evaluate_mode(gold: list[dict], runner: Runner, k: int) -> dict:
    per_q, lat = [], []
    agg: dict[str, list[float]] = {x: [] for x in ("recall", "mrr", "ndcg", "region_recall", "object_recall",
                                                   "citation_correct", "citation_precision", "unsupported",
                                                   "abstention")}
    by_domain: dict[str, list[float]] = {}
    calls = errors = 0
    for q in gold:
        t0 = time.perf_counter()
        try:
            res = runner(q, k) or {}
            err = None
        except Exception as e:  # noqa: BLE001 - one failing question must not stop the evaluation
            res, err = {}, repr(e)[:300]
            errors += 1
        ms = (time.perf_counter() - t0) * 1000
        lat.append(ms)
        items = res.get("items") or []
        calls += int(res.get("model_calls") or 0)
        row: dict = {"id": q["id"], "latency_ms": round(ms, 1), "n_results": len(items),
                     "pages": ranked_pages(items)[:k]}
        if err:
            row["error"] = err
        if not q["expect_insufficient"] and q["gold_pages"]:
            pm = page_metrics(row["pages"], q["gold_pages"], k)
            row.update(pm)
            for m in ("recall", "mrr", "ndcg"):
                agg[m].append(pm[m])
            for d in q["domains"]:
                by_domain.setdefault(d, []).append(pm["recall"])
        if q["gold_regions"] and not q["expect_insufficient"]:
            row["region_recall"] = region_recall(items, q["gold_regions"], k)
            agg["region_recall"].append(row["region_recall"])
        if q["gold_objects"] and not q["expect_insufficient"]:
            row["object_recall"] = object_recall(items, q["gold_objects"], k)
            agg["object_recall"].append(row["object_recall"])
        cm = citation_metrics(res.get("citations"), q["gold_pages"]) if res.get("citations") is not None else None
        if cm:
            row["citation_correct"] = cm["correct"]
            agg["citation_correct"].append(1.0 if cm["correct"] else 0.0)
            agg["citation_precision"].append(cm["precision"])
        if res.get("abstained") is not None:
            row["abstained"] = bool(res["abstained"])
            agg["abstention"].append(1.0 if row["abstained"] == q["expect_insufficient"] else 0.0)
            if not row["abstained"]:
                ur = unsupported_rate(res.get("answer"))
                if ur is not None:
                    row["unsupported_rate"] = ur
                    agg["unsupported"].append(ur)
        per_q.append(row)
    metrics = {f"recall@{k}": _mean(agg["recall"]), "mrr": _mean(agg["mrr"]), f"ndcg@{k}": _mean(agg["ndcg"]),
               "region_recall": _mean(agg["region_recall"]), "object_recall": _mean(agg["object_recall"]),
               "citation_correctness": _mean(agg["citation_correct"]),
               "citation_precision": _mean(agg["citation_precision"]),
               "unsupported_claim_rate": _mean(agg["unsupported"]), "abstention_accuracy": _mean(agg["abstention"]),
               "latency_ms_mean": round(sum(lat) / len(lat), 1) if lat else None,
               "latency_ms_p50": round(_pct(lat, 0.5), 1) if lat else None,
               "latency_ms_p95": round(_pct(lat, 0.95), 1) if lat else None,
               "model_calls": calls, "errors": errors,
               "recall_by_domain": {d: _mean(v) for d, v in sorted(by_domain.items())}}
    return {"available": True, "n": len(gold), "n_answerable": len(agg["recall"]), "metrics": metrics,
            "questions": per_q}


def run_eval(gold: list[dict], version_id: str, modes: list[str] | None = None, k: int = 10,
             runners: dict[str, Runner | str] | None = None) -> dict:
    modes = [m for m in (modes or list(ALL_MODES))]
    unknown = [m for m in modes if m not in ALL_MODES]
    if unknown:
        raise ValueError(f"unknown modes {unknown}; available: {list(ALL_MODES)}")
    runners = runners if runners is not None else default_runners(version_id, modes)
    report: dict = {"version_id": str(version_id), "k": k, "n_questions": len(gold), "modes": {}}
    for m in modes:
        r = runners.get(m, "not available")
        if isinstance(r, str) or r is None:
            report["modes"][m] = {"available": False, "reason": r or "not available"}
            continue
        report["modes"][m] = evaluate_mode(gold, r, k)
    return report


def format_report(report: dict) -> str:
    k = report["k"]
    cols = [(f"recall@{k}", "R@k"), ("mrr", "MRR"), (f"ndcg@{k}", "nDCG"), ("region_recall", "RegR"),
            ("citation_correctness", "CitOK"), ("unsupported_claim_rate", "Unsup"), ("abstention_accuracy", "Abst"),
            ("latency_ms_mean", "ms"), ("model_calls", "calls")]
    lines = [f"version {report['version_id']}  questions {report['n_questions']}  k={k}",
             f"{'mode':<10}" + "".join(f"{h:>8}" for _c, h in cols)]
    for m, r in report["modes"].items():
        if not r.get("available"):
            lines.append(f"{m:<10}  {r.get('reason')}")
            continue
        vals = []
        for c, _h in cols:
            v = r["metrics"].get(c)
            vals.append(f"{'-':>8}" if v is None else (f"{v:>8.3f}" if isinstance(v, float) else f"{v:>8}"))
        lines.append(f"{m:<10}" + "".join(vals))
    return "\n".join(lines)
