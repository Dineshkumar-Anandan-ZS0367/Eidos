"""Cached access to the read model, images and registry. Everything keyed by ids (str) + small option tuples."""

from __future__ import annotations

import io
import logging
from pathlib import Path

import streamlit as st
from PIL import Image

from eidos.ui_data import labels, read
from eidos.ui_data import overlay as ov

log = logging.getLogger("eidos.ui")
TTL = 30  # seconds; "Refresh data" clears everything immediately


# ------------------------------------------------------------------------------------------- resources
@st.cache_resource(show_spinner=False)
def engine():
    from eidos.db.session import get_engine

    return get_engine()


@st.cache_resource(show_spinner=False)
def storage():
    from eidos.storage import get_storage

    return get_storage()


@st.cache_resource(show_spinner=False)
def stage_defs() -> list[dict]:
    """Registered stages (name, order, label). Falls back to the agreed stage list if modules are missing."""
    defs: dict[str, dict] = {n: {"name": n, "order": o, "label": lab, "installed": False}
                             for n, (o, lab) in labels.STAGE_FALLBACK.items()}
    try:
        from eidos.pipeline.stages import registered_stages

        for d in registered_stages():
            defs[d.name] = {"name": d.name, "order": d.order, "label": d.label, "installed": True}
    except Exception as e:  # noqa: BLE001 - other modules may be mid-build
        log.warning("stage registry unavailable: %s", e)
    return sorted(defs.values(), key=lambda d: d["order"])


def stage_labels() -> dict[str, str]:
    return {d["name"]: d["label"] for d in stage_defs()}


def clear_all() -> None:
    st.cache_data.clear()
    stage_defs.clear()


# ------------------------------------------------------------------------------------------- read model
@st.cache_data(ttl=10, show_spinner=False)
def db_ok():
    return read.db_ok()


@st.cache_data(ttl=TTL, show_spinner=False)
def list_versions():
    return read.list_versions()


@st.cache_data(ttl=TTL, show_spinner=False)
def version(vid: str):
    return read.version(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def version_counts(vid: str):
    return read.version_counts(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_family_counts(vid: str):
    return read.page_family_counts(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def job_counts(vid: str):
    return read.job_counts(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def thumbnails(vid: str, start: int, limit: int):
    return read.thumbnails(vid, start, limit)


@st.cache_data(ttl=300, show_spinner=False)
def active_profiles():
    return read.active_profiles()


@st.cache_data(ttl=TTL, show_spinner=False)
def toc_nodes(vid: str):
    return read.toc_nodes(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def toc_family_mix(vid: str):
    return read.toc_family_mix(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def toc_node(node_id: str):
    return read.toc_node(node_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def toc_issues(vid: str):
    return read.toc_issues(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def incoming_references(node_id: str):
    return read.incoming_references(node_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_bounds(vid: str):
    return read.page_bounds(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def page(vid: str, n: int):
    return read.page(vid, n)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_by_id(page_id: str):
    return read.page_by_id(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def pack_to_page(vid: str, pack_page: int):
    return read.page_number_for_pack_page(vid, pack_page)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_full_text(page_id: str):
    return read.page_full_text(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_regions(page_id: str):
    return read.page_regions(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_objects(page_id: str):
    return read.page_objects(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def object_detail(object_id: str):
    return read.object_detail(object_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_tables(page_id: str):
    return read.page_tables(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_entities(page_id: str):
    return read.page_entities(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_relationships(page_id: str):
    return read.page_relationships(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_evidence(page_id: str):
    return read.page_evidence(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_references(page_id: str):
    return read.page_references(page_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def entity_facets(vid: str):
    return read.entity_facets(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def entities(vid: str, et: tuple, di: tuple, rs: tuple, q: str, limit: int, offset: int):
    return read.entities(vid, list(et), list(di), list(rs), q, limit, offset)


@st.cache_data(ttl=TTL, show_spinner=False)
def entity(entity_id: str):
    return read.entity(entity_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def entity_occurrences(entity_id: str):
    return read.entity_occurrences(entity_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def neighbourhood(entity_id: str, depth: int, rel_types: tuple, max_nodes: int):
    from eidos.ui_data import graph

    return graph.neighbourhood(entity_id, depth, list(rel_types) or None, max_nodes)


@st.cache_data(ttl=TTL, show_spinner=False)
def coverage(vid: str):
    return read.coverage(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def page_stage_status_counts(vid: str):
    return read.page_stage_status_counts(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def failed_jobs(vid: str):
    return read.failed_jobs(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def query_logs(vid: str | None, limit: int = 30):
    return read.query_logs(vid, limit)


# ------------------------------------------------------------------------------------------- graph / quality
@st.cache_data(ttl=300, show_spinner=False)
def ui_graph_settings() -> dict:
    from eidos.ui_data import graph_explorer

    return graph_explorer.ui_settings()


@st.cache_data(ttl=300, show_spinner=False)
def edge_families() -> dict:
    from eidos.ui_data import graph_explorer

    return graph_explorer.edge_families()


@st.cache_data(ttl=TTL, show_spinner=False)
def search_nodes(vid: str, q: str):
    from eidos.ui_data import graph_explorer

    return graph_explorer.search_nodes(vid, q)


@st.cache_data(ttl=TTL, show_spinner=False)
def node_neighbourhood(vid: str, kind: str, node_id: str, depth: int, families: tuple, tiers: tuple,
                       statuses: tuple, max_nodes: int):
    from eidos.ui_data import graph_explorer

    return graph_explorer.node_neighbourhood(vid, kind, node_id, depth, list(families) or None, list(tiers) or None,
                                             list(statuses) or None, max_nodes)


@st.cache_data(ttl=TTL, show_spinner=False)
def edge_detail(edge_id: str):
    from eidos.ui_data import graph_explorer

    return graph_explorer.edge_detail(edge_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def sheet_tree(page_id: str):
    from eidos.ui_data import sheet

    return sheet.sheet_tree(page_id, ui_graph_settings())


@st.cache_data(ttl=TTL, show_spinner=False)
def view_links(page_id: str):
    from eidos.ui_data import sheet

    return sheet.view_links(page_id, ui_graph_settings())


@st.cache_data(ttl=TTL, show_spinner=False)
def residuals(page_id: str):
    from eidos.ui_data import sheet

    return sheet.residuals(page_id, ui_graph_settings())


@st.cache_data(ttl=TTL, show_spinner=False)
def coverage_stages(vid: str):
    from eidos.ui_data import quality

    return quality.coverage_stages(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def coverage_metrics(vid: str):
    from eidos.ui_data import quality

    return quality.coverage_metrics(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def coverage_heatmap(vid: str, metric: str | None):
    from eidos.ui_data import quality

    return quality.coverage_heatmap(vid, metric)


@st.cache_data(ttl=TTL, show_spinner=False)
def low_coverage_pages(vid: str, metric: str | None, threshold: float, stage: str | None):
    from eidos.ui_data import quality

    return quality.low_coverage_pages(vid, metric, threshold, stage)


@st.cache_data(ttl=TTL, show_spinner=False)
def review_facets(vid: str):
    from eidos.ui_data import quality

    return quality.review_facets(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def review_queue(vid: str, state: str, issue_types: tuple, severities: tuple, limit: int, offset: int):
    from eidos.ui_data import quality

    return quality.review_queue(vid, state, list(issue_types) or None, list(severities) or None, limit, offset)


# ------------------------------------------------------------------------------------------- images
MAX_RENDER_SIDE = 2400  # overlays are drawn on a bounded copy; coordinates are normalized so this is exact


@st.cache_data(ttl=600, max_entries=24, show_spinner=False)
def image(uri: str | None, max_side: int = MAX_RENDER_SIDE) -> Image.Image | None:
    if not uri:
        return None
    try:
        data = storage().get_bytes(uri)
    except Exception:  # noqa: BLE001 - missing file -> placeholder
        try:
            data = Path(uri).read_bytes()
        except OSError:
            return None
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        return ov.downscale(im.convert("RGB"), max_side)
    except Exception:  # noqa: BLE001
        return None


@st.cache_data(ttl=600, max_entries=12, show_spinner="Rendering page…")
def render_from_pdf(source_uri: str, pdf_page_index: int, dpi: int = 72) -> Image.Image | None:
    """Fallback when the 'render' stage has not produced an image yet: render one page on demand."""
    try:
        import pymupdf

        path = storage().local_path(source_uri) if source_uri.startswith("file://") else Path(source_uri)
        with pymupdf.open(str(path)) as doc:
            pix = doc[int(pdf_page_index)].get_pixmap(dpi=dpi)
            return ov.downscale(Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB"), MAX_RENDER_SIDE)
    except Exception:  # noqa: BLE001
        return None


def page_image(pg: dict, src_uri: str | None = None, allow_pdf_fallback: bool = True) -> tuple[Image.Image, bool]:
    """-> (image, is_real). Falls back to on-demand PDF render, then to a placeholder."""
    im = image(pg.get("image_uri"))
    if im is None and allow_pdf_fallback and src_uri:
        im = render_from_pdf(src_uri, int(pg.get("pdf_page_index") or (pg["page_number"] - 1)))
    if im is None:
        return ov.placeholder(pg.get("width") or 595, pg.get("height") or 842), False
    return im, True


@st.cache_data(ttl=600, max_entries=48, show_spinner=False)
def overlay_image(page_id: str, image_uri: str | None, boxes: tuple, selected: str | None, labels_on: bool,
                  _base: Image.Image, arrows: tuple = ()) -> Image.Image:
    """Rendered overlay, cached by (page, toggles->boxes, selection, arrows). `_base` is not hashed (keyed by uri).
    boxes: (id, bbox items, kind, label, dashed[, style]); arrows: (src items, tgt items | None, label, uncertain)."""
    bx = [ov.Box(id=b[0], bbox=dict(b[1]), kind=b[2], label=b[3], dashed=b[4], style=b[5] if len(b) > 5 else None)
          for b in boxes]
    ar = [ov.Arrow(src=dict(a[0]), tgt=dict(a[1]) if a[1] else None, label=a[2], uncertain=a[3]) for a in arrows]
    return ov.render_overlay(_base, bx, selected_id=selected, show_labels=labels_on, arrows=ar)


@st.cache_data(ttl=600, max_entries=200, show_spinner=False)
def crop(uri: str | None, bbox: tuple, pad: float = 0.01, max_side: int = 700) -> Image.Image | None:
    im = image(uri)
    if im is None or not bbox:
        return None
    return ov.downscale(ov.crop_norm(im, dict(bbox), pad), max_side)


@st.cache_data(ttl=300, show_spinner=False)
def taxonomy_labels():
    try:
        return read.taxonomy_labels()
    except Exception:  # noqa: BLE001 - labels are cosmetic
        return {}


def term(taxonomy: str, key: str | None) -> str:
    """Engineer label for a vocabulary key (from the DB taxonomies), e.g. doc_kind 'pid' -> 'P&ID'."""
    if not isinstance(key, str) or not key:  # None / pandas NaN for empty DB values
        return "–"
    t = taxonomy_labels()
    return t.get(taxonomy, {}).get(key) or (t.get("object_type", {}).get(key) if taxonomy == "object_subtype"
                                            else None) or labels.humanize(key)


def term_any(key: str | None, *taxonomies: str) -> str:
    """Label from the first vocabulary that knows the key (e.g. overlay types: object or region types)."""
    t = taxonomy_labels()
    for tax in taxonomies or ("object_type", "region_type", "entity_type"):
        if key in t.get(tax, {}):
            return t[tax][key]
    return labels.humanize(key)


# ------------------------------------------------------------------------------------------------ knowledge graph
# click-to-expand canvas: every call loads one node's neighbourhood page (never the whole graph)
@st.cache_data(ttl=TTL, show_spinner=False)
def kg_start(vid: str):
    from eidos.ui_data import kg

    return kg.start_nodes(vid)


@st.cache_data(ttl=TTL, show_spinner=False)
def kg_primary_groups(vid: str, kind: str, node_id: str, families: tuple = ()):
    from eidos.ui_data import kg

    return kg.primary_groups(vid, kind, node_id, list(families) or None)


@st.cache_data(ttl=TTL, show_spinner=False)
def kg_expand(vid: str, node_id: str, groups: tuple, limit: int, offsets: tuple = ()):
    from eidos.ui_data import kg

    return kg.expand(vid, node_id, groups=[tuple(g) for g in groups] or None, limit=limit, offsets=dict(offsets))


@st.cache_data(ttl=TTL, show_spinner=False)
def kg_card(vid: str, kind: str, node_id: str):
    from eidos.ui_data import kg

    return kg.node_card(vid, kind, node_id)


@st.cache_data(ttl=TTL, show_spinner=False)
def kg_label(node_id: str, kind: str):
    from eidos.ui_data import kg

    return kg._label_rows([(kind, node_id)]).get(str(node_id))
