"""Query-time visual zoom of the Evidence agent (eidos.rag.tools): sheet titles from the stored words, the region a
question is about, high-resolution region renders from the source PDF, and the "named subject" filter that keeps
look-alike sheets of other buildings out. Synthetic data only; no model endpoint, no database rows needed."""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import pytest

from eidos.rag import tools as T

W, H = 3370.0, 2384.0  # an A0 sheet in points (displayed orientation)


def _w(x0, y0, x1, y1, text, block, line):
    return [x0, y0, x1, y1, text, block, line, 0]


def _words(*items) -> dict:
    return {"page_w": W, "page_h": H, "coord": "pt_topleft_displayed", "words": list(items)}


# a finishes schedule at the top right, a title block at the bottom right, a plan caption at the left
SHEET = _words(
    _w(2950, 400, 3100, 420, "ARCHITECTURAL", 1, 0), _w(3105, 400, 3200, 420, "FINISHES", 1, 0),
    _w(3205, 400, 3300, 420, "SCHEDULE", 1, 0),
    _w(2950, 450, 3050, 465, "SECURITY", 2, 0), _w(3055, 450, 3150, 465, "MANAGER", 2, 0),
    _w(3155, 450, 3220, 465, "ROOM", 2, 0),
    _w(2950, 480, 3050, 495, "CEMENT", 3, 0), _w(3055, 480, 3150, 495, "PLASTER", 3, 0),
    _w(3000, 2050, 3150, 2075, "ISSUED", 9, 0), _w(3155, 2050, 3220, 2075, "FOR", 9, 0),
    _w(3225, 2050, 3330, 2075, "COMMENTS", 9, 0),
    _w(3000, 2150, 3100, 2185, "GATE", 10, 0), _w(3110, 2150, 3220, 2185, "HOUSE", 10, 0),
    _w(3000, 2200, 3330, 2220, "PLANS, ELEVATIONS & SECTION", 11, 0),
    _w(3000, 2250, 3040, 2262, "SCALE", 12, 0), _w(3050, 2250, 3080, 2262, "REV.", 12, 0),
    _w(3150, 2350, 3330, 2362, "3-1641-0500 REV.2 A0-1189 x 841", 13, 0),
    _w(3000, 2300, 3330, 2315, "Engineers India limited (a Govt undertaking)", 14, 0),
    _w(200, 1800, 400, 1815, "GROUND", 20, 0), _w(405, 1800, 500, 1815, "FLOOR", 20, 0),
    _w(505, 1800, 560, 1815, "PLAN", 20, 0),
)
SCHEDULE = {"x0": 0.86, "y0": 0.15, "x1": 0.99, "y1": 0.30}
TITLE = {"x0": 0.86, "y0": 0.85, "x1": 0.99, "y1": 0.97}
PLAN = {"x0": 0.03, "y0": 0.45, "x1": 0.45, "y1": 0.78}
REGIONS = [
    {"id": "r-sched", "region_type": "view", "label": "ARCHITECTURAL FINISHES SCHEDULE", "bbox": SCHEDULE},
    {"id": "r-title", "region_type": "title_block", "label": "Title block", "bbox": TITLE},
    {"id": "r-plan", "region_type": "view", "label": "GROUND FLOOR PLAN", "bbox": PLAN},
    {"id": "r-sheet", "region_type": "view", "label": "Whole sheet", "bbox": {"x0": 0, "y0": 0, "x1": 1, "y1": 1}},
]


@pytest.fixture(autouse=True)
def _fresh_caches():
    T.sheet_title.cache_clear()
    T.title_index.cache_clear()
    yield
    for fn in (T.sheet_title, T.title_index):  # still the cached functions unless a test replaced them
        getattr(fn, "cache_clear", lambda: None)()


@pytest.fixture
def sheet(monkeypatch):
    from eidos.ui_data import read

    monkeypatch.setattr(T, "_page_words", lambda v, p: SHEET if (v, p) == ("v1", 7) else None)
    monkeypatch.setattr(read, "_rows", lambda sql, **kw: [dict(r) for r in REGIONS])


def test_terms_strip_plurals_consistently():
    assert T._terms("Finishes notes rooms houses glasses boxes switches pass") == {
        "finish", "note", "room", "house", "glass", "box", "switch", "pass"}
    assert T._terms("the drawing of a page") == set()  # stop words / short words


def test_region_text_reading_order_and_bbox():
    text = T.region_text(SHEET, SCHEDULE)
    assert text.startswith("ARCHITECTURAL FINISHES SCHEDULE SECURITY MANAGER ROOM CEMENT PLASTER")
    assert "GATE" not in text
    assert T.region_text(SHEET, None) == "" and T.region_text(None, SCHEDULE) == ""


def test_sheet_title_drops_labels_revision_rows_template_code_and_sentence_case(sheet):
    title = T.sheet_title("v1", 7)
    assert "GATE HOUSE" in title and "PLANS, ELEVATIONS & SECTION" in title
    for noise in ("ISSUED FOR COMMENTS", "SCALE", "REV.", "A0-1189", "Engineers"):
        assert noise not in title
    assert T.sheet_title("v1", 8) == ""  # no stored words


def test_zoom_picks_the_region_the_question_is_about(sheet):
    z = T.zoom_region("p1", "What is the wall and ceiling finish of the Security / Manager Room?", SHEET)
    assert z["region_id"] == "r-sched" and z["bbox"] == SCHEDULE
    assert T.zoom_region("p1", "Show the ground floor plan", SHEET)["region_id"] == "r-plan"
    # project words sit in every title block: only a title-block question zooms there
    assert T.zoom_region("p1", "gate house drawing number and revision", SHEET)["region_id"] == "r-title"
    assert T.zoom_region("p1", "capacity of the gate house crude tank", SHEET) is None
    assert T.zoom_region("p1", "pump", SHEET) is None  # one weak term is not enough


def _index(entries):
    """A title_index for entries [(page_number, title)]."""
    import collections

    out, line_df, term_df = [], collections.Counter(), collections.Counter()
    for pn, title in entries:
        lines = title.split(" · ")
        out.append({"page_id": f"p{pn}", "page_number": pn, "lines": lines, "terms": T._terms(title)})
        line_df.update(set(lines))
        term_df.update(T._terms(title))
    return {"entries": out, "line_df": line_df, "term_df": term_df, "n": len(out),
            "line_terms": {x: frozenset(T._terms(x)) for x in line_df}, "line_seq": {x: T._seq(x) for x in line_df}}


TITLES = [(3259, "GATE HOUSE · PLANS, ELEVATIONS & SECTION · RAJASTHAN REFINERY"),
          (3254, "WARE HOUSE-COT AREA · PLANS, ELEVATIONS & SECTION · RAJASTHAN REFINERY"),
          (3256, "FIRE STATION · PLANS, ELEVATIONS & SECTION · RAJASTHAN REFINERY"),
          (5009, "WALL FINISH · DETAIL OF GRAB RAIL")] + [(9000 + i, f"PUMP {i} · RAJASTHAN REFINERY")
                                                       for i in range(40)]


@pytest.fixture
def titles(monkeypatch):
    idx = _index(TITLES)
    by_page = dict(TITLES)
    monkeypatch.setattr(T, "title_index", lambda v: idx)
    monkeypatch.setattr(T, "sheet_title", lambda v, p: by_page.get(int(p), "") if v == "v1" else "")
    return idx


def test_named_subjects_need_a_specific_title_line(titles):
    assert T.named_subjects(["v1"], "toilet floor finish in the Gate House") == [frozenset({"gate", "house"})]
    assert set(T.named_subjects(["v1"], "compare the gate house and the fire station")) == {
        frozenset({"gate", "house"}), frozenset({"fire", "station"})}
    assert T.named_subjects(["v1"], "What is the wall finish?") == []  # generic vocabulary only
    assert T.named_subjects(["v1"], "show the warehouse floor plan") == []


def test_match_sheet_titles_ranks_the_named_sheet(titles):
    m = T.match_sheet_titles(["v1"], "wall and ceiling finish of the security room in the Gate House")
    assert m[0]["page_number"] == 3259 and set(m[0]["terms"]) >= {"gate", "house"}
    assert T.match_sheet_titles(["v1"], "refinery") == []  # a common term alone is not a match


def test_distinctive_title_puts_the_rare_line_first(titles):
    assert T.distinctive_title("v1", 3259).startswith("GATE HOUSE")


@dataclass
class _C:
    page_number: int | None
    document_version_id: str = "v1"
    page_id: str = "pg"
    channels: dict = field(default_factory=dict)

    @property
    def ref(self) -> dict:  # EvidenceRegistry.key_of -> (kind, id)
        return {"kind": "page", "id": f"page-{self.page_number}"}


def test_names_subject_and_the_registry_filter(titles):
    subjects = [frozenset({"gate", "house"})]
    assert T.names_subject(_C(3259), subjects) is True
    assert T.names_subject(_C(3256), subjects) is False  # the Fire Station's look-alike schedule
    assert T.names_subject(_C(1), subjects) is None  # no title block text: never filtered
    assert T.names_subject(_C(3256), []) is None

    ctx = T.ToolContext(service=None, registry=T.EvidenceRegistry(), version_ids=["v1"])
    ctx.subjects = subjects
    _, hs = ctx.lines([_C(3256), _C(3259), _C(1)])
    assert hs == ["E1", "E2"] and ctx.set_aside == 1
    assert [c.page_number for c in (ctx.registry.get(h) for h in hs)] == [3259, 1]
    ctx.subjects = []  # no subject named: nothing is set aside
    _, hs = ctx.lines([_C(3256)])
    assert hs == ["E3"] and ctx.set_aside == 1


def test_observation_of_a_zoom_cites_the_region():
    @dataclass
    class Cand:
        page_id: str = "pg"
        region_id: str | None = None
        bbox: dict | None = None
        title: str | None = "Page 7"
        text: str = ""
        origin: str = "visual"
        status: str = "observed"
        uncertain: bool = False
        via: list = field(default_factory=list)
        channels: dict = field(default_factory=dict)
        models: dict = field(default_factory=dict)
        image_url: str | None = None
        result: dict = field(default_factory=dict)

    zoom = {"region_id": "r-sched", "label": "ARCHITECTURAL FINISHES SCHEDULE", "bbox": SCHEDULE}
    o = T._observation(Cand(result={"bbox": None}), "seen", uncertain=False, model="vlm", zoom=zoom)
    assert o.origin == "vision_observation" and o.region_id == "r-sched" and o.bbox == SCHEDULE
    assert o.title == "ARCHITECTURAL FINISHES SCHEDULE" and o.result == {}
    assert o.image_url.startswith("/api/pages/pg/crop?")
    plain = T._observation(Cand(), "seen", uncertain=True, model=None)
    assert plain.region_id is None and plain.bbox is None


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_render_region_matches_the_displayed_page(tmp_path, rotation):
    """A region is rendered from the PDF in displayed coordinates, whatever the page rotation: the crop of the
    black square at the displayed top right is dark, the opposite corner is white."""
    pymupdf = pytest.importorskip("pymupdf")
    from PIL import ImageStat

    from eidos.api.routers.pages import render_region

    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.set_rotation(rotation)
    # draw the square where it appears at the displayed top right
    r = page.rect  # displayed
    shown = pymupdf.Rect(r.x0 + 0.8 * r.width, r.y0 + 0.05 * r.height, r.x0 + 0.95 * r.width, r.y0 + 0.25 * r.height)
    page.draw_rect(shown * page.derotation_matrix, color=(0, 0, 0), fill=(0, 0, 0))
    path = tmp_path / "s.pdf"
    doc.save(str(path))
    p = {"source_uri": str(path), "pdf_page_index": 0, "page_number": 1}
    dark = render_region(p, {"x0": 0.82, "y0": 0.08, "x1": 0.93, "y1": 0.22}, max_side=400)
    light = render_region(p, {"x0": 0.05, "y0": 0.75, "x1": 0.2, "y1": 0.95}, max_side=400)
    assert dark is not None and max(dark.size) == pytest.approx(400, abs=8)
    assert ImageStat.Stat(dark.convert("L")).mean[0] < 40
    assert ImageStat.Stat(light.convert("L")).mean[0] > 215
    assert render_region({"source_uri": None, "page_number": 1}, SCHEDULE) is None
    buf = io.BytesIO()
    dark.save(buf, format="PNG")
    assert buf.getvalue()[:4] == b"\x89PNG"
