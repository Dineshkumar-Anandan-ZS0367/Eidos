"""Page Workspace - page image with bounding boxes + the page's organised information, evidence and review."""

from __future__ import annotations

import pandas as pd
import streamlit as st
from uikit import cache, review, state, widgets

from eidos.ui_data import labels
from eidos.ui_data import overlay as ov

P = state.PAGE_KEY
LAYERS = ["Information", "Regions", "Both", "Sheet views", "None"]


def _items(b: dict | None) -> tuple:
    return tuple(sorted((b or {}).items()))


def _sheet_boxes(pid: str, selected: str | None) -> list[tuple]:
    """Nested view tree (sheet -> views -> details) with distinct styles."""
    from eidos.ui_data.sheet import flatten_tree

    out = []
    for n in flatten_tree(cache.sheet_tree(pid)):
        if not n["bbox"] or n["region_id"] == selected:
            continue
        lab = n["label"] or cache.term_any(n["region_subtype"] or n["region_type"], "region_type")
        out.append((n["region_id"], _items(n["bbox"]), n["region_type"], lab, n["role"] == "detail", n["role"]))
    return out


def _residual_boxes(pid: str) -> list[tuple]:
    return [(str(r["id"]), _items(r["bbox"]), r["type"], f"residual: {(r['label'] or '')[:30]}", True, "residual")
            for r in cache.residuals(pid) if r["bbox"]]


def _arrows(pid: str) -> tuple:
    out = []
    for a in cache.view_links(pid):
        lab = a["rel_type"].replace("_", " ").lower()
        if a["same_page"]:
            out.append((_items(a["src_bbox"]), _items(a["tgt_bbox"]), lab, bool(a["uncertain"])))
        elif a["src_page_id"] == pid:  # target on another sheet: point at the page edge
            out.append((_items(a["src_bbox"]), None, f"{lab} → p.{a['tgt_page_number']} {a['tgt_label'] or ''}",
                        bool(a["uncertain"])))
    return tuple(out)


# --------------------------------------------------------------------------------------------- navigation
def _clamp(n, first, last) -> int:
    try:
        n = int(n)
    except (TypeError, ValueError):
        n = first
    return max(first, min(last, n))


def _nav(vid: str, first: int, last: int, bounds: dict) -> None:
    def step(d):
        st.session_state[P] = _clamp(st.session_state.get(P, first) + d, first, last)

    def go_pack():
        n = cache.pack_to_page(vid, int(st.session_state.get("ws_pack_in") or 0))
        if n is not None:
            st.session_state[P] = _clamp(n, first, last)

    def go_doc():
        nid = st.session_state.get("ws_doc_jump")
        n = cache.toc_node(nid) if nid else None
        if n and n["start_page"]:
            st.session_state[P] = _clamp(n["start_page"], first, last)

    c = st.columns([0.5, 1.1, 0.5, 1.4, 3.2], vertical_alignment="bottom")
    c[0].button("", icon=":material/chevron_left:", key="ws_prev", on_click=step, args=(-1,), help="Previous page",
                width="stretch")
    c[1].number_input(f"Page (1–{last})", min_value=first, max_value=last, step=1, key=P)
    c[2].button("", icon=":material/chevron_right:", key="ws_next", on_click=step, args=(1,), help="Next page",
                width="stretch")
    with c[3]:
        cc = st.columns([2, 1], vertical_alignment="bottom")
        pf, pl = bounds.get("pack_first"), bounds.get("pack_last")
        cc[0].number_input("Pack page" + (f" ({pf}–{pl})" if pf else ""), min_value=0, step=1, key="ws_pack_in",
                           value=None, placeholder="e.g. 1050")
        cc[1].button("Go", key="ws_pack_go", on_click=go_pack)
    nodes = cache.toc_nodes(vid)
    if not nodes.empty:
        docs = nodes[(nodes["node_type"].isin(["document", "subsection"])) & (nodes["in_file"].fillna(True))
                     & nodes["start_page"].notna()]
        opts = list(docs["node_id"])
        lab = {r.node_id: f"{r.doc_number or ''}  {r.title}  (p. {int(r.start_page)})" for r in docs.itertuples()}
        c[4].selectbox("Go to TOC document", opts, index=None, key="ws_doc_jump", on_change=go_doc,
                       format_func=lambda i: lab.get(i, i), placeholder="Search document number or title…")


# ------------------------------------------------------------------------------------------------ overlay
def _boxes(regions, objects, layer, types, show_boiler, selected, pid: str | None = None) -> tuple[tuple, list[str]]:
    out, kinds = [], []
    if layer == "Sheet views" and pid:
        sb = _sheet_boxes(pid, selected)
        out.extend(sb)
        kinds.extend(b[2] for b in sb)
    if layer in ("Regions", "Both"):
        for r in regions:
            if (r["is_boilerplate"] and not show_boiler) or (types and r["region_type"] not in types):
                continue
            if r["region_id"] == selected:
                continue
            out.append((r["region_id"], tuple(sorted(r["bbox_normalized"].items())), r["region_type"],
                        r["label"] if r["label"] and len(r["label"]) < 40 else cache.term_any(r["region_type"], "region_type"), True))
            kinds.append(r["region_type"])
    if layer in ("Information", "Both"):
        for o in objects:
            if not o["bbox_normalized"] or o["object_id"] == selected:
                continue
            if (o["is_boilerplate"] and not show_boiler) or (types and o["object_type"] not in types):
                continue
            out.append((o["object_id"], tuple(sorted(o["bbox_normalized"].items())), o["object_type"],
                        cache.term_any(o["object_subtype"] or o["object_type"]), False))
            kinds.append(o["object_type"])
    # the selected item is always drawn (even if filtered out)
    for o in objects:
        if o["object_id"] == selected and o["bbox_normalized"]:
            out.append((o["object_id"], tuple(sorted(o["bbox_normalized"].items())), o["object_type"],
                        cache.term_any(o["object_subtype"] or o["object_type"]), False))
    for r in regions:
        if r["region_id"] == selected and r["bbox_normalized"]:
            out.append((r["region_id"], tuple(sorted(r["bbox_normalized"].items())), r["region_type"],
                        cache.term_any(r["region_type"], "region_type"), True))
    return tuple(out), sorted(set(kinds))


def _viewer(pg: dict, v: dict, regions: list, objects: list, selected: str | None) -> None:
    c = st.columns([1.6, 2.4], vertical_alignment="bottom")
    layer = c[0].segmented_control("Boxes", LAYERS, default="Information", key="ws_layer") or "None"
    present = sorted({o["object_type"] for o in objects} if layer == "Information" else
                     {r["region_type"] for r in regions} if layer == "Regions" else
                     {o["object_type"] for o in objects} | {r["region_type"] for r in regions})
    types = c[1].multiselect("Types", present, key="ws_types", placeholder="All types",
                             format_func=lambda k: cache.term_any(k))
    c = st.columns([1, 1, 1, 1, 2.4], vertical_alignment="center")
    labels_on = c[0].toggle("Labels", value=True, key="ws_labels")
    boiler = c[1].toggle("Boilerplate", value=False, key="ws_boiler", help="Show repeated stamps, logos, disclaimers")
    links_on = c[2].toggle("Links", value=True, key="ws_links",
                           help="Arrows from callouts / section cuts to the view they point to")
    resid_on = c[3].toggle("Residuals", value=True, key="ws_resid",
                           help="Highlight words / ink no extracted item accounts for")
    zoom = c[4].select_slider("Zoom", [1.0, 1.5, 2.0, 3.0, 4.0, 6.0], value=1.0, key="ws_zoom",
                              format_func=lambda z: f"Zoom {z:g}×", label_visibility="collapsed")
    boxes, kinds = _boxes(regions, objects, layer, set(types), boiler, selected, pg["page_id"])
    if resid_on:
        boxes = boxes + tuple(_residual_boxes(pg["page_id"]))
    hl = st.session_state.get(state.HIGHLIGHT_KEY) or {}
    if hl.get("bbox") and hl.get("page_number") == pg["page_number"]:
        boxes = boxes + (("__highlight__", _items(hl["bbox"]), "highlight", hl.get("label") or "evidence", False,
                          "highlight"),)
    arrows = _arrows(pg["page_id"]) if links_on else ()
    base, real = cache.page_image(pg, v.get("source_uri") if v else None)
    img = cache.overlay_image(pg["page_id"], pg.get("image_uri"), boxes, selected, labels_on, _base=base,
                              arrows=arrows)
    if zoom > 1:
        sel_box = next((dict(b[1]) for b in boxes if b[0] == selected), None) or (
            dict(_items(hl["bbox"])) if hl.get("bbox") and hl.get("page_number") == pg["page_number"] else None)
        follow = sel_box is not None and st.session_state.get("ws_follow", True)
        with st.popover("Pan", icon=":material/open_with:"):
            st.toggle("Follow selected item", value=True, key="ws_follow")
            cx = st.slider("Left ↔ right", 0.0, 1.0, 0.5, 0.05, key="ws_cx")
            cy = st.slider("Top ↕ bottom", 0.0, 1.0, 0.5, 0.05, key="ws_cy")
        if follow:
            cx, cy = ov.center_of(sel_box)
        img = ov.crop_norm(img, ov.zoom_window(zoom, cx, cy))
    st.image(img, width="stretch")
    if hl.get("bbox") and hl.get("page_number") == pg["page_number"]:
        c1, c2 = st.columns([4, 1], vertical_alignment="center")
        c1.caption(f"Highlighted evidence: {hl.get('label') or ''}")
        if c2.button("Clear", key="ws_hl_clear", icon=":material/close:"):
            st.session_state.pop(state.HIGHLIGHT_KEY, None)
            st.rerun()
    if not real:
        st.caption("The page image has not been prepared yet (run “Preparing pages”).")
    if kinds:
        st.html("<div class='eidos-muted'>" + "".join(
            f"<span style='margin-right:12px'><span class='eidos-swatch' style='background:"
            f"{ov.hex_color(ov.color_for(k))}'></span>{widgets.esc(cache.term_any(k))}</span>" for k in kinds)
            + "</div>")
    # pick an item by name (the image itself is not clickable)
    if objects:
        ids = [None] + [o["object_id"] for o in objects]
        lab = {o["object_id"]: f"{cache.term("object_type", o["object_subtype"] or o["object_type"])} · "
                               f"{(o['title'] or o['content_text'] or '')[:70]}" for o in objects}
        idx = ids.index(selected) if selected in ids else 0
        choice = st.selectbox("Selected item", ids, index=idx, format_func=lambda i: lab.get(i, "— none —"),
                              key=f"ws_pick_{pg['page_id']}_{idx}")
        if choice != selected and not (choice is None and selected not in ids):
            st.session_state[state.OBJ_KEY] = choice
            st.rerun()


# ------------------------------------------------------------------------------------------------ side tabs
def _overview(pg: dict, v: dict) -> None:
    node = cache.toc_node(pg["toc_node_id"]) if pg.get("toc_node_id") else None
    if node:
        with st.container(border=True):
            st.markdown(f"<span class='eidos-docno'>{widgets.esc(node['doc_number'] or '')}</span>"
                        f"{' &nbsp;rev ' + widgets.esc(node['revision']) if node['revision'] else ''}"
                        f"<div class='eidos-title'>{widgets.esc(node['title'])}</div>", unsafe_allow_html=True)
            widgets.verification(node["verification_status"], node["in_file"])
            sp, ep = node["start_page"], node["end_page"]
            pos = f"page {pg['page_number'] - sp + 1} of {ep - sp + 1}" if sp and ep else ""
            widgets.kv({"Kind": cache.term("doc_kind", node["doc_kind"]), "Discipline": cache.term("discipline", node["discipline"]),
                        "Document pages": f"{widgets.page_range(sp, ep)} ({pos})" if pos else None})
            if sp and sp != pg["page_number"]:
                state.open_page_button("First page of this document", page_number=sp, key="ws_docstart")
    else:
        st.caption("This page is not assigned to a TOC document yet.")
    cls = pg.get("page_classifications") or []
    cls_txt = [c.get("label") or c.get("key") or str(c) if isinstance(c, dict) else str(c) for c in cls]
    widgets.kv({
        "Page type": cache.term("page_family", pg["page_family"]),
        "Pack page": pg["pack_page_number"],
        "Sheet": labels.page_size_label(pg["width"], pg["height"]) + (f", rotated {pg['rotation']}°"
                                                                       if pg["rotation"] else ""),
        "Text": labels.text_layer_label(pg["text_layer"]),
        "Scanned": "yes" if pg["is_scanned"] else ("no" if pg["is_scanned"] is False else None),
        "Classified as": widgets.raw(widgets.chips(cls_txt)) if cls_txt else None,
        "Stamp": (pg.get("triage") or {}).get("stamp") or (pg.get("metadata") or {}).get("stamp"),
    })
    if pg.get("summary"):
        st.markdown(f"**Summary**  \n{pg['summary']}")
    ss = pg.get("stage_status") or {}
    if ss:
        sl = cache.stage_labels()
        st.caption("Steps on this page: " + " · ".join(
            f"{sl.get(k, k)} {'✓' if s == 'done' else '✗' if s == 'failed' else s}" for k, s in ss.items()))
    with st.expander("Page text"):
        txt = cache.page_full_text(pg["page_id"])
        st.text(txt[:20000] if txt else "(no text layer)")


def _information(objects: list, selected: str | None, pid: str) -> None:
    if not objects:
        widgets.empty("No information extracted on this page yet",
                      "Run “Organizing page information” for this page.")
        return
    q = st.text_input("Filter", key="ws_info_q", placeholder="Filter by type or text", label_visibility="collapsed")
    rows = [o for o in objects if not q or q.lower() in
            f"{o['object_type']} {o['object_subtype']} {o['title']} {o['content_text']}".lower()]
    ids = [o["object_id"] for o in rows]
    df = pd.DataFrame([{
        "Type": cache.term("object_type", o["object_type"]), "Subtype": cache.term("object_subtype", o["object_subtype"]),
        "Text": ((o["correction"] or {}).get("content_text") or o["title"] or o["content_text"] or "")[:120],
        "Confidence": labels.confidence_label(o["confidence"]),
        "Review": labels.object_status_label(o["verification_status"]),
    } for o in rows])

    def on_sel():
        r = st.session_state[f"ws_obj_tbl_{pid}"].selection.rows
        st.session_state[state.OBJ_KEY] = ids[r[0]] if r and r[0] < len(ids) else None

    st.dataframe(df, hide_index=True, on_select=on_sel, selection_mode="single-row", key=f"ws_obj_tbl_{pid}",
                 height=min(360, 38 + 35 * len(df)))
    if selected and selected in {o["object_id"] for o in objects}:
        _object_detail(selected)
    else:
        st.caption("Select a row to highlight it on the page and see details.")


def _object_detail(oid: str) -> None:
    o = cache.object_detail(oid)
    if not o:
        return
    with st.container(border=True):
        st.markdown(f"**{cache.term("object_type", o['object_type'])}**"
                    + (f" · {cache.term("object_subtype", o['object_subtype'])}" if o["object_subtype"] else ""))
        b = st.columns(3)
        b[0].badge(labels.object_status_label(o["verification_status"]),
                   color={"accepted": "green", "corrected": "green", "rejected": "red",
                          "needs_review": "orange"}.get(o["verification_status"], "gray"))
        b[1].caption(f"Confidence: {labels.confidence_label(o['confidence'])}")
        b[2].caption(labels.method_label(o["extraction_method"]))
        if o.get("title"):
            st.markdown(f"**{widgets.esc(o['title'])}**")
        if o.get("content_text"):
            st.text(o["content_text"][:4000])
        corr = next((r["after"] for r in o["reviews"] if r["action"] == "correct"), None)
        if corr:
            st.info("Engineer correction: " + ", ".join(f"{labels.humanize(k)} = {v}" for k, v in corr.items()
                                                       if k != "verification_status"), icon=":material/edit:")
        widgets.kv({"Discipline": cache.term("discipline", o["discipline"]),
                    "Evidence": labels.humanize(o["evidence_completeness"]),
                    "Location": _bbox_txt(o["bbox_normalized"])})
        if o.get("structured_content"):
            st.caption("Structured attributes")
            widgets.pretty_json(o["structured_content"], expanded=2)
    if o["entities"]:
        st.markdown("**Linked entities**")
        for e in o["entities"][:20]:
            c1, c2 = st.columns([3, 1.3], vertical_alignment="center")
            c1.markdown(f"{widgets.esc(e['canonical_name'])} <span class='eidos-muted'>· "
                        f"{widgets.esc(cache.term("entity_type", e['entity_type']))} · {widgets.esc(e['association_type'])}</span>",
                        unsafe_allow_html=True)
            if c2.button("Explore", key=f"ws_ent_{oid}_{e['entity_id']}", icon=":material/hub:", width="stretch"):
                state.goto("knowledge", entity_id=e["entity_id"])
    if st.button("Explore in Graph", key=f"ws_obj_graph_{oid}", icon=":material/share:",
                 help="Views, entities, references and continuations linked to this item"):
        state.goto("graph", graph_node=("object", oid))
    _evidence_list(o["evidence"], o["page_id"], key=f"obj_{oid}")
    with st.expander("Review"):
        review.review_form("information_objects", oid, {"title": o["title"], "content_text": o["content_text"],
                                                        "structured_content": o["structured_content"]}, key=oid)
        review.history(oid)


def _bbox_txt(b: dict | None) -> str | None:
    if not b:
        return None
    return f"x {b['x0']:.2f}–{b['x1']:.2f}, y {b['y0']:.2f}–{b['y1']:.2f} (fraction of page)"


def _evidence_list(evidence: list[dict], page_id: str, key: str) -> None:
    if not evidence:
        return
    st.markdown("**Evidence**")
    cur = cache.page_by_id(page_id)
    for i, e in enumerate(evidence[:12]):
        ep = cur if e.get("page_id") in (None, page_id) else cache.page_by_id(e["page_id"])
        c1, c2 = st.columns([1.3, 2], vertical_alignment="top")
        with c1:
            im = cache.image(e["source_crop_uri"], 700) if e.get("source_crop_uri") else None
            if im is None and e.get("bbox_normalized") and ep:
                im = cache.crop(ep.get("image_uri"), tuple(sorted(e["bbox_normalized"].items())))
            if im is not None:
                st.image(im, width="stretch")
        with c2:
            st.caption(f"{labels.humanize(e['evidence_type'])} · {labels.method_label(e['extraction_method'])}"
                       f" · confidence {labels.confidence_label(e['confidence'])}")
            if e.get("source_text"):
                st.text(e["source_text"][:600])
            if ep and ep["page_id"] != page_id:
                state.open_page_button(f"Open page {ep['page_number']}", page_number=ep["page_number"],
                                       key=f"ev_open_{key}_{i}")


def _tables(pid: str) -> None:
    tables = cache.page_tables(pid)
    if not tables:
        widgets.empty("No tables on this page")
        return
    for t in tables:
        with st.container(border=True):
            c1, c2 = st.columns([4, 1], vertical_alignment="center")
            c1.markdown(f"**{widgets.esc(t['title'] or 'Table')}** "
                        f"<span class='eidos-muted'>{t['n_rows']} rows × {t['n_cols']} columns</span>",
                        unsafe_allow_html=True)
            if c2.button("Show on page", key=f"tb_show_{t['table_id']}", icon=":material/my_location:"):
                st.session_state[state.OBJ_KEY] = t["information_object_id"]
                st.rerun()
            if t.get("table_summary"):
                st.caption(t["table_summary"])
            if t["frame"].empty:
                st.caption("No cells extracted.")
            else:
                st.dataframe(t["frame"], hide_index=True)
            if t["units"]:
                st.caption("Units: " + ", ".join(f"{k.split(' [')[0]} → {u}" for k, u in t["units"].items()))


def _diagrams(pg: dict, regions: list, objects: list) -> None:
    diag_regions = [r for r in regions if (r["detector"] or "").startswith("vlm") or (r["route"] or "") == "vlm"
                    or any(o["region_id"] == r["region_id"] and o["extraction_method"] in ("vlm", "hybrid")
                           for o in objects)]
    rels = [r for r in cache.page_relationships(pg["page_id"]) if r["extraction_method"] in ("vlm", "hybrid")]
    if not diag_regions:
        widgets.empty("No diagrams analysed on this page",
                      "Diagram regions are read by the “Analyzing diagrams” step.")
        return
    for r in diag_regions:
        comps = [o for o in objects if o["region_id"] == r["region_id"]]
        with st.container(border=True):
            c1, c2 = st.columns([1.2, 2])
            with c1:
                im = cache.image(r["crop_uri"], 900) if r.get("crop_uri") else None
                if im is None:
                    im = cache.crop(pg.get("image_uri"), tuple(sorted(r["bbox_normalized"].items())))
                if im is not None:
                    st.image(im, width="stretch")
                if st.button("Show on page", key=f"dg_show_{r['region_id']}", icon=":material/my_location:"):
                    st.session_state[state.OBJ_KEY] = r["region_id"]
                    st.rerun()
            with c2:
                st.markdown(f"**{widgets.esc(r['label'] or cache.term("region_type", r['region_type']))}**")
                if comps:
                    st.dataframe(pd.DataFrame([{
                        "Component": cache.term("object_type", o["object_subtype"] or o["object_type"]),
                        "Tag / text": (o["title"] or o["content_text"] or "")[:80],
                        "Confidence": labels.confidence_label(o["confidence"]),
                        "Review": labels.object_status_label(o["verification_status"])} for o in comps]),
                        hide_index=True)
                else:
                    st.caption("No components recorded for this region.")
    if rels:
        st.markdown("**Connections**")
        st.dataframe(pd.DataFrame([{"From": r["source_name"], "Connection": cache.term("relationship_type", r["relationship_type"]),
                                    "To": r["target_name"], "Confidence": labels.confidence_label(r["confidence"])}
                                   for r in rels]), hide_index=True)


def _views(pg: dict, vid: str) -> None:
    """The sheet's view tree (sheet -> views -> details) and the callout / section-cut links of this page."""
    from eidos.ui_data.sheet import flatten_tree

    tree = flatten_tree(cache.sheet_tree(pg["page_id"]))
    if not tree:
        widgets.empty("No drawing views on this page", "Views are found by the drawing step (sheet segmentation).")
    for i, n in enumerate(tree):
        c1, c2, c3 = st.columns([4, 1.2, 1.1], vertical_alignment="center")
        icon = {"sheet": "▣", "view": "▢", "detail": "◇"}.get(n["role"], "·")
        lab = n["label"] or cache.term_any(n["region_subtype"] or n["region_type"], "region_type")
        c1.markdown(f"<span style='margin-left:{18 * n['depth']}px'>{icon} <b>{widgets.esc(lab)}</b></span> "
                    f"<span class='eidos-muted'>{widgets.esc(labels.humanize(n['region_subtype'] or n['region_type']))}"
                    f" · {n['role']}</span>", unsafe_allow_html=True)
        if c2.button("Show", key=f"ws_view_show_{i}", icon=":material/my_location:", width="stretch"):
            st.session_state[state.OBJ_KEY] = n["region_id"]
            state.set_pending(ws_layer="Sheet views")  # the layer widget is already drawn this run
            st.rerun()
        if c3.button("Graph", key=f"ws_view_graph_{i}", icon=":material/share:", width="stretch"):
            state.goto("graph", graph_node=("region", n["region_id"]))
    links = cache.view_links(pg["page_id"])
    if links:
        st.markdown("**Links to views**")
        for i, a in enumerate(links):
            c1, c2 = st.columns([4, 1.2], vertical_alignment="center")
            unc = " · unconfirmed" if a["uncertain"] else ""
            c1.markdown(f"{widgets.esc(a['src_label'])} → <b>{widgets.esc(a['tgt_label'])}</b> "
                        f"<span class='eidos-muted'>{widgets.esc(a['rel_type'])}"
                        f"{' · page ' + str(a['tgt_page_number']) if not a['same_page'] else ''}{unc}</span>",
                        unsafe_allow_html=True)
            if not a["same_page"] and a["tgt_page_number"]:
                with c2:
                    state.open_page_button("Open", page_number=a["tgt_page_number"], key=f"ws_link_open_{i}")
    res = cache.residuals(pg["page_id"])
    if res:
        st.caption(f"{len(res)} residual item(s) on this page (hatched red on the image): words or ink that no "
                   "extracted item accounts for.")


def _entities(pid: str) -> None:
    ents = cache.page_entities(pid)
    if not ents:
        widgets.empty("No entities on this page")
        return
    ids = [e["entity_id"] for e in ents]
    df = pd.DataFrame([{"Type": cache.term("entity_type", e["entity_type"]), "Name": e["canonical_name"],
                        "Identifier": e["canonical_identifier"], "Discipline": cache.term("discipline", e["discipline"]),
                        "Resolution": labels.humanize(e["resolution_status"]), "On this page": e["mentions_on_page"],
                        "In pack": e["occurrence_count"]} for e in ents])
    ev = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="single-row", key=f"ws_ent_tbl_{pid}")
    rows = ev.selection.rows if ev is not None else []
    if rows:
        e = ents[rows[0]]
        c1, c2 = st.columns(2)
        if c1.button("Explore connections", key="ws_ent_explore", icon=":material/hub:"):
            state.goto("knowledge", entity_id=ids[rows[0]])
        if e.get("object_ids") and c2.button("Show on page", key="ws_ent_show", icon=":material/my_location:"):
            st.session_state[state.OBJ_KEY] = e["object_ids"][0]
            st.rerun()


def _relationships(pid: str) -> None:
    rels = cache.page_relationships(pid)
    if not rels:
        widgets.empty("No relationships found on this page")
        return
    df = pd.DataFrame([{"From": r["source_name"], "Relation": cache.term("relationship_type", r["relationship_type"]),
                        "To": r["target_name"], "Read by": labels.method_label(r["extraction_method"]),
                        "Confidence": labels.confidence_label(r["confidence"]),
                        "Review": labels.object_status_label(r["verification_status"])} for r in rels])
    ev = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="single-row", key=f"ws_rel_tbl_{pid}")
    rows = ev.selection.rows if ev is not None else []
    if rows:
        r = rels[rows[0]]
        if r.get("source_information_object_id") and st.button("Show source on page", key="ws_rel_show",
                                                               icon=":material/my_location:"):
            st.session_state[state.OBJ_KEY] = r["source_information_object_id"]
            st.rerun()
        if r["evidence"]:
            _evidence_list([{**e, "source_crop_uri": None, "extraction_method": r["extraction_method"]}
                            for e in r["evidence"]], pid, key=f"rel_{r['relationship_id']}")
        with st.expander("Review this relationship"):
            review.review_form("relationships", r["relationship_id"],
                               {"relationship_type": r["relationship_type"]}, key=r["relationship_id"])
            review.history(r["relationship_id"])


def _evidence_tab(pid: str, image_uri: str | None) -> None:
    ev = cache.page_evidence(pid)
    if not ev:
        widgets.empty("No evidence recorded on this page")
        return
    st.caption(f"{len(ev)} evidence record(s)" + (" · showing first 30" if len(ev) > 30 else ""))
    cols = st.columns(3)
    for i, e in enumerate(ev[:30]):
        with cols[i % 3], st.container(border=True):
            im = cache.image(e["source_crop_uri"], 500) if e.get("source_crop_uri") else None
            if im is None and e.get("bbox_normalized"):
                im = cache.crop(image_uri, tuple(sorted(e["bbox_normalized"].items())))
            if im is not None:
                st.image(im, width="stretch")
            st.caption(f"{cache.term('object_type', e['object_type'])} · {labels.humanize(e['evidence_type'])}")
            if e.get("source_text"):
                st.caption(e["source_text"][:160])
            if st.button("Select", key=f"ev_sel_{e['evidence_id']}"):
                st.session_state[state.OBJ_KEY] = e["object_id"]
                st.rerun()


def _references(pid: str, vid: str) -> None:
    refs = cache.page_references(pid)
    if not refs:
        widgets.empty("No references to other documents on this page")
        return
    for i, r in enumerate(refs[:100]):
        c1, c2 = st.columns([4, 1.2], vertical_alignment="center")
        resolved = r["referenced_toc_node_id"] is not None
        status = "→ " + (f"{r['target_doc_number'] or ''} {r['target_title'] or ''}".strip() if resolved
                         else labels.humanize(r["resolution_status"]))
        c1.markdown(f"<span class='eidos-docno'>{widgets.esc(r['referenced_identifier'])}</span> "
                    f"<span class='eidos-muted'>{widgets.esc(labels.humanize(r['reference_type']))} "
                    f"{widgets.esc(status)}</span>", unsafe_allow_html=True)
        with c2:
            if resolved and r["target_in_file"] is not False and r["target_start_page"]:
                state.open_page_button("Open", page_number=r["target_start_page"], key=f"ref_open_{i}")
            elif resolved:
                st.caption(f"pack p. {r['target_pack_start_page'] or '?'} (not in this file)")
            elif r.get("resolution_candidates"):
                st.caption(f"{len(r['resolution_candidates'])} candidate(s)")


# ------------------------------------------------------------------------------------------------ render
def render() -> None:
    vid = widgets.require_version()
    if not vid:
        return
    b = cache.page_bounds(vid)
    if not b or not b.get("n"):
        widgets.section_header("Page Workspace")
        widgets.empty("No pages yet", "Run “Preparing pages” for this document on the Documents page.")
        return
    first, last = int(b["first"]), int(b["last"])
    state.apply_pending(P, "ws_layer")
    st.session_state[P] = _clamp(st.session_state.get(P, first), first, last)
    _nav(vid, first, last, b)
    pg = cache.page(vid, st.session_state[P])
    if pg is None:
        st.warning(f"Page {st.session_state[P]} is not registered in this file.")
        return
    v = cache.version(vid) or {}
    regions = cache.page_regions(pg["page_id"])
    objects = cache.page_objects(pg["page_id"])
    selected = st.session_state.get(state.OBJ_KEY)
    if selected not in {o["object_id"] for o in objects} | {r["region_id"] for r in regions}:
        selected = st.session_state[state.OBJ_KEY] = None

    left, right = st.columns([1.45, 1], gap="medium")
    with left:
        _viewer(pg, v, regions, objects, selected)
    with right:
        st.caption(f"Page {pg['page_number']} of {last}" + (f" · pack page {pg['pack_page_number']}"
                                                            if pg["pack_page_number"] else "")
                   + f" · {len(objects)} information item(s) · {len(regions)} region(s)")
        tabs = st.tabs(["Overview", "Information", "Views", "Tables", "Diagrams", "Entities", "Relationships",
                        "Evidence", "References"])
        with tabs[0]:
            _overview(pg, v)
        with tabs[1]:
            _information(objects, selected, pg["page_id"])
        with tabs[2]:
            _views(pg, vid)
        with tabs[3]:
            _tables(pg["page_id"])
        with tabs[4]:
            _diagrams(pg, regions, objects)
        with tabs[5]:
            _entities(pg["page_id"])
        with tabs[6]:
            _relationships(pg["page_id"])
        with tabs[7]:
            _evidence_tab(pg["page_id"], pg.get("image_uri"))
        with tabs[8]:
            _references(pg["page_id"], vid)
