"""BOQ metrics over persisted answers: answerable accuracy apart from abstention correctness (a blank needs a valid
proof), unsupported rate, attribution, coverage, cost per row, breakdowns, the report, and RAGAS reported as not
computed (with the reason) when no judge model is configured."""

from __future__ import annotations

from boq_synth import (
    HV,
    MV,
    SCOPE,
    VERSION,
    FakeRetriever,
    accept_all,
    build_workbook,
    fake_adjudicate,
    row_of,
    text_reply,
)

from eidos.copilot import graph as cell_graph
from eidos.copilot.boq_agent import graph as row_graph
from eidos.copilot.boq_agent import runtime
from eidos.copilot.boq_agent.metrics import custom, ragas_adapter, report

KEY = """sheet,cell,expected,status,unit,pages,field,section,modality,complexity,verified,split
Sheet1,D{r31},1200,value,m,1,qty,power_cable,table,simple,false,dev
Sheet1,D{r312},,not_in_evidence,,,qty,power_cable,table,simple,false,dev
Sheet1,K{r31},,not_in_evidence,,,remarks,power_cable,text,simple,false,dev
Sheet1,G{r31},,not_in_evidence,,,unit_rate,power_cable,text,simple,false,heldout
Sheet1,D{r14},,not_in_evidence,,,qty,junction_box,table,simple,false,heldout
"""


def test_metrics_and_report(db, fake_chat, tmp_path, monkeypatch):
    wb, rows = build_workbook(f"met{id(object())}")
    cell_graph.OVERRIDES["retrieve"] = FakeRetriever([HV, MV, SCOPE])
    cell_graph.OVERRIDES["retrieve_visual"] = FakeRetriever([])
    cell_graph.OVERRIDES["adjudicate"] = fake_adjudicate
    runtime.OVERRIDES["reasoning"] = fake_chat(boq_text_fields=text_reply)
    runtime.OVERRIDES["critic"] = fake_chat(boq_critic=accept_all)
    opts = {"refine_queries": False, "investigate": False}
    for key in ("3.1", "5.2", "14"):
        row_graph.run_row(rows[row_of(key)], [VERSION], options=opts)
    key = tmp_path / "key.csv"
    key.write_text(KEY.format(r31=row_of("3.1"), r312=row_of("5.2"), r14=row_of("14")))
    res = custom.evaluate(str(wb.id), key)
    o = res["overall"]
    assert o["key_cells"] == 5 and o["value_cells"] == 1 and o["unmatched"] == 0
    # 3.1 found 1200; 5.2 (LV 3C X 240 under "650 / 1100 V") does not take the MV cable's 800 m (6.6 kV)
    by_cell = {r["cell"]: r for r in res["cells"]}
    assert by_cell[f"D{row_of('3.1')}"]["correct_tol"] and o["answerable_accuracy"] == 1.0
    assert by_cell[f"D{row_of('5.2')}"]["value"] is None
    # abstentions: LV cable qty, remarks, unit_rate (no commercial source), JB qty - each with a valid proof
    assert o["abstention_correctness"] == 1.0 and o["abstained_without_proof"] == 0.0
    assert o["unsupported_rate"] == 0.0
    assert o["attribution_accuracy"] == 1.0                 # 1200 cites page 1
    assert o["evidence_coverage"] >= 0.5
    assert res["costs"]["rows"] == 3 and res["costs"]["query_plan_completeness"] == 1.0
    assert res["costs"]["queries"]["mean"] >= 5
    assert set(res["by_field"]) == {"qty", "remarks", "unit_rate"}
    assert res["key_unverified_rows"] == 5
    dev = custom.evaluate(str(wb.id), key, split="dev")
    assert dev["overall"]["key_cells"] == 3
    # RAGAS without a judge model: not computed, with the reason - never 0
    monkeypatch.setattr(ragas_adapter, "judge_llm", lambda *a, **k: (None, {"reason": "no judge provider"}))
    full = report.run(str(wb.id), key)
    rm = full["ragas"]["metrics"]
    assert rm["faithfulness"] == {"computed": False, "reason": "no judge provider"}
    assert rm["multimodal_faithfulness"]["computed"] is False
    ss = ragas_adapter.samples(full["cells"])
    s31 = next(s for s in ss if s["cell"] == f"D{row_of('3.1')}")
    assert s31["response"] == "1200 m" and s31["reference"] == "1200 m" and s31["retrieved_contexts"]
    md = report.markdown(full)
    assert "not verified by an engineer" in md and "| answerable_accuracy |" in md and "not computed" in md
