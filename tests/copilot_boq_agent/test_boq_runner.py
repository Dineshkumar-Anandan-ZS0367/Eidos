"""The fill run routes boq_agent sheets through the row-level agent (one graph run per row, every field of the row
persisted with the run id), keeps per-cell requirements on the per-cell graph, counts progress per cell and resumes
without redoing answered rows."""

from __future__ import annotations

from boq_synth import HV, MV, SCOPE, VERSION, FakeRetriever, accept_all, build_workbook, row_of, text_reply

from eidos.copilot import graph as cell_graph
from eidos.copilot import runner
from eidos.copilot.boq_agent import graph as row_graph
from eidos.copilot.boq_agent import runtime


def test_run_routes_rows_to_the_agent(db, fake_chat, monkeypatch):
    from boq_synth import fake_adjudicate

    wb, rows = build_workbook(f"run{id(object())}")
    cell_graph.OVERRIDES["retrieve"] = FakeRetriever([HV, MV, SCOPE])
    cell_graph.OVERRIDES["retrieve_visual"] = FakeRetriever([])
    cell_graph.OVERRIDES["adjudicate"] = fake_adjudicate
    runtime.OVERRIDES["reasoning"] = fake_chat(boq_text_fields=text_reply)
    runtime.OVERRIDES["critic"] = fake_chat(boq_critic=accept_all)
    calls = []
    real = row_graph.run_row

    def spy(row, *a, **k):
        calls.append((row.row, tuple(k["options"]["fields"])))
        return real(row, *a, **k)

    monkeypatch.setattr(row_graph, "run_row", spy)
    cells = sorted(r["id"] for key in ("3.1", "14") for r in rows[row_of(key)].fields.values())
    opts = {"version_ids": [VERSION], "requirement_ids": cells, "refine_queries": False, "investigate": False}
    run = runner.start_run(str(wb.id), opts, launch="inline")
    run = runner.get_run(run["id"], events=True)
    assert run["state"] == "completed", run
    assert sorted(c[0] for c in calls) == sorted([row_of("3.1"), row_of("14")])
    assert all(len(f) == 7 for _r, f in calls)
    p = run["progress"]
    assert p["total"] == 14 and p["done"] == 14 and p["failed"] == 0
    assert p["by_status"].get("supported", 0) >= 2 and p["by_status"].get("not_found", 0) >= 7
    assert any(e["kind"] == "boq_agent" for e in run["events"])
    # resume: answered rows are not redone; NOT_FOUND cells are retried (runner default) but only their fields
    calls.clear()
    run2 = runner.start_run(str(wb.id), {**opts, "retry_not_found": False}, launch="inline")
    assert runner.get_run(run2["id"], events=False)["state"] == "completed"
    assert calls == []
    run3 = runner.start_run(str(wb.id), opts, launch="inline")
    assert runner.get_run(run3["id"], events=False)["state"] == "completed"
    f31 = dict(calls)[row_of("3.1")]
    assert "qty" not in f31 and "scope_of_supply" not in f31 and "unit_rate" in f31
