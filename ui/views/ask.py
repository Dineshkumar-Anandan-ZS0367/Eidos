"""Ask - TOC-first question answering: route trace, answer with citations, evidence cards, history."""

from __future__ import annotations

import inspect
import time
import uuid

import pandas as pd
import streamlit as st
from uikit import cache, state, widgets

from eidos.ui_data import answer as ans
from eidos.ui_data import labels


def _ask_fn():
    try:
        from eidos.query import ask  # built by the index-query module

        return ask if callable(ask) else None
    except Exception:  # noqa: BLE001 - module not built yet / import error
        return None


def _params(fn) -> dict:
    try:
        return dict(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return {}


ANSWER_MODE = {"llm": "Written by the language model from the cited evidence",
               "extractive": "Most relevant passages (no generated answer)",
               "structured": "Listed directly from the extracted data"}


def _run(question: str, vid: str | None, use_llm: bool | None) -> dict:
    fn = _ask_fn()
    kwargs = {}
    params = _params(fn)
    if "version_id" in params and vid:
        kwargs["version_id"] = uuid.UUID(vid)
    if "use_llm" in params and use_llm is not None:
        kwargs["use_llm"] = use_llm
    t = time.time()
    res = fn(question, **kwargs)
    out = ans.normalize(res)
    out["latency_ms"] = int((time.time() - t) * 1000)
    return out


def _trace(tr: dict) -> None:
    st.markdown("**How the question was routed**")
    steps = []
    if tr.get("intent"):
        steps.append(("1 · Understood as", labels.humanize(str(tr["intent"]))))
    if tr.get("identifiers"):
        ids = tr["identifiers"]
        ids = ids if isinstance(ids, list) else [ids]
        steps.append(("2 · Identifiers found", widgets.raw(widgets.chips(
            [i if not isinstance(i, dict) else (i.get("value") or i.get("text") or str(i)) for i in ids]))))
    if isinstance(tr.get("confidence"), (int, float)):
        steps.append(("3 · Routing confidence", f"{tr['confidence']:.2f}"))
    sc = tr.get("scope")
    if isinstance(sc, dict) and ("toc_node_ids" in sc or "page_count" in sc):
        n_docs = len(sc.get("toc_node_ids") or [])
        if n_docs:
            pages = ", ".join(map(str, (sc.get("pages") or [])[:8])) + (" …" if len(sc.get("pages") or []) > 8 else "")
            steps.append(("4 · Searched in", f"{n_docs} TOC document(s), {sc.get('page_count', '?')} pages"
                                             + (f" (pages {pages})" if pages else "")))
    elif sc not in (None, {}, []):
        if isinstance(sc, dict):
            sc = ", ".join(f"{labels.humanize(k)}: {v}" for k, v in sc.items() if not isinstance(v, (dict, list)))
        elif isinstance(sc, list):
            sc = f"{len(sc)} TOC document(s)"
        steps.append(("4 · Searched in", str(sc)))
    fb = tr.get("fallback")
    if fb:
        why = tr.get("fallback_reason")
        steps.append(("5 · Safety net", "Searched the whole pack" + (f" - {why}" if why else "")
                      if fb is True else str(fb)))
    if tr.get("answer_mode"):
        steps.append(("6 · Answer", ANSWER_MODE.get(tr["answer_mode"], labels.humanize(tr["answer_mode"]))))
    if steps:
        widgets.kv(dict(steps))
    cands = tr.get("candidates") or []
    if cands:
        st.caption("3 · Candidate documents from the table of contents")
        rows = []
        sig_keys = sorted({k for c in cands for k in (c.get("signals") or {})})
        for c in cands:
            row = {"": "●" if c.get("chosen") else "", "Doc number": c.get("doc_number"), "Title": c.get("title"),
                   "Pages": widgets.page_range(c.get("start_page"), c.get("end_page")),
                   "Score": round(float(c["score"]), 3) if isinstance(c.get("score"), (int, float)) else c.get("score")}
            for k in sig_keys:
                v = (c.get("signals") or {}).get(k)
                row[labels.humanize(k)] = round(v, 3) if isinstance(v, float) else v
            row["Why"] = "; ".join(map(str, c.get("reasons") or []))[:200]
            rows.append(row)
        st.dataframe(pd.DataFrame(rows), hide_index=True)
    if tr.get("steps"):
        with st.expander("Route steps"):
            widgets.pretty_json(tr["steps"], expanded=1)
    if tr.get("extra"):
        with st.expander("More routing details"):
            widgets.pretty_json(tr["extra"], expanded=1)


def _evidence_cards(evidence: list[dict], vid: str | None, key: str) -> None:
    if not evidence:
        st.caption("No evidence returned.")
        return
    cols = st.columns(2)
    for i, e in enumerate(evidence[:20]):
        pg = cache.page_by_id(e["page_id"]) if e.get("page_id") else (
            cache.page(e.get("version_id") or vid, int(e["page_number"])) if e.get("page_number") and
            (e.get("version_id") or vid) else None)
        node = cache.toc_node(e["toc_node_id"]) if e.get("toc_node_id") else None
        with cols[i % 2], st.container(border=True):
            c1, c2 = st.columns([1, 1.6])
            with c1:
                im = cache.image(e["crop_uri"], 500) if e.get("crop_uri") else None
                if im is None and pg and e.get("bbox"):
                    im = cache.crop(pg.get("image_uri"), tuple(sorted(e["bbox"].items())), 0.01, 500)
                elif im is None and pg:
                    im = cache.image(pg.get("thumb_uri") or pg.get("image_uri"), 400)
                if im is not None:
                    st.image(im, width="stretch")
            with c2:
                docno = e.get("doc_number") or (node or {}).get("doc_number") or ""
                title = e.get("title") or (node or {}).get("title") or ""
                st.markdown(f"**[{e['n']}]** <span class='eidos-docno'>{widgets.esc(docno)}</span> "
                            f"{widgets.esc(title)}", unsafe_allow_html=True)
                pnum = (pg or {}).get("page_number") or e.get("page_number")
                pack = (pg or {}).get("pack_page_number") or e.get("pack_page_number")
                st.caption(" · ".join(x for x in [f"page {pnum}" if pnum else "", f"pack page {pack}" if pack else "",
                                                  f"printed “{e['printed_label']}”" if e.get("printed_label") else "",
                                                  f"view {e['view_label']}" if e.get("view_label") else "",
                                                  cache.term("object_type", e.get("object_type")) if e.get("object_type") else ""]
                                      if x))
                if e.get("section"):
                    st.caption(f"Section: {e['section']}")
                if e.get("via"):
                    st.caption("Linked via " + " → ".join(e["via"]))
                if e.get("uncertain"):
                    st.badge("Unconfirmed link", icon=":material/help:", color="orange")
                if e.get("text"):
                    st.caption(str(e["text"])[:300])
                state.open_page_button("Open page", page_number=pnum,
                                       version_id=(pg or {}).get("document_version_id") or e.get("version_id") or vid,
                                       object_id=e.get("object_id"), key=f"ask_open_{key}_{i}")


def _cite(c, i: int) -> str:
    if not isinstance(c, dict):
        return f"[{c}]"
    node = c.get("toc_node") if isinstance(c.get("toc_node"), dict) else {}
    doc = c.get("doc_number") or node.get("doc_number") or ""
    loc = c.get("location") or (f"p.{c.get('page_number') or c.get('page')}" if c.get("page_number") or c.get("page")
                                else "")
    return f"[{c.get('n') or c.get('index') or i + 1}] {doc} {loc}".strip()


def _show(result: dict, vid: str | None, key: str) -> None:
    if result.get("answer"):
        with st.container(border=True):
            st.markdown(result["answer"])
            cits = result.get("citations") or []
            if cits:
                st.caption("Sources: " + " · ".join(_cite(c, i) for i, c in enumerate(cits[:20])))
    else:
        st.caption("No written answer (showing the evidence found).")
    left, right = st.columns([1.1, 1.4], gap="large")
    with left:
        _trace(result.get("trace") or {})
    with right:
        st.markdown("**Evidence**")
        _evidence_cards(result.get("evidence") or [], vid, key)


def render() -> None:
    widgets.section_header("Ask", "Questions are routed through the table of contents first, then searched inside "
                                  "the matching documents. Every statement links to its source page.")
    vid = state.current_version()
    fn = _ask_fn()
    has_llm_opt = fn is not None and "use_llm" in _params(fn)
    with st.form("ask_form", border=False):
        c1, c2 = st.columns([6, 1], vertical_alignment="bottom")
        q = c1.text_input("Question", placeholder="e.g. What is the design pressure of the flare knock-out drum?",
                          label_visibility="collapsed")
        go = c2.form_submit_button("Ask", type="primary", icon=":material/search:", disabled=fn is None,
                                   width="stretch")
        use_llm = st.toggle("Write an answer with the language model", value=True, disabled=not has_llm_opt,
                            help="Off: show the most relevant passages only (faster, no model call).")
    if fn is None:
        st.info("Search is not available yet (the query module is still being built). Past questions are listed "
                "below.", icon=":material/hourglass_empty:")
    if go and q.strip() and fn is not None:
        with st.spinner("Routing through the table of contents and searching…"):
            try:
                st.session_state["ask_result"] = {"q": q.strip(),
                                                  **_run(q.strip(), vid, use_llm if has_llm_opt else None)}
            except Exception as e:  # noqa: BLE001 - show a friendly error
                st.session_state["ask_result"] = None
                st.error("The search could not be completed. Check that the search index has been prepared and "
                         "the services are running (Admin).")
                with st.expander("Technical message"):
                    st.code(repr(e), wrap_lines=True)
        cache.query_logs.clear()
    res = st.session_state.get("ask_result")
    if res:
        st.markdown(f"#### {widgets.esc(res['q'])}")
        st.caption(f"{res.get('latency_ms', 0) / 1000:.1f} s")
        _show(res, vid, "cur")

    st.divider()
    st.markdown("**Recent questions**")
    logs = cache.query_logs(vid, 30)
    if not logs:
        st.caption("No questions asked yet.")
        return
    df = pd.DataFrame([{"Question": r["query_text"], "When": r["created_at"],
                        "Seconds": (r["latency_ms"] or 0) / 1000 if r.get("latency_ms") is not None else None,
                        "Evidence": len(r.get("results") or [])} for r in logs])
    ev = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="single-row", key="ask_hist",
                      column_config={"When": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm"),
                                     "Question": st.column_config.TextColumn(width="large")})
    rows = ev.selection.rows if ev is not None else []
    if rows:
        row = logs[rows[0]]
        st.markdown(f"#### {widgets.esc(row['query_text'])}")
        _show(ans.from_query_log(row), vid, f"log{rows[0]}")
