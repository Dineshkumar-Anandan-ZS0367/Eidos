"""Evaluation harness: metrics on a tiny fixture with fake retrieval / agent results (no DB, no models)."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

from eidos.rag import eval as ev

HERE = Path(__file__).resolve().parent

GOLD = ev.normalize_gold({"questions": [
    {"id": "q1", "question": "level transmitter?", "gold_pages": [3],
     "gold_regions": [{"page": 3, "bbox": {"x0": 0, "y0": 0, "x1": 0.5, "y1": 0.5}}], "domains": ["instrumentation"]},
    {"id": "q2", "question": "cable schedule?", "gold_pages": [1, 2], "gold_objects": ["obj-a"],
     "domains": ["electrical"]},
    {"id": "q3", "question": "not answerable?", "expect_insufficient": True},
]})


def fake_retrieval(q, k):
    items = {
        "q1": [{"page_number": 5}, {"page_number": 3, "bbox": {"x0": 0, "y0": 0, "x1": 0.5, "y1": 0.4}},
               {"page_number": 7}],
        "q2": [{"page_number": 2, "id": "obj-a"}, {"page_number": 9}, {"page_number": 1}],
        "q3": [{"page_number": 4}],
    }[q["id"]]
    return {"items": items, "answer": None, "citations": None, "abstained": None, "model_calls": 0}


def fake_agent(q, k):
    if q["id"] == "q3":
        return {"items": [], "answer": "The documents do not contain this.", "citations": [], "abstained": True,
                "model_calls": 2}
    cits = {"q1": [{"page_number": 3}], "q2": [{"page_number": 2}, {"page_number": 9}]}[q["id"]]
    answer = "The level transmitter is LT-101 [1]. It is located near the crude drum."
    return {"items": [{"page_number": c["page_number"]} for c in cits], "answer": answer, "citations": cits,
            "abstained": False, "model_calls": 3}


def test_metric_primitives():
    assert ev.iou({"x0": 0, "y0": 0, "x1": 0.5, "y1": 0.5}, {"x0": 0, "y0": 0, "x1": 0.5, "y1": 0.4}) \
        == pytest.approx(0.8)
    assert ev.iou([0, 0, 1, 1], None) == 0.0
    pm = ev.page_metrics([5, 3, 7], [3], 2)
    assert pm == {"recall": 1.0, "mrr": 0.5, "ndcg": pytest.approx(1 / math.log2(3))}
    pm = ev.page_metrics([2, 9, 1], [1, 2], 2)
    assert pm["recall"] == 0.5 and pm["mrr"] == 1.0
    assert pm["ndcg"] == pytest.approx(1.0 / (1.0 + 1.0 / math.log2(3)))
    assert ev.unsupported_rate("Short. The level transmitter is LT-101 [1]. It sits near the crude drum.") == 0.5
    assert ev.citation_metrics([{"page_number": 2}, {"page_number": 9}], [1, 2]) == {"correct": False,
                                                                                      "precision": 0.5}


def test_run_eval_with_fake_modes():
    rep = ev.run_eval(GOLD, "vid-x", ["lexical", "visual", "agent"], k=2,
                      runners={"lexical": fake_retrieval, "agent": fake_agent,
                               "visual": "not available: no visual index for this version"})
    lex = rep["modes"]["lexical"]
    assert lex["available"] and lex["n_answerable"] == 2
    m = lex["metrics"]
    assert m["recall@2"] == pytest.approx(0.75) and m["mrr"] == pytest.approx(0.75)
    assert m["ndcg@2"] == pytest.approx(round((1 / math.log2(3) + 1 / (1 + 1 / math.log2(3))) / 2, 4))
    assert m["region_recall"] == 1.0 and m["object_recall"] == 1.0
    assert m["citation_correctness"] is None and m["abstention_accuracy"] is None
    assert m["recall_by_domain"] == {"electrical": 0.5, "instrumentation": 1.0}
    assert m["latency_ms_p95"] is not None and m["errors"] == 0
    assert rep["modes"]["visual"] == {"available": False, "reason": "not available: no visual index for this version"}
    ag = rep["modes"]["agent"]["metrics"]
    assert ag["citation_correctness"] == 0.5 and ag["citation_precision"] == 0.75
    assert ag["abstention_accuracy"] == 1.0 and ag["unsupported_claim_rate"] == 0.5 and ag["model_calls"] == 8
    text = ev.format_report(rep)
    assert "lexical" in text and "not available" in text


def test_failing_question_is_counted_not_fatal():
    def flaky(q, k):
        if q["id"] == "q2":
            raise RuntimeError("boom")
        return fake_retrieval(q, k)

    rep = ev.run_eval(GOLD, "vid-x", ["combined"], k=2, runners={"combined": flaky})
    m = rep["modes"]["combined"]["metrics"]
    assert m["errors"] == 1 and m["recall@2"] == pytest.approx(0.5)


def test_missing_modules_make_modes_unavailable(monkeypatch):
    monkeypatch.setitem(sys.modules, "eidos.rag.retrieval_service", None)
    monkeypatch.setitem(sys.modules, "eidos.rag.agent", None)
    runners = ev.default_runners("vid-x", ["lexical", "visual", "agent"])
    assert all(isinstance(v, str) and v.startswith("not available") for v in runners.values())
    rep = ev.run_eval(GOLD, "vid-x", ["text", "agent"], runners=runners)
    assert rep["modes"]["text"]["available"] is False and rep["modes"]["agent"]["available"] is False
    with pytest.raises(ValueError):
        ev.run_eval(GOLD, "vid-x", ["nonsense"], runners={})


def test_sample_gold_set_parses():
    gold = ev.load_gold(HERE / "eval_sample.yaml")
    assert [q["id"] for q in gold][:2] == ["q_level_transmitter", "q_cable_schedule"]
    assert gold[0]["gold_regions"][0]["bbox"]["x1"] == 0.34 and gold[-1]["expect_insufficient"] is True


def test_cli_rag_eval_json(monkeypatch, tmp_path):
    import json

    import typer
    from typer.testing import CliRunner

    from eidos.rag import eval_commands

    monkeypatch.setattr(ev, "default_runners", lambda vid, modes: {m: fake_retrieval for m in modes})
    app = typer.Typer()
    eval_commands.register(app)

    @app.command("noop")
    def _noop():  # a second command keeps typer in multi-command mode
        pass

    out = tmp_path / "r.json"
    r = CliRunner().invoke(app, ["rag-eval", "--set", str(HERE / "eval_sample.yaml"), "--version", "vid-x",
                                 "--modes", "lexical,combined", "--k", "3", "--json", "--out", str(out)])
    assert r.exit_code == 0, r.output
    rep = json.loads(r.output)
    assert set(rep["modes"]) == {"lexical", "combined"} and json.loads(out.read_text())["k"] == 3
