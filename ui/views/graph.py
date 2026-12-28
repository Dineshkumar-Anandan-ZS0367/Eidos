"""Knowledge graph explorer - a click-to-expand canvas over the organised document graph.

Nothing is loaded up front. Start from the TOC backbone (pack -> sections) or search for a tag / document number /
view label; then
  - click a node            -> its details, location on the page and relationship counts (right panel)
  - double-click / expand   -> loads that node's main relationships, a page of N per relationship
  - "+N more" node          -> loads the next page of that relationship group
  - "Show" in the panel     -> loads one specific relationship group (e.g. all items in a view)
  - click an edge           -> its evidence (page crop, matched text, rule) and tier / status
  - right-click / Delete    -> takes a node off the canvas
Edge colours: grey = read from the document (EXTRACTED), amber = inferred candidate, red = ambiguous (review).
"""

from __future__ import annotations

import streamlit as st
from kgcanvas import kg_canvas
from uikit import cache, state, widgets

from eidos.ui_data import kg, labels

NODE = state.GRAPH_NODE_KEY
CANVAS = "kg_canvas"
STYLE = {  # display group -> (colour, cytoscape shape, size)
    "Pack": ("#7c3aed", "star", 40), "Section": ("#6366f1", "round-rectangle", 32),
    "Document": ("#2563eb", "round-rectangle", 30), "Subsection": ("#0ea5e9", "round-rectangle", 24),
    "Page": ("#14b8a6", "rectangle", 24), "Sheet": ("#0d9488", "round-pentagon", 30),
    "View": ("#22c55e", "round-hexagon", 30), "Region": ("#65a30d", "round-diamond", 22),
    "Title block": ("#eab308", "round-tag", 24), "Table": ("#f97316", "round-rectangle", 24),
    "Item": ("#64748b", "ellipse", 20), "Residual": ("#ef4444", "round-triangle", 20),
    "Entity": ("#db2777", "diamond", 26), "Version": ("#475569", "octagon", 28), "More": ("#1f2937", "ellipse", 30),
}
TIER_STYLE = {"EXTRACTED": ("#94a3b8", "solid"), "INFERRED": ("#f59e0b", "dashed"),
              "AMBIGUOUS": ("#ef4444", "dotted"), "MORE": ("#64748b", "dashed")}
KIND_LABEL = {"entity": "Tag / entity", "toc_node": "Document / section", "region": "Drawing view / region",
              "object": "Information item", "page": "Page", "table": "Table", "table_group": "Table group",
              "row": "Table row", "document_version": "Document version", "more": "More"}


# ---------------------------------------------------------------------------------------------- canvas state
def _canvas(vid: str) -> dict:
    allc = st.session_state.setdefault(CANVAS, {})
    c = allc.get(vid)
    if c is None:
        c = allc[vid] = {"nodes": {}, "edges": {}, "shown": {}, "selected": None, "last_ts": None, "rev": 0,
                         "expanded": set(), "focus": None, "relayout": 0}
    return c


def _reset(vid: str) -> None:
    c = _canvas(vid)
    rev = c["rev"] + 1
    st.session_state[CANVAS][vid] = {"nodes": {}, "edges": {}, "shown": {}, "selected": None, "last_ts": None,
                                     "rev": rev, "expanded": set(), "focus": None, "relayout": 0}


def _merge(c: dict, res: dict, parent: str | None = None) -> int:
    added = 0
    for n in res["nodes"]:
        if n["id"] not in c["nodes"]:
            c["nodes"][n["id"]] = n
            added += 1
    for e in res["edges"]:
        c["edges"][e["id"]] = e
    for m in res.get("more") or []:
        if parent:
            stub = kg.more_stub(parent, m)
            c["nodes"][stub["node"]["id"]] = stub["node"]
            c["edges"][stub["edge"]["id"]] = stub["edge"]
    return added


def _drop_stubs(c: dict, parent: str, rel: str | None = None, d: str | None = None) -> None:
    for sid in [i for i, n in c["nodes"].items() if n["kind"] == kg.MORE and n.get("parent") == parent
                and (rel is None or (n.get("rel_type") == rel and n.get("dir") == d))]:
        _remove(c, [sid])


def _remove(c: dict, ids: list[str]) -> None:
    gone = set(ids)
    for i in gone:
        c["nodes"].pop(i, None)
    c["edges"] = {k: e for k, e in c["edges"].items() if e["source"] not in gone and e["target"] not in gone}
    if c["selected"] and c["selected"][1] in gone:
        c["selected"] = None


def _limit() -> int:
    return int(st.session_state.get("kg_limit", kg.DEFAULT_LIMIT))


def _families() -> tuple:
    return tuple(st.session_state.get("kg_fam") or ())


def _expand_node(vid: str, c: dict, nid: str) -> int:
    """Double-click / expand action: the node's primary relationship groups, first page of each."""
    n = c["nodes"].get(nid)
    if n is None:
        return 0
    if n["kind"] == kg.MORE:
        return _load_more(vid, c, nid)
    groups = cache.kg_primary_groups(vid, n["kind"], nid, _families())
    pending = [g for g in groups if f"{g[0]}|{g[1]}" not in c["shown"].get(nid, {})]
    if not pending:
        return 0
    res = cache.kg_expand(vid, nid, tuple(pending), _limit())
    c["focus"] = nid
    for rel, d in pending:
        c["shown"].setdefault(nid, {})[f"{rel}|{d}"] = _limit()
    c["expanded"].add(nid)
    return _merge(c, res, parent=nid)


def _load_group(vid: str, c: dict, nid: str, rel: str, d: str) -> int:
    key = f"{rel}|{d}"
    done = c["shown"].setdefault(nid, {}).get(key, 0)
    res = cache.kg_expand(vid, nid, ((rel, d),), _limit(), ((key, done),) if done else ())
    c["shown"][nid][key] = done + _limit()
    c["focus"] = nid
    _drop_stubs(c, nid, rel, d)
    return _merge(c, res, parent=nid)


def _load_more(vid: str, c: dict, stub_id: str) -> int:
    s = kg.parse_stub(stub_id)
    if not s:
        return 0
    _remove(c, [stub_id])
    key = f"{s['rel_type']}|{s['dir']}"
    res = cache.kg_expand(vid, s["parent"], ((s["rel_type"], s["dir"]),), _limit(), ((key, s["offset"]),))
    c["shown"].setdefault(s["parent"], {})[key] = s["offset"] + _limit()
    c["focus"] = s["parent"]
    return _merge(c, res, parent=s["parent"])


def _add_node(vid: str, c: dict, kind: str, nid: str, *, expand: bool = True) -> None:
    nid = str(nid)
    if nid not in c["nodes"]:
        lab = cache.kg_label(nid, kind)
        if lab is None:
            return
        c["nodes"][nid] = lab
    c["selected"] = ("node", nid)
    if expand:
        _expand_node(vid, c, nid)


# ---------------------------------------------------------------------------------------------- toolbar
def _toolbar(vid: str, c: dict) -> None:
    t = st.columns([3.2, 1.2, 1.2, 1.1], vertical_alignment="bottom")
    q = t[0].text_input("Find a starting node", key="kg_q",
                        placeholder="Tag (P-101A), document number, view label (SECTION A-A), title…")
    if t[1].button("Start from TOC", icon=":material/account_tree:", width="stretch",
                   help="Pack and its top-level sections"):
        res = cache.kg_start(vid)
        if res["nodes"]:
            root = res["nodes"][0]["id"]
            _merge(c, res, parent=root)
            c["shown"].setdefault(root, {})["CHILD_SECTION_OF|in"] = 40
            c["expanded"].add(root)
            c["selected"] = ("node", root)
        st.rerun()
    if t[2].button("Clear canvas", icon=":material/restart_alt:", width="stretch"):
        _reset(vid)
        st.rerun()
    with t[3].popover("Options", icon=":material/tune:", width="stretch"):
        st.number_input("Nodes per relationship", 3, 60, kg.DEFAULT_LIMIT, 1, key="kg_limit",
                        help="How many neighbours one click loads per relationship; the rest become a “+N more” node")
        st.multiselect("Relationship families", sorted(cache.edge_families()), key="kg_fam",
                       placeholder="All families", format_func=labels.humanize,
                       help="Limit what double-click loads (hierarchy, content, drawing, semantics, crosslink …)")
        st.toggle("Names on every link", value=False, key="kg_edge_labels",
                  help="Off: only the selected node's links are named")
        st.toggle("Hide duplicate and shortcut links", value=True, key="kg_tidy",
                  help="One link per node pair, and no view → page link when view → sheet → page is shown")
    if q and q.strip():
        hits = cache.search_nodes(vid, q)
        if not hits:
            st.caption("Nothing matches. Try part of a tag, a document number or a view label.")
            return
        keys = [f"{h['kind']}|{h['id']}" for h in hits]
        lab = {f"{h['kind']}|{h['id']}": f"{h['label']}  ·  {KIND_LABEL.get(h['kind'], h['kind'])}"
                                         f"{' · ' + str(h['detail']) if h['detail'] else ''}"
                                         f"{' · p.' + str(h['page_number']) if h['page_number'] else ''}"
               for h in hits}
        s1, s2 = st.columns([4.4, 1.2], vertical_alignment="bottom")
        pick = s1.selectbox("Matches", keys, format_func=lambda k: lab.get(k, k), key="kg_pick")
        if s2.button("Add to canvas", icon=":material/add_circle:", width="stretch", type="primary") and pick:
            kind, nid = pick.split("|", 1)
            _add_node(vid, c, kind, nid)
            st.rerun()


# ---------------------------------------------------------------------------------------------- canvas
def _styles() -> dict:
    return {"groups": {g: {"color": col, "shape": shape, "size": size} for g, (col, shape, size) in STYLE.items()},
            "tiers": {t: {"color": col, "line": line} for t, (col, line) in TIER_STYLE.items()}}


def _handle(vid: str, c: dict, ev) -> bool:
    """Apply a canvas event once (a component repeats its last value on every rerun). True = canvas changed."""
    if not ev or not isinstance(ev, dict) or ev.get("ts") in (None, c["last_ts"]):
        return False
    c["last_ts"] = ev["ts"]
    act, nid = ev.get("action"), ev.get("id")
    if act == "expand":
        _expand_node(vid, c, nid)
        c["selected"] = ("node", nid) if nid in c["nodes"] else c["selected"]
        return True
    if act == "remove":
        _remove(c, [nid])
        return True
    if act == "select":
        if nid in c["nodes"] and c["nodes"][nid]["kind"] == kg.MORE:
            _load_more(vid, c, nid)
            return True
        c["selected"] = ("node", nid)
        return False
    if act == "edge":
        c["selected"] = ("edge", nid)
    return False


def _draw(vid: str, c: dict) -> None:
    if not c["nodes"]:
        widgets.empty("Empty canvas", "Press “Start from TOC” to begin at the pack, or search a tag, document number "
                                      "or drawing view and add it. Then click nodes to explore their relationships.")
        return
    sel = c["selected"][1] if c.get("selected") else None
    ev = kg_canvas(kg.to_elements(c["nodes"], c["edges"], tidy=st.session_state.get("kg_tidy", True)),
                   styles=_styles(), focus=c.get("focus"), selected=sel,
                   show_labels=st.session_state.get("kg_edge_labels", False), relayout=c.get("relayout", 0),
                   height=660, key=f"kg_{vid}_{c['rev']}")
    if _handle(vid, c, ev):
        st.rerun()
    n_real = sum(1 for n in c["nodes"].values() if n["kind"] != kg.MORE)
    st.caption(f"{n_real} nodes · {len(c['edges'])} links loaded · solid grey = read from the document · "
               "dashed amber = inferred · dotted red = ambiguous (needs review) · dashed circle = load more")
    legend = " ".join(f"<span style='display:inline-block;padding:1px 8px;margin:2px;border-radius:9px;"
                      f"background:{col};color:white;font-size:0.75rem'>{g}</span>"
                      for g, (col, _, _) in STYLE.items() if g not in ("Version", "More"))
    st.html(f"<div>{legend}</div>")


# ---------------------------------------------------------------------------------------------- detail panel
def _node_panel(vid: str, c: dict, nid: str) -> None:
    n = c["nodes"].get(nid)
    if n is None:
        st.caption("Select a node on the canvas.")
        return
    if n["kind"] == kg.MORE:
        st.markdown(f"**{widgets.esc(n['full_name'])}**")
        if st.button("Load next page", key="kg_more_btn", icon=":material/expand_more:"):
            _load_more(vid, c, nid)
            st.rerun()
        return
    card = cache.kg_card(vid, n["kind"], nid)
    col = STYLE.get(card.get("group"), ("#64748b", "", 0))[0]
    st.html(f"<div style='border-left:4px solid {col};padding-left:8px'><div class='eidos-title'>"
            f"{widgets.esc(card.get('full_name') or card.get('name'))}</div><span class='eidos-muted'>"
            f"{widgets.esc(card.get('group'))} · {widgets.esc(KIND_LABEL.get(n['kind'], n['kind']))}"
            f"{' · page ' + str(card['page_number']) if card.get('page_number') else ''}</span></div>")
    b = st.columns(2)
    if nid not in c["expanded"] and b[0].button("Expand", key="kg_exp_btn", icon=":material/hub:", width="stretch"):
        _expand_node(vid, c, nid)
        st.rerun()
    if card.get("page_number") is not None and b[1].button("Open page", key="kg_open_btn",
                                                           icon=":material/open_in_new:", width="stretch"):
        state.goto("workspace", version_id=vid, page_number=card["page_number"],
                   object_id=nid if n["kind"] in ("object", "region") else None,
                   highlight={"bbox": card.get("bbox"), "label": card.get("name")} if card.get("bbox") else None)
    im = None
    if card.get("bbox") and card.get("image_uri"):
        im = cache.crop(card["image_uri"], tuple(sorted(card["bbox"].items())))
    elif n["kind"] == "page" and card.get("image_uri"):
        im = cache.image(card["image_uri"], 700)
    if im is not None:
        st.image(im, width="stretch")
    fields = dict(card.get("fields") or {})
    fields.pop("image_uri", None)
    widgets.kv({labels.humanize(k): (v if not isinstance(v, (dict, list)) else str(v)[:300]) for k, v in fields.items()})
    if card.get("text"):
        with st.expander("Text", expanded=len(card["text"]) < 400):
            st.text(card["text"][:3000])
    rels = card.get("relations") or []
    if rels:
        st.markdown("**Relationships**")
        shown = c["shown"].get(nid, {})
        for i, r in enumerate(rels):
            key = f"{r['rel_type']}|{r['dir']}"
            arrow = "→" if r["dir"] == "out" else "←"
            loaded = min(shown.get(key, 0), r["total"])
            rc = st.columns([3.4, 1.3], vertical_alignment="center")
            rc[0].markdown(f"{arrow} `{kg.short_rel(r['rel_type'])}` · {r['total']} "
                           f"{widgets.esc(KIND_LABEL.get(r['other_kind'], r['other_kind']).lower())}"
                           f"<span class='eidos-muted'> · {labels.humanize(r['family'])}"
                           f"{f' · {loaded} shown' if loaded else ''}</span>", unsafe_allow_html=True)
            if loaded < r["total"] and rc[1].button("Show" if not loaded else "More", key=f"kg_grp_{nid}_{i}",
                                                    width="stretch"):
                _load_group(vid, c, nid, r["rel_type"], r["dir"])
                st.rerun()


def _edge_panel(vid: str, c: dict, eid: str) -> None:
    e = c["edges"].get(eid)
    if e is None or e.get("origin") == "stub":
        st.caption("Select a node or a relationship.")
        return
    d = cache.edge_detail(eid)
    if not d:
        st.caption("This relationship was rebuilt; click it again after refreshing.")
        return
    st.markdown(f"**{widgets.esc(d['src'].get('label'))}** → `{d['rel_type']}` → **{widgets.esc(d['tgt'].get('label'))}**")
    widgets.kv({"Tier": labels.humanize(d["tier"]), "Status": labels.humanize(d["status"]),
                "Read by": labels.method_label(d["method"]), "Confidence": labels.confidence_label(d["confidence"]),
                "Found by step": d.get("stage"), "Origin": labels.humanize(d.get("origin")),
                "Qualifier": d.get("qualifier")})
    if d.get("attributes"):
        with st.expander("Attributes"):
            st.json(d["attributes"])
    if d.get("also_seen"):
        st.caption(f"Also found by {len(d['also_seen'])} other step(s).")
    if not d["evidence"]:
        st.caption("No evidence recorded for this relationship.")
    for i, ev in enumerate(d["evidence"][:8]):
        im = cache.image(ev["source_crop_uri"], 600) if ev.get("source_crop_uri") else None
        if im is None and ev.get("bbox_normalized") and ev.get("image_uri"):
            im = cache.crop(ev["image_uri"], tuple(sorted(ev["bbox_normalized"].items())))
        if im is not None:
            st.image(im, width="stretch")
        st.caption(f"{labels.humanize(ev['evidence_type'])}" + (f" · page {ev['page_number']}" if ev.get("page_number") else "")
                   + (f" · rule {ev['rule']}" if ev.get("rule") else ""))
        if ev.get("source_text"):
            st.text(str(ev["source_text"])[:400])
        if ev.get("page_number") is not None and st.button(f"Open page {ev['page_number']}", key=f"kg_ev_{eid}_{i}",
                                                           icon=":material/open_in_new:"):
            state.goto("workspace", version_id=vid, page_number=ev["page_number"],
                       highlight={"bbox": ev.get("bbox_normalized"), "label": d["rel_type"]})


# ---------------------------------------------------------------------------------------------- page
def render() -> None:
    widgets.section_header("Knowledge graph", "Start at the TOC or a search hit, then click your way through the "
                                              "document: sections → pages → drawing views → tags. Only what you "
                                              "click is loaded.")
    vid = widgets.require_version()
    if not vid:
        return
    c = _canvas(vid)
    incoming = st.session_state.pop(NODE, None)  # "Explore in Graph" from another view
    if incoming:
        _add_node(vid, c, incoming[0], str(incoming[1]))
    _toolbar(vid, c)
    left, right = st.columns([2.6, 1.4], gap="medium")
    with left:
        _draw(vid, c)
    with right, st.container(border=True):
        sel = c.get("selected")
        if not sel:
            st.caption("Click a node to see its details and relationships; click a link to see its evidence.")
        elif sel[0] == "node":
            _node_panel(vid, c, sel[1])
        else:
            _edge_panel(vid, c, sel[1])
    if c["edges"]:
        with st.expander(f"Links on the canvas ({len(c['edges'])})"):
            names = {i: n.get("full_name") or n["name"] for i, n in c["nodes"].items()}
            st.dataframe([{"From": names.get(e["source"]), "Relation": kg.short_rel(e["rel_type"]),
                           "To": names.get(e["target"]), "Tier": e.get("tier"), "Status": e.get("status")}
                          for e in c["edges"].values() if e.get("origin") != "stub"],
                         hide_index=True, width="stretch")
