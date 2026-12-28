"""GET /api/usage/* over synthetic rows: chat answers (both engines), usage events, query logs, pipeline runs,
Copilot caches. Checks the numbers, the version filter, honest "not tracked" values and input validation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from eidos import usage

NOW = datetime.now(UTC).replace(microsecond=0)
TODAY = NOW.date().isoformat()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    with TestClient(create_app()) as c:
        yield c


def _doc(s, title: str):
    from eidos.db.models import Document, DocumentVersion

    d = Document(filename=f"{title}.pdf", title=title, checksum_sha256=uuid.uuid4().hex, storage_uri="x",
                 size_bytes=1)
    s.add(d)
    s.flush()
    v = DocumentVersion(document_id=d.id, checksum=uuid.uuid4().hex, source_uri="x")
    s.add(v)
    s.flush()
    return str(v.id)


def _answer(s, cs, *, engine, latency, vid=None, steps=None, insufficient=False, sources=(), mode=None,
            at=None, error=None):
    from eidos.db.models import ChatMessage

    at = at or NOW - timedelta(minutes=5)
    scope = {"scope_mode": "explicit" if vid else "all", "scope_version_id": vid,
             "scope_version_ids": [vid] if vid else None}
    s.add(ChatMessage(session_id=cs.id, role="user", content="q", meta=scope, created_at=at - timedelta(seconds=1)))
    meta = {"engine": engine, "latency_ms": latency, **scope}
    if mode:
        meta["answer_mode"] = mode
    if error:
        meta["error"] = error
    if engine == "evidence":
        meta["evidence"] = {"steps": steps or [], "insufficient_evidence": insufficient, "turns": 2}
    m = ChatMessage(session_id=cs.id, role="assistant", content="a", meta=meta, created_at=at,
                    sources=[{"n": i + 1, "page_link": {"vid": v, "page": 1}} for i, v in enumerate(sources)])
    s.add(m)
    s.flush()
    return str(m.id)


@pytest.fixture
def data():
    from eidos.db.models import (
        ChatSession,
        PipelineRun,
        QueryLog,
        QueryPlanCache,
        RetrievalCache,
        RunEvent,
        VectorIndexReference,
    )
    from eidos.db.session import session_scope

    with session_scope() as s:
        va, vb = _doc(s, "Pack A"), _doc(s, "Pack B")
        cs = ChatSession(title="t", engine="evidence")
        s.add(cs)
        s.flush()
        steps = [{"n": 1, "tool": "plan", "summary": "intent x"},
                 {"n": 2, "tool": "sheet_titles", "summary": "sheet titles naming the subject → 2 page(s)"},
                 {"n": 3, "tool": "search_text", "summary": "text → 4"},
                 {"n": 4, "tool": "inspect_visual", "summary": "vision check of E1"}]
        m_ev = _answer(s, cs, engine="evidence", latency=4000, vid=va, steps=steps, sources=[va, va, vb])
        _answer(s, cs, engine="evidence", latency=6000, vid=va, insufficient=True,
                steps=[{"n": 1, "tool": "sheet_titles", "summary": "sheet titles naming the subject → 0 page(s)"}])
        _answer(s, cs, engine="toc", latency=1000, vid=vb, sources=[vb])
        _answer(s, cs, engine="toc", latency=2000, vid=vb)  # no sources -> insufficient (Standard proxy)
        _answer(s, cs, engine="toc", latency=0, mode="upload_ack")  # not a question
        _answer(s, cs, engine="toc", latency=900, at=NOW - timedelta(days=60))  # outside the default range
        s.add(QueryLog(document_version_id=uuid.UUID(vb), query_text="q", latency_ms=5,
                       plan={"retrieval": {"hits": {"semantic": 3, "fulltext": 0}}}))
        run = PipelineRun(document_version_id=uuid.UUID(va), state="completed",
                          progress={"stages": {"render": {"done": 10, "total": 10}, "toc": {"done": 4}}})
        s.add(run)
        s.flush()
        t0 = NOW - timedelta(hours=1)
        s.add_all([RunEvent(run_id=run.id, event="stage_started", stage="render", at=t0),
                   RunEvent(run_id=run.id, event="stage_finished", stage="render", at=t0 + timedelta(seconds=30),
                            detail={"ok": True})])
        s.add(VectorIndexReference(qdrant_collection="cop_visual", qdrant_point_id=uuid.uuid4(), vector_type="visual",
                                   representation="page_image", model_name="colqwen", unit_kind="page_image",
                                   document_version_id=uuid.UUID(va), indexing_status="indexed"))
        s.add(QueryPlanCache(key="k1", plan={}, hits=3, approved=True))
        s.add(QueryPlanCache(key="k2", plan={}, hits=0))
        s.add(RetrievalCache(key="r1", plan_key="k1", results=[]))
    with usage.context(source="chat", message_id=m_ev, version_id=va):
        usage.record("llm_call", role="reasoning", provider="default_llm", model="big", prompt_tokens=1000,
                     completion_tokens=100, latency_ms=2000)
        usage.record("llm_call", role="vision", provider="default_vlm", model="eye", prompt_tokens=500,
                     completion_tokens=20, latency_ms=3000)
        usage.record("llm_call", role="reasoning", provider="default_llm", model="big", ok=False, error="HTTP 500",
                     latency_ms=100)
        usage.record_retrieval({"fulltext": 2, "table_row": 0, "semantic": 0}, engine="evidence")
        usage.record_retrieval({"visual": 5, "visual_grounded": 1}, engine="evidence")
        usage.record("agent_step", name="search_text")
    usage.record("embedding", role="visual_embedding", provider="colqwen", model="colqwen", count=1700, source="pipeline")
    usage.record("cache", name="retrieval_cache", count=1, source="copilot")
    usage.record("cache", name="retrieval_cache", count=0, source="copilot")
    usage.flush()
    return {"va": va, "vb": vb, "m_ev": m_ev}


def test_summary_sections(client, data):
    r = client.get("/api/usage/summary")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["tracking"]["usage_events"] is True and j["tracking"]["events_in_range"] >= 8

    ai = j["ai"]
    assert ai["tracked"] is True
    assert ai["totals"]["calls"] == 4 and ai["totals"]["errors"] == 1
    assert ai["totals"]["prompt_tokens"] == 1500 and ai["totals"]["completion_tokens"] == 120
    roles = {r["role"]: r for r in ai["by_role"]}
    assert roles["reasoning"]["calls"] == 2 and roles["vision"]["prompt_tokens"] == 500
    assert roles["visual_embedding"]["units"] == 1700 and roles["visual_embedding"]["tokens_tracked"] is False
    assert roles["verifier"]["calls"] == 0  # every role is listed, zero when unused
    assert {m["model"] for m in ai["by_model"]} >= {"big", "eye", "colqwen"}

    an = j["analytics"]
    assert an["answers"] == 4 and an["engine_split"] == {"toc": 2, "evidence": 2}
    assert an["by_engine"]["evidence"]["insufficient"] == 1
    assert an["by_engine"]["toc"]["insufficient"] == 1
    assert an["insufficient_rate"] == 0.5
    assert an["latency"]["p50_ms"] == 3000.0
    top = {d["title"]: d for d in an["top_documents"]}
    assert top["Pack A"]["citations"] == 2 and top["Pack B"]["citations"] == 2

    ret = {c["channel"]: c for c in j["retrieval"]["channels"]}
    assert ret["lexical"]["calls"] == 1 and ret["lexical"]["results"] == 2 and ret["lexical"]["hit_rate"] == 1.0
    assert ret["text"]["calls"] == 1 and ret["text"]["nonempty"] == 0
    assert ret["visual"]["results"] == 6
    assert ret["sheet_title"]["calls"] == 2 and ret["sheet_title"]["nonempty"] == 1
    assert ret["graph"]["calls"] == 0
    sig = {r["signal"]: r for r in j["retrieval"]["query_log_signals"]}
    assert sig["semantic"]["nonempty"] == 1 and sig["fulltext"]["nonempty"] == 0
    cache = j["retrieval"]["copilot_cache"]
    assert cache["plan_cache"]["entries"] == 2 and cache["plan_cache"]["hits"] == 3
    assert cache["plan_cache"]["hit_rate"] == 0.6
    assert cache["retrieval_cache"]["tracked"] is True and cache["retrieval_cache"]["hit_rate"] == 0.5

    ag = j["agents"]
    assert ag["evidence_answers"] == 2 and ag["vision_inspections"] == 1
    assert ag["steps_per_answer"]["max"] == 4
    tok = {t["engine"]: t for t in ag["tokens_per_answer"]}
    assert tok["evidence"]["prompt_tokens"] == 1500 and tok["evidence"]["llm_calls"] == 3
    assert ag["copilot"]["runs"] == 0

    pl = j["pipeline"]
    assert pl["runs"] == 1 and pl["pages_processed"] == 10
    st = {r["stage"]: r for r in pl["stages"]}
    assert st["render"]["avg_s"] == 30.0
    assert pl["visual_units_total"] == 1


def test_summary_version_filter(client, data):
    j = client.get("/api/usage/summary", params={"version_id": data["vb"]}).json()
    assert j["analytics"]["answers"] == 2 and j["analytics"]["engine_split"] == {"toc": 2, "evidence": 0}
    assert j["ai"]["totals"]["calls"] == 0  # the model calls were attributed to Pack A
    assert j["pipeline"]["runs"] == 0


def test_summary_date_range(client, data):
    old = (datetime.now(UTC) - timedelta(days=60)).date().isoformat()
    j = client.get("/api/usage/summary", params={"from": old, "to": old}).json()
    assert j["analytics"]["answers"] == 1 and j["ai"]["totals"]["calls"] == 0
    assert j["range"]["days"] == 1


def test_timeseries(client, data):
    r = client.get("/api/usage/timeseries", params={"metric": "questions", "from": TODAY, "to": TODAY})
    assert r.status_code == 200
    j = r.json()
    assert len(j["buckets"]) == 1
    assert {s["key"]: s["values"] for s in j["series"]} == {"toc": [2.0], "evidence": [2.0]}
    j = client.get("/api/usage/timeseries", params={"metric": "tokens"}).json()
    assert len(j["buckets"]) == 30
    assert {s["key"]: sum(s["values"]) for s in j["series"]} == {"prompt": 1500.0, "completion": 120.0}
    j = client.get("/api/usage/timeseries", params={"metric": "llm_calls", "bucket": "hour", "from": TODAY,
                                                    "to": TODAY}).json()
    assert j["bucket"] == "hour" and len(j["buckets"]) == 24
    for m in ("latency", "retrieval", "agent_steps", "pipeline"):
        assert client.get("/api/usage/timeseries", params={"metric": m}).status_code == 200
    assert client.get("/api/usage/metrics").json()["metrics"]


def test_validation(client):
    assert client.get("/api/usage/summary", params={"from": "yesterday"}).status_code == 422
    assert client.get("/api/usage/summary", params={"version_id": "nope"}).status_code == 422
    assert client.get("/api/usage/timeseries", params={"metric": "nope"}).status_code == 422


def test_empty_database_is_honest(client):
    j = client.get("/api/usage/summary").json()
    assert j["ai"]["totals"]["calls"] == 0 and j["ai"]["totals"]["tokens_tracked"] is False
    assert j["analytics"]["insufficient_rate"] is None
    assert j["retrieval"]["copilot_cache"]["retrieval_cache"]["tracked"] is False
    assert j["agents"]["steps_per_answer"]["avg"] is None
