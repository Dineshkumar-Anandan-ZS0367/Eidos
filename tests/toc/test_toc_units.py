"""Unit tests: normalisation, ranges, wrapped-row assembly, header handling, detection."""

from __future__ import annotations

from eidos.toc.config import load_config
from eidos.toc.detect import detect_runs
from eidos.toc.entries import RowLine, assemble, finalize
from eidos.toc.parse_geometric import parse_pages
from eidos.toc.ranges import build_pack_map, compute_ranges
from eidos.toc.text import PageWords, Word, norm_doc_number, norm_title


def test_normalisation():
    assert norm_doc_number("b224–020-81-41- \n34213") == "B224-020-81-41-34213"
    assert norm_doc_number(" 6 – 52 — 0014 ") == "6-52-0014"
    assert norm_title("  Data   Sheet  for Pümp (P&ID)\n") == "data sheet for pump p&id"


def test_compute_ranges_and_pack_map():
    starts = [4, 6, 9, 9, 11, 10, None, 13]
    assert compute_ranges(starts, 14) == [(4, 5), (6, 8), (9, 9), (9, 9), (11, 12), (10, 10), None, (13, 14)]
    pm = build_pack_map([{"page_number": n, "pack_page_number": 100 + n, "triage": {"stamp": {"total": 500}}}
                         for n in range(1, 11)])
    assert pm.pack_total == 500
    assert pm.file_range(103, 105) == (3, 5, True, False)
    assert pm.file_range(108, 120) == (8, 10, True, True)
    assert pm.file_range(200, 210) == (None, None, False, False)
    pm2 = build_pack_map([{"page_number": n, "pack_page_number": None} for n in range(1, 4)], page_offset=50)
    assert pm2.file_to_pack == {1: 51, 2: 52, 3: 53} and pm2.pack_total == 53


def _rl(doc="", rev="", title="", page="", y=0.0, tp=2):
    cells = {k: v for k, v in (("doc_number", doc), ("revision", rev), ("title", title), ("page", page)) if v}
    return RowLine(tp, cells, (0, y, 100, y + 8), 595, 842)


def test_assemble_wrapped_rows_and_headings():
    cfg = load_config()
    lines = [
        _rl(title="PART - II TECHNICAL", y=10),                          # printed section heading row
        _rl("B224-020-16-50-SP-", "0", "JOB SPECIFICATION FOR", "", 20),   # page centred on next line
        _rl("9902", "", "PIPING WORKS", "11", 30),
        _rl("6-52-0014", "4", "STANDARD SPECIFICATION", "7", 40),
        _rl("", "", "FOR VALVES", "", 50),
        _rl("6-81-0133", "0", "(Deleted) ITP FOR VALVES", "", 60),         # deleted entry without page
        _rl("B224-020-81-41", "0", "P&ID", "4", 70),                       # hyphen moved to the next line
        _rl("-34213", "", "", "", 80),
        _rl("", "", "BIDDING DOCUMENT", "2", 90),                         # title-only entry
    ]
    es = [finalize(e, cfg) for e in assemble(lines, cfg)]
    got = [(e.doc_number_normalized, e.title, e.printed_page) for e in es]
    assert got == [
        ("B224-020-16-50-SP-9902", "JOB SPECIFICATION FOR PIPING WORKS", 11),
        ("6-52-0014", "STANDARD SPECIFICATION FOR VALVES", 7),
        ("6-81-0133", "(Deleted) ITP FOR VALVES", None),
        ("B224-020-81-41-34213", "P&ID", 4),
        (None, "BIDDING DOCUMENT", 2),
    ]
    assert es[0].printed_section == "PART - II TECHNICAL"
    assert es[2].flags == {"deleted": True}


def _words(spec, page_no=2, w=595, h=842):
    out = []
    for x, y, text in spec:
        out.append(Word(x, y, x + 5.0 * len(text), y + 8, text))
    return PageWords(page_no, w, h, out)


def test_geometric_two_line_header_and_layout_reuse():
    cfg = load_config()
    p1 = _words([(40, 80, "Doc."), (62, 80, "No."), (150, 80, "Rev."), (185, 80, "Title"), (505, 80, "Page"),
                 (505, 90, "No."),
                 (40, 110, "7-75-0097"), (154, 110, "0"), (185, 110, "PIPE"), (215, 110, "SUPPORT"), (520, 110, "9")])
    p2 = _words([(40, 60, "6-52-0014"), (154, 60, "4"), (185, 60, "FLAME"), (220, 60, "ARRESTOR"), (520, 60, "7"),
                 (430, 800, "Page"), (455, 800, "3"), (462, 800, "of"), (475, 800, "14")], page_no=3)
    rows, info = parse_pages([p1, p2], cfg)
    assert info[2]["columns"] == ["doc_number", "revision", "title", "page"]
    assert info[3]["header_found"] is False and info[3]["rows"] == 1  # header-less page reused page 2 layout
    assert [r.cells for r in rows] == [
        {"doc_number": "7-75-0097", "revision": "0", "title": "PIPE SUPPORT", "page": "9"},
        {"doc_number": "6-52-0014", "revision": "4", "title": "FLAME ARRESTOR", "page": "7"},
    ]


def test_detection_ignores_spec_contents_page():
    cfg = load_config()
    texts = {
        1: "TENDER DOCUMENT",
        2: "Click on the Document Title to go to that section of the document\nTable of Contents\n"
           "Document Number Rev. Document Title Page Number\nB224 0 P&ID 4",
        3: "Document Number Rev. Document Title Page Number\n6-52-0014 4 SPEC 7",
        4: "STANDARD SPECIFICATION No. 6-52-0014\nCONTENTS\n1.0 SCOPE 3\n2.0 DESIGN 4",
        5: "body",
    }
    runs, info = detect_runs(list(texts), texts.get, lambda n: None, cfg)
    assert runs == [[2, 3]]
    assert info["scores"][4]["weight"] < cfg.p("detect_min_weight")


def test_stamp_on_row_line_is_stripped():
    cfg = load_config()
    p = _words([(40, 80, "Document"), (85, 80, "Number"), (150, 80, "Rev."), (185, 80, "Document"),
                (230, 80, "Title"), (505, 80, "Page"), (530, 80, "Number"),
                (40, 110, "7-75-0097"), (154, 110, "0"), (185, 110, "PIPE"), (215, 110, "SUPPORT"),
                (380, 110, "Page"), (405, 110, "3"), (415, 110, "of"), (428, 110, "10705"), (520, 110, "9")])
    rows, _ = parse_pages([p], cfg)
    assert rows[0].cells == {"doc_number": "7-75-0097", "revision": "0", "title": "PIPE SUPPORT", "page": "9"}


def test_stages_registered():
    from eidos.pipeline.stages import _REGISTRY
    from eidos.toc import stages  # noqa: F401

    assert (_REGISTRY["toc"].order, _REGISTRY["toc"].label) == (40, "Reading document structure")
    assert (_REGISTRY["toc_assign"].order, _REGISTRY["toc_assign"].label) == (45, "Organizing page information")
