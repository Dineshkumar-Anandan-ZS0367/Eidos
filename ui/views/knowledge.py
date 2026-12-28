"""Knowledge - entities, their occurrences across pages/documents and a local relationship neighbourhood."""

from __future__ import annotations

import pandas as pd
import streamlit as st
from uikit import cache, state, widgets

from eidos.ui_data import graph, labels

PAGE_SIZE = 200


def _entity_list(vid: str) -> None:
    facets = cache.entity_facets(vid)
    q = st.text_input("Search", key="kn_q", placeholder="Search name or tag / identifier",
                      label_visibility="collapsed")
    c = st.columns(3)
    et = c[0].multiselect("Type", facets["entity_type"], key="kn_et", placeholder="Type", label_visibility="collapsed",
                          format_func=lambda k: cache.term("entity_type", k))
    di = c[1].multiselect("Discipline", facets["discipline"], key="kn_di", placeholder="Discipline",
                          label_visibility="collapsed", format_func=lambda k: cache.term("discipline", k))
    rs = c[2].multiselect("Resolution", facets["resolution_status"], key="kn_rs", placeholder="Resolution",
                          label_visibility="collapsed", format_func=labels.humanize)
    sig = (q, tuple(et), tuple(di), tuple(rs))
    if st.session_state.get("_kn_sig") != sig:
        st.session_state["_kn_sig"], st.session_state["kn_limit"] = sig, PAGE_SIZE
    limit = st.session_state.get("kn_limit", PAGE_SIZE)
    rows = cache.entities(vid, tuple(et), tuple(di), tuple(rs), q, limit, 0)
    if not rows:
        widgets.empty("No entities", "Entities appear after “Connecting engineering information” has run.")
        return
    ids = [r["entity_id"] for r in rows]
    df = pd.DataFrame([{"Name": r["canonical_name"], "Type": cache.term("entity_type", r["entity_type"]),
                        "Identifier": r["canonical_identifier"], "Discipline": cache.term("discipline", r["discipline"]),
                        "Resolution": labels.humanize(r["resolution_status"]), "Occurrences": r["occurrence_count"]}
                       for r in rows])

    def on_sel():
        sel = st.session_state["kn_tbl"].selection.rows
        if sel and sel[0] < len(ids):
            st.session_state[state.ENTITY_KEY] = ids[sel[0]]

    st.dataframe(df, hide_index=True, on_select=on_sel, selection_mode="single-row", key="kn_tbl",
                 height=widgets.table_height(len(df), 600))
    if len(rows) >= limit and st.button(f"Load {PAGE_SIZE} more", key="kn_more"):
        st.session_state["kn_limit"] = limit + PAGE_SIZE
        st.rerun()


def _entity_panel(vid: str, eid: str) -> None:
    e = cache.entity(eid)
    if not e:
        widgets.empty("Select an entity")
        return
    facets = cache.entity_facets(vid)
    with st.container(border=True):
        st.markdown(f"<div class='eidos-title'>{widgets.esc(e['canonical_name'])}</div>"
                    f"<span class='eidos-muted'>{widgets.esc(cache.term("entity_type", e['entity_type']))}"
                    f"{' · ' + widgets.esc(e['entity_subtype']) if e['entity_subtype'] else ''}</span>",
                    unsafe_allow_html=True)
        widgets.kv({"Identifier": e["canonical_identifier"], "Discipline": cache.term("discipline", e["discipline"]),
                    "Resolution": labels.humanize(e["resolution_status"]), "Occurrences": e["occurrence_count"],
                    "Description": e["description"]})
        if e.get("attributes"):
            with st.expander("Attributes"):
                widgets.pretty_json(e["attributes"])
        if st.button("Explore in Graph", key="kn_graph", icon=":material/share:",
                     help="All connections of this entity: views it is depicted in, specifications, mentions"):
            state.goto("graph", graph_node=("entity", eid))
    t1, t2 = st.tabs(["Connections", "Occurrences"])
    with t1:
        c = st.columns([1, 2.5, 1])
        depth = c[0].segmented_control("Depth", [1, 2], default=1, key="kn_depth") or 1
        rt = c[1].multiselect("Relationship types", facets["relationship_type"], key="kn_rt",
                              placeholder="All relationship types",
                             format_func=lambda k: cache.term("relationship_type", k))
        mx = c[2].number_input("Max nodes", 10, 200, 60, 10, key="kn_max")
        nb = cache.neighbourhood(eid, int(depth), tuple(rt), int(mx))
        if not nb["edges"]:
            st.caption("No relationships recorded for this entity" + (" with these types." if rt else "."))
        else:
            st.graphviz_chart(graph.to_dot(nb), width="stretch")
            st.caption(f"{len(nb['nodes'])} entities, {len(nb['edges'])} relationships"
                       + (" · limited, increase Max nodes to see more" if nb["truncated"] else "")
                       + " · dashed = not reviewed yet")
            edges = nb["edges"]
            df = pd.DataFrame([{"From": x["source_name"], "Relation": cache.term("relationship_type", x["relationship_type"]),
                                "To": x["target_name"], "Page": x.get("page_number"),
                                "Read by": labels.method_label(x["extraction_method"]),
                                "Confidence": labels.confidence_label(x["confidence"]),
                                "Review": labels.object_status_label(x["verification_status"])} for x in edges])
            ev = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="single-row", key=f"kn_edges_{eid}")
            sel = ev.selection.rows if ev is not None else []
            if sel:
                x = edges[sel[0]]
                other = x["target_entity_id"] if x["source_entity_id"] == eid else x["source_entity_id"]
                b1, b2 = st.columns(2)
                with b1:
                    state.open_page_button("Open evidence page", page_number=x.get("page_number"),
                                           object_id=x.get("source_information_object_id"), key="kn_edge_open")
                if other != eid and b2.button("Explore the other entity", key="kn_recentre", icon=":material/hub:"):
                    st.session_state[state.ENTITY_KEY] = other
                    st.rerun()
    with t2:
        occ = cache.entity_occurrences(eid)
        if not occ:
            st.caption("No occurrences recorded.")
        for i, o in enumerate(occ[:60]):
            c1, c2 = st.columns([5, 1], vertical_alignment="center")
            c1.markdown(f"<span class='eidos-docno'>{widgets.esc(o['doc_number'] or '')}</span> "
                        f"{widgets.esc(o['toc_title'] or '')} <span class='eidos-muted'>· page {o['page_number']}"
                        f"{' (pack ' + str(o['pack_page_number']) + ')' if o['pack_page_number'] else ''} · "
                        f"{widgets.esc(cache.term("object_type", o['object_type']))}: {widgets.esc((o['snippet'] or '')[:90])}"
                        f"</span>", unsafe_allow_html=True)
            with c2:
                state.open_page_button("Open", page_number=o["page_number"], version_id=o["document_version_id"],
                                       object_id=o["object_id"], key=f"kn_occ_{i}")
        if len(occ) > 60:
            st.caption(f"… and {len(occ) - 60} more")


def render() -> None:
    widgets.section_header("Knowledge", "Equipment, tags, documents and standards found in the pack, and how they "
                                        "connect. Every connection links back to its source page.")
    vid = widgets.require_version()
    if not vid:
        return
    left, right = st.columns([1.2, 1.5], gap="large")
    with left:
        _entity_list(vid)
    with right:
        eid = st.session_state.get(state.ENTITY_KEY)
        if eid:
            _entity_panel(vid, eid)
        else:
            widgets.empty("Select an entity", "Pick one from the list to see its connections and where it appears.")
