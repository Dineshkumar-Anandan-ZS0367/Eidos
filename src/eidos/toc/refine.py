"""Stage 57 `toc_refine`: subsections INSIDE the documents of the TOC backbone.

A printed-TOC span such as pages 31-904 is one document node; many such documents (specifications) carry their
own contents page and numbered headings (2.2 -> 2.2.1 -> 2.2.2). This stage adds them below the document node,
never re-parenting the document itself:

(a) nested TOC  - contents / index pages among the first pages of the document are detected with the shared
                  detection code (`detect.detect_runs`, ruleset toc_params.refine.nested.detection_ruleset)
                  and parsed with the shared geometric parser (`parse_geometric.parse_page`, nested column
                  labels first) or, for header-less pages with dot leaders, with refine.nested.line_regexes.
                  Printed page numbers are resolved INSIDE the document range (printed page labels, document-
                  relative numbering or pack numbering - whichever verifies most titles) -> child toc_nodes
                  (node_type subsection, source nested_toc) + page_sections role nested.
(b) headings    - when no nested TOC covers the document: Docling heading objects (structured_content.level,
                  section_path) -> provisional subsection nodes (source headings) + page_sections role derived;
                  HEADING_OF_SECTION heading object -> node.

Spans: a node runs from its start page to the page before the next sibling (or higher-level entry) starts,
bounded by its parent. Depth is bounded (refine.max_depth). Unresolved, out-of-parent and overlapping spans
become review items. Docling TOC-entry objects map onto the nodes with MAPS_TO_SECTION.

Idempotent: a re-run deletes only this stage's nodes (source nested_toc / headings with metadata.stage =
toc_refine - page_sections cascade), its edges (clear_edges) and its open review items.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace

from rapidfuzz import fuzz
from sqlalchemy import delete, select

from eidos.db.models import InformationObject, Page, PageSection, Region, TocNode
from eidos.graph import EdgeEvidence, add_edge, add_review_item, clear_edges, clear_review_items
from eidos.ids import IdScope
from eidos.pipeline.stages import StageContext, StageResult, stage
from eidos.toc.config import TocConfig, load_config
from eidos.toc.detect import detect_runs
from eidos.toc.entries import RowLine, assemble, finalize
from eidos.toc.parse_geometric import Layout, parse_page
from eidos.toc.text import SourcePdf, cluster_lines, collapse_ws, load_page_words, norm_text, norm_title
from eidos.toc.verify import membership_status, section_row, upsert_page_sections

log = logging.getLogger("eidos.toc.refine")

STAGE = "toc_refine"
REFINE_SOURCES = ("nested_toc", "headings")
ROLE = {"nested_toc": "nested", "headings": "derived"}


# ---------------------------------------------------------------------------------------------- model
@dataclass
class Sub:
    """One subsection candidate (a nested-TOC entry or a heading) before it becomes a toc_node."""
    title: str
    level: int
    number: str | None = None
    start: int | None = None  # file page
    order: int = 0
    toc_page: int | None = None
    bbox: dict | None = None
    printed_page: int | None = None
    basis: str | None = None
    heading_id: uuid.UUID | None = None
    verification: dict = field(default_factory=dict)
    status: str = "unverified"
    parent: int | None = None  # index into the kept list (None = the document node)
    end: int | None = None
    flags: dict = field(default_factory=dict)  # unresolved | outside_parent | overlap
    node_id: uuid.UUID | None = None
    depth: int = 0


def nested_config(cfg: TocConfig) -> TocConfig:
    """The shared detection / parsing config with the nested rulesets and parameter overrides swapped in."""
    rc = (cfg.p("refine") or {}).get("nested") or {}
    params = {**cfg.params, **(rc.get("params") or {})}
    for k in ("detect_min_weight", "detect_continuation_rules"):
        if k in rc:
            params[k] = rc[k]
    params["max_toc_scan_pages"] = int(rc.get("scan_pages", 6))
    params["detect_extend_beyond_window"] = True
    rules = dict(cfg.rules)
    rules["toc_detection"] = cfg.rules.get(rc.get("detection_ruleset", "toc_nested_detection")) or []
    rules["toc_columns"] = list(cfg.rules.get(rc.get("columns_ruleset", "toc_nested_columns")) or []) + \
        list(cfg.rules.get("toc_columns") or [])
    return replace(cfg, params=params, rules=rules)


def level_of(number: str | None, rc: dict) -> int:
    if not number:
        return 1
    m = re.match(rc.get("number_regex") or r"^(?P<num>\d+(?:\.\d+)*)\.?$", number.strip())
    if not m:
        return 1
    parts = m.group("num").split(".")
    if rc.get("strip_zero_components", True):
        while len(parts) > 1 and parts[-1].strip("0") == "":
            parts.pop()
    return len(parts)


def layout(subs: list[Sub], doc_start: int, doc_end: int, max_depth: int) -> tuple[list[Sub], int]:
    """Parent links (by level), spans and flags. Returns (kept subs in order, number folded by max_depth)."""
    kept: list[Sub] = []
    folded = 0
    stack: list[int] = []
    for sb in subs:
        if sb.level > max_depth:
            folded += 1
            continue
        while stack and kept[stack[-1]].level >= sb.level:
            stack.pop()
        sb.parent = stack[-1] if stack else None
        sb.depth = (kept[sb.parent].depth + 1) if sb.parent is not None else 1
        kept.append(sb)
        stack.append(len(kept) - 1)
    for i, sb in enumerate(kept):
        par = kept[sb.parent] if sb.parent is not None else None
        lo, hi = (par.start, par.end) if par is not None and par.start is not None else (doc_start, doc_end)
        if sb.start is None:
            sb.flags["unresolved"] = True
            continue
        if not lo <= sb.start <= hi:
            sb.flags["outside_parent"] = {"start": sb.start, "parent_range": [lo, hi]}
            sb.start = None
            continue
        end = hi
        for j in range(i + 1, len(kept)):
            nx = kept[j]
            if nx.level > sb.level or nx.start is None:
                continue
            if nx.start < sb.start:
                sb.flags["overlap"] = {"next_start": nx.start, "next": nx.title}
                nx.flags["overlap"] = {"previous_start": sb.start, "previous": sb.title}
                continue
            end = max(sb.start, nx.start - 1)
            break
        sb.end = min(end, hi)
    return kept, folded


# ---------------------------------------------------------------------------------------------- pages
class DocPages:
    """Text access for the pages of one version (words.json -> visual lines, else pages.full_text)."""

    def __init__(self, ctx: StageContext, pages: dict[int, Page], cfg: TocConfig, src: SourcePdf):
        self.ctx, self.pages, self.cfg, self.src = ctx, pages, cfg, src
        self._lines: dict[int, str] = {}
        self._words: dict = {}

    def words(self, n: int):
        if n not in self._words:
            self._words[n] = load_page_words(self.ctx.storage, self.ctx.document_version_id, n, self.src)
        return self._words[n]

    def line_text(self, n: int) -> str:
        if n not in self._lines:
            pw = self.words(n)
            if pw is not None and pw.words:
                self._lines[n] = pw.text(float(self.cfg.p("line_y_tol_factor", 0.5)))
            else:
                p = self.pages.get(n)
                self._lines[n] = (p.full_text or "") if p is not None else ""
        return self._lines[n]

    def family(self, n: int) -> str | None:
        p = self.pages.get(n)
        return p.page_family if p is not None else None


def _title_score(title: str | None, page_text: str) -> float:
    t = norm_title(title) or ""
    if len(t) < 3 or not page_text:
        return 0.0
    return float(fuzz.partial_ratio(t, page_text))


# ---------------------------------------------------------------------------------------------- nested TOC
def _regex_rows(pw, n: int, rc: dict, cfg: TocConfig) -> list[RowLine]:
    """Header-less contents lines ("2.1 DESIGN BASIS ........ 5") -> row lines for the shared assembler."""
    rxs = [re.compile(x, re.IGNORECASE) for x in rc.get("line_regexes") or []]
    rows = []
    if pw is None or not pw.words:
        return rows
    for ln in cluster_lines(pw.words, float(cfg.p("line_y_tol_factor", 0.5))):
        txt = collapse_ws(ln.text)
        for rx in rxs:
            m = rx.match(txt)
            if m:
                g = {k: v for k, v in m.groupdict().items() if v}
                cells = {"title": g.get("title", ""), "page": g.get("page", "")}
                if g.get("number"):
                    cells["doc_number"] = g["number"]
                rows.append(RowLine(n, cells, ln.bbox, pw.page_w, pw.page_h, txt))
                break
    return rows


def parse_nested(run: list[int], dp: DocPages, ncfg: TocConfig, rc: dict) -> tuple[list[Sub], dict]:
    rows: list[RowLine] = []
    prev: Layout | None = None
    info: dict = {}
    for n in run:
        pw = dp.words(n)
        if pw is None:
            info[n] = {"words": False}
            continue
        r, lay = parse_page(pw, ncfg, prev)
        if lay is not None and r:
            prev = lay
            info[n] = {"parser": "geometric", "rows": len(r), "columns": [c[0] for c in lay.columns]}
        else:
            r = _regex_rows(pw, n, rc, ncfg)
            info[n] = {"parser": "line_regex", "rows": len(r)}
        rows += r
    strip = re.compile(rc["title_strip_regex"]) if rc.get("title_strip_regex") else None
    subs = []
    for i, e in enumerate(finalize(x, ncfg) for x in assemble(rows, ncfg)):
        title = e.title or ""
        if strip:
            title = strip.sub("", title).strip()
        number = (e.doc_number or "").strip() or None
        if not title and not number:
            continue
        subs.append(Sub(title=title or number or "", level=level_of(number, rc), number=number, order=i,
                        toc_page=e.toc_page, bbox=e.bbox_norm(), printed_page=e.printed_page))
    return subs, info


def resolve_nested(subs: list[Sub], doc: TocNode, dp: DocPages, rc: dict) -> dict:
    """Choose the page basis (printed labels / document-relative / pack numbering) that verifies most titles,
    then resolve, verify and flag each entry. Returns info."""
    rng = range(doc.start_page, doc.end_page + 1)
    lab_rx = re.compile(rc.get("label_number_regex") or r"(?P<n>\d{1,5})")
    label_map: dict[int, int] = {}
    pack_map: dict[int, int] = {}
    for n in rng:
        p = dp.pages.get(n)
        if p is None:
            continue
        if p.printed_label:
            m = lab_rx.search(p.printed_label)
            if m:
                label_map.setdefault(int(m.group("n")), n)
        if p.pack_page_number:
            pack_map.setdefault(int(p.pack_page_number), n)

    def file_page(pp: int | None, basis: str) -> int | None:
        if pp is None:
            return None
        if basis == "printed_label":
            return label_map.get(pp)
        if basis == "document_relative":
            f = doc.start_page + pp - 1
            return f if f in rng else None
        if basis == "pack":
            return pack_map.get(pp)
        return None

    texts: dict[int, str] = {}

    def ptext(n: int) -> str:
        if n not in texts:
            texts[n] = norm_text(dp.line_text(n))
        return texts[n]

    min_score = float(dp.cfg.p("verify_title_min_score", 70))
    scores = {}
    for basis in rc.get("page_bases") or ["document_relative"]:
        ok = resolved = 0
        for sb in subs:
            f = file_page(sb.printed_page, basis)
            if f is None:
                continue
            resolved += 1
            ok += _title_score(sb.title, ptext(f)) >= min_score
        scores[basis] = (ok, resolved)
    order = list(scores)
    best = max(order, key=lambda b: (scores[b][0], scores[b][1], -order.index(b))) if order else None
    offsets = [int(x) for x in dp.cfg.p("verify_neighbour_offsets") or []]
    for sb in subs:
        f = file_page(sb.printed_page, best) if best else None
        sb.basis = best
        if f is None:
            sb.start = None
            sb.status = "needs_review"
            sb.verification = {"reason": "unresolved_page", "printed_page": sb.printed_page}
            continue
        sb.start = f
        sc = _title_score(sb.title, ptext(f))
        sb.verification = {"checked_page": f, "title_score": round(sc, 1), "basis": best}
        if sc >= min_score:
            sb.status = "accepted"
            continue
        sb.status = "needs_review"
        for off in offsets:
            g = f + off
            if g in rng and _title_score(sb.title, ptext(g)) >= min_score:
                sb.verification["suggested_start_page"] = g
                break
    return {"bases": {k: {"verified": v[0], "resolved": v[1]} for k, v in scores.items()}, "basis": best}


def find_nested(doc: TocNode, dp: DocPages, ncfg: TocConfig, rc: dict) -> tuple[list[Sub], dict] | None:
    scan = int(rc.get("scan_pages", 6))
    skip = set(rc.get("skip_page_families") or [])
    cand = [n for n in range(doc.start_page, min(doc.end_page, doc.start_page + scan - 1) + 1)
            if n in dp.pages and dp.family(n) not in skip]
    if not cand:
        return None
    runs, _dinfo = detect_runs(cand, dp.line_text, dp.family, ncfg)
    for run in runs:
        subs, pinfo = parse_nested(run, dp, ncfg, rc)
        if len(subs) < int(rc.get("min_entries", 2)):
            continue
        rinfo = resolve_nested(subs, doc, dp, rc)
        share = sum(1 for sb in subs if sb.start is not None) / len(subs)
        info = {"pages": run, "parse": pinfo, "entries": len(subs), "resolved_share": round(share, 3), **rinfo}
        if share >= float(rc.get("min_resolved_share", 0.5)):
            return subs, info
    return None


# ---------------------------------------------------------------------------------------------- headings
def heading_subs(heads: list, rc: dict) -> list[Sub]:
    """Heading objects of one document (ordered by page and reading order) -> subs."""
    skip = set(rc.get("skip_subtypes") or [])
    skip_kinds = set(rc.get("skip_section_kinds") or [])
    min_level = int(rc.get("min_level", 1))
    subs = []
    for i, h in enumerate(heads):
        sc = h.structured_content or {}
        lvl = sc.get("level")
        try:
            lvl = int(lvl)
        except (TypeError, ValueError):
            continue
        if lvl < min_level or h.object_subtype in skip or sc.get("section_kind") in skip_kinds:
            continue
        title = collapse_ws(sc.get("heading") or h.title or h.content_text or "")
        number = sc.get("clause_no") or None
        if not title and not number:
            continue
        subs.append(Sub(title=title or number, level=lvl - min_level + 1, number=number, start=h.page_number,
                        order=i, heading_id=h.id, bbox=h.bbox_normalized,
                        verification={"heading_object_id": str(h.id), "section_path": sc.get("section_path")}))
    return subs


# ---------------------------------------------------------------------------------------------- persist
def _label(sb: Sub) -> str:
    return " ".join(x for x in (sb.number, sb.title if sb.title != sb.number else None) if x)


def persist_subs(s, vid, doc: TocNode, kept: list[Sub], source: str, pages: dict[int, Page], cfg: TocConfig,
                 rc_root: dict, extra_meta: dict) -> Counter:
    c: Counter = Counter()
    scope = IdScope()
    nested_rc = rc_root.get("nested") or {}
    head_rc = rc_root.get("headings") or {}
    for i, sb in enumerate(kept):
        sb.node_id = scope.alloc("toc_node", doc.id, source, sb.number or "", norm_title(sb.title) or "")
        parent_id = kept[sb.parent].node_id if sb.parent is not None else doc.id
        in_file = sb.start is not None and sb.end is not None
        if source == "nested_toc":
            conf = float(nested_rc.get("confidence", 0.8)) if sb.status == "accepted" else \
                float(nested_rc.get("confidence_unverified", 0.6))
        else:
            conf = float(head_rc.get("confidence", 0.55))
        status = sb.status
        if sb.flags:
            status = "needs_review"
        pstart = pages.get(sb.start) if in_file else None
        pend = pages.get(sb.end) if in_file else None
        meta = {"stage": STAGE, "number": sb.number, "level": sb.level, "parent_document_id": str(doc.id),
                "printed_page": sb.printed_page, "page_basis": sb.basis, **({"flags": sb.flags} if sb.flags else {}),
                **extra_meta}
        if sb.heading_id:
            meta["heading_object_id"] = str(sb.heading_id)
        s.add(TocNode(
            id=sb.node_id, document_version_id=vid, parent_id=parent_id, node_type="subsection", order_index=i,
            depth=doc.depth + sb.depth, title=_label(sb)[:2000], title_normalized=norm_title(sb.title),
            doc_kind=doc.doc_kind, discipline=doc.discipline, section_key=doc.section_key,
            start_page=sb.start if in_file else None, end_page=sb.end if in_file else None,
            pack_start_page=pstart.pack_page_number if pstart else None,
            pack_end_page=pend.pack_page_number if pend else None, in_file=in_file, source=source,
            toc_page_number=sb.toc_page, toc_bbox_normalized=sb.bbox if source == "nested_toc" else None,
            confidence=conf, verification_status=status, verification=sb.verification,
            metadata_={k: v for k, v in meta.items() if v is not None}))
        s.flush()
        c["nodes"] += 1
        c[f"status_{status}"] += 1
        # ---- review items for unresolved / out-of-parent / overlapping spans
        anchor = pages.get(sb.start) if sb.start else pages.get(doc.start_page)
        for flag, issue, sev in (("unresolved", "toc_refine_unresolved_span", "medium"),
                                 ("outside_parent", "toc_refine_span_outside_parent", "medium"),
                                 ("overlap", "toc_refine_overlapping_span", "low")):
            if flag in sb.flags:
                add_review_item(s, version_id=vid, issue_type=issue, target_kind="toc_node", target_id=sb.node_id,
                                stage=STAGE, page_id=anchor.id if anchor else None, severity=sev,
                                summary=f"{source} subsection '{_label(sb)[:120]}' of {doc.doc_number or doc.title}"
                                        f": {flag.replace('_', ' ')}",
                                details={"flag": sb.flags[flag], "source": source, "document_id": str(doc.id),
                                         "printed_page": sb.printed_page})
                c[f"review_{flag}"] += 1
        # ---- page memberships
        if in_file:
            mst = membership_status(status, cfg)
            rows = [section_row(vid, pages[n].id, sb.node_id, ROLE[source], source, mst, conf, STAGE)
                    for n in range(sb.start, sb.end + 1) if n in pages]
            upsert_page_sections(s, rows)
            c["page_sections"] += len(rows)
        # ---- heading object -> its section
        if sb.heading_id is not None and anchor is not None:
            add_edge(s, version_id=vid, rel_type="HEADING_OF_SECTION", src=("object", sb.heading_id),
                     tgt=("toc_node", sb.node_id), stage=STAGE, method="deterministic", page_id=anchor.id,
                     evidence=EdgeEvidence(page_id=anchor.id, bbox=sb.bbox, text=_label(sb)[:500],
                                           rule=f"{STAGE}:heading"))
            c["heading_edges"] += 1
    return c


def link_headings(s, vid, kept: list[Sub], heads: list, pages: dict[int, Page], min_score: float) -> int:
    """Nested-TOC nodes: heading objects inside a node's span with the same clause number (or a matching title)
    on the node's start page -> HEADING_OF_SECTION."""
    n = 0
    for sb in kept:
        if sb.start is None or sb.end is None:
            continue
        best = None
        for h in heads:
            if h.page_number < sb.start or h.page_number > min(sb.end, sb.start + 1):
                continue
            sc = h.structured_content or {}
            num_ok = sb.number and sc.get("clause_no") and str(sc["clause_no"]).rstrip(".") == sb.number.rstrip(".")
            score = 100.0 if num_ok else float(fuzz.ratio(norm_title(sb.title) or "",
                                                          norm_title(sc.get("heading") or h.title or "") or ""))
            if score >= min_score and (best is None or score > best[0]):
                best = (score, h)
        if best is not None:
            h = best[1]
            add_edge(s, version_id=vid, rel_type="HEADING_OF_SECTION", src=("object", h.id),
                     tgt=("toc_node", sb.node_id), stage=STAGE, method="deterministic",
                     tier="EXTRACTED" if best[0] >= 100 else "INFERRED", confidence=best[0] / 100.0,
                     page_id=pages[h.page_number].id,
                     evidence=EdgeEvidence(page_id=pages[h.page_number].id, bbox=h.bbox_normalized,
                                           text=(h.title or "")[:500], rule=f"{STAGE}:heading_match"))
            n += 1
    return n


def map_toc_entries(s, vid, kept: list[Sub], entries: list, pages: dict[int, Page], min_score: float) -> int:
    """Docling TOC-entry objects inside the document -> the best matching subsection (MAPS_TO_SECTION)."""
    n = 0
    for e in entries:
        sc = e.structured_content or {}
        text = collapse_ws(sc.get("entry") or e.content_text or "")
        if not text:
            continue
        num_m = re.match(r"^\s*(\d+(?:\.\d+)*)\.?\s+(.*)$", text)
        num, rest = (num_m.group(1), num_m.group(2)) if num_m else (None, text)
        best = None
        for sb in kept:
            if sb.node_id is None:
                continue
            if num and sb.number and sb.number.rstrip(".") == num:
                score = 100.0
            else:
                score = float(fuzz.ratio(norm_title(rest) or "", norm_title(sb.title) or ""))
            if score >= min_score and (best is None or score > best[0]):
                best = (score, sb)
        if best is None:
            continue
        exact = best[0] >= 100
        add_edge(s, version_id=vid, rel_type="MAPS_TO_SECTION", src=("object", e.id),
                 tgt=("toc_node", best[1].node_id), stage=STAGE, method="deterministic",
                 tier="EXTRACTED" if exact else "INFERRED", confidence=best[0] / 100.0,
                 page_id=pages[e.page_number].id,
                 evidence=EdgeEvidence(page_id=pages[e.page_number].id, bbox=e.bbox_normalized, text=text[:500],
                                       rule=f"{STAGE}:toc_entry"))
        n += 1
    return n


# ---------------------------------------------------------------------------------------------- stage
def _clear(s, vid, doc_ids: list | None, page_ids: list | None) -> int:
    q = delete(TocNode).where(TocNode.document_version_id == vid, TocNode.source.in_(REFINE_SOURCES),
                              TocNode.metadata_["stage"].astext == STAGE)
    if doc_ids is not None:
        q = q.where(TocNode.metadata_["parent_document_id"].astext.in_([str(d) for d in doc_ids]))
    n = s.execute(q.execution_options(synchronize_session=False)).rowcount or 0
    pq = delete(PageSection).where(PageSection.document_version_id == vid, PageSection.stage == STAGE)
    if page_ids is not None:
        pq = pq.where(PageSection.page_id.in_(page_ids))
    s.execute(pq.execution_options(synchronize_session=False))
    clear_edges(s, version_id=vid, stage=STAGE, page_ids=page_ids)
    clear_review_items(s, version_id=vid, stage=STAGE, page_ids=page_ids)
    return n


@dataclass
class _Obj:
    id: uuid.UUID
    page_number: int
    object_type: str
    object_subtype: str | None
    title: str | None
    content_text: str | None
    structured_content: dict
    bbox_normalized: dict | None


@stage(STAGE, order=57, label="Organizing page information")
def run_toc_refine(ctx: StageContext) -> StageResult:
    from eidos.toc.stages import profile_key_of

    with ctx.session() as s:
        v = ctx.version(s)
        if v is None:
            return StageResult(ok=False, message="document version not found")
        vid = v.id
        cfg = load_config(s, profile_key_of(s, v), ctx.options.get("toc"))
        rc = cfg.p("refine") or {}
        source_uri = v.source_uri
        pages = {p.page_number: p for p in s.scalars(select(Page).where(Page.document_version_id == vid))}
        nodes = list(s.scalars(select(TocNode).where(TocNode.document_version_id == vid)))
        skip_kinds = set(rc.get("skip_doc_kinds") or [])
        min_pages = int(rc.get("min_document_pages", 1))
        docs = [n for n in nodes if n.node_type == "document" and n.source not in REFINE_SOURCES and n.in_file
                and n.start_page is not None and n.end_page is not None and n.end_page >= n.start_page
                and (n.end_page - n.start_page + 1) >= min_pages and n.doc_kind not in skip_kinds
                and not (n.metadata_ or {}).get("generated")]
        if ctx.page_numbers:
            flt = set(ctx.page_numbers)
            docs = [d for d in docs if any(d.start_page <= p <= d.end_page for p in flt)]
            page_ids = [pages[p].id for d in docs for p in range(d.start_page, d.end_page + 1) if p in pages]
            cleared = _clear(s, vid, [d.id for d in docs], page_ids)
        else:
            cleared = _clear(s, vid, None, None)
        num_of = {p.id: n for n, p in pages.items()}
        head_types = list((rc.get("headings") or {}).get("object_types") or ["heading"])
        entry_types = list(rc.get("toc_entry_object_types") or ["toc_entry"])
        objs: dict[str, list[_Obj]] = defaultdict(list)
        for r in s.execute(select(InformationObject.id, InformationObject.page_id, InformationObject.object_type,
                                  InformationObject.object_subtype, InformationObject.title,
                                  InformationObject.content_text, InformationObject.structured_content,
                                  InformationObject.bbox_normalized, Region.reading_order)
                           .outerjoin(Region, Region.id == InformationObject.region_id)
                           .where(InformationObject.document_version_id == vid,
                                  InformationObject.object_type.in_(head_types + entry_types))):
            if r.page_id not in num_of:
                continue
            kind = "heading" if r.object_type in head_types else "entry"
            objs[kind].append((num_of[r.page_id], r.reading_order if r.reading_order is not None else 1 << 30,
                               (r.bbox_normalized or {}).get("y0", 0.0), (r.bbox_normalized or {}).get("x0", 0.0),
                               _Obj(r.id, num_of[r.page_id], r.object_type, r.object_subtype, r.title,
                                    r.content_text, r.structured_content or {}, r.bbox_normalized)))
    heads = [t[-1] for t in sorted(objs["heading"], key=lambda t: t[:4])]
    entries = [t[-1] for t in sorted(objs["entry"], key=lambda t: t[:4])]
    heads_by_page: dict[int, list[_Obj]] = defaultdict(list)
    for h in heads:
        heads_by_page[h.page_number].append(h)
    entries_by_page: dict[int, list[_Obj]] = defaultdict(list)
    for e in entries:
        entries_by_page[e.page_number].append(e)

    ncfg = nested_config(cfg)
    nrc, hrc = rc.get("nested") or {}, rc.get("headings") or {}
    max_depth = int(rc.get("max_depth", 3))
    map_min = float(rc.get("map_min_score", 85))
    counts: Counter = Counter(cleared=cleared, documents=len(docs))
    failed: list[int] = []
    src = SourcePdf(ctx.storage, vid, source_uri)
    dp = DocPages(ctx, pages, cfg, src)
    try:
        for doc in sorted(docs, key=lambda d: (d.start_page, d.end_page)):
            anchor_page = pages.get(doc.start_page)
            if anchor_page is None:
                continue
            ok = False
            with ctx.page_job(anchor_page):
                c = refine_document(ctx, vid, doc, dp, cfg, ncfg, rc, nrc, hrc, max_depth, map_min, pages,
                                    heads_by_page, entries_by_page)
                counts.update(c)
                ok = True
            if not ok:
                failed.append(doc.start_page)
                counts["documents_failed"] += 1
    finally:
        src.close()
    return StageResult(ok=True, counts=dict(counts), failed_pages=failed,
                       message=f"{counts.get('nodes', 0)} subsections in {counts.get('documents_refined', 0)} "
                               f"documents")


def refine_document(ctx, vid, doc: TocNode, dp: DocPages, cfg: TocConfig, ncfg: TocConfig, rc: dict, nrc: dict,
                    hrc: dict, max_depth: int, map_min: float, pages: dict[int, Page], heads_by_page: dict,
                    entries_by_page: dict) -> Counter:
    c: Counter = Counter()
    rng = range(doc.start_page, doc.end_page + 1)
    doc_heads = [h for n in rng for h in heads_by_page.get(n, [])]
    doc_entries = [e for n in rng for e in entries_by_page.get(n, [])]
    found = find_nested(doc, dp, ncfg, nrc) if nrc.get("enabled", True) else None
    with ctx.session() as s:
        if found is not None:
            subs, info = found
            kept, folded = layout(subs, doc.start_page, doc.end_page, max_depth)
            c.update(persist_subs(s, vid, doc, kept, "nested_toc", pages, cfg, rc,
                                  {"nested_toc_pages": info.get("pages")}))
            c["heading_edges"] += link_headings(s, vid, kept, doc_heads, pages, map_min)
            c["nested_documents"] += 1
        elif hrc.get("enabled", True):
            subs = heading_subs(doc_heads, hrc)
            if len(subs) < int(hrc.get("min_headings", 2)):
                return c
            kept, folded = layout(subs, doc.start_page, doc.end_page, max_depth)
            c.update(persist_subs(s, vid, doc, kept, "headings", pages, cfg, rc, {}))
            c["heading_documents"] += 1
        else:
            return c
        c["folded_by_depth"] += folded
        c["toc_entry_edges"] += map_toc_entries(s, vid, kept, doc_entries, pages, map_min)
        c["documents_refined"] += 1
    return c
