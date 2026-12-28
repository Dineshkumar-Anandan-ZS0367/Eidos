"""TOC Explorer - the organised backbone: pack -> sections -> documents, with verification and quick open."""

from __future__ import annotations

import pandas as pd
import streamlit as st
from uikit import cache, state, widgets

from eidos.ui_data import labels, write

NO_SECTION = "(no section)"
VERIF_FILTERS = {"All": None, "✓ verified": "ok", "⚠ needs review": "warn", "· not checked": "none",
                 "– not in this file": "out"}


def _verif_bucket(status: str | None, in_file: bool) -> str:
    if in_file is False:
        return "out"
    s = (status or "unverified").lower()
    if s in labels.VERIFIED_OK or s == "corrected":
        return "ok"
    if s in labels.VERIFIED_WARN or s == "rejected":
        return "warn"
    return "none"


def _sections_table(docs: pd.DataFrame) -> pd.DataFrame:
    g = docs.groupby("section", sort=False)
    out = pd.DataFrame({
        "Section": list(g.groups.keys()),
        "Documents": g.size().values,
        "Pack pages": [widgets.page_range(int(x.min()), int(y.max())) if pd.notna(x.min()) and pd.notna(y.max())
                       else (widgets.page_range(int(x.min()), None) if pd.notna(x.min()) else "–")
                       for (_, x), (_, y) in zip(g["pack_start_page"], g["pack_end_page"], strict=True)],
        "Needs review": g["bucket"].apply(lambda s: int((s == "warn").sum())).values,
    })
    return out


def _filters(docs: pd.DataFrame) -> pd.DataFrame:
    c1, c2, c3, c4, c5 = st.columns([2.2, 1, 1, 1.2, 1])
    q = c1.text_input("Search", placeholder="Document number, title or key term", key="toc_q",
                      label_visibility="collapsed")
    kinds = sorted(k for k in docs["doc_kind"].dropna().unique())
    discs = sorted(k for k in docs["discipline"].dropna().unique())
    kind = c2.multiselect("Kind", kinds, key="toc_kind", placeholder="Document kind", label_visibility="collapsed",
                          format_func=lambda k: cache.term("doc_kind", k))
    disc = c3.multiselect("Discipline", discs, key="toc_disc", placeholder="Discipline",
                          label_visibility="collapsed", format_func=lambda k: cache.term("discipline", k))
    ver = c4.selectbox("Check", list(VERIF_FILTERS), key="toc_ver", label_visibility="collapsed")
    in_file_only = c5.toggle("In this file only", key="toc_infile", value=False)
    f = docs
    if q.strip():
        qq = q.strip().lower()
        qn = "".join(ch for ch in qq if ch.isalnum())
        hay = (f["doc_number"].fillna("") + " " + f["title"].fillna("") + " " + f["terms"]).str.lower()
        hay_n = f["doc_number"].fillna("").str.lower().str.replace(r"[^0-9a-z]", "", regex=True)
        f = f[hay.str.contains(qq, regex=False) | (hay_n.str.contains(qn, regex=False) if qn else False)]
    if kind:
        f = f[f["doc_kind"].isin(kind)]
    if disc:
        f = f[f["discipline"].isin(disc)]
    if VERIF_FILTERS[ver]:
        f = f[f["bucket"] == VERIF_FILTERS[ver]]
    if in_file_only:
        f = f[f["in_file"].fillna(True)]
    return f


def _detail(node_id: str, vid: str, fam_mix: dict) -> None:
    n = cache.toc_node(node_id)
    if not n:
        st.caption("Select a document.")
        return
    with st.container(border=True):
        st.markdown(f"<span class='eidos-docno'>{widgets.esc(n['doc_number'] or '')}</span>"
                    f"{' &nbsp;rev ' + widgets.esc(n['revision']) if n['revision'] else ''}"
                    f"<div class='eidos-title'>{widgets.esc(n['title'])}</div>", unsafe_allow_html=True)
        widgets.verification(n["verification_status"], n["in_file"])
        reason, sugg = labels.verification_reason(n.get("verification"))
        if _verif_bucket(n["verification_status"], n["in_file"]) == "warn":
            if reason:
                st.caption(f"Why: {reason}")
            if sugg:
                st.caption(f"Suggested correction: {sugg}")
        mix = fam_mix.get(node_id, {})
        widgets.kv({
            "Kind": cache.term("doc_kind", n["doc_kind"]), "Discipline": cache.term("discipline", n["discipline"]),
            "Pack pages": widgets.page_range(n["pack_start_page"], n["pack_end_page"]),
            "File pages": widgets.page_range(n["start_page"], n["end_page"]) if n["in_file"] else "not in this file",
            "From": f"{labels.humanize(n['source'])}" + (f", TOC page {n['toc_page_number']}"
                                                          if n["toc_page_number"] else ""),
            "Page types": widgets.raw(widgets.chips([f"{cache.term('page_family', k)} {v}" for k, v in
                                                     sorted(mix.items(), key=lambda t: -t[1])])) if mix else None,
            "Key terms": widgets.raw(widgets.chips((n.get("key_terms") or [])[:20])) if n.get("key_terms") else None,
        })
        if n.get("summary"):
            st.markdown(f"<div class='eidos-muted' style='margin-top:6px'>{widgets.esc(n['summary'])}</div>",
                        unsafe_allow_html=True)
        b1, b2 = st.columns(2)
        with b1:
            state.open_page_button("Open", page_number=n["start_page"] if n["in_file"] else None,
                                   key=f"toc_open_{node_id}", type="primary", width="stretch",
                                   help="Open the document's first page" if n["in_file"]
                                   else "This document's pages are not in this file")
        with b2:
            state.open_page_button("TOC page", page_number=n["toc_page_number"], key=f"toc_src_{node_id}",
                                   width="stretch", help="The printed table-of-contents page this entry came from")
    inc = cache.incoming_references(node_id)
    if inc:
        with st.expander(f"Referenced from {len(inc)} place(s)"):
            for i, r in enumerate(inc[:30]):
                c1, c2 = st.columns([4, 1], vertical_alignment="center")
                c1.caption(f"{r['source_doc_number'] or ''} {r['source_title'] or ''} · p. {r['page_number']}")
                with c2:
                    state.open_page_button("Open", page_number=r["page_number"], key=f"toc_inc_{node_id}_{i}")
    with st.expander("Review this entry"):
        _review(n)
    with st.expander("Verification details"):
        widgets.pretty_json(n.get("verification"))


def _review(n: dict) -> None:
    with st.form(f"toc_review_{n['node_id']}", border=False):
        action = st.segmented_control("Decision", ["confirm", "flag", "correct", "reject"], default="confirm",
                                      format_func=lambda a: {"confirm": "Confirm", "flag": "Flag",
                                                             "correct": "Correct", "reject": "Reject"}[a])
        c1, c2 = st.columns(2)
        doc_no = c1.text_input("Document number", value=n["doc_number"] or "")
        title = c2.text_input("Title", value=n["title"] or "")
        c3, c4 = st.columns(2)
        sp = c3.number_input("First page in file", min_value=0, value=int(n["start_page"] or 0))
        ep = c4.number_input("Last page in file", min_value=0, value=int(n["end_page"] or 0))
        comment = st.text_input("Comment")
        if st.form_submit_button("Save review"):
            corr = None
            if action == "correct":
                corr = {k: v for k, v, old in (("doc_number", doc_no, n["doc_number"]), ("title", title, n["title"]),
                                               ("start_page", int(sp) or None, n["start_page"]),
                                               ("end_page", int(ep) or None, n["end_page"])) if v != old}
                if not corr:
                    st.error("Change at least one value to save a correction.")
                    return
            write.record_review("toc_nodes", n["node_id"], action or "annotate", comment=comment, correction=corr)
            cache.clear_all()
            st.success("Saved. The original entry is kept; your decision is stored separately.")
            st.rerun()


def render() -> None:
    widgets.section_header("TOC Explorer", "The pack's table of contents: sections, documents and where they are.")
    vid = widgets.require_version()
    if not vid:
        return
    nodes = cache.toc_nodes(vid)
    if nodes.empty:
        widgets.empty("No table of contents yet",
                      "Run the “Reading document structure” steps (toc, toc_assign) on the Documents page.")
        return
    fam_mix = cache.toc_family_mix(vid)
    docs = nodes[nodes["node_type"].isin(["document", "subsection"])].copy()
    if docs.empty:
        docs = nodes[nodes["node_type"] != "pack"].copy()
    docs["section"] = docs["section_title"].fillna(NO_SECTION)
    docs["bucket"] = [_verif_bucket(s, f) for s, f in zip(docs["verification_status"], docs["in_file"], strict=True)]
    docs["terms"] = docs["key_terms"].apply(lambda t: " ".join(map(str, t)) if isinstance(t, list) else "")

    packs = nodes[nodes["node_type"] == "pack"]
    tot = len(docs)
    nwarn = int((docs["bucket"] == "warn").sum())
    nout = int((docs["bucket"] == "out").sum())
    nok = int((docs["bucket"] == "ok").sum())
    m = st.columns(5)
    m[0].metric("Pack", packs.iloc[0]["title"] if len(packs) else "–")
    m[1].metric("Documents", f"{tot:,}")
    m[2].metric("Auto-verified", f"{nok:,}")
    m[3].metric("Needs review", f"{nwarn:,}")
    m[4].metric("Not in this file", f"{nout:,}")

    f = _filters(docs)
    sec_col, doc_col, det_col = st.columns([1.15, 2.6, 1.6], gap="medium")
    with sec_col:
        st.markdown("**Sections**")
        secs = _sections_table(f) if not f.empty else pd.DataFrame(columns=["Section", "Documents"])
        sec_names = list(secs["Section"])

        def on_sec():
            rows = st.session_state["toc_sec_tbl"].selection.rows
            st.session_state["toc_section"] = sec_names[rows[0]] if rows else None

        st.dataframe(secs, hide_index=True, on_select=on_sec, selection_mode="single-row", key="toc_sec_tbl",
                     height=min(640, 38 + 35 * max(1, len(secs))))
        cur_sec = st.session_state.get("toc_section")
        if cur_sec and cur_sec in sec_names:
            f = f[f["section"] == cur_sec]
            st.caption(f"Showing section: {cur_sec}")
    with doc_col:
        st.markdown(f"**Documents** · {len(f):,} shown")
        view = pd.DataFrame({
            "Section": f["section"], "Doc number": f["doc_number"].fillna(""), "Rev": f["revision"].fillna(""),
            "Title": f["title"],
            "Pack pages": [widgets.page_range(a, b) for a, b in zip(f["pack_start_page"], f["pack_end_page"],
                                                                     strict=True)],
            "File pages": [widgets.page_range(a, b) if i is not False else "–"
                           for a, b, i in zip(f["start_page"], f["end_page"], f["in_file"], strict=True)],
            "Check": [labels.verification_badge(s, i)[0] for s, i in zip(f["verification_status"], f["in_file"],
                                                                          strict=True)],
            "Kind": f["doc_kind"].map(lambda k: cache.term("doc_kind", k)),
            "Discipline": f["discipline"].map(lambda k: cache.term("discipline", k)),
        })
        ids = list(f["node_id"])

        def on_doc():
            rows = st.session_state["toc_doc_tbl"].selection.rows
            if rows and rows[0] < len(ids):
                st.session_state["toc_selected"] = ids[rows[0]]

        st.dataframe(view, hide_index=True, on_select=on_doc, selection_mode="single-row", key="toc_doc_tbl",
                     height=widgets.table_height(len(view)), column_config={"Title": st.column_config.TextColumn(width="large"),
                                                "Section": st.column_config.TextColumn(width="small")})
    with det_col:
        sel = st.session_state.get("toc_selected")
        if sel and sel in set(nodes["node_id"]):
            _detail(sel, vid, fam_mix)
        else:
            widgets.empty("Select a document", "Click a row to see its details, verification and pages.")
