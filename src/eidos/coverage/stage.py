"""Stage 85 `coverage`: word accounting on every page, residual_text objects, page_coverage roll-up, review items.

Per page (each in its own page_job, so one bad page never stops the stage):
1. Words of words.json (eidos.extract.common.load_words) are normalized and claimed by
   - any stage's objects on the page (object bbox and evidence bboxes) whose text contains the word
     (coverage_params.require_text_match; continuation fragments also match their first fragment's text),
   - boilerplate: boilerplate regions (page header/footer, repeated lines) and the triage repeated lines,
   - nothing, for punctuation-only words (coverage_params.ignore_word_regex: not counted).
2. Unclaimed words are clustered into lines and blocks and become `residual_text` objects (stage coverage,
   deterministic ids keyed by their box, evidence with the text) - indexed like other text, so nothing is lost.
3. page_coverage(stage="coverage") rolls the page up: expected kinds (ruleset coverage_expectations), detected
   counts by object type, word metrics, the other stages' page_coverage metrics (docling_item_coverage,
   drawing_extract ink/word coverage ...), failed / not-run stages (pages.stage_status + processing_jobs),
   review_count; state complete | partial | failed.
4. Review items (stage coverage): low_word_coverage, page_without_objects, missing_expected_kind, stage_failed,
   stage_not_run.

Metrics: word_coverage = (claimed + boilerplate + residual) / words (the accounting - 1.0 unless residual
creation failed); word_coverage_extracted = (claimed + boilerplate) / words (how much structured extraction
read - compared with coverage_params.word_coverage_min).
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from eidos.coverage.words import (
    Claimer,
    Line,
    NWord,
    claim_words,
    cluster_blocks,
    cluster_lines,
    compact,
    normalize_words,
)
from eidos.db.models import InformationObject, ObjectEvidence, Page, PageCoverage, Region, ReviewItem, TocNode
from eidos.extract.common import (
    add_evidence,
    add_object,
    boilerplate_key,
    boilerplate_keys,
    clear_stage_outputs,
    load_words,
    page_route,
)
from eidos.geometry import union, valid
from eidos.graph import add_review_item, upsert_coverage
from eidos.ids import bbox_key
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.registry import get_profile, get_ruleset
from eidos.registry.rules import evaluate

STAGE = "coverage"
METHOD = "word_accounting"
RESIDUAL = "residual_text"
_DEFAULTS: dict[str, Any] = {
    "word_coverage_min": 0.85, "min_word_overlap": 0.5, "require_text_match": True, "bbox_only_object_types": [],
    "ignore_word_regex": r"^[\W_]+$", "non_claiming_stages": [STAGE], "line_y_overlap": 0.5, "line_max_gap_h": 3.0,
    "block_max_gap_h": 1.0, "block_x_tolerance": 0.05, "max_residual_chars": 4000, "no_object_ok_families": ["blank"],
    "route_stages": {"docling": ["docling_extract"], "drawing": ["drawing_extract"],
                     "datasheet": ["drawing_extract"]},
    "max_gaps": 50,
}
_LIFT = ("docling_item_coverage", "ink_coverage", "residual_ink_share")


def coverage_params(s: Session, profile_key: str = "generic", overrides: dict | None = None) -> dict:
    """coverage_params ruleset < profile `coverage` block < call overrides."""
    base = next(((r.get("then") or {}) for r in get_ruleset("coverage_params", s) if r.get("kind") == "params"), {})
    prof = (get_profile(profile_key, s) or {}).get("coverage") or {}
    return {**_DEFAULTS, **base, **prof, **(overrides or {})}


# ------------------------------------------------------------------------------------------------ claimers
def _claimers(s: Session, page: Page, p: dict) -> list[Claimer]:
    skip_stages = set(p.get("non_claiming_stages") or [])
    bbox_only = set(p.get("bbox_only_object_types") or [])
    require_text = bool(p.get("require_text_match", True))
    objs = [o for o in s.scalars(select(InformationObject).where(InformationObject.page_id == page.id))
            if (o.metadata_ or {}).get("stage") not in skip_stages]
    texts: dict[Any, str] = {o.id: " ".join(x for x in (o.title, o.content_text) if x) for o in objs}
    # continuation fragments (Docling multi-page items) also match the text of their first fragment
    firsts = {(o.structured_content or {}).get("continuation_of") for o in objs} - {None}
    if firsts:
        for fid, t, c in s.execute(select(InformationObject.id, InformationObject.title,
                                          InformationObject.content_text)
                                   .where(InformationObject.id.in_([f for f in firsts if _is_uuid(f)]))):
            texts[str(fid)] = " ".join(x for x in (t, c) if x)
    out: list[Claimer] = []
    by_id = {o.id: o for o in objs}
    for o in objs:
        own = texts.get(o.id, "")
        cont = (o.structured_content or {}).get("continuation_of")
        full = compact(" ".join(x for x in (own, texts.get(cont, "") if cont else "") if x))
        txt = None if (o.object_type in bbox_only or not require_text) else full
        if (txt is None or txt) and valid(o.bbox_normalized):
            out.append(Claimer(o.bbox_normalized, "object", str(o.id), txt, (o.metadata_ or {}).get("stage")))
    for ev in s.scalars(select(ObjectEvidence).where(ObjectEvidence.page_id == page.id,
                                                     ObjectEvidence.information_object_id.in_(list(by_id)))):
        o = by_id.get(ev.information_object_id)
        if o is None or not valid(ev.bbox_normalized):
            continue
        txt_raw = " ".join(x for x in (ev.source_text, texts.get(o.id)) if x)
        txt = None if (o.object_type in bbox_only or not require_text) else compact(txt_raw)
        if txt is None or txt:
            out.append(Claimer(ev.bbox_normalized, "object", str(o.id), txt, (o.metadata_ or {}).get("stage")))
    for r in s.scalars(select(Region).where(Region.page_id == page.id, Region.is_boilerplate.is_(True))):
        if valid(r.bbox_normalized) and not (r.metadata_ or {}).get("bbox_missing"):
            out.append(Claimer(r.bbox_normalized, "boilerplate", str(r.id), None, (r.metadata_ or {}).get("stage")))
    return out


def _is_uuid(v: Any) -> bool:
    return isinstance(v, str) and len(v) == 36 and v.count("-") == 4


def _triage_lines(words: list[NWord], p: dict) -> list[list[NWord]]:
    """Text lines for boilerplate matching: words.json block/line numbers when present, else geometry."""
    if any(w.block or w.line for w in words):
        groups: dict[tuple[int, int], list[NWord]] = {}
        for w in words:
            groups.setdefault((w.block, w.line), []).append(w)
        return list(groups.values())
    return [ln.words for ln in cluster_lines(words, y_overlap=float(p["line_y_overlap"]),
                                            max_gap_h=float(p["line_max_gap_h"]))]


# ------------------------------------------------------------------------------------------------ one page
def account_page(s: Session, ctx: StageContext, page: Page, p: dict, rules: dict) -> dict:
    """Word accounting + roll-up for one page (inside the page's session). Returns the page counts."""
    clear_stage_outputs(s, [page.id], STAGE)
    page = s.get(Page, page.id)
    words = normalize_words(load_words(ctx.storage, page.document_version_id, page.page_number),
                            page.width, page.height)
    ignore = re.compile(p.get("ignore_word_regex") or r"^[\W_]+$")
    counted = [w for w in words if w.token and not ignore.match(w.text)]
    trivial = len(words) - len(counted)

    claims = claim_words(counted, _claimers(s, page, p), min_overlap=float(p["min_word_overlap"]))
    bp_keys = boilerplate_keys(page.triage)
    bp_words: set[int] = set()
    if bp_keys:  # lines over ALL words (a "-" in "Confidential - ACME" is part of the repeated line's text)
        for ln in _triage_lines(words, p):
            if boilerplate_key(" ".join(w.text for w in sorted(ln, key=lambda w: w.x0))) in bp_keys:
                bp_words.update(w.idx for w in ln)
    by_stage: Counter = Counter()
    n_obj = n_bp = 0
    unclaimed: list[NWord] = []
    for w, c in zip(counted, claims):
        if c is not None and c.kind == "object":
            n_obj += 1
            by_stage[c.stage or "unknown"] += 1
        elif c is not None or w.idx in bp_words:
            n_bp += 1
        else:
            unclaimed.append(w)

    residual_ids, residual_words, gaps = _write_residuals(s, page, unclaimed, p)
    total = len(counted)
    extracted = (n_obj + n_bp) / total if total else 1.0
    accounted = (n_obj + n_bp + residual_words) / total if total else 1.0

    # ---- roll-up
    detected = dict(s.execute(select(InformationObject.object_type, func.count())
                              .where(InformationObject.page_id == page.id)
                              .group_by(InformationObject.object_type)).all())
    n_structured = sum(v for k, v in detected.items() if k != RESIDUAL)
    node = s.get(TocNode, page.toc_node_id) if page.toc_node_id else None
    route = page_route(s, page, rules=rules["routing"], toc_node=node)
    data = {"page_family": page.page_family, "doc_kind": node.doc_kind if node else None,
            "discipline": node.discipline if node else None, "route": route, "words_total": total}
    expected: list[dict] = []
    for hit in evaluate(rules["expectations"], data):
        expected.extend(hit.get("expected") or [])
    missing = [e["kind"] for e in expected if not any(detected.get(t) for t in e.get("object_types") or [])]

    other = list(s.scalars(select(PageCoverage).where(PageCoverage.page_id == page.id,
                                                      PageCoverage.stage != STAGE)))
    stage_metrics = {c.stage: {"state": c.state, **(c.metrics or {})} for c in other}
    status = page.stage_status or {}
    failed = sorted({k for k, v in status.items() if v == "failed"} | _failed_jobs(s, page.id)
                    | {c.stage for c in other if c.state == "failed"})
    failed = [f for f in failed if f != STAGE]
    expected_stages = (p.get("route_stages") or {}).get(route) or []
    not_run = [st for st in expected_stages if st not in status and st not in stage_metrics]
    for c in other:
        for g in (c.gaps or [])[: int(p["max_gaps"])]:
            gaps.append({**g, "stage": c.stage})

    metrics: dict[str, Any] = {
        "words_total": total, "words_ignored": trivial, "words_claimed": n_obj, "words_boilerplate": n_bp,
        "words_residual": residual_words, "residual_blocks": len(residual_ids),
        "word_coverage": round(accounted, 4), "word_coverage_extracted": round(extracted, 4),
        "words_by_stage": dict(by_stage), "objects": n_structured, "route": route, "stages": stage_metrics,
    }
    for key in _LIFT:
        for m in stage_metrics.values():
            if key in m and key not in metrics:
                metrics[key] = m[key]
    if "word_coverage" in stage_metrics.get("drawing_extract", {}):
        metrics["drawing_word_coverage"] = stage_metrics["drawing_extract"]["word_coverage"]

    reviews = _review(s, page, p, total=total, extracted=extracted, n_structured=n_structured, missing=missing,
                      failed=failed, not_run=not_run)
    gaps += [{"kind": "missing_expected_kind", "detail": k} for k in missing]
    gaps += [{"kind": "stage_failed", "detail": st} for st in failed]
    gaps += [{"kind": "stage_not_run", "detail": st} for st in not_run]
    low = total > 0 and extracted < float(p["word_coverage_min"])
    no_obj = n_structured == 0 and page.page_family not in (p.get("no_object_ok_families") or [])
    state = "failed" if failed else ("partial" if (missing or not_run or low or no_obj or accounted < 1.0)
                                     else "complete")
    s.flush()
    review_count = s.scalar(select(func.count()).select_from(ReviewItem).where(
        ReviewItem.page_id == page.id, ReviewItem.state == "open")) or 0
    upsert_coverage(s, version_id=page.document_version_id, page_id=page.id, stage=STAGE, state=state,
                    expected_kinds=[e["kind"] for e in expected], detected_counts=detected, metrics=metrics,
                    gaps=gaps[: int(p["max_gaps"]) * 4], review_count=review_count)
    return {"words": total, "residual_words": residual_words, "residual_objects": len(residual_ids),
            "reviews": reviews, f"state:{state}": 1}


def _failed_jobs(s: Session, page_id) -> set[str]:
    rows = s.execute(text("""
        SELECT DISTINCT ON (stage) stage, status FROM processing_jobs
        WHERE page_id = :p ORDER BY stage, created_at DESC"""), {"p": page_id}).all()
    return {st for st, status in rows if status == "failed"}


def _write_residuals(s: Session, page: Page, unclaimed: list[NWord], p: dict) -> tuple[list, int, list[dict]]:
    if not unclaimed:
        return [], 0, []
    lines = cluster_lines(unclaimed, y_overlap=float(p["line_y_overlap"]), max_gap_h=float(p["line_max_gap_h"]))
    blocks = cluster_blocks(lines, max_gap_h=float(p["block_max_gap_h"]), x_tolerance=float(p["block_x_tolerance"]))
    ids, n_words, gaps = [], 0, []
    max_chars = int(p["max_residual_chars"])
    for blk in sorted(blocks, key=lambda b: (round(b[0].box["y0"], 4), b[0].box["x0"])):
        box = union([ln.box for ln in blk])
        body = "\n".join(ln.text for ln in blk)
        o = add_object(s, page, stage=STAGE, object_type=RESIDUAL, extraction_method=METHOD,
                       content_text=body[:max_chars], bbox=box, key=f"residual:{bbox_key(box)}",
                       observed_type=RESIDUAL, confidence=1.0,
                       structured={"n_words": sum(len(ln.words) for ln in blk), "n_lines": len(blk),
                                   "lines": [_line_json(ln) for ln in blk], "source": "words.json"},
                       metadata={"truncated": len(body) > max_chars})
        add_evidence(s, o, evidence_type="text_span", bbox=box, source_text=body[:max_chars],
                     extraction_method=METHOD)
        ids.append(o.id)
        n_words += sum(len(ln.words) for ln in blk)
        gaps.append({"kind": RESIDUAL, "object_id": str(o.id), "bbox": box, "text": body[:80]})
    return ids, n_words, gaps


def _line_json(ln: Line) -> dict:
    return {"text": ln.text, "bbox": {k: round(v, 5) for k, v in ln.box.items()}}


def _review(s: Session, page: Page, p: dict, *, total: int, extracted: float, n_structured: int,
            missing: list[str], failed: list[str], not_run: list[str]) -> int:
    n = 0

    def add(issue: str, summary: str, severity: str, details: dict) -> None:
        nonlocal n
        add_review_item(s, version_id=page.document_version_id, issue_type=issue, target_kind="page",
                        target_id=page.id, summary=summary, stage=STAGE, page_id=page.id, severity=severity,
                        details=details)
        n += 1

    pn = page.page_number
    if n_structured == 0 and page.page_family not in (p.get("no_object_ok_families") or []):
        add("page_without_objects", f"Page {pn}: nothing was extracted", "high" if total else "medium",
            {"words_total": total, "page_family": page.page_family})
    if total and extracted < float(p["word_coverage_min"]):
        add("low_word_coverage", f"Page {pn}: only {extracted:.0%} of the words were read into extracted items",
            "medium", {"word_coverage_extracted": round(extracted, 4), "threshold": p["word_coverage_min"],
                       "words_total": total})
    if missing:
        add("missing_expected_kind", f"Page {pn}: expected {', '.join(missing)} not found", "medium",
            {"missing": missing, "page_family": page.page_family})
    if failed:
        add("stage_failed", f"Page {pn}: stage(s) failed: {', '.join(failed)}", "high", {"stages": failed})
    if not_run:
        add("stage_not_run", f"Page {pn}: stage(s) not run: {', '.join(not_run)}", "low", {"stages": not_run})
    return n


# ------------------------------------------------------------------------------------------------ stage
@stage(STAGE, order=85, label="Checking nothing was missed")
def run(ctx: StageContext) -> StageResult:
    with ctx.session() as s:
        p = coverage_params(s, ctx.options.get("profile", "generic"), ctx.options.get("coverage"))
        rules = {"routing": get_ruleset("extract_routing", s), "expectations": get_ruleset("coverage_expectations", s)}
        pages = ctx.pages(s)
    counts: Counter = Counter()
    failed: list[int] = []
    for pg in pages:
        done = False
        page_counts: dict = {}
        with ctx.page_job(pg):
            with ctx.session() as s:
                page_counts = account_page(s, ctx, pg, p, rules)
            done = True
        if done:
            counts.update(page_counts)
            counts["pages"] += 1
        else:
            failed.append(pg.page_number)
    states = {k.split(":", 1)[1]: v for k, v in counts.items() if k.startswith("state:")}
    out = {"pages": counts["pages"], "words": counts["words"], "residual_words": counts["residual_words"],
           "residual_objects": counts["residual_objects"], "review_items": counts["reviews"], "states": states,
           "failed_pages": len(failed)}
    msg = (f"{counts['words']} words accounted on {counts['pages']} pages; {counts['residual_words']} kept as "
           f"residual text; {states.get('partial', 0)} partial, {states.get('failed', 0)} failed pages")
    return StageResult(ok=True, counts=out, failed_pages=failed, message=msg)


__all__ = ["account_page", "coverage_params", "run"]
