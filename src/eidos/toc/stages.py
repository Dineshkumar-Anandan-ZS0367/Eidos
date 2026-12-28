"""Stage 1 - TOC backbone.

  toc        (40) detect printed TOC pages -> two parsers (geometric words.json + Docling tables) ->
                  reconcile -> links -> ranges -> pack/section/document tree; derived TOC fallback.
  toc_assign (45) verify document nodes against their start pages, pages.toc_node_id, node stats.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select

from eidos.db.models import Document, ExtractionRun, Page, ProcessingProfile, TocNode
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.storage import keys
from eidos.toc.build import DocSpec, persist_tree
from eidos.toc.classify import classify, section_of
from eidos.toc.config import TocConfig, load_config
from eidos.toc.derived import group_pages, page_signals, title_from_page
from eidos.toc.detect import detect_runs
from eidos.toc.entries import Entry, assemble, attach_links, finalize, reconcile, resolve_starts
from eidos.toc.parse_geometric import Layout, parse_page
from eidos.toc.ranges import PackMap, build_pack_map, compute_ranges
from eidos.toc.text import PageWords, SourcePdf, load_page_words, norm_doc_number, norm_title

log = logging.getLogger("eidos.toc")


def profile_key_of(s, version) -> str:
    if version.processing_profile_id:
        p = s.get(ProcessingProfile, version.processing_profile_id)
        if p is not None:
            return p.profile_key
    return "generic"


class PageCache:
    """Page rows (as dicts) + lazily loaded words/text for one version."""

    def __init__(self, ctx: StageContext, rows: list[Page], src: SourcePdf, cfg: TocConfig):
        self.ctx, self.src, self.cfg = ctx, src, cfg
        self.rows = {p.page_number: p for p in rows}
        self._words: dict[int, PageWords | None] = {}

    def words(self, n: int) -> PageWords | None:
        if n not in self._words:
            self._words[n] = load_page_words(self.ctx.storage, self.ctx.document_version_id, n, self.src)
        return self._words[n]

    def text(self, n: int) -> str:
        p = self.rows.get(n)
        if p is not None and p.full_text and p.full_text.strip():
            return p.full_text
        pw = self.words(n)
        return pw.text(float(self.cfg.p("line_y_tol_factor", 0.5))) if pw else ""

    def line_text(self, n: int) -> str:
        """Words clustered into visual lines (header cells of one row end up on one line)."""
        pw = self.words(n)
        if pw is not None and pw.words:
            return pw.text(float(self.cfg.p("line_y_tol_factor", 0.5)))
        return self.text(n)

    def family(self, n: int) -> str | None:
        p = self.rows.get(n)
        return p.page_family if p is not None else None


# ---------------------------------------------------------------------------------------------- printed
def _parse_run(ctx: StageContext, run: list[int], pc: PageCache, pmap: PackMap, cfg: TocConfig,
               failed: list[int], use_docling: bool) -> tuple[list[Entry], dict, dict | None]:
    info: dict = {"pages": run, "geometric": {}, "docling": None}
    geo_rows = []
    prev: Layout | None = None
    links: dict[int, list[dict]] = {}
    for n in run:
        page = pc.rows[n]
        ok = False
        with ctx.page_job(page):
            pw = pc.words(n)
            if pw is not None:
                rows, lay = parse_page(pw, cfg, prev)
                geo_rows += rows
                prev = lay or prev
                info["geometric"][n] = {"rows": len(rows), "words_source": pw.source,
                                        "columns": [c[0] for c in lay.columns] if lay else None,
                                        "header_found": bool(lay and not lay.reused)}
            links[n] = pc.src.links(n)
            ok = True
        if not ok:
            failed.append(n)
    geo = [finalize(e, cfg) for e in assemble(geo_rows, cfg)]
    for i, e in enumerate(geo):
        e.order = i
    dl: list[Entry] | None = None
    raw = None
    if use_docling:
        path = pc.src.path()
        if path is None:
            info["docling"] = {"skipped": "source pdf not available"}
        else:
            try:
                from eidos.toc.parse_docling import run_docling

                no_text = all(not (pc.words(n) and pc.words(n).words) for n in run)  # scanned TOC
                dl_rows, dinfo, raw = run_docling(path, run, cfg, do_ocr=no_text)
                dl = [finalize(e, cfg) for e in assemble(dl_rows, cfg)]
                for i, e in enumerate(dl):
                    e.order = i
                info["docling"] = {**dinfo, "entries": len(dl)}
            except Exception as e:  # noqa: BLE001 - geometric path alone must work
                log.warning("docling TOC parse unavailable: %r", e)
                info["docling"] = {"error": repr(e)[:500]}
                dl = None
    merged = reconcile(geo, dl, cfg)
    attach_links(merged, links, cfg)
    resolve_starts(merged, pmap.file_to_pack, cfg)
    info.update({"geometric_entries": len(geo), "docling_entries": len(dl) if dl is not None else None,
                 "entries": len(merged), "links": sum(len(v) for v in links.values())})
    return merged, info, raw


def _printed_specs(entries: list[Entry], runs: list[list[int]], pmap: PackMap, cfg: TocConfig) -> list[DocSpec]:
    specs: list[DocSpec] = []
    fm_key, fm_title = section_of("toc", None, None, None, None, cfg)
    toc_pages = sorted(p for r in runs for p in r)
    first_toc = toc_pages[0]
    if first_toc > 1:  # cover / front matter before the TOC
        sp, ep, inf, _ = 1, first_toc - 1, True, False
        specs.append(DocSpec(
            title=cfg.label("cover"), source="printed_toc", doc_kind="cover", section_key=fm_key,
            section_title=fm_title, start_page=sp, end_page=ep, in_file=inf,
            pack_start=pmap.file_to_pack.get(sp), pack_end=pmap.file_to_pack.get(ep), title_normalized=norm_title(
                cfg.label("cover")), metadata={"generated": "front_matter"}))
    for r in runs:
        specs.append(DocSpec(
            title=cfg.label("toc"), source="printed_toc", doc_kind="toc", section_key=fm_key, section_title=fm_title,
            start_page=r[0], end_page=r[-1], in_file=True, pack_start=pmap.file_to_pack.get(r[0]),
            pack_end=pmap.file_to_pack.get(r[-1]), title_normalized=norm_title(cfg.label("toc")),
            metadata={"generated": "toc_pages", "toc_pages": r}))
    toc_last_pack = pmap.file_to_pack.get(toc_pages[-1], toc_pages[-1])
    starts = [e.pack_start for e in entries if e.pack_start is not None]
    if starts and min(starts) > toc_last_pack + 1:  # unlisted pages between TOC and first entry
        sp, ep, inf, clipped = pmap.file_range(toc_last_pack + 1, min(starts) - 1)
        if inf:
            specs.append(DocSpec(
                title=cfg.label("unlisted"), source="printed_toc", doc_kind="cover", section_key=fm_key,
                section_title=fm_title, start_page=sp, end_page=ep, in_file=True,
                pack_start=toc_last_pack + 1, pack_end=min(starts) - 1,
                title_normalized=norm_title(cfg.label("unlisted")), metadata={"generated": "unlisted"}))
    ranges = compute_ranges([e.pack_start for e in entries], pmap.pack_total)
    for e, rg in zip(entries, ranges, strict=True):
        ps, pe = rg if rg else (None, None)
        sp, ep, inf, clipped = pmap.file_range(ps, pe)
        cls = classify(e.doc_number, e.doc_number_normalized, e.title, e.revision, cfg)
        skey, stitle = section_of(cls["doc_kind"], cls["discipline"], e.doc_number_normalized, e.title,
                                  e.printed_section, cfg)
        meta = {
            **{k: True for k, v in e.flags.items() if v},
            "printed_page": e.printed_page, "printed_page_raw": e.printed_page_raw,
            "link_target_page": e.link_target_page, "link_target_pack": e.link_target_pack,
            "link_conflict": e.link_conflict, "sources": e.sources, "agreement": e.agreement, "alt": e.alt,
            "toc_order": e.order, "clipped": clipped, "classified_by": cls["rules"],
            "printed_section": e.printed_section, "n_lines": e.n_lines,
        }
        if e.pack_start is None:
            meta["no_start_page"] = True
        elif e.pack_start > pmap.pack_total:
            meta["start_beyond_pack"] = True
        elif pmap.file_to_pack.get(toc_pages[0], 0) <= e.pack_start <= toc_last_pack:
            meta["start_inside_toc"] = True
        specs.append(DocSpec(
            title=e.title or e.doc_number or "", source="printed_toc", doc_number=e.doc_number,
            doc_number_normalized=e.doc_number_normalized, revision=e.revision, title_normalized=e.title_normalized,
            doc_kind=cls["doc_kind"], discipline=cls["discipline"], section_key=skey, section_title=stitle,
            pack_start=ps, pack_end=pe, start_page=sp, end_page=ep, in_file=inf, toc_page_number=e.toc_page,
            toc_bbox_normalized=e.bbox_norm(), confidence=round(e.confidence, 3),
            metadata={k: v for k, v in meta.items() if v not in (None, {}, [])} | {"clipped": clipped}))
    return specs


# ---------------------------------------------------------------------------------------------- derived
def _derived_specs(pc: PageCache, pmap: PackMap, cfg: TocConfig, failed: list[int]) -> tuple[list[DocSpec], dict]:
    sigs = []
    for n in sorted(pc.rows):
        p = pc.rows[n]
        try:
            sigs.append(page_signals(n, pc.words(n), p.full_text, p.page_family, pmap.file_to_pack.get(n),
                                     (p.triage or {}).get("stamp"), cfg))
        except Exception as e:  # noqa: BLE001 - per-page isolation
            log.warning("derived signals failed on page %s: %r", n, e)
            failed.append(n)
    groups = group_pages(sigs, cfg)
    specs = []
    for g in groups:
        ident = g.identifier
        title = g.first("title") or (title_from_page(pc.words(g.start), pc.text(g.start), cfg) if not ident
                                       else None) or ident
        if not title:
            title = cfg.label("untitled", start=g.start, end=g.end)
        rev = g.first("revision")
        hint = g.first("doc_kind")
        cls = classify(ident, norm_doc_number(ident), title, rev, cfg, hint_kind=None)
        kind = cls["doc_kind"] or hint
        skey, stitle = section_of(kind, cls["discipline"], norm_doc_number(ident), title, None, cfg)
        if ident:
            conf = cfg.conf("derived_identifier")
        elif any(s.counter for s in g.pages):
            conf = cfg.conf("derived_counter")
        else:
            conf = cfg.conf("derived_none")
        ctrs = [s.counter for s in g.pages if s.counter]
        specs.append(DocSpec(
            title=title, source="derived", doc_number=ident, doc_number_normalized=norm_doc_number(ident),
            revision=(rev or None) and rev.upper(), title_normalized=norm_title(title), doc_kind=kind,
            discipline=cls["discipline"], section_key=skey, section_title=stitle,
            pack_start=pmap.file_to_pack.get(g.start), pack_end=pmap.file_to_pack.get(g.end),
            start_page=g.start, end_page=g.end, in_file=True, confidence=conf,
            metadata={"derived_reason": g.reason, "ident_rule": next((s.ident_rule for s in g.pages if s.ident_rule),
                                                                      None),
                      "counters": ctrs[:50], "pages_with_identifier": sum(1 for s in g.pages if s.ident_norm),
                      "classified_by": cls["rules"], "doc_kind_hint": hint}))
    info = {"pages": len(sigs), "groups": len(groups),
            "reasons": {r: sum(1 for g in groups if g.reason == r) for r in {g.reason for g in groups}}}
    return specs, info


# ---------------------------------------------------------------------------------------------- stage
def write_toc_entry_objects(s, version_id, toc_pages: list[int], run_id, *, method: str) -> int:
    """One `toc_entry` object per printed TOC row (exact wording, source page + box), linked to the section it
    resolves to with MAPS_TO_SECTION. These are the TOCEntry nodes of the graph model and they account for the
    words on TOC pages. Idempotent: the toc stage's previous objects/edges on these pages are cleared first."""
    from eidos.extract.common import add_evidence, add_object, clear_stage_outputs
    from eidos.graph import EdgeEvidence, add_edge

    pages = {p.page_number: p for p in s.scalars(select(Page).where(
        Page.document_version_id == version_id, Page.page_number.in_(toc_pages or [-1])))}
    if not pages:
        return 0
    clear_stage_outputs(s, [p.id for p in pages.values()], "toc", include_runs=False)
    nodes = s.scalars(select(TocNode).where(TocNode.document_version_id == version_id,
                                            TocNode.toc_page_number.in_(list(pages)))
                      .order_by(TocNode.toc_page_number, TocNode.order_index)).all()
    n = 0
    for node in nodes:
        page = pages.get(node.toc_page_number)
        if page is None or not node.toc_bbox_normalized:
            continue
        stated = node.pack_start_page or node.start_page
        text = " ".join(str(x) for x in (node.doc_number, node.revision, node.title, stated) if x)
        o = add_object(s, page, stage="toc", object_type="toc_entry", extraction_method=method, content_text=text,
                       title=node.title, bbox=node.toc_bbox_normalized, run_id=run_id, key=f"toc_entry:{node.id}",
                       confidence=node.confidence,
                       structured={"doc_number": node.doc_number, "revision": node.revision, "title": node.title,
                                   "stated_page": stated, "node_type": node.node_type,
                                   "verification_status": node.verification_status})
        add_evidence(s, o, evidence_type="text_span", source_text=text)
        add_edge(s, version_id=version_id, rel_type="MAPS_TO_SECTION", src=("object", o.id),
                 tgt=("toc_node", node.id), stage="toc", page_id=page.id,
                 evidence=EdgeEvidence(page_id=page.id, bbox=node.toc_bbox_normalized, text=text,
                                       evidence_type="toc", rule="toc:printed_entry"))
        n += 1
    return n


@stage("toc", order=40, label="Reading document structure")
def run_toc(ctx: StageContext) -> StageResult:
    failed: list[int] = []
    with ctx.session() as s:
        v = ctx.version(s)
        if v is None:
            return StageResult(ok=False, message="document version not found")
        doc = s.get(Document, v.document_id)
        cfg = load_config(s, profile_key_of(s, v), ctx.options.get("toc"))
        rows = list(s.scalars(select(Page).where(Page.document_version_id == v.id).order_by(Page.page_number)))
        pack_title = (doc.title or doc.filename) if doc else "Document pack"
        page_offset, source_uri = v.page_offset or 0, v.source_uri
    if not rows:
        return StageResult(ok=False, message="no pages registered (run register_pages first)")
    src = SourcePdf(ctx.storage, ctx.document_version_id, source_uri)
    try:
        pc = PageCache(ctx, rows, src, cfg)
        pmap = build_pack_map([{"page_number": p.page_number, "pack_page_number": p.pack_page_number,
                                "triage": p.triage} for p in rows], page_offset)
        runs, detect_info = detect_runs(sorted(pc.rows), pc.line_text, pc.family, cfg)
        use_docling = bool(cfg.p("use_docling", True)) and ctx.options.get("docling", True) is not False
        entries: list[Entry] = []
        accepted_runs: list[list[int]] = []
        run_infos, raws = [], []
        for run in runs:
            ents, info, raw = _parse_run(ctx, run, pc, pmap, cfg, failed, use_docling)
            last_pack = pmap.file_to_pack.get(run[-1], run[-1])
            starts = [e.pack_start for e in ents if e.pack_start is not None]
            fwd = (sum(1 for x in starts if x > last_pack) / len(starts)) if starts else 0.0
            ok = len(ents) >= int(cfg.p("min_entries_per_run", 2)) and fwd >= float(cfg.p("min_forward_share", 0.5))
            info.update({"accepted": ok, "forward_share": round(fwd, 3)})
            run_infos.append(info)
            if raw:
                raws.append(raw)
            if ok:
                accepted_runs.append(run)
                entries += ents
        docling_used = any((ri.get("docling") or {}).get("entries") is not None
                           for ri in run_infos if ri.get("accepted"))
        if entries:
            source = "printed_toc"
            specs = _printed_specs(entries, accepted_runs, pmap, cfg)
            provider = "docling+rules" if docling_used else "rules"
            derived_info = None
        else:
            source = "derived"
            specs, derived_info = _derived_specs(pc, pmap, cfg, failed)
            provider = "rules"
    finally:
        src.close()

    k = keys(ctx.document_version_id)
    with ctx.session() as s:
        run = ctx.start_run(s, provider=provider, model_name="toc_backbone", config=cfg.snapshot())
        run_id = run.id
        raw_uri = None
        if raws:
            raw_uri = ctx.storage.put_json(k["docling_raw"].format(name="toc"),
                                           {"runs": raws, "at": datetime.now(UTC).isoformat()})
        payload = {
            "source": source, "toc_runs": accepted_runs, "detect": detect_info, "parse": run_infos,
            "derived": derived_info, "pack_total": pmap.pack_total,
            "entries": [e.to_json() for e in entries],
            "documents": [{**sp.__dict__} for sp in specs],
        }
        val_uri = ctx.storage.put_json(k["run_validated"].format(run_id=run_id), payload)
        counts = persist_tree(s, ctx.document_version_id, pack_title, specs, pmap, cfg, source, run_id,
                              root_meta={"toc_source": source, "toc_pages": [p for r in accepted_runs for p in r],
                                         "pack_total": pmap.pack_total, "provider": provider})
        counts["toc_entry_objects"] = write_toc_entry_objects(
            s, ctx.document_version_id, sorted({p for r in accepted_runs for p in r}), run_id,
            method="docling" if docling_used else "rules")
        r = s.get(ExtractionRun, run_id)
        r.raw_output_uri = raw_uri
        r.validated_output_uri = val_uri
        r.status = "done"
        r.completed_at = datetime.now(UTC)
        r.metrics = {"entries": len(entries), "toc_pages": sum(len(x) for x in accepted_runs),
                     "documents": counts.get("documents", 0), "docling_used": docling_used,
                     "failed_pages": failed[:200]}
    res_counts = {"source": source, "toc_pages": sum(len(x) for x in accepted_runs), "entries": len(entries),
                  "documents": counts.get("documents", 0), "sections": counts.get("sections", 0),
                  "in_file": counts.get("in_file", 0), "deleted": counts.get("deleted", 0),
                  "docling_used": docling_used, "toc_entry_objects": counts.get("toc_entry_objects", 0)}
    return StageResult(ok=True, counts=res_counts, failed_pages=failed,
                       message=f"{source}: {res_counts['documents']} documents")


@stage("toc_assign", order=45, label="Organizing page information")
def run_toc_assign(ctx: StageContext) -> StageResult:
    from eidos.toc.verify import assign_and_verify

    return assign_and_verify(ctx)
