"""Small shared widgets: sidebar document picker, badges, key/value blocks, empty states, CSS."""

from __future__ import annotations

import json
from typing import Any

import streamlit as st

from eidos.ui_data import labels
from uikit import cache, state

CSS = """
<style>
  .block-container {padding-top: 4.2rem; padding-bottom: 2rem; max-width: 100%;}
  [data-testid="stSidebar"] {min-width: 270px; max-width: 320px;}
  [data-testid="stMetricValue"] {font-size: 1.45rem;}
  .eidos-muted {color: var(--eidos-muted, #8b949e); font-size: 0.86rem;}
  .eidos-kv {display: grid; grid-template-columns: max-content 1fr; gap: 2px 14px; font-size: 0.9rem;}
  .eidos-kv .k {color: #8b949e;}
  .eidos-title {font-size: 1.05rem; font-weight: 600; margin: 0 0 2px 0;}
  .eidos-docno {font-family: ui-monospace, SFMono-Regular, Menlo, monospace; color: #3cc9b5;}
  .eidos-chip {display:inline-block; padding:1px 8px; margin:1px 4px 1px 0; border-radius:10px;
               background:#1f2730; color:#c9d1d9; font-size:0.78rem;}
  .eidos-swatch {display:inline-block; width:10px; height:10px; border-radius:2px; margin-right:5px;}
</style>
"""


def inject_css() -> None:
    st.html(CSS)


def esc(s: Any) -> str:
    import html

    return html.escape("" if s is None else str(s))


def sidebar() -> str | None:
    """Document picker (+ refresh). Sets st.session_state['version_id']."""
    with st.sidebar:
        st.markdown("### Eidos")
        st.caption("Engineering document intelligence")
        ok, err = cache.db_ok()
        if not ok:
            st.error("Database not reachable.")
            st.caption(err)
            st.session_state["version_id"] = None
            return None
        versions = cache.list_versions()
        state.apply_pending(state.VERSION_KEY)
        if not versions:
            st.info("No documents yet. Add one on the Documents page.")
            st.session_state["version_id"] = None
        else:
            ids = [v["version_id"] for v in versions]
            by_id = {v["version_id"]: v for v in versions}
            if st.session_state.get(state.VERSION_KEY) not in ids:
                st.session_state[state.VERSION_KEY] = ids[0]

            def fmt(i):
                v = by_id[i]
                name = v["title"] or v["filename"]
                return f"{name} · {v['version_label']}"

            vid = st.selectbox("Document", ids, format_func=fmt, key=state.VERSION_KEY)
            st.session_state["version_id"] = vid
            v = by_id[vid]
            lab = labels.version_status_label(v["status"], cache.stage_labels())
            st.badge(lab, color=labels.status_color(lab))
            st.caption(f"{v['n_pages'] or 0} pages · page offset {v['page_offset'] or 0}")
        if st.button("Refresh data", icon=":material/refresh:", width="stretch",
                     help="Reload everything from the database"):
            cache.clear_all()
            st.rerun()
    return st.session_state.get("version_id")


def require_version() -> str | None:
    vid = state.current_version()
    if not vid:
        empty("No document selected", "Add a document on the Documents page, then pick it in the sidebar.")
    return vid


def empty(title: str, hint: str = "") -> None:
    st.info(f"**{title}**" + (f"  \n{hint}" if hint else ""), icon=":material/inbox:")


def kv(rows: dict[str, Any]) -> None:
    items = "".join(f"<div class='k'>{esc(k)}</div><div>{v if isinstance(v, _Raw) else esc(v)}</div>"
                    for k, v in rows.items() if v not in (None, "", [], {}))
    if items:
        st.html(f"<div class='eidos-kv'>{items}</div>")


class _Raw(str):
    """Marks pre-escaped HTML for kv()."""


def raw(s: str) -> _Raw:
    return _Raw(s)


def chips(values: list[Any]) -> str:
    return "".join(f"<span class='eidos-chip'>{esc(v)}</span>" for v in values if v not in (None, ""))


def verification(status: str | None, in_file: bool | None = True) -> None:
    text, color = labels.verification_badge(status, in_file)
    st.badge(text, color=color)


def page_range(a, b) -> str:
    if a is None:
        return "–"
    return f"{a}" if b in (None, a) else f"{a}–{b}"


def pretty_json(obj: Any, expanded: bool | int = 2) -> None:
    if obj in (None, {}, []):
        st.caption("–")
        return
    try:
        st.json(json.loads(json.dumps(obj, default=str)), expanded=expanded)
    except (TypeError, ValueError):
        st.code(str(obj))


def table_height(n_rows: int, max_h: int = 640) -> int:
    """Fit-to-content dataframe height (no empty filler rows), capped."""
    return int(min(max_h, 38 + 35 * max(1, n_rows)))


def section_header(title: str, caption: str | None = None) -> None:
    st.subheader(title, anchor=False)
    if caption:
        st.caption(caption)
