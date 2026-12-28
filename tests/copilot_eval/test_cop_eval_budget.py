"""Phase 6: execution budgets (eidos.copilot.budget) and usage stage tags."""

from __future__ import annotations

import threading


def _settings(**budget):
    return {"budget": budget, "max_vlm_calls_per_requirement": 2}


def test_defaults_are_unlimited_except_the_existing_vlm_cap():
    from eidos.copilot import caches
    from eidos.copilot.budget import Budget

    s = caches.copilot_settings()
    assert set(s["budget"]) == {"requirement", "row", "column", "workbook"}
    assert all(v is None for scope in s["budget"].values() for v in scope.values())
    b = Budget.for_run(s, workbook_id="wb", requirement_id="r1")
    assert b.remaining("llm") is None and b.remaining("retrieval") is None
    assert b.remaining("vlm") == s["max_vlm_calls_per_requirement"]  # falls back to today's setting
    assert all(b.charge("llm") for _ in range(100))
    assert "budget" in caches.RUN_SETTING_KEYS


def test_requirement_exhaustion_and_all_or_nothing():
    from eidos.copilot.budget import Budget

    b = Budget.for_run(_settings(requirement={"llm": 3}, workbook={"llm": 10}), workbook_id="wb", requirement_id="r1")
    assert b.charge("llm") and b.charge("llm", 2)
    assert b.remaining("llm") == 0 and not b.charge("llm")
    assert b.used("llm") == 3 and b.used("llm", "workbook") == 3
    b2 = Budget.for_run(_settings(requirement={"llm": 3}, workbook={"llm": 10}), workbook_id="wb", requirement_id="r2")
    assert b2.remaining("llm") == 3
    assert not b2.charge("llm", 4)  # over the requirement limit: nothing charged anywhere
    assert b2.used("llm", "workbook") == 3
    assert b2.charge("vlm") and b2.charge("vlm") and not b2.charge("vlm")  # vlm cap 2 per requirement
    assert b2.charge("unknown_kind", 50)  # a kind without a limit is counted, never refused
    snap = b2.snapshot()
    assert snap["workbook"]["llm"] == {"used": 3, "limit": 10} and snap["requirement"]["vlm"]["used"] == 2


def test_workbook_budget_is_shared_and_resettable():
    from eidos.copilot.budget import Budget

    st = _settings(workbook={"retrieval": 5})
    bs = [Budget.for_run(st, workbook_id="wbX", requirement_id=f"r{i}") for i in range(4)]
    got = [b.charge("retrieval", 2) for b in bs]
    assert got == [True, True, False, False] and bs[3].remaining("retrieval") == 1
    other = Budget.for_run(st, workbook_id="wbY", requirement_id="r0")
    assert other.remaining("retrieval") == 5
    Budget.reset("wbX")
    assert bs[0].remaining("retrieval") == 5 and other.remaining("retrieval") == 5
    # a run id in the settings separates two runs of one workbook
    r1 = Budget.for_run({**st, "run_id": "A"}, workbook_id="wbZ")
    r2 = Budget.for_run({**st, "run_id": "B"}, workbook_id="wbZ")
    assert r1.charge("retrieval", 5) and r2.remaining("retrieval") == 5


def test_row_and_column_scopes():
    from eidos.copilot.budget import Budget

    st = _settings(row={"llm": 2}, column={"llm": 3})
    a = Budget.for_run(st, workbook_id="w", requirement_id="a", row=("S", 7), column=("S", "D"))
    b = Budget.for_run(st, workbook_id="w", requirement_id="b", row=("S", 7), column=("S", "E"))
    c = Budget.for_run(st, workbook_id="w", requirement_id="c", row=("S", 8), column=("S", "D"))
    assert a.charge("llm") and b.charge("llm") and not b.charge("llm")  # row 7 exhausted
    assert c.charge("llm") and c.charge("llm") and not c.charge("llm")  # column D: 1 + 2 = 3


def test_thread_safety():
    from eidos.copilot.budget import Budget

    st = _settings(workbook={"llm": 100})
    ok = []
    lock = threading.Lock()

    def worker(i):
        b = Budget.for_run(st, workbook_id="wbT", requirement_id=f"r{i % 7}")
        for _ in range(20):
            r = b.charge("llm")
            with lock:
                ok.append(r)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sum(ok) == 100 and len(ok) == 320
    assert Budget.for_run(st, workbook_id="wbT").remaining("llm") == 0


def test_usage_events_tagged_by_stage(monkeypatch):
    from eidos import usage
    from eidos.copilot import budget

    monkeypatch.delenv("EIDOS_USAGE_DISABLED", raising=False)
    monkeypatch.setattr(usage, "_ensure_thread", lambda: None)  # keep the events in the queue
    usage.discard()
    assert budget.stage_of("plan") == "query_generation" and budget.stage_of("investigate") == "vision"
    assert budget.stage_of("retrieve") == "retrieval" and budget.stage_of("validate") == "calculation"
    assert set(budget.STAGES) >= {budget.stage_of(n) for n in ("plan", "retrieve", "adjudicate", "investigate",
                                                                "compute")}
    with budget.stage("adjudicate"):
        usage.record("llm_call", role="reasoning", model="m")
        with budget.stage("investigate"):
            usage.record("llm_call", role="vision", model="v")
        usage.record("llm_call", role="reasoning", model="m2", stage="explicit")
    usage.record("retrieval", name="lexical")
    rows = list(usage._queue)
    usage.discard()
    stages = [(r["model"] or r["name"], (r["extra"] or {}).get("stage")) for r in rows]
    assert stages == [("m", "llm_reasoning"), ("v", "vision"), ("m2", "explicit"), ("lexical", None)]
