"""Unit tests of the generic ingest algorithms (no PDF processing pipeline)."""

from __future__ import annotations

import pytest

from eidos.ingest.boilerplate import find_boilerplate
from eidos.ingest.workers import norm_line, render_dpi, text_metrics


@pytest.fixture
def params(store_root):
    from eidos.ingest.config import load_config  # noqa: F401  (ensures module imports)
    from eidos.registry import get_ruleset
    from eidos.registry.rules import evaluate

    out = {}
    for r in evaluate(get_ruleset("triage_params"), {"profile_key": "generic"}):
        out.update({k: v for k, v in r.items() if k != "_rule"})
    return out


def test_text_quality_good_vs_garbled(params):
    good = ("1.0 SCOPE The vendor shall supply pump P-101A per B224-020-81-41-34213 Rev. 4, "
            "design pressure 10.5 bar(g) at 65 deg C; see clause 2.1.3 a) and b).")
    soup = "~~}{ |\\|/ ^^% @#$%& ,;:'\" ]]]][ !!@@ ~` ^^^^ ##@! tHiSiS gArBlEd ��"
    g, b = text_metrics(good, params), text_metrics(soup, params)
    assert g["text_quality"] > 0.9 and g["garbled_ratio"] < 0.1
    assert b["text_quality"] < 0.5 and b["garbled_ratio"] > 0.5
    assert b["bad_char_ratio"] > 0


def test_script_counts_language_agnostic(params):
    m = text_metrics("STANDARD SPECIFICATION मानक विनिर्देश 6-52-0014", params)
    assert m["script_counts"]["latin"] == len("STANDARDSPECIFICATION")
    assert m["script_counts"]["devanagari"] > 5
    assert m["garbled_ratio"] == 0.0  # Devanagari words (with vowel signs) are words, not garbage


def test_norm_line_stamps_collapse():
    assert norm_line("Page 1001 of 10705") == norm_line("Page 7 of 10705") == "page # of #"


def test_boilerplate_window():
    pages = [(n, {"page # of #", f"unique {chr(64 + n)}"} | ({"hdr"} if n <= 20 else set()))
             for n in range(1, 101)]
    bp = find_boilerplate(pages, window=50, min_share=0.3, min_pages=3)
    assert all("page # of #" in bp[n] for n in range(1, 101))
    assert "hdr" in bp[5]  # 20 of the 50 pages in the first window
    assert "hdr" not in bp.get(90, set())
    assert not any(k.startswith("unique") for ks in bp.values() for k in ks)


def test_render_dpi_policy():
    cfg = {"dpi_by_long_side": [{"max_pt": 900, "dpi": 150}, {"max_pt": 1800, "dpi": 110},
                                {"max_pt": 99999, "dpi": 72}], "max_pixels": 40_000_000}
    assert render_dpi(842, 595, 842, cfg) == 150
    assert render_dpi(1191, 1191, 842, cfg) == 110
    assert render_dpi(3370, 3370, 2384, cfg) == 72
    huge = render_dpi(14400, 14400, 3370, cfg)  # oversize roll: capped by max_pixels
    assert huge < 72
    assert (14400 * huge / 72) * (3370 * huge / 72) <= 40_000_000


def test_size_class_rules(store_root):
    from eidos.registry import get_ruleset
    from eidos.registry.rules import evaluate_first

    rules = get_ruleset("size_class")

    def sc(w, h):
        return evaluate_first(rules, {"long_pt": max(w, h), "short_pt": min(w, h)})["size_class"]

    assert sc(595, 842) == "A4"
    assert sc(842, 595) == "A4"
    assert sc(612, 792) == "letter"
    assert sc(1191, 842) == "A3"
    assert sc(1684, 1191) == "A2"
    assert sc(2384, 1684) == "A1"
    assert sc(3370, 2384) == "A0"
    assert sc(5000, 2384) == "oversize"
    assert sc(500, 500) == "other"
