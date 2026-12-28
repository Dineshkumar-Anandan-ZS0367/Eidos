"""Specification check (eidos.copilot.spec_check): parsing, comparison and the per-row check on synthetic spec rows.
Pure functions only (no database, no model)."""

from __future__ import annotations

import copy

import pytest

from eidos.copilot import spec_check as sc

CFG = copy.deepcopy(sc.DEFAULTS)
F = {"item_field": "Item", "low_field": "Lo", "high_field": "Hi", "schedule_field": "Sch", "material_field": "Mat",
     "description_field": "Desc", "standard_field": "Std", "class_pattern": r"Class : (\S+)", "pipe_items": ["PIPE"]}
MAPPING = {"spec": F, "attributes": {"class": "cls", "size": "size", "material": "mat", "rating_schedule": "rs",
                                     "end_face": "ef", "standard": "std"},
           "item_map": {"PIPE": ["PIPE"], "WN FLANGE": ["FLNG.WN"], "ELBOW 90": ["ELBOW.90"],
                        "SPCR & BLIND": ["SPCR&BLND"], "STUD BOLTS": ["BOLT.STUD"]},
           "no_size_check": ["STUD BOLTS"]}


def spec(item, lo, hi, sch, mat, desc, std, cls="C1"):
    return {"id": f"{item}-{lo}-{hi}-{desc}", "page": 7, "class": cls,
            "data": {"Item": item, "Lo": lo, "Hi": hi, "Sch": sch, "Mat": mat, "Desc": desc, "Std": std}}


SPEC = [spec("PIPE", ".5", "1.5", "XS", "ASTM A 106 GR.B", "PE, SEAMLESS", "B-36.10"),
        spec("PIPE", "2", "14", "STD", "ASTM A 106 GR.B", "BE, SEAMLESS", "B-36.10"),
        spec("FLNG.WN", ".5", "24", "M", "ASTM A 105", "150, RF/125AARH", "B-16.5"),
        spec("FLNG.WN", "26", "60", "M", "ASTM A 105", "150, RF/125AARH", "B-16.47-B"),
        spec("ELBOW.90", "2", "14", "M", "ASTM A 234 GR.WPB", "BW, 1.5D", "B-16.9"),
        spec("SPCR&BLND", "10", "24", "", "ASTM A 105", "150, FF/125AARH", "ASME- B16.48"),
        spec("BOLT.STUD", ".5", "84", "", "BOLT:A193 GR.B7, NUT:A194 GR.2H", "", "B-18.2")]


def row(n, item, **attrs):
    return {"row": n, "item": item, "attributes": {"cls": "C1", **attrs}, "remarks": None}


@pytest.mark.parametrize("text, want", [("1/2", [0.5]), ("1 1/2", [1.5]), ("10 X 8", [10, 8]), ("48 X 30 (H)", [48, 30]),
                                        ('1-3/8" x 210 LG', [1.375]), ('5/8" x 90 LG', [0.625])])
def test_sizes(text, want):
    assert sc.parse_size(text) == want


def test_schedules_ratings_standards_materials_tokens():
    assert sc.schedules("SCH XS x 160", CFG) == ["XS", "160"] and sc.schedules("150#, SCH STD", CFG) == ["STD"]
    assert sc.schedules("S160", CFG) == ["160"] and sc.schedules("M, M", CFG) == ["M", "M"]
    assert sc.ratings("150#, SCH 160", CFG) == {150} and sc.ratings("SW, 6000", CFG) == {6000}
    assert sc.standards("B 16.47-B", CFG) == sc.standards("ASME B16.47B/EIL' STD", CFG) == {"B16.47B"}
    assert sc.standards("BS-3799", CFG) == {"BS3799"}
    assert sc.material_ok("A 106 GR. B, SMLS", "ASTM A 106 GR.B", CFG) is True
    assert sc.material_ok("A 234 GR. WPB", "ASTM A 234 GR.WPB-W", CFG) is False  # a grade suffix matters
    assert sc.material_ok("BOLT:A193 GR.B7(GALV), NUT:A194 2H(GALV)", "BOLT:A193 GR.B7, NUT:A194 GR.2H", CFG) is True
    assert sc.material_ok("SP.WND, SS316+GRAFIL+ I RING", "SP.WND SS316+GRAFIL+ I RING", CFG) is True
    assert sc.vocab_tokens("BW, 1.5D", CFG) == {"end": {"BE"}}  # BW and BE are one end type
    assert sc.vocab_tokens("PE, SEAMLESS", CFG) == {"end": {"PE"}, "make": {"SMLS"}}


def test_check_row_ok_mismatch_not_in_spec_and_not_checkable():
    ok = sc.check_row(row(1, "PIPE", size="1", mat="A 106 GR. B, SMLS", rs="SCH XS", ef="PE", std="B 36.10"),
                      SPEC, MAPPING, CFG)
    assert ok["status"] == "ok" and {c["check"] for c in ok["checks"]} >= {"material", "schedule", "end", "standard"}
    bad_end = sc.check_row(row(2, "PIPE", size="1 1/2", mat="A 106 GR. B", rs="SCH XS", ef="BE", std="B 36.10"),
                           SPEC, MAPPING, CFG)
    assert bad_end["status"] == "mismatch" and [c["check"] for c in bad_end["checks"] if not c["ok"]] == ["end"]
    assert bad_end["spec"]["page"] == 7
    # "M" resolves to the pipe schedule of that size (3 in. pipe is STD)
    elbow = sc.check_row(row(3, "ELBOW 90", size="3", mat="A 234 GR. WPB", rs="SCH XS", ef="BE", std="B 16.9"),
                         SPEC, MAPPING, CFG)
    sch = next(c for c in elbow["checks"] if c["check"] == "schedule")
    assert sch == {"check": "schedule", "workbook": ["XS"], "spec": ["STD"], "ok": False}
    big = sc.check_row(row(4, "WN FLANGE", size="30", mat="A 105", rs="150#, SCH STD", ef="RF, 125AARH",
                           std="B 16.5"), SPEC, MAPPING, CFG)
    assert [c["check"] for c in big["checks"] if not c["ok"]] == ["standard"]
    outside = sc.check_row(row(5, "SPCR & BLIND", size="3", mat="A 105", rs="150#", ef="FF", std="B 16.48"),
                           SPEC, MAPPING, CFG)
    assert outside["status"] == "not_in_spec" and "outside" in outside["reason"]
    bolt = sc.check_row(row(6, "STUD BOLTS", size='3/4" x 110 LG', mat="BOLT:A307 GR. B, NUT:A563 GR. B",
                            std="B 18.2"), SPEC, MAPPING, CFG)  # no size check: the bolt diameter is not a pipe size
    assert bolt["status"] == "mismatch" and [c["check"] for c in bolt["checks"] if not c["ok"]] == ["material"]
    unmapped = sc.check_row(row(7, "VALVE", size="2"), SPEC, MAPPING, CFG)
    assert unmapped["status"] == "not_checkable" and "not mapped" in unmapped["reason"]
    other_class = sc.check_row({**row(8, "PIPE", size="1"), "attributes": {"cls": "Z9", "size": "1"}}, SPEC, MAPPING,
                               CFG)
    assert other_class["status"] == "not_in_spec" and "class Z9" in other_class["reason"]


def test_mapping_validation_catches_a_class_pattern_that_misses_the_classes():
    sigs = [{"headers": ["Item", "Lo", "Hi", "Sch", "Mat", "Desc", "Std"]}]
    m = {"spec": {**F, "signature": 1, "class_pattern": r"JOB No\. (\S+)"}, "attributes": {"class": "cls", "size": "size"},
         "items": [{"workbook_item": "PIPE", "spec_items": ["PIPE"], "size_check": True}]}
    heads = {1: ["JOB No. B224-6 PIPING MATERIAL SPECIFICATION Pipe Class : C1 Sheet 4"]}
    errs = sc.validate_mapping(m, sigs, {"cls", "size"}, {"PIPE"}, {"PIPE"}, {"C1"}, heads)
    assert any("class_pattern captures" in e for e in errs)
    m["spec"]["class_pattern"] = r"Pipe Class : (\S+)"
    assert sc.validate_mapping(m, sigs, {"cls", "size"}, {"PIPE"}, {"PIPE"}, {"C1"}, heads) == []
    m["spec"]["pipe_items"] = []
    assert any("pipe_items" in e for e in sc.validate_mapping(m, sigs, {"cls", "size"}, {"PIPE"}, {"PIPE"}, {"C1"}, heads))
    m["items"] = []
    assert any("items missing" in e for e in sc.validate_mapping(m, sigs, {"cls", "size"}, {"PIPE"}, {"PIPE"}))


def test_seed_matches_code_defaults():
    from pathlib import Path

    import yaml

    doc = yaml.safe_load((Path(__file__).resolve().parents[2] / "config/seed/copilot/spec_check.yaml").read_text())
    assert doc["rulesets"][0]["rules"][0]["then"] == sc.DEFAULTS
    p = doc["prompts"][0]
    assert p["system_prompt"].strip() == sc.SYSTEM_PROMPT.strip() and p["output_schema"] == sc.MAPPING_SCHEMA


def test_reports(tmp_path):
    from openpyxl import load_workbook

    findings = [{**sc.check_row(row(1, "PIPE", size="1 1/2", mat="A 106 GR. B", rs="SCH XS", ef="BE", std="B 36.10"),
                                SPEC, MAPPING, CFG), "sheet": "COT"},
                {**sc.check_row(row(2, "VALVE", size="2"), SPEC, MAPPING, CFG), "sheet": "COT"}]
    res = {"summary": {"rows": 2, "status": {"mismatch": 1, "not_checkable": 1}, "mismatch_checks": {"end": 1}},
           "findings": findings}
    md = sc.report_markdown(res)
    assert "| 1 | PIPE |" in md and "end: workbook ['BE'] vs spec ['PE']" in md
    sc.report_xlsx(res, tmp_path / "r.xlsx")
    wb = load_workbook(tmp_path / "r.xlsx")
    assert wb.sheetnames == ["Summary", "Rows"] and wb["Rows"].max_row == 3
    assert wb["Rows"]["F2"].value == "mismatch" and wb["Rows"]["I2"].value == 7
