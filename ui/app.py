"""Eidos - Streamlit workspace to run the pipeline and inspect what it produced.

    uv run streamlit run ui/app.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

UI_DIR = Path(__file__).resolve().parent
if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

from uikit import state, widgets
from views import admin, ask, documents, graph, knowledge, quality, toc, workspace

st.set_page_config(page_title="Eidos", page_icon=":material/architecture:", layout="wide",
                   initial_sidebar_state="expanded")
widgets.inject_css()

pages = {
    "documents": st.Page(documents.render, title="Documents", icon=":material/folder_open:", default=True),
    "toc": st.Page(toc.render, title="TOC Explorer", icon=":material/account_tree:", url_path="toc"),
    "workspace": st.Page(workspace.render, title="Page Workspace", icon=":material/draw:", url_path="workspace"),
    "ask": st.Page(ask.render, title="Ask", icon=":material/search:", url_path="ask"),
    "knowledge": st.Page(knowledge.render, title="Knowledge", icon=":material/hub:", url_path="knowledge"),
    "graph": st.Page(graph.render, title="Knowledge graph", icon=":material/share:", url_path="graph"),
    "quality": st.Page(quality.render, title="Quality", icon=":material/fact_check:", url_path="quality"),
    "admin": st.Page(admin.render, title="Admin", icon=":material/admin_panel_settings:", url_path="admin"),
}
state.register_pages(pages)
nav = st.navigation({"Explore": [pages[k] for k in ("documents", "toc", "workspace", "ask", "knowledge", "graph")],
                     "Operate": [pages["quality"], pages["admin"]]}, position="top")
widgets.sidebar()
nav.run()
