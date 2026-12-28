"""Evidence pipeline v2, step 2 - fanout_retrieve: every sub-question of the plan (eidos.rag.understand) runs against
ALL retrieval channels of eidos.rag.retrieval_service.RetrievalService, and count / list questions over tagged
instruments get the exhaustive census of the BOQ Copilot (eidos.copilot.census, imported only).

    fanout(plan, service, version_ids, cfg) -> FanoutResult

Channels per sub-question (results and hit counts are kept per channel, so an empty or skipped source is visible):
    graph   exact-identifier lookup of the validated identifiers (search_exact_identifier); without identifiers the
            `identifier` channel of hybrid() over the keywords; plus bounded graph neighbours of the top hits
            (get_graph_neighbors, depth 1). Neighbours remember the hit they were expanded from.
    text    search_text over the semantic phrasing and over the keywords (lexical + text vectors + table rows)
    visual  search_visual (ColQwen page / view units) over the visual description
    sheet   page images of the sheets whose title block names the subject (understand's validation; shared by
            every sub-question)
    census  (count / list with a valid census spec) the census of every tag of the versions in scope: spec grounded
            in the documents (census.ground_spec), area -> tag units (alias registry), DELETED excluded, one
            instrument per tag identity; reported per page

Channels run in parallel lanes (one thread per channel; the sub-questions of one channel run in order, because the
text embedder and the ColQwen client are shared per service). Nothing here changes RetrievalService. Every failure
is recorded on its channel and never raises."""

from __future__ import annotations

import contextvars
import dataclasses
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any

log = logging.getLogger(__name__)

CHANNELS = ("graph", "text", "visual")

DEFAULTS: dict = {
    "top_k": {"graph": 6, "text": 8, "visual": 6},
    "graph_seeds": 2,          # top graph hits expanded through the graph (per sub-question)
    "graph_per_seed": 3,
    "parallel": True,
    "timeout_s": 90,           # the whole fanout; lanes still running after it are reported as timed out
    "census_max_tags": 400,    # tags listed in the census result
    "census_max_occurrences": 3,
    "page_hint_window": 0,     # page_hints -> filters.page_range [min - w, max + w]
    "doc_kind_filters": {},    # optional doc kind -> RetrievalService filters (e.g. {"data_sheet": {"domains": [...]}})
}


@dataclasses.dataclass
class ChannelResult:
    name: str
    queries: list[str] = dataclasses.field(default_factory=list)
    hits: list = dataclasses.field(default_factory=list)  # Candidates in channel rank order
    linked: list = dataclasses.field(default_factory=list)  # [(Candidate, seed Candidate)] graph neighbours
    error: str | None = None
    skipped: str | None = None
    note: str | None = None
    ms: float = 0.0

    @property
    def count(self) -> int:
        return len(self.hits) + len(self.linked)

    def summary(self) -> dict:
        return {"queries": self.queries[:4], "hits": len(self.hits), "linked": len(self.linked),
                "error": self.error, "skipped": self.skipped, "note": self.note, "ms": round(self.ms, 1)}

    def label(self) -> str:
        if self.error:
            return f"{self.name} error"
        if self.skipped:
            return f"{self.name} skipped"
        return f"{self.name} {self.count}"


@dataclasses.dataclass
class SubResult:
    index: int
    question: str
    channels: dict[str, ChannelResult] = dataclasses.field(default_factory=dict)

    def counts(self) -> dict:
        return {k: c.count for k, c in self.channels.items()}


@dataclasses.dataclass
class FanoutResult:
    subs: list[SubResult]
    sheets: list = dataclasses.field(default_factory=list)  # sheet-title page Candidates of the subject
    census: dict | None = None
    ms: float = 0.0
    timed_out: list[str] = dataclasses.field(default_factory=list)

    def summary(self) -> dict:
        return {"sub_questions": [{"index": s.index, "question": s.question,
                                   "channels": {k: c.summary() for k, c in s.channels.items()}} for s in self.subs],
                "sheets": len(self.sheets), "census": census_summary(self.census), "ms": round(self.ms, 1),
                "timed_out": self.timed_out}


# ---------------------------------------------------------------------------------------------- filters
def _filters(sq: dict, cfg: dict) -> dict | None:
    f: dict = {}
    hints = (sq.get("scope") or {}).get("page_hints") or []
    if hints:
        w = int(cfg.get("page_hint_window") or 0)
        f["page_range"] = [max(1, min(hints) - w), max(hints) + w]
    kinds = (sq.get("scope") or {}).get("doc_kinds") or []
    for k in kinds:
        extra = (cfg.get("doc_kind_filters") or {}).get(k)
        if isinstance(extra, dict):
            for fk, fv in extra.items():
                if isinstance(fv, list):
                    f[fk] = list(dict.fromkeys([*(f.get(fk) or []), *fv]))
                else:
                    f[fk] = fv
    return f or None


def _interleave(lists: list[list]) -> list:
    out, seen = [], set()
    for i in range(max((len(x) for x in lists), default=0)):
        for lst in lists:
            if i < len(lst):
                c = lst[i]
                k = _key(c)
                if k not in seen:
                    seen.add(k)
                    out.append(c)
    return out


def _key(c: Any) -> tuple:
    from eidos.rag.tools import EvidenceRegistry

    return EvidenceRegistry.key_of(c)


# ---------------------------------------------------------------------------------------------- channels
def run_graph(service, sq: dict, subject_ids: list[str], cfg: dict) -> ChannelResult:
    r = ChannelResult("graph")
    t0 = time.perf_counter()
    k = int((cfg.get("top_k") or {}).get("graph", 6))
    flt = _filters(sq, cfg)
    try:
        idents = list(dict.fromkeys([*(sq.get("graph") or {}).get("identifiers", []), *subject_ids]))[:4]
        lists = []
        for ident in idents:
            r.queries.append(f"identifier {ident}")
            lists.append(list(service.search_exact_identifier(ident, filters=flt, top_k=k) or []))
        if not idents:
            q = " ".join((sq.get("text") or {}).get("keywords") or []) or sq["question"]
            r.queries.append(f"identifier channel “{q[:60]}”")
            cands, _trace = service.hybrid(q, filters=flt, top_k=k, channels=("identifier",))
            lists.append(list(cands or []))
        r.hits = _interleave(lists)[:k]
        seeds = r.hits[: int(cfg.get("graph_seeds") or 2)]
        per = int(cfg.get("graph_per_seed") or 3)
        seen = {_key(c) for c in r.hits}
        for s in seeds:
            try:
                res = service.get_graph_neighbors(s.ref, depth=1, limits={"max_results": per})
            except Exception as e:  # noqa: BLE001 - neighbours are a bonus
                r.note = f"neighbours: {type(e).__name__}"
                continue
            for n in list((res or {}).get("nodes") or [])[:per]:
                if _key(n) not in seen:
                    seen.add(_key(n))
                    r.linked.append((n, s))
        if not r.hits and not idents:
            r.skipped = "no identifiers named and none found by the identifier channel"
    except Exception as e:  # noqa: BLE001
        log.warning("fanout graph channel failed: %s", e)
        r.error = f"{type(e).__name__}: {str(e)[:160]}"
    r.ms = (time.perf_counter() - t0) * 1000
    return r


def run_text(service, sq: dict, cfg: dict) -> ChannelResult:
    r = ChannelResult("text")
    t0 = time.perf_counter()
    k = int((cfg.get("top_k") or {}).get("text", 8))
    flt = _filters(sq, cfg)
    t = sq.get("text") or {}
    queries = [x for x in dict.fromkeys([t.get("semantic") or sq["question"], " ".join(t.get("keywords") or [])])
               if x and x.strip()]
    try:
        lists = []
        for q in queries:
            r.queries.append(q[:120])
            lists.append(list(service.search_text(q, filters=flt, top_k=k) or []))
        r.hits = _interleave(lists)[:k]
    except Exception as e:  # noqa: BLE001
        log.warning("fanout text channel failed: %s", e)
        r.error = f"{type(e).__name__}: {str(e)[:160]}"
    r.ms = (time.perf_counter() - t0) * 1000
    return r


def run_visual(service, sq: dict, cfg: dict) -> ChannelResult:
    r = ChannelResult("visual")
    t0 = time.perf_counter()
    k = int((cfg.get("top_k") or {}).get("visual", 6))
    desc = (sq.get("visual") or {}).get("description") or (sq.get("text") or {}).get("semantic") or sq["question"]
    r.queries.append(desc[:120])
    try:
        r.hits = list(service.search_visual(desc, filters=_filters(sq, cfg), top_k=k) or [])[:k]
        if not r.hits:
            r.note = "no visual hits; the visual index may not be built for these documents"
    except Exception as e:  # noqa: BLE001
        log.warning("fanout visual channel failed: %s", e)
        r.error = f"{type(e).__name__}: {str(e)[:160]}"
    r.ms = (time.perf_counter() - t0) * 1000
    return r


def subject_sheets(plan: dict, version_ids: list[str], question: str) -> list:
    """Page Candidates of the sheets whose title block names the subject (eidos.rag.tools.title_candidates)."""
    val = plan.get("validation") or {}
    names = [s["name"] for s in val.get("sheets") or []]
    if not names:
        return []
    try:
        from eidos.rag.tools import title_candidates

        return list(title_candidates(version_ids, " ".join(names)) or [])
    except Exception as e:  # noqa: BLE001
        log.warning("subject sheets failed: %s", e)
        return []


# ---------------------------------------------------------------------------------------------- census
def run_census(census_plan: dict | None, version_ids: list[str], cfg: dict) -> dict | None:
    """The census of the plan's spec over every version in scope; None when the plan has none. Result:
    {applied, skipped, spec, units, count, tags, by_page: [{version_id, page_id, page_number, tags}], excluded,
     excluded_total, context_rejected, grounding, pages_read}."""
    if not census_plan:
        return None
    out = {"applied": False, "skipped": census_plan.get("skipped"), "spec": census_plan.get("spec"),
           "units": census_plan.get("units"), "count": 0, "tags": [], "by_page": [], "excluded": [],
           "excluded_total": 0, "context_rejected": 0, "grounding": [], "pages_read": 0}
    if out["skipped"] or not out["spec"]:
        out["skipped"] = out["skipped"] or "no census spec"
        return out
    from eidos.rag.understand import _census_module

    C = _census_module()
    if C is None:
        out["skipped"] = "census not available"
        return out
    t0 = time.perf_counter()
    try:
        ccfg, _ = C.settings()
        ghash = C.grammar_hash(ccfg)
        indexes = [C.tag_index(str(v), ghash) for v in version_ids or []]
        units = out["units"] or []
        if not any(h for idx in indexes for h in idx.hits if not units or h.unit in units):
            out["skipped"] = "no tags in the documents for this scope"
            return out
        spec = dict(out["spec"])
        if hasattr(C, "ground_spec"):
            spec = C.ground_spec(indexes, spec, units, ccfg)
        out["spec"], out["grounding"] = spec, list(spec.get("grounding") or [])
        max_occ = int(cfg.get("census_max_occurrences") or 3)
        pages: dict[tuple, dict] = {}
        tags: list[str] = []
        for idx in indexes:
            o = C.select(idx, spec, units, ccfg)
            out["excluded"] += list(o.excluded)
            out["context_rejected"] += int(o.context_rejected)
            out["pages_read"] += int(o.pages_read)
            for h in o.counted:
                tags.append(h.tag)
                for occ in (o.occurrences.get(h.key) or [h])[:max_occ]:
                    pk = (str(idx.version_id), str(occ.page_id))
                    e = pages.setdefault(pk, {"version_id": str(idx.version_id), "page_id": occ.page_id,
                                              "page_number": occ.page_number, "sheet": occ.sheet,
                                              "doc": idx.doc_number.get(occ.toc_node_id or "", "") or None,
                                              "tags": [], "bboxes": []})
                    if occ.tag not in e["tags"]:
                        e["tags"].append(occ.tag)
                        e["bboxes"].append(occ.bbox)
        out["count"] = len(tags)
        out["tags"] = tags[: int(cfg.get("census_max_tags") or 400)]
        out["by_page"] = sorted(pages.values(), key=lambda e: (-len(e["tags"]), e["page_number"] or 0))
        out["excluded_total"] = len(out["excluded"])
        out["excluded"] = out["excluded"][:50]
        out["applied"] = True
    except Exception as e:  # noqa: BLE001 - normal retrieval still answers
        log.warning("census failed: %s", e)
        out["skipped"] = f"census failed: {type(e).__name__}: {str(e)[:120]}"
    out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


def census_summary(c: dict | None) -> dict | None:
    if not c:
        return None
    return {k: c.get(k) for k in ("applied", "skipped", "spec", "units", "count", "excluded_total",
                                  "context_rejected", "grounding", "pages_read")} | {
        "pages": len(c.get("by_page") or []), "tags": (c.get("tags") or [])[:50]}


# ---------------------------------------------------------------------------------------------- fanout
def fanout(plan: dict, service, version_ids: list[str], cfg: dict | None = None, *, question: str = "") -> FanoutResult:
    """Run every sub-question against every channel (+ the census); parallel lanes, one per channel."""
    cfg = {**DEFAULTS, **(cfg or {})}
    t0 = time.perf_counter()
    subs = [SubResult(i + 1, sq["question"]) for i, sq in enumerate(plan["sub_questions"])]
    subj = plan.get("subject") or {}
    subject_ids = list(dict.fromkeys([*subj.get("tags", []), *subj.get("drawing_numbers", [])]))

    def lane(channel: str) -> list[ChannelResult]:
        out = []
        for sq in plan["sub_questions"]:
            if channel == "graph":
                out.append(run_graph(service, sq, subject_ids, cfg))
            elif channel == "text":
                out.append(run_text(service, sq, cfg))
            else:
                out.append(run_visual(service, sq, cfg))
        return out

    jobs: dict[str, Any] = {ch: (lambda ch=ch: lane(ch)) for ch in CHANNELS}
    jobs["sheet"] = lambda: subject_sheets(plan, version_ids, question)
    jobs["census"] = lambda: run_census(plan.get("census"), version_ids, cfg)
    results: dict[str, Any] = {}
    timed_out: list[str] = []
    if cfg.get("parallel", True):
        ex = ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="rag-fanout")
        futs = {name: ex.submit(contextvars.copy_context().run, fn) for name, fn in jobs.items()}
        wait(list(futs.values()), timeout=float(cfg.get("timeout_s") or 90))
        for name, f in futs.items():
            if f.done():
                try:
                    results[name] = f.result()
                except Exception as e:  # noqa: BLE001
                    results[name] = e
            else:
                timed_out.append(name)
        ex.shutdown(wait=False, cancel_futures=True)
    else:
        for name, fn in jobs.items():
            try:
                results[name] = fn()
            except Exception as e:  # noqa: BLE001
                results[name] = e
    for ch in CHANNELS:
        res = results.get(ch)
        for i, s in enumerate(subs):
            if isinstance(res, list) and i < len(res):
                s.channels[ch] = res[i]
            else:
                s.channels[ch] = ChannelResult(ch, error="timed out" if ch in timed_out else
                                               f"{type(res).__name__}: {str(res)[:120]}")
    sheets = results.get("sheet")
    census = results.get("census")
    if "census" in timed_out:
        census = {"applied": False, "skipped": "census timed out", "spec": None, "units": None, "count": 0,
                  "tags": [], "by_page": [], "excluded": [], "excluded_total": 0}
    return FanoutResult(subs=subs, sheets=sheets if isinstance(sheets, list) else [],
                        census=census if isinstance(census, dict) else None,
                        ms=(time.perf_counter() - t0) * 1000, timed_out=timed_out)


__all__ = ["CHANNELS", "DEFAULTS", "ChannelResult", "FanoutResult", "SubResult", "census_summary", "fanout",
           "run_census", "run_graph", "run_text", "run_visual", "subject_sheets"]
