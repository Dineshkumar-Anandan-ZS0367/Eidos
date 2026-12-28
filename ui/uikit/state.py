"""Session state + cross-page navigation.

Widget-bound keys cannot be set after their widget is drawn, so jumps are written to *pending* keys that the
target view applies before it draws its widgets.
"""

from __future__ import annotations

import streamlit as st

PAGES: dict[str, object] = {}  # name -> st.Page, filled by app.py on every run

VERSION_KEY = "version_pick"  # sidebar selectbox
PAGE_KEY = "ws_page_in"  # workspace page number input
OBJ_KEY = "ws_selected_object"
ENTITY_KEY = "kn_entity"


def register_pages(pages: dict[str, object]) -> None:
    PAGES.clear()
    PAGES.update(pages)


def current_version() -> str | None:
    return st.session_state.get("version_id")


def set_pending(**kw) -> None:
    st.session_state.setdefault("_pending", {}).update(kw)


def apply_pending(*keys: str) -> dict:
    """Pop pending values for these keys and write them to session_state (call before drawing widgets)."""
    pend = st.session_state.get("_pending", {})
    out = {}
    for k in keys:
        if k in pend:
            out[k] = st.session_state[k] = pend.pop(k)
    return out


HIGHLIGHT_KEY = "ws_highlight"  # {page_number, bbox, label}: an evidence box the workspace draws highlighted
GRAPH_NODE_KEY = "gr_node"  # (kind, id) centre of the Graph tab


def goto(page: str, *, version_id: str | None = None, page_number: int | None = None,
         object_id: str | None = None, entity_id: str | None = None, highlight: dict | None = None,
         graph_node: tuple | None = None) -> None:
    """Jump to another view with context (version, page, selection, highlighted evidence bbox, graph node)."""
    if highlight is not None:
        st.session_state[HIGHLIGHT_KEY] = {**highlight, "page_number": page_number}
    if graph_node is not None:
        st.session_state[GRAPH_NODE_KEY] = tuple(graph_node)
    if version_id:
        set_pending(**{VERSION_KEY: version_id})
        st.session_state["version_id"] = version_id
    if page_number is not None:
        set_pending(**{PAGE_KEY: int(page_number)})
    if object_id is not None:
        st.session_state[OBJ_KEY] = object_id
    if entity_id is not None:
        st.session_state[ENTITY_KEY] = entity_id
    target = PAGES.get(page)
    if target is not None:
        st.switch_page(target)
    else:  # not running under app.py navigation (e.g. a single view in a test)
        st.rerun()


def open_page_button(label: str, *, page_number: int | None, version_id: str | None = None,
                     object_id: str | None = None, key: str, help: str | None = None,
                     disabled: bool = False, type: str = "secondary", width: str = "content") -> None:
    """Button that opens the Page Workspace at a page (evidence is always one click away)."""
    if st.button(label, key=key, help=help, disabled=disabled or page_number is None, type=type,
                 icon=":material/open_in_new:", width=width):
        goto("workspace", version_id=version_id or current_version(), page_number=page_number, object_id=object_id)
