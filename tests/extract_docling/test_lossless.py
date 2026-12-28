"""Phase 2 Docling completeness: prov fragments, lists, captions/footnotes, table groups, picture classes, item
accounting, request switches. Synthetic DoclingDocuments only (DocBuilder + FakeDocling)."""

from __future__ import annotations

from sqlalchemy import select

from eidos.db.models import (
    ExtractedTable,
    GraphEdge,
    InformationObject,
    Page,
    PageCoverage,
    Region,
    TableGroup,
)
from eidos.db.session import session_scope
from eidos.docling.client import encode_form
from eidos.docling.doc import iter_items, picture_classes
from eidos.extract import docling_stage
from eidos.pipeline.stages import StageContext

from .conftest import DocBuilder, PageSpec

STAGE = "docling_extract"


def run_stage(built, storage, *, force=True, pages=None, profile=None):
    ctx = StageContext(built.version_id, STAGE, page_numbers=pages, force=force, storage=storage,
                       options={"profile": profile} if profile else {})
    return docling_stage.run(ctx)


def objects(version_id) -> list[InformationObject]:
    with session_scope() as s:
        return list(s.scalars(select(InformationObject).where(InformationObject.document_version_id == version_id)
                              .order_by(InformationObject.created_at)))


def edges(version_id, rel=None) -> list[GraphEdge]:
    with session_scope() as s:
        q = select(GraphEdge).where(GraphEdge.document_version_id == version_id)
        if rel:
            q = q.where(GraphEdge.rel_type == rel)
        return list(s.scalars(q))


def coverage(page_id, stage=STAGE) -> PageCoverage:
    with session_scope() as s:
        return s.scalar(select(PageCoverage).where(PageCoverage.page_id == page_id, PageCoverage.stage == stage))


# ------------------------------------------------------------------------------------------------- units
def test_encode_form_lists_bools_dicts():
    form = encode_form({"to_formats": ["json", "md"], "do_ocr": False, "do_picture_classification": True,
                        "images_scale": 2.0, "skip": None,
                        "pdf_heading_hierarchy_options": {"use_bookmarks": True}})
    assert form["to_formats"] == ["json", "md"]
    assert form["do_ocr"] == "false" and form["do_picture_classification"] == "true"
    assert form["images_scale"] == "2.0" and "skip" not in form
    assert form["pdf_heading_hierarchy_options"] == '{"use_bookmarks": true}'


def test_picture_classes_both_docling_core_shapes():
    b = DocBuilder(1)
    b.picture(1, cls="engineering_drawing", conf=0.8, shape="meta")
    b.picture(1, cls="logo", conf=0.7, shape="annotations")
    b.picture(1)
    pics = b.build()["pictures"]
    assert picture_classes(pics[0])[0] == {"class_name": "engineering_drawing", "confidence": 0.8,
                                           "source": "DocumentPictureClassifier"}
    assert picture_classes(pics[1])[0]["class_name"] == "logo"  # best-first even when listed second
    assert picture_classes(pics[2]) == []


def test_iter_items_splits_prov_fragments_and_groups():
    b = DocBuilder(2)
    b.multi_text("text", [("First half on page one.", 1, (50, 100, 545, 60)),
                          ("Second half on page two.", 2, (50, 800, 545, 760))])
    b.list_group([("one", 1, (60, 50, 300, 40))])
    items = list(iter_items(b.build()))
    frags = [i for i in items if i.ref == "#/texts/0"]
    assert [(f.page_no, f.text, f.frag_index, f.n_frags) for f in frags] == [
        (1, "First half on page one.", 0, 2), (2, "Second half on page two.", 1, 2)]
    grp = next(i for i in items if i.kind == "groups")
    li = next(i for i in items if i.label == "list_item")
    assert grp.page_no == 1 and grp.bbox_norm and li.parent_ref == grp.ref
    assert items.index(grp) < items.index(li)


# ------------------------------------------------------------------------------------------------- stage
def test_multi_page_paragraph_fragments(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec()])
    b = DocBuilder(2)
    b.text("section_header", "1.0 SCOPE", 1, (50, 800, 300, 780), level=1)
    b.multi_text("text", [("The contractor shall supply all pipes and", 1, (50, 100, 545, 60)),
                          ("fittings as listed in the schedule.", 2, (50, 800, 545, 760))])
    b.multi_text("text", [("Unsplit paragraph start", 1, (50, 50, 545, 30)),
                          ("unsplit continuation", 2, (50, 740, 545, 700))], charspans=False)
    fake_docling.docs["1-2"] = b.build()
    res = run_stage(built, storage)
    assert res.ok and res.failed_pages == []
    objs = objects(built.version_id)
    f1 = next(o for o in objs if (o.content_text or "").startswith("The contractor"))
    f2 = next(o for o in objs if (o.content_text or "").startswith("fittings"))
    assert f1.page_id == built.page_ids[1] and f2.page_id == built.page_ids[2]
    assert f1.object_type == "requirement" and f2.object_type == "requirement"
    assert f2.parent_object_id == f1.parent_object_id
    assert f2.structured_content["continuation_of"] == str(f1.id)
    assert f2.structured_content["section_path"] == ["1.0 SCOPE"]
    assert f1.metadata_["n_fragments"] == 2 and f2.metadata_["fragment_index"] == 1
    cont = edges(built.version_id, "CONTINUES_ON")
    pairs = {(e.src_id, e.tgt_id) for e in cont}
    assert (f1.id, f2.id) in pairs
    e = next(e for e in cont if e.src_id == f1.id)
    assert e.page_id == built.page_ids[2] and e.tier == "EXTRACTED" and e.attributes["text_split"] is True
    # without charspans: the full text stays on fragment 1, fragment 2 is a text-less continuation
    u1 = next(o for o in objs if (o.content_text or "").startswith("Unsplit paragraph start unsplit"))
    u2 = next(o for o in objs if (o.structured_content or {}).get("continuation_of") == str(u1.id))
    assert u2.content_text is None and u2.structured_content["text_split"] is False
    assert (u1.id, u2.id) in pairs


def test_list_group_items_and_edges(build_version, storage, fake_docling):
    built = build_version([PageSpec()])
    b = DocBuilder(1)
    b.text("section_header", "2.0 MATERIALS", 1, (50, 800, 300, 780), level=1)
    b.list_group([("Carbon steel pipes", 1, (60, 760, 545, 745)),
                  ("Stainless steel fittings", 1, (60, 740, 545, 725)),
                  ("Gaskets", 1, (60, 720, 545, 705))])
    fake_docling.docs["1-1"] = b.build()
    run_stage(built, storage)
    objs = objects(built.version_id)
    lst = next(o for o in objs if o.object_type == "list")
    head = next(o for o in objs if o.object_type == "heading")
    items = [next(o for o in objs if (o.content_text or "").endswith(t))
             for t in ("Carbon steel pipes", "Stainless steel fittings", "Gaskets")]
    assert lst.parent_object_id == head.id and lst.structured_content["n_items"] == 3
    assert all(i.parent_object_id == lst.id for i in items)
    assert all(i.object_type == "list_item" and i.observed_type == "list_item" for i in items)
    has = sorted(edges(built.version_id, "HAS_LIST_ITEM"), key=lambda e: e.attributes["index"])
    assert [(e.src_id, e.tgt_id) for e in has] == [(lst.id, i.id) for i in items]
    nxt = {(e.src_id, e.tgt_id) for e in edges(built.version_id, "NEXT_LIST_ITEM")}
    assert nxt == {(items[0].id, items[1].id), (items[1].id, items[2].id)}


def test_caption_and_footnote_links(build_version, storage, fake_docling):
    built = build_version([PageSpec()])
    b = DocBuilder(1)
    tref = b.table(1, [["Tag", "Size"], ["P-101", "50"]], caption="Table 2 - Pumps")
    b.table_footnote(tref, "* Sizes in NB", 1)
    b.picture(1, (100, 360, 400, 300), cls="photograph", caption="Figure 1 - Site photo",
              footnote="Source: survey")
    fake_docling.docs["1-1"] = b.build()
    run_stage(built, storage)
    objs = objects(built.version_id)
    tbl = next(o for o in objs if o.object_type == "table")
    fig = next(o for o in objs if o.observed_type == "photograph")
    by = {o.content_text: o for o in objs}
    cap_t, cap_f = by["Table 2 - Pumps"], by["Figure 1 - Site photo"]
    fn_t, fn_f = by["* Sizes in NB"], by["Source: survey"]
    cap = {(e.src_id, e.tgt_id) for e in edges(built.version_id, "CAPTION_OF")}
    foot = {(e.src_id, e.tgt_id) for e in edges(built.version_id, "FOOTNOTE_OF")}
    assert cap == {(cap_t.id, tbl.id), (cap_f.id, fig.id)}
    assert foot == {(fn_t.id, tbl.id), (fn_f.id, fig.id)}
    assert cap_t.object_type == "caption" and fn_t.object_type == "footnote"


def three_page_table() -> DocBuilder:
    b = DocBuilder(3)
    hdr = ["Tag No", "Service", "Size"]
    b.text("section_header", "LINE LIST", 1, (50, 800, 300, 780), level=1)
    b.table(1, [hdr, ["L-001", "Cooling water", "100"]], caption="Table 5 - Line list")
    b.text("page_footer", "Page 1", 1, (250, 30, 345, 15), layer="furniture")
    b.text("page_header", "LINE LIST (CONTD.)", 2, (50, 830, 545, 815), layer="furniture")
    b.table(2, [hdr, ["L-002", "Steam", "80"]], bbox=(50, 800, 545, 700))
    b.table(3, [hdr, ["L-003", "Condensate", "50"]], bbox=(50, 800, 545, 700))
    b.text("text", "End of line list.", 3, (50, 600, 545, 580))
    return b


def test_table_over_three_pages_forms_group(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec(), PageSpec()])
    fake_docling.docs["1-3"] = three_page_table().build()
    res = run_stage(built, storage)
    assert res.counts["tables"] == 3
    with session_scope() as s:
        tables = list(s.scalars(select(ExtractedTable).join(Page, Page.id == ExtractedTable.page_id)
                                .where(Page.document_version_id == built.version_id)
                                .order_by(ExtractedTable.fragment_index)))
        groups = list(s.scalars(select(TableGroup).where(TableGroup.document_version_id == built.version_id)))
        assert len(groups) == 1
        g = groups[0]
        assert g.n_fragments == 3 and g.first_page == 1 and g.last_page == 3
        assert g.method == "repeated_header" and g.confidence == 0.95 and g.title == "Table 5 - Line list"
        assert [t.table_group_id for t in tables] == [g.id] * 3
        assert [t.fragment_index for t in tables] == [0, 1, 2]
        assert [t.repeated_header for t in tables] == [False, True, True]
        assert [t.n_rows for t in tables] == [2, 2, 2]  # each fragment keeps its own cells
        tids = [t.id for t in tables]
    chain = {(e.src_kind, e.src_id, e.tgt_kind, e.tgt_id): e for e in edges(built.version_id, "CONTINUES_ON")}
    assert set(chain) == {("table", tids[0], "table", tids[1]), ("table", tids[1], "table", tids[2])}
    e = chain[("table", tids[0], "table", tids[1])]
    assert e.tier == "INFERRED" and e.confidence == 0.95 and e.attributes["repeated_header"] is True


def test_table_not_continued_when_text_in_between(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec()])
    b = DocBuilder(2)
    b.table(1, [["A", "B"], ["1", "2"]])
    b.text("text", "Paragraph after the table.", 1, (50, 300, 545, 280))
    b.table(2, [["3", "4"]], header_rows=0, bbox=(50, 800, 545, 700))
    fake_docling.docs["1-2"] = b.build()
    run_stage(built, storage)
    with session_scope() as s:
        assert s.scalar(select(TableGroup).where(TableGroup.document_version_id == built.version_id)) is None
    assert edges(built.version_id, "CONTINUES_ON") == []


def test_picture_classes_route_and_types(build_version, storage, fake_docling):
    built = build_version([PageSpec()])
    b = DocBuilder(1)
    b.picture(1, (50, 800, 545, 500), cls="engineering_drawing", conf=0.88, shape="meta")
    b.picture(1, (50, 480, 545, 300), cls="flow_chart", conf=0.7, shape="annotations")
    b.picture(1, (50, 290, 150, 250), cls="logo", conf=0.95, shape="both")
    b.picture(1, (160, 290, 260, 250), cls="stamp", conf=0.9)
    b.picture(1, (270, 290, 370, 250), cls="bar_chart", conf=0.9)
    b.picture(1, (380, 290, 480, 250), cls="engineering_drawing", conf=0.2)  # below the confidence floor
    b.d["pictures"][-1]["meta"]["classification"]["predictions"].pop()  # no stronger "other" prediction
    b.picture(1, (380, 240, 480, 200))  # not classified
    fake_docling.docs["1-1"] = b.build()
    run_stage(built, storage)
    objs = objects(built.version_id)
    with session_scope() as s:
        regs = {r.id: r for r in s.scalars(select(Region).where(Region.document_version_id == built.version_id))}
    pics = [(o, regs[o.region_id]) for o in objs if o.source_ref and o.source_ref.startswith("#/pictures/")]
    by_ref = {o.source_ref: (o, r) for o, r in pics}

    drw, reg = by_ref["#/pictures/0"]
    assert drw.object_type == "figure" and drw.normalized_type == "figure"
    assert drw.observed_type == "engineering_drawing" and drw.structured_content["picture_class"] == "engineering_drawing"
    assert reg.region_type == "figure" and reg.route == "vlm_candidate"
    assert reg.metadata_["picture_class"] == "engineering_drawing" and reg.metadata_["picture_confidence"] == 0.88
    flow, freg = by_ref["#/pictures/1"]
    assert freg.route == "vlm_candidate" and flow.observed_type == "flow_chart"  # legacy annotations shape
    logo, lreg = by_ref["#/pictures/2"]
    assert logo.object_type == "image_graphic" and logo.object_subtype == "logo" and lreg.route is None
    stamp, _ = by_ref["#/pictures/3"]
    assert stamp.object_type == "stamp_or_signature"
    chart, creg = by_ref["#/pictures/4"]
    assert chart.object_type == "figure" and chart.object_subtype == "chart" and creg.route is None
    low, lowreg = by_ref["#/pictures/5"]
    assert lowreg.route == "vlm_candidate" and low.object_subtype is None
    unc, ureg = by_ref["#/pictures/6"]
    assert ureg.route == "vlm_candidate" and unc.observed_type == "picture"


def test_item_accounting_complete_with_explicit_skips(build_version, storage, fake_docling):
    built = build_version([PageSpec(boilerplate_lines=["Confidential"]), PageSpec()])
    b = DocBuilder(2)
    b.text("page_header", "SPEC 6-52-0014", 1, (50, 830, 545, 815), layer="furniture")
    b.text("section_header", "1.0 GENERAL", 1, (50, 800, 300, 780), level=1)
    b.text("text", "Confidential", 1, (50, 770, 545, 750))
    b.text("text", "   ", 1, (50, 740, 545, 730))  # empty text item
    b.list_group([("item a", 1, (60, 700, 545, 690)), ("item b", 2, (60, 800, 545, 790))])
    gref = f"#/groups/{len(b.d['groups'])}"  # an empty structural group with no page
    b.d["groups"].append({"self_ref": gref, "parent": {"$ref": "#/body"}, "children": [],
                          "content_layer": "body", "name": "group", "label": "unspecified"})
    b.d["body"]["children"].append({"$ref": gref})
    b.multi_text("text", [("Spans the break and", 1, (50, 100, 545, 60)), ("ends here.", 2, (50, 700, 545, 680))])
    b.text("page_footer", "Page 2 of 2", 2, (250, 30, 345, 15), layer="furniture")
    fake_docling.docs["1-2"] = b.build()
    res = run_stage(built, storage)
    assert res.counts["docling_items_unmapped"] == 0
    c1, c2 = coverage(built.page_ids[1]), coverage(built.page_ids[2])
    assert c1.state == "complete" and c1.metrics["docling_item_coverage"] == 1.0 and c1.gaps == []
    assert c1.metrics["skip_reasons"] == {"furniture": 1, "boilerplate": 1, "empty": 1, "structural_group": 1}
    assert c2.metrics["docling_item_coverage"] == 1.0 and c2.metrics["continuation_fragments"] == 1
    assert c2.metrics["skip_reasons"] == {"furniture": 1}
    with session_scope() as s:
        p1 = s.get(Page, built.page_ids[1])
        items = p1.docling_reference["items"]
        assert all(("object_ids" in i) != ("reason" in i) for i in items)
        mapped = {i["ref"] for i in items if "object_ids" in i}
        assert {"#/texts/1", "#/groups/0"} <= mapped
    # every object carries observed + normalized type
    assert all(o.observed_type and o.normalized_type == o.object_type for o in objects(built.version_id))


def test_unmapped_item_is_a_visible_gap(build_version, storage, fake_docling):
    built = build_version([PageSpec()])
    b = DocBuilder(1)
    b.text("text", "Has a page.", 1, (50, 800, 545, 780))
    b.d["texts"].append({"self_ref": "#/texts/1", "parent": {"$ref": "#/body"}, "children": [],
                         "content_layer": "body", "label": "text", "prov": [], "orig": "x", "text": "No page!"})
    fake_docling.docs["1-1"] = b.build()
    run_stage(built, storage)
    c = coverage(built.page_ids[1])
    assert c.state == "partial" and c.metrics["docling_item_coverage"] == 0.5
    assert c.gaps == [{"kind": "docling_item_unmapped", "ref": "#/texts/1", "frag": 0, "label": "text",
                       "reason": "no_page"}]


def test_request_switches_by_profile_and_doc_kind(build_version, storage, fake_docling):
    tocs = {"spec": {"doc_kind": "specification", "title": "Spec"}, "dl": {"doc_kind": "list", "title": "List"}}
    built = build_version([PageSpec(toc="spec"), PageSpec(toc="dl")], tocs=tocs)
    run_stage(built, storage)
    calls = {c["range"]: c for c in fake_docling.calls}
    assert calls["1-1"]["do_picture_classification"] is True and calls["1-1"]["do_pdf_heading_hierarchy"] is True
    # formula enrichment needs a model the default Docling image lacks: off unless doc kinds are configured
    assert calls["1-1"]["do_formula_enrichment"] is False
    assert calls["2-2"]["do_formula_enrichment"] is False and calls["2-2"]["do_picture_classification"] is True
    prof = {"do_picture_classification": True, "formula_enrichment_doc_kinds": ["specification"]}
    assert docling_stage.docling_options(prof, "specification")["do_formula_enrichment"] is True
    assert docling_stage.docling_options(prof, "list")["do_formula_enrichment"] is False


def test_failed_enrichment_retried_without_it(build_version, storage, fake_docling, monkeypatch):
    """A chunk that fails with an optional enrichment (server lacks the model) is retried once without it."""
    built = build_version([PageSpec()])
    real = fake_docling.convert
    seen = []

    def flaky(client, pdf, filename="document.pdf", **kw):
        seen.append(kw.get("do_picture_classification"))
        if kw.get("do_picture_classification"):
            raise RuntimeError("Model not found in artifacts_path")
        return real(client, pdf, filename, **kw)

    monkeypatch.setattr(fake_docling, "convert", flaky)
    res = run_stage(built, storage)
    assert res.ok and res.counts["failed_chunks"] == 0 and res.counts["pages"] == 1
    assert seen == [True, None]


def test_heading_level_contract(build_version, storage, fake_docling):
    built = build_version([PageSpec()])
    b = DocBuilder(1)
    b.text("section_header", "Scope of supply", 1, (50, 800, 300, 780), level=2)
    fake_docling.docs["1-1"] = b.build()
    run_stage(built, storage)
    h = next(o for o in objects(built.version_id) if o.object_type == "heading")
    assert h.structured_content["level"] == 2 and h.structured_content["section_path"] == ["Scope of supply"]


def _snapshot(version_id) -> dict:
    with session_scope() as s:
        objs = sorted(str(i) for i in s.scalars(select(InformationObject.id).where(
            InformationObject.document_version_id == version_id)))
        regs = sorted(str(i) for i in s.scalars(select(Region.id).where(Region.document_version_id == version_id)))
        eds = sorted((e.rel_type, str(e.src_id), str(e.tgt_id)) for e in s.scalars(select(GraphEdge).where(
            GraphEdge.document_version_id == version_id)))
        grps = sorted((str(g.id), g.n_fragments) for g in s.scalars(select(TableGroup).where(
            TableGroup.document_version_id == version_id)))
        tbls = sorted((str(t.id), str(t.table_group_id), t.fragment_index) for t in s.scalars(
            select(ExtractedTable).join(Page, Page.id == ExtractedTable.page_id)
            .where(Page.document_version_id == version_id)))
    return {"objects": objs, "regions": regs, "edges": eds, "groups": grps, "tables": tbls}


def test_rerun_reproduces_identical_ids(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec(), PageSpec()])
    b = three_page_table()
    b.list_group([("first", 3, (60, 560, 545, 550)), ("second", 3, (60, 540, 545, 530))])
    b.multi_text("text", [("Across pages", 2, (50, 100, 545, 80)), ("two and three.", 3, (50, 500, 545, 480))])
    b.picture(3, (50, 400, 545, 200), cls="engineering_drawing", caption="Figure 3 - Layout")
    fake_docling.docs["1-3"] = b.build()
    run_stage(built, storage)
    first = _snapshot(built.version_id)
    assert first["groups"] and first["edges"]
    run_stage(built, storage, force=True)
    assert _snapshot(built.version_id) == first
    # re-running only the middle page leaves the group consistent (no orphan group rows, recounted)
    run_stage(built, storage, force=True, pages=[2])
    snap = _snapshot(built.version_id)
    assert all(n == sum(1 for t in snap["tables"] if t[1] == gid) for gid, n in snap["groups"])
