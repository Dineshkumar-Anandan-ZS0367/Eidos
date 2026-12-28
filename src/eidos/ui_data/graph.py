"""Local entity neighbourhood (never the whole graph) -> Graphviz DOT for st.graphviz_chart."""

from __future__ import annotations

from eidos.ui_data import read
from eidos.ui_data.overlay import color_for, hex_color


def neighbourhood(entity_id: str, depth: int = 1, rel_types: list[str] | None = None,
                  max_nodes: int = 60) -> dict:
    """Breadth-first expansion over relationships, bounded by depth and node count."""
    center = read.entity(entity_id)
    if not center:
        return {"nodes": {}, "edges": [], "truncated": False, "center": entity_id}
    nodes: dict[str, dict] = {entity_id: {"id": entity_id, "name": center["canonical_name"],
                                          "type": center["entity_type"], "depth": 0}}
    edges: dict[str, dict] = {}
    frontier = [entity_id]
    truncated = False
    for level in range(1, max(1, depth) + 1):
        rels = read.relationships_for_entities(frontier, rel_types)
        nxt: list[str] = []
        for r in rels:
            edges.setdefault(r["relationship_id"], r)
            for nid, name, typ in ((r["source_entity_id"], r["source_name"], r["source_type"]),
                                   (r["target_entity_id"], r["target_name"], r["target_type"])):
                if nid in nodes:
                    continue
                if len(nodes) >= max_nodes:
                    truncated = True
                    continue
                nodes[nid] = {"id": nid, "name": name, "type": typ, "depth": level}
                nxt.append(nid)
        frontier = nxt
        if not frontier:
            break
    kept = [e for e in edges.values() if e["source_entity_id"] in nodes and e["target_entity_id"] in nodes]
    return {"nodes": nodes, "edges": kept, "truncated": truncated, "center": entity_id}


def _esc(s) -> str:
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _q(s) -> str:
    return '"' + _esc(s) + '"'


def _label(*lines) -> str:
    """Multi-line DOT label: each part escaped, joined with DOT's \\n line break."""
    return '"' + "\\n".join(_esc(x) for x in lines) + '"'


def to_dot(nb: dict, dark: bool = True) -> str:
    fg, bg, edge = ("#e6e9ec", "transparent", "#8b949e") if dark else ("#1f2328", "white", "#57606a")
    lines = [
        "digraph G {",
        f'  graph [rankdir=LR, bgcolor="{bg}", fontcolor="{fg}", fontname="Helvetica", pad=0.3, nodesep=0.35];',
        (f'  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=11, fontcolor="{fg}", '
         f'color="{edge}", fillcolor="#1c2228"];'),
        f'  edge [fontname="Helvetica", fontsize=9, color="{edge}", fontcolor="{fg}", arrowsize=0.7];',
    ]
    for n in nb["nodes"].values():
        col = hex_color(color_for(n["type"]))
        label = _label(n["name"], f"({n['type']})")
        extra = ', penwidth=2.5, color="#3cc9b5"' if n["id"] == nb.get("center") else f', color="{col}"'
        lines.append(f"  {_q(n['id'])} [label={label}{extra}];")
    for e in nb["edges"]:
        style = ", style=dashed" if e.get("verification_status") in ("unverified", None) else ""
        if e.get("verification_status") == "rejected":
            style = ', style=dotted, color="#a04040"'
        lines.append(f"  {_q(e['source_entity_id'])} -> {_q(e['target_entity_id'])} "
                     f"[label={_q(e['relationship_type'])}{style}];")
    lines.append("}")
    return "\n".join(lines)
