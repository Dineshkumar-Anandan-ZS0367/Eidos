"""Per-run model settings: a Copilot run may use other providers than the app profile (pilot qwen9b vs qwen38)
without changing the profile; keys are whitelisted, providers must exist, and they apply to the worker only."""

from __future__ import annotations

import pytest

from eidos.copilot import caches, runner


def test_clean_options_validates_run_settings():
    o = runner._clean_options({"settings": {"reasoning_provider": "default_llm", "vision_provider": "default_vlm"}})
    assert o["settings"] == {"reasoning_provider": "default_llm", "vision_provider": "default_vlm"}
    with pytest.raises(runner.RunInvalid, match="not allowed"):
        runner._clean_options({"settings": {"base_url": "http://x"}})
    with pytest.raises(runner.RunInvalid, match="unknown provider"):
        runner._clean_options({"settings": {"reasoning_provider": "no_such_provider"}})
    with pytest.raises(runner.RunInvalid, match="launch=process"):
        runner._clean_options({"settings": {"reasoning_provider": "default_llm"}, "launch": "thread"})


def test_run_overrides_apply_only_while_set():
    base = caches.copilot_settings()["reasoning_provider"]
    try:
        caches.set_run_overrides({"reasoning_provider": "qwen_pilot", "secret": "x"})
        cfg = caches.copilot_settings()
        assert cfg["reasoning_provider"] == "qwen_pilot" and "secret" not in cfg
        assert caches.copilot_settings(overrides={"reasoning_provider": "y"})["reasoning_provider"] == "y"
    finally:
        caches.set_run_overrides(None)
    assert caches.copilot_settings()["reasoning_provider"] == base


def test_workbook_settings_follow_run_overrides():
    """The schema proposal reads eidos.copilot.workbook.copilot_settings: a run's / the CLI's reasoning provider
    must reach it (it used to fall back to the profile's default model)."""
    from eidos.copilot.workbook import copilot_settings as wb_settings

    base = wb_settings().get("reasoning_provider")
    try:
        caches.set_run_overrides({"reasoning_provider": "qwen_pilot"})
        assert wb_settings()["reasoning_provider"] == "qwen_pilot"
    finally:
        caches.set_run_overrides(None)
    assert wb_settings().get("reasoning_provider") == base


def test_sheet_notes_reach_requirements_as_context_only():
    """Approved sheet notes travel with every requirement of the sheet (attributes.notes) for the planner /
    adjudicator / calculator, but are neither an attribute constraint nor an identifier source."""
    import io

    import openpyxl

    from eidos.copilot import planner
    from eidos.copilot.contracts import ColumnRole, SheetSchema, WorkbookSchemaProposal
    from eidos.copilot.requirements import build_requirements
    from eidos.copilot.workbook.parser import parse_workbook

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Breakup"
    ws.append(["Sl No.", "TITLE", "WEIGHT(kg)"])
    ws.append([1, "SHELL PLATE LAYOUT (020-T-1001 ~ 1012)", None])
    ws.append([2, "ROOF NOZZLE DETAIL (020-T-1001 ~ 1012)", None])
    buf = io.BytesIO()
    wb.save(buf)
    note = "Weight per ONE tank; the list is 020-T-9997 ~ 9999"
    prop = WorkbookSchemaProposal(sheets=[SheetSchema(
        sheet_name="Breakup", table_type="weight_breakup", header_rows=[1], data_start_row=2, data_end_row=3,
        hierarchy={"mode": "numbering", "include_unitless_items": True}, notes=[note],
        columns=[ColumnRole(column="A", role="serial"), ColumnRole(column="B", role="description"),
                 ColumnRole(column="C", role="quantity", header="WEIGHT(kg)", target=True)])])
    reqs = build_requirements("wb", prop, parse_workbook(buf.getvalue()))
    assert len(reqs) == 2 and all(r.attributes.get("notes") == [note] for r in reqs)
    assert all(r.unit_normalized == "kg" for r in reqs)
    assert "notes" not in planner.attribute_constraints(reqs[0], {})
    cfg = {**planner.planner_settings()[0], "identifier_sources": ["description", "attributes"]}
    plan = planner.deterministic_plan(reqs[0], cfg)
    assert any("1001" in str(i) for i in plan.identifiers)
    assert not any("9999" in str(i) for i in plan.identifiers)


def test_allocation_is_single_flight_for_a_sibling_group():
    """Sibling rows answered in parallel must share ONE allocation decision: two separate model answers let two
    rows count the same instruments (seen in a real run: both radar rows counted all 30 level transmitters)."""
    import json
    import threading
    import time
    import uuid as _uuid

    from eidos.copilot import census

    calls = []

    class Slow:
        def chat(self, messages, **kw):
            from eidos.providers.openai_compat import ChatResult

            calls.append(1)
            time.sleep(0.2)  # long enough for every thread to be waiting
            n = len(calls)
            d = {"assignments": [{"sheet": "DS-1", "row": "R11" if n == 1 else "R24", "why": f"call {n}"}],
                 "reason": f"call {n}"}
            return ChatResult(json.dumps(d), d, {}, "fake", 0.0, 1)

    key = "census:alloc:test:" + _uuid.uuid4().hex[:12]
    results = []

    def one():
        results.append(census._decide_allocation(key, type("R", (), {"id": "x"})(), "{}", {"DS-1"}, {"R11", "R24"},
                                                 Slow(), {"grammar_version": 1}, True))

    threads = [threading.Thread(target=one) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1
    assert {r["assignments"]["DS-1"] for r in results} == {"R11"}


def test_census_provider_routes_only_the_census_calls():
    from eidos.copilot import caches, census

    try:
        caches.set_run_overrides({"census_provider": "default_llm"})
        _cl, model = census.census_llm(None)
        assert model.startswith("default_llm:")
        assert caches.copilot_settings()["census_provider"] == "default_llm"
    finally:
        caches.set_run_overrides(None)
    assert caches.copilot_settings().get("census_provider") is None
