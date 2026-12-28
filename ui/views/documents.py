"""Documents - library, processing status/progress, add + process actions, background runs."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st
from uikit import cache, state, widgets

from eidos.ui_data import jobs, labels


def _stage_rows(v: dict, job_counts: list[dict], running: bool) -> list[dict]:
    ss = v.get("stage_status") or {}
    jc: dict[str, dict[str, int]] = {}
    for r in job_counts:
        jc.setdefault(r["stage"], {})[r["status"]] = int(r["n"])
    rows = []
    for d in cache.stage_defs():
        name = d["name"]
        s = ss.get(name)
        if isinstance(s, dict):
            nfail = len(s.get("failed_pages") or [])
            state_ = ("Done" if not nfail else f"Done · {nfail} page(s) failed") if s.get("ok") else "Failed"
        elif v.get("status") == name:
            state_ = "In progress" if running else "Interrupted"
        else:
            state_ = "Not run"
        counts = s.get("counts", {}) if isinstance(s, dict) else {}
        j = jc.get(name, {})
        rows.append({
            "Step": d["label"], "Does": labels.STAGE_HINT.get(name, ""), "Status": state_,
            "Pages done": j.get("done", 0), "Pages failed": j.get("failed", 0), "Running": j.get("running", 0),
            "Seconds": counts.get("seconds"),
            "Result": ", ".join(f"{k}: {val}" for k, val in counts.items() if k != "seconds")[:160],
            "Message": (s or {}).get("message", "") if isinstance(s, dict) else "",
            "stage": name, "installed": d["installed"],
        })
    return rows


def _library(versions: list[dict]) -> None:
    rows = []
    sl = cache.stage_labels()
    n_stages = len(cache.stage_defs()) or 1
    for v in versions:
        ss = v.get("stage_status") or {}
        done = sum(1 for s in ss.values() if isinstance(s, dict) and s.get("ok"))
        rows.append({"Document": v["title"] or v["filename"], "File": v["filename"], "Version": v["version_label"],
                     "Status": labels.version_status_label(v["status"], sl), "Progress": done / n_stages,
                     "Pages": v["n_pages"], "Page offset": v["page_offset"], "Profile": v.get("profile_key") or "–",
                     "Added": v["created_at"]})
    df = pd.DataFrame(rows)
    ids = [v["version_id"] for v in versions]

    def on_pick():
        sel = st.session_state["doc_library"].selection.rows
        if sel:
            state.set_pending(**{state.VERSION_KEY: ids[sel[0]]})

    st.dataframe(df, hide_index=True, on_select=on_pick, selection_mode="single-row", key="doc_library",
                 column_config={"Progress": st.column_config.ProgressColumn("Progress", min_value=0, max_value=1,
                                                                            format="percent"),
                                "Added": st.column_config.DatetimeColumn("Added", format="YYYY-MM-DD HH:mm")})
    st.caption("Select a row to open that document (or use the picker in the sidebar).")


def _overview(vid: str) -> None:
    v = cache.version(vid)
    if not v:
        widgets.empty("Document not found", "It may have been removed. Click Refresh data.")
        return
    running_jobs = [j for j in jobs.list_jobs(vid, 20) if j["state"] == "running"]
    lab = labels.version_status_label(v["status"], cache.stage_labels())
    c1, c2 = st.columns([3, 1], vertical_alignment="center")
    with c1:
        st.markdown(f"<div class='eidos-title'>{widgets.esc(v['title'] or v['filename'])}</div>"
                    f"<div class='eidos-muted'>{widgets.esc(v['filename'])} · {widgets.esc(v['version_label'])}"
                    f"{' · rev ' + widgets.esc(v['revision']) if v['revision'] else ''} · "
                    f"profile {widgets.esc(v.get('profile_key') or '–')}</div>", unsafe_allow_html=True)
    with c2:
        st.badge(lab + (" · running" if running_jobs else ""), color=labels.status_color(lab))

    if v["status"] == "failed":
        failed = [(k, s) for k, s in (v.get("stage_status") or {}).items() if isinstance(s, dict) and not s.get("ok")]
        msg = failed[-1][1].get("message", "") if failed else ""
        step = cache.stage_labels().get(failed[-1][0], failed[-1][0]) if failed else "a step"
        st.error(f"**Processing stopped at “{step}”.** {labels.failure_hint(msg)}", icon=":material/error:")
        if msg:
            with st.expander("Technical message"):
                st.code(msg, wrap_lines=True)
    elif v["status"] == "needs_review":
        st.warning("Processing finished, but some pages could not be processed. Review them in Quality.",
                   icon=":material/rule:")

    counts = cache.version_counts(vid)
    cols = st.columns(8)
    for col, (k, label) in zip(cols, [("pages", "Pages"), ("toc_documents", "TOC documents"),
                                      ("toc_sections", "Sections"), ("objects", "Information items"),
                                      ("tables", "Tables"), ("entities", "Entities"),
                                      ("relationships", "Relations"), ("references", "References")], strict=True):
        col.metric(label, f"{counts[k]:,}")

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.markdown("**Processing steps**")
        rows = _stage_rows(v, cache.job_counts(vid), bool(running_jobs))
        df = pd.DataFrame(rows)
        st.dataframe(df[["Step", "Status", "Does", "Pages done", "Pages failed", "Running", "Seconds", "Result"]],
                     hide_index=True, height=min(500, 38 + 35 * len(df)),
                     column_config={"Status": st.column_config.TextColumn(width="medium"),
                                    "Pages done": st.column_config.NumberColumn("Done", width="small"),
                                    "Pages failed": st.column_config.NumberColumn("Failed", width="small"),
                                    "Running": st.column_config.NumberColumn(width="small"),
                                    "Seconds": st.column_config.NumberColumn("s", width="small")})
        not_installed = [r["Step"] + f" ({r['stage']})" for r in rows if not r["installed"]]
        if not_installed:
            st.caption("Not installed yet: " + ", ".join(not_installed))
    with right:
        st.markdown("**Page types**")
        fam = cache.page_family_counts(vid)
        if fam:
            fdf = pd.DataFrame(fam).rename(columns={"page_family": "Page type", "pages": "Pages"})
            fdf["Page type"] = fdf["Page type"].map(lambda k: cache.term("page_family", k))
            st.bar_chart(fdf, x="Page type", y="Pages", horizontal=True, height=260, color="#3cc9b5")
        else:
            st.caption("Page types appear after the pages are prepared.")
    _thumb_strip(vid, counts["pages"])


def _thumb_strip(vid: str, n_pages: int) -> None:
    if not n_pages:
        return
    st.markdown("**Pages**")
    per = 8
    c1, _ = st.columns([1, 4])
    start = c1.number_input("From page", min_value=1, max_value=max(1, n_pages), value=1, step=per,
                            key="thumb_start", label_visibility="collapsed")
    thumbs = cache.thumbnails(vid, int(start), per)
    cols = st.columns(per)
    for col, t in zip(cols, thumbs, strict=False):
        with col:
            im = cache.image(t["thumb_uri"] or t["image_uri"], 360)
            if im is not None:
                st.image(im, width="stretch")
            else:
                st.caption("no image yet")
            cap = f"p. {t['page_number']}" + (f" · pack {t['pack_page_number']}" if t["pack_page_number"] else "")
            st.caption(cap + (f"  \n{cache.term("page_family", t['page_family'])}" if t["page_family"] else ""))
            state.open_page_button("Open", page_number=t["page_number"], key=f"thumb_open_{t['page_id']}")


def _ingest_available() -> bool:
    try:
        import eidos.ingest as ing

        return hasattr(ing, "register_document")
    except Exception:  # noqa: BLE001
        return False


def _add_form() -> None:
    avail = _ingest_available()
    with st.form("add_doc", border=False):
        path = st.text_input("PDF path on the server", placeholder="/data/packs/tender_pack.pdf")
        c1, c2, c3 = st.columns(3)
        offset = c1.number_input("Page offset", min_value=0, value=0,
                                 help="If this file is a slice of a bigger pack: pack page = offset + page in file")
        profs = [p["profile_key"] for p in cache.active_profiles()] or ["generic"]
        profile = c2.selectbox("Processing profile", profs, index=profs.index("generic") if "generic" in profs else 0)
        title = c3.text_input("Title (optional)")
        sub = st.form_submit_button("Add document", type="primary", disabled=not avail, icon=":material/add:")
    if not avail:
        st.caption("Adding documents is not available yet (the ingest module is still being built).")
    if sub:
        p = Path(path.strip()).expanduser()
        if not path.strip() or not p.is_file():
            st.error("File not found on the server. Enter the full path to a PDF file.")
        elif p.suffix.lower() != ".pdf":
            st.error("Only PDF files are supported.")
        else:
            meta = jobs.launch(jobs.register_args(str(p), int(offset), profile, title or None),
                               label=f"register_{p.stem}")
            st.success(f"Registering in the background - see Background runs. ({meta['command']})")


def _process_form(vid: str) -> None:
    defs = cache.stage_defs()
    installed = [d["name"] for d in defs if d["installed"]]
    lab = {d["name"]: f"{d['order']:>3} · {d['name']} — {d['label']}" + ("" if d["installed"] else " (not installed)")
           for d in defs}
    with st.form("process", border=False):
        stages = st.multiselect("Steps to run", [d["name"] for d in defs], default=installed,
                                format_func=lambda n: lab[n],
                                help="Steps run in order. Leave all selected for a full run.")
        c1, c2, c3 = st.columns([2, 1, 1])
        pages = c1.text_input("Pages (in this file)", placeholder="all pages, or e.g. 1-200,350",
                              help="Page numbers inside this file, e.g. 1-200 or 1-50,75")
        workers = c2.number_input("Workers", min_value=1, max_value=32, value=4)
        force = c3.checkbox("Redo finished pages", help="Re-run steps even for pages that are already done")
        sub = st.form_submit_button("Process", type="primary", icon=":material/play_arrow:",
                                    disabled=not installed)
    if not installed:
        st.caption("No processing steps are installed yet.")
    if sub:
        if not stages:
            st.error("Select at least one step.")
            return
        missing = [s for s in stages if s not in installed]
        if missing:
            st.error(f"These steps are not installed yet: {', '.join(missing)}")
            return
        try:
            all_selected = set(stages) == set(installed)
            args = jobs.process_args(vid, None if all_selected else stages, pages, force, int(workers))
        except ValueError as e:
            st.error(str(e))
            return
        meta = jobs.launch(args, label=f"process_{vid[:8]}", version_id=vid)
        st.session_state["bg_selected"] = meta["meta"]
        st.success(f"Started in the background: `{meta['command']}`")


def _runs_panel(vid: str | None) -> None:
    running = jobs.any_running(vid)

    @st.fragment(run_every=3 if running else None)
    def panel():
        runs = jobs.list_jobs(vid, 12)
        if not runs:
            st.caption("No background runs yet.")
            return
        was = st.session_state.setdefault("bg_running", set())
        now = {r["meta"] for r in runs if r["state"] == "running"}
        if was - now:  # something finished -> refresh data on the whole page
            st.session_state["bg_running"] = now
            cache.clear_all()
            st.rerun(scope="app")
        st.session_state["bg_running"] = now
        if running and not now:
            st.rerun(scope="app")  # stop auto-refresh
        icon = {"running": "⏳", "finished": "✓", "failed": "✗", "stopped": "■"}
        opts = [r["meta"] for r in runs]
        by = {r["meta"]: r for r in runs}
        if st.session_state.get("bg_selected") not in opts:
            st.session_state["bg_selected"] = opts[0]
        c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
        sel = c1.selectbox("Run", opts, key="bg_selected",
                           format_func=lambda m: f"{icon.get(by[m]['state'], '?')} {by[m]['state']} · "
                                                 f"{by[m]['started_at']} · {by[m]['command'][:90]}")
        r = by[sel]
        if r["state"] == "running" and c2.button("Stop", icon=":material/stop:", key="bg_stop"):
            jobs.stop(r)
            st.rerun()
        st.code(jobs.tail(r["log"], 60) or "(no output yet)", language="log", height=320, wrap_lines=True)
        st.caption(f"Log file: {r['log']}" + (" · refreshing every 3 s" if r["state"] == "running" else ""))

    panel()


def render() -> None:
    widgets.section_header("Documents", "Tender packs and drawing sets: processing status and what was found.")
    ok, err = cache.db_ok()
    if not ok:
        st.error(f"Cannot reach the database. Start it with `docker compose up -d postgres`, then "
                 f"`uv run eidos db-init` and `uv run eidos seed`.  \n{err}")
        return
    versions = cache.list_versions()
    if versions:
        _library(versions)
    else:
        widgets.empty("No documents yet", "Add a PDF below, then process it.")
    vid = state.current_version()
    t1, t2, t3, t4 = st.tabs(["Overview", "Process", "Add document", "Background runs"])
    with t1:
        if vid:
            _overview(vid)
        else:
            st.caption("Select a document.")
    with t2:
        if vid:
            _process_form(vid)
        else:
            st.caption("Add and select a document first.")
    with t3:
        _add_form()
    with t4:
        _runs_panel(None)
