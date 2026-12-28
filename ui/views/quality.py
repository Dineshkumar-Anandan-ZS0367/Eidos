"""Quality - coverage, page coverage heatmap and low-coverage pages, the review queue (confirm / reject / dismiss),
validation report, failed pages with retry, TOC verification issues."""

from __future__ import annotations

import json
from collections import defaultdict

import pandas as pd
import streamlit as st
from uikit import cache, state, widgets

from eidos.ui_data import jobs, labels, write

STATE_COLORS = {"complete": "#2ea043", "partial": "#d29922", "failed": "#f85149", "skipped": "#8b949e",
                "missing": "#30363d"}


def _pct(a: int, b: int) -> str:
    return f"{(100 * a / b):.0f}%" if b else "–"


def _retry(vid: str, stage: str, pages: list[int] | None) -> None:
    spec = ",".join(str(p) for p in sorted(set(pages))) if pages else None
    meta = jobs.launch(jobs.process_args(vid, [stage], spec, force=True),
                       label=f"retry_{stage}_{vid[:8]}", version_id=vid)
    st.session_state["bg_selected"] = meta["meta"]
    st.toast(f"Retry started: {meta['command']}", icon=":material/replay:")


def _coverage(vid: str) -> None:
    cov = cache.coverage(vid)
    n = cov.get("pages", 0)
    m = st.columns(6)
    m[0].metric("Pages", f"{n:,}")
    m[1].metric("Images ready", _pct(cov.get("rendered", 0), n))
    m[2].metric("Page type known", _pct(cov.get("classified", 0), n))
    m[3].metric("In a TOC document", _pct(cov.get("in_toc_document", 0), n))
    m[4].metric("With information", _pct(cov.get("with_information", 0), n))
    m[5].metric("Scanned pages", f"{cov.get('scanned', 0):,}")
    rows = cache.page_stage_status_counts(vid)
    if rows:
        sl = cache.stage_labels()
        piv = defaultdict(dict)
        for r in rows:
            piv[r["stage"]][r["status"]] = int(r["pages"])
        order = {d["name"]: d["order"] for d in cache.stage_defs()}
        df = pd.DataFrame([{"Step": sl.get(s, s), "stage": s, "Done": v.get("done", 0), "Failed": v.get("failed", 0),
                            "Other": sum(c for k, c in v.items() if k not in ("done", "failed")),
                            "Coverage": v.get("done", 0) / n if n else 0}
                           for s, v in sorted(piv.items(), key=lambda t: order.get(t[0], 999))])
        st.dataframe(df.drop(columns=["stage"]), hide_index=True,
                     column_config={"Coverage": st.column_config.ProgressColumn(min_value=0, max_value=1,
                                                                                format="percent")})


def _validate(v: dict) -> None:
    rep = (v.get("stage_status") or {}).get("validate")
    if not rep:
        st.caption("No validation report yet - it is produced by the “Quality checks” step.")
        return
    ok = rep.get("ok")
    (st.success if ok else st.warning)(rep.get("message") or ("All checks passed" if ok else "Some checks failed"))
    counts = rep.get("counts") or {}
    simple = {k: val for k, val in counts.items() if not isinstance(val, (dict, list))}
    if simple:
        st.dataframe(pd.DataFrame([{"Check": labels.humanize(k), "Value": str(val)} for k, val in simple.items()]),
                     hide_index=True)
    issues = counts.get("issues")
    if isinstance(issues, list) and issues and all(isinstance(i, dict) for i in issues):
        st.markdown("**Issues found**")
        st.dataframe(pd.DataFrame([{labels.humanize(k): (json.dumps(val, default=str) if isinstance(val, (dict, list))
                                                        else val) for k, val in i.items()} for i in issues]),
                     hide_index=True)
    nested = {k: val for k, val in counts.items() if isinstance(val, (dict, list)) and k != "issues"}
    if nested:
        with st.expander("Report details"):
            widgets.pretty_json(nested)


def _stage_failures(vid: str, v: dict) -> None:
    sl = cache.stage_labels()
    bad = [(k, s) for k, s in (v.get("stage_status") or {}).items() if isinstance(s, dict) and not s.get("ok")]
    for k, s in bad:
        with st.container(border=True):
            c1, c2 = st.columns([5, 1], vertical_alignment="center")
            c1.markdown(f"**{sl.get(k, k)}** did not complete. "
                        f"{labels.failure_hint(s.get('message'), 'Fix the cause below, then retry the step.')}")
            c1.caption(str(s.get("message") or "")[:400])
            if c2.button("Retry step", key=f"q_retry_stage_{k}", icon=":material/replay:"):
                _retry(vid, k, None)


def _failed_jobs(vid: str) -> None:
    fj = cache.failed_jobs(vid)
    if not fj:
        st.success("No failed pages.", icon=":material/check_circle:")
        return
    sl = cache.stage_labels()
    df = pd.DataFrame([{"Step": sl.get(j["stage"], j["stage"]), "Page": j["page_number"],
                        "Pack page": j["pack_page_number"], "Attempts": j["attempt_count"],
                        "Error": str((j["error_details"] or {}).get("error", ""))[:160], "When": j["created_at"]}
                       for j in fj])
    st.caption(f"{len(fj)} failed page step(s) (latest attempt). Select rows to retry them.")
    ev = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="multi-row", key="q_failed",
                      column_config={"When": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm"),
                                     "Error": st.column_config.TextColumn(width="large")})
    sel = ev.selection.rows if ev is not None else []
    c1, c2, c3 = st.columns([1.2, 1.2, 3])
    if c1.button(f"Retry selected ({len(sel)})", disabled=not sel, icon=":material/replay:", key="q_retry_sel",
                 type="primary"):
        by_stage: dict[str, list[int]] = defaultdict(list)
        for i in sel:
            if fj[i]["page_number"] is not None:
                by_stage[fj[i]["stage"]].append(fj[i]["page_number"])
        for stg, pages in by_stage.items():
            _retry(vid, stg, pages)
    if c2.button("Retry all failed", icon=":material/replay:", key="q_retry_all"):
        by_stage = defaultdict(list)
        for j in fj:
            if j["page_number"] is not None:
                by_stage[j["stage"]].append(j["page_number"])
        for stg, pages in by_stage.items():
            _retry(vid, stg, pages)
    if len(sel) == 1:
        j = fj[sel[0]]
        with c3:
            state.open_page_button(f"Open page {j['page_number']}", page_number=j["page_number"], key="q_open_failed")
        with st.expander("Error details", expanded=True):
            st.code((j["error_details"] or {}).get("trace") or (j["error_details"] or {}).get("error") or "",
                    wrap_lines=True)
    st.caption("Retries run in the background; follow them under Documents → Background runs.")


def _toc_issues(vid: str) -> None:
    issues = cache.toc_issues(vid)
    if not issues:
        st.success("No TOC entries need review.", icon=":material/check_circle:")
        return
    rows = []
    for n in issues:
        reason, sugg = labels.verification_reason(n.get("verification"))
        if not reason and n["in_file"] and (n["start_page"] is None or n["end_page"] is None):
            reason = "Page range could not be determined"
        rows.append({"Doc number": n["doc_number"], "Title": n["title"],
                     "File pages": widgets.page_range(n["start_page"], n["end_page"]),
                     "Pack pages": widgets.page_range(n["pack_start_page"], n["pack_end_page"]),
                     "Why": reason or "", "Suggested correction": sugg or ""})
    st.caption(f"{len(issues)} TOC entr{'y' if len(issues) == 1 else 'ies'} to review. Review them in the TOC Explorer.")
    ev = st.dataframe(pd.DataFrame(rows), hide_index=True, on_select="rerun", selection_mode="single-row",
                      key="q_toc_issues", column_config={"Title": st.column_config.TextColumn(width="large")})
    sel = ev.selection.rows if ev is not None else []
    if sel:
        n = issues[sel[0]]
        c1, c2 = st.columns(2)
        with c1:
            state.open_page_button("Open first page", page_number=n["start_page"], key="q_toc_open")
        if c2.button("Review in TOC Explorer", key="q_toc_review", icon=":material/account_tree:"):
            st.session_state["toc_selected"] = n["node_id"]
            state.goto("toc")


def _heatmap(vid: str) -> None:
    import altair as alt

    stages = cache.coverage_stages(vid)
    if not stages:
        widgets.empty("No page coverage records yet", "They are written by the extraction steps and the "
                                                      "“Coverage” step.")
        return
    cfg = cache.ui_graph_settings()
    metrics = cache.coverage_metrics(vid)
    c = st.columns([1.4, 2, 1.2], vertical_alignment="bottom")
    colour = c[0].segmented_control("Colour by", ["State", "Metric"], default="State", key="q_hm_colour") or "State"
    default_metric = cfg["coverage_metric"] if cfg["coverage_metric"] in metrics else (metrics[0] if metrics else None)
    metric = c[1].selectbox("Metric", metrics, index=metrics.index(default_metric) if default_metric else None,
                            key="q_hm_metric", format_func=labels.humanize, disabled=not metrics)
    thr = c[2].number_input("Low below", 0.0, 1.0, float(cfg["low_coverage"]), 0.05, key="q_hm_thr")
    df = cache.coverage_heatmap(vid, metric)
    if df.empty:
        st.caption("No pages.")
        return
    df = df.copy()
    df["Pages"] = [f"{a}" if a == b else f"{a}–{b}" for a, b in zip(df["first_page"], df["last_page"], strict=True)]
    df["Step"] = [cache.stage_labels().get(x, labels.humanize(x)) for x in df["stage"]]
    order = list(dict.fromkeys(df.sort_values("bin")["Pages"]))
    states = list(cfg["heatmap_states"])
    if colour == "Metric" and metric:
        col = alt.Color("metric_mean:Q", title=labels.humanize(metric),
                        scale=alt.Scale(domain=[0, 1], scheme="redyellowgreen"))
    else:
        col = alt.Color("worst_state:N", title="Worst state",
                        scale=alt.Scale(domain=states, range=[STATE_COLORS.get(x, "#888") for x in states]))
    chart = alt.Chart(df).mark_rect().encode(
        x=alt.X("Pages:O", sort=order, title="Pages" + (f" (bins of {df.attrs.get('bin_size')})"
                                                         if df.attrs.get("bin_size", 1) > 1 else ""),
                axis=alt.Axis(labelAngle=-60, labelOverlap=True)),
        y=alt.Y("Step:N", title=None), color=col,
        tooltip=["Pages", "Step", "pages", "complete", "partial", "failed", "skipped", "missing",
                 alt.Tooltip("metric_mean:Q", format=".2f", title=labels.humanize(metric or "metric"))],
    ).properties(height=max(120, 34 * df["stage"].nunique()))
    st.altair_chart(chart, width="stretch")
    st.markdown("**Low-coverage pages**")
    stage = cfg.get("coverage_stage") if cfg.get("coverage_stage") in stages else None  # roll-up when present
    low = cache.low_coverage_pages(vid, metric, float(thr), stage)
    if not low:
        st.success("No page is below the threshold or partially covered.", icon=":material/check_circle:")
        return
    sl = cache.stage_labels()
    ldf = pd.DataFrame([{"Page": r["page_number"], "Pack page": r["pack_page_number"], "Label": r["printed_label"],
                         "Step": sl.get(r["stage"], r["stage"]), "State": labels.humanize(r["state"]),
                         labels.humanize(metric or "value"): r["value"],
                         "Gaps": ", ".join(str(g.get("kind") or g) for g in (r["gaps"] or []) if g)[:120]}
                        for r in low])
    ev = st.dataframe(ldf, hide_index=True, on_select="rerun", selection_mode="single-row", key="q_low_cov",
                      height=widgets.table_height(len(ldf), 360),
                      column_config={labels.humanize(metric or "value"): st.column_config.ProgressColumn(
                          min_value=0, max_value=1, format="percent")})
    sel = ev.selection.rows if ev is not None else []
    if sel:
        state.open_page_button(f"Open page {low[sel[0]]['page_number']}", page_number=low[sel[0]]["page_number"],
                               key="q_low_open")


def _review_queue(vid: str) -> None:
    f = cache.review_facets(vid)
    if not f["issue_type"]:
        st.success("No review items.", icon=":material/check_circle:")
        return
    c = st.columns([1.2, 2.4, 1.6], vertical_alignment="bottom")
    st_ = c[0].selectbox("State", ["open", "resolved", "dismissed"], key="q_rv_state", format_func=labels.humanize)
    it = c[1].multiselect("Issue", f["issue_type"], key="q_rv_issue", placeholder="All issues",
                          format_func=labels.humanize)
    sev = c[2].multiselect("Severity", f["severity"], key="q_rv_sev", placeholder="All severities",
                           format_func=labels.humanize)
    size = int(cache.ui_graph_settings()["review_page_size"])
    items = cache.review_queue(vid, st_, tuple(it), tuple(sev), size, 0)
    st.caption(f"{f['open']} open item(s)" + (f" · showing the first {size}" if len(items) >= size else ""))
    if not items:
        st.caption("Nothing matches these filters.")
        return
    df = pd.DataFrame([{"Severity": labels.humanize(r["severity"]), "Issue": labels.humanize(r["issue_type"]),
                        "Summary": r["summary"], "Page": r["page_number"],
                        "Target": (f"{r['edge_rel_type']} ({labels.humanize(r['edge_tier'])}, "
                                   f"{labels.humanize(r['edge_status'])})" if r["edge_rel_type"]
                                   else labels.humanize(r["target_kind"])),
                        "Raised by": cache.stage_labels().get(r["stage"], r["stage"])} for r in items])
    ev = st.dataframe(df, hide_index=True, on_select="rerun", selection_mode="multi-row", key="q_rv_tbl",
                      height=widgets.table_height(len(df), 420),
                      column_config={"Summary": st.column_config.TextColumn(width="large")})
    sel = [i for i in (ev.selection.rows if ev is not None else []) if i < len(items)]
    if st_ == "open":
        comment = st.text_input("Comment", key="q_rv_comment", placeholder="Why? (optional, stored with the decision)")
        b = st.columns([1, 1, 1, 3])
        for col, action, icon in ((b[0], "confirm", ":material/check:"), (b[1], "reject", ":material/close:"),
                                  (b[2], "dismiss", ":material/do_not_disturb_on:")):
            if col.button(f"{labels.humanize(action)} ({len(sel)})", key=f"q_rv_{action}", icon=icon,
                          disabled=not sel, type="primary" if action == "confirm" else "secondary"):
                done = 0
                for i in sel:
                    try:
                        write.resolve_review_item(items[i]["review_id"], action, comment=comment or None)
                        done += 1
                    except ValueError as e:
                        st.error(str(e))
                cache.clear_all()
                st.toast(f"{labels.humanize(action)}: {done} item(s)", icon=icon)
                st.rerun()
        st.caption("Confirm / reject also set the status of a linked edge (method: human review); dismiss closes "
                   "the question without changing the target.")
    if len(sel) == 1:
        r = items[sel[0]]
        with st.container(border=True):
            widgets.kv({"Summary": r["summary"], "Target": f"{r['target_kind']} {r['target_id']}",
                        "Resolution": (r["resolution"] or {}).get("action") if r["resolution"] else None})
            if r.get("details"):
                with st.expander("Details"):
                    widgets.pretty_json(r["details"])
            c1, c2 = st.columns(2)
            with c1:
                state.open_page_button("Open page", page_number=r["page_number"], key="q_rv_open")
            if r["target_kind"] == "edge" and r.get("edge_src_id") and c2.button(
                    "Explore in Graph", key="q_rv_graph", icon=":material/share:"):
                state.goto("graph", graph_node=(r["edge_src_kind"], r["edge_src_id"]))
            elif r["target_kind"] != "edge" and r["target_kind"] in ("object", "region", "entity", "toc_node", "page") \
                    and c2.button("Explore in Graph", key="q_rv_graph_n", icon=":material/share:"):
                state.goto("graph", graph_node=(r["target_kind"], r["target_id"]))


def render() -> None:
    widgets.section_header("Quality", "Coverage, failed pages and entries that need an engineer's check.")
    vid = widgets.require_version()
    if not vid:
        return
    v = cache.version(vid)
    if not v:
        widgets.empty("Document not found")
        return
    _coverage(vid)
    t0, tr, t1, t2, t3 = st.tabs(["Page coverage", "Review queue", "Failed pages", "TOC verification",
                                  "Validation report"])
    with t0:
        _heatmap(vid)
    with tr:
        _review_queue(vid)
    with t1:
        _stage_failures(vid, v)
        _failed_jobs(vid)
    with t2:
        _toc_issues(vid)
    with t3:
        _validate(v)
