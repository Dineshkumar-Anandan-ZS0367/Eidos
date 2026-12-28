"""kg_canvas - a small Streamlit component around Cytoscape.js (vendored, MIT; see frontend/cytoscape.LICENSE).

Incremental by design: the browser keeps the graph between reruns and only applies the difference, so expanding
a node places its new neighbours around it (and fits the view to them) instead of re-laying out everything.

    ev = kg_canvas(elements, styles=..., focus=<id just expanded>, selected=<id>, key=...)
    ev -> {"action": "select" | "expand" | "remove" | "edge", "id": ..., "ts": ...} or None

elements = {"nodes": [{"data": {id, group, name, full, detail, page}}],
            "edges": [{"data": {id, source, target, name, tier}}]}
styles   = {"groups": {group: {color, shape, size}}, "tiers": {tier: {color, line}}}
"""

from __future__ import annotations

from pathlib import Path

import streamlit.components.v1 as components

_FRONTEND = Path(__file__).resolve().parent / "frontend"
_component = components.declare_component("kg_canvas", path=str(_FRONTEND))


def kg_canvas(elements: dict, *, styles: dict, focus: str | None = None, selected: str | None = None,
              show_labels: bool = True, relayout: int = 0, fit: int = 0, height: int = 640,
              key: str | None = None):
    return _component(elements=elements, styles=styles, focus=focus, selected=selected, show_labels=show_labels,
                      relayout=relayout, fit=fit, height=height, key=key, default=None)
