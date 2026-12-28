"""HITL #2: corrections, viewer edits and rejects become reason-coded notes on the template and pack scopes; the
AI value and the corrected value never reach memory; a memory failure never fails the decision."""

from __future__ import annotations

import hashlib
import uuid

import pytest
from sqlalchemy import select

from eidos.copilot import answers
from eidos.copilot.contracts import EngineeringAnswerModel, EvidenceItem
from eidos.copilot.workbook import schema_agent as sa
from eidos.db.session import session_scope
from eidos.memory import service as m


def _doc(name: str) -> tuple[str, str]:
    """A synthetic Document + DocumentVersion -> (document_id, version_id)."""
    from eidos.db.models import Document, DocumentVersion

    did, vid = uuid.uuid4(), uuid.uuid4()
    with session_scope() as s:
        s.add(Document(id=did, filename=f"{name}.pdf", title=name, checksum_sha256=hashlib.sha256(
            did.bytes).hexdigest(), storage_uri=f"mem://{did}", size_bytes=1))
        s.flush()
        s.add(DocumentVersion(id=vid, document_id=did, checksum=hashlib.sha256(vid.bytes).hexdigest(),
                              source_uri=f"mem://{vid}"))
    return str(did), str(vid)


@pytest.fixture
def case(stored):
    """An approved synthetic civil workbook, one ADMIN BLDG requirement, an evidence document and a factory for
    the AI answer (value, evidence) -> answer id."""
    from eidos.copilot.requirements import normalize

    wb = stored("civil")
    sa.approve_schema(wb.id, sa.propose_schema(wb.id, use_llm=False), "ana", None)
    reqs = normalize(wb.id)
    req = next(r for r in reqs if r.sheet_name == "General Civil" and r.status == "pending"
               and (r.target or {}).get("writable") and (r.dimension or {}).get("label") == "ADMIN BLDG")
    doc_id, ver_id = _doc("civil-drawings")

    def answer(value, *, unit="Cum", evidence=True, status="supported") -> str:
        ev = [EvidenceItem(ref_kind="object", ref_id=str(uuid.uuid4()), document_version_id=ver_id,
                           doc_number="020-C-2001", page_id=str(uuid.uuid4()), page_number=4, source_type="table",
                           source_text=f"{req.description_raw} {value} {unit}", retrieval_method="lexical",
                           score=0.9, extracted={"value": value, "unit": unit})] if evidence else []
        model = EngineeringAnswerModel(
            requirement_id=req.id, value={"value": value, "unit": unit} if value is not None else None,
            status=status if value is not None else "not_found",
            basis="direct_extraction" if value is not None else "not_found", evidence=ev, confidence=0.8)
        return answers.persist(model, plan_key="p", retrieval_key="r", answer_key=str(uuid.uuid4()))

    from types import SimpleNamespace

    return SimpleNamespace(wb=wb, req=req, doc_id=doc_id, ver_id=ver_id, answer=answer,
                           sig=sa.approved_schema(wb.id)[0].header_signature)


def _corrections(scope_kind=None) -> list[dict]:
    with session_scope() as s:
        items = m.list_entries(s, scope_kind=scope_kind)["items"]
    return [e for e in items if (e["source"] or {}).get("kind") == "hitl_correction"]


def test_double_count_note_on_template_and_pack_without_values(case, memory_on, h):
    aid = case.answer(1234.5)
    out = answers.correct(aid, {"value": 617.25, "unit": "Cum"}, actor="ana",
                          note="617.25 cum is right; 1,234.5 counted both views of the same slab")
    assert out["status"] == "approved"
    notes = _corrections()
    assert {(n["scope_kind"], n["scope_key"]) for n in notes} == {("template", case.sig), ("pack", case.doc_id)}
    assert {n["topic"] for n in notes} == {"correction_double_count"}
    n = notes[0]
    assert n["status"] == "active" and n["source"]["refs"]["reason"] == "double_count"
    assert "General Civil" in n["content"] and "ADMIN BLDG" in n["content"] and "020-C-2001 p.4" in n["content"]
    assert "counted the same item twice" in n["content"] and "[value]" in n["content"]
    blob = h.all_memory_text()
    for v in ("617.25", "617,25", "1234.5", "1,234.5", "617", "1234"):
        assert v not in blob, v  # the corrected value and the AI value never reach memory
    assert m.value_like(n["content"], m.DEFAULTS) is None


def test_unit_scale_and_value_free_note(case, memory_on, h):
    aid = case.answer(4500, unit="kg")
    answers.correct(aid, {"value": 4.5, "unit": "kg"}, actor="ana", note="should be 4.5")
    notes = _corrections("template")
    assert [n["topic"] for n in notes] == ["correction_unit_scale"]
    assert "4500" not in h.all_memory_text() and "4.5" not in h.all_memory_text()


def test_comment_keyword_gives_wrong_location_through_the_viewer_edit(case, memory_on, h):
    from eidos.copilot import provenance

    aid = case.answer(3709.5)
    assert aid
    cell = case.req.target["cell"]
    provenance.review(str(case.wb.id), case.req.sheet_name, cell, "edit", value=5281.25, unit="Cum",
                      comment="this came from the GATE HOUSE drawing - wrong building", actor="ana")
    notes = _corrections("template")
    assert [n["topic"] for n in notes] == ["correction_wrong_location"]
    assert "another location" in notes[0]["content"] and "GATE HOUSE" in notes[0]["content"]
    blob = h.all_memory_text()
    assert "5281" not in blob and "3709" not in blob


def test_reject_with_revision_comment_and_missing_evidence(case, memory_on):
    aid = case.answer(37)
    answers.reject(aid, actor="ana", note="taken from an old drawing, Rev C supersedes it")
    assert [n["topic"] for n in _corrections("template")] == ["correction_wrong_revision"]
    aid2 = case.answer(None, evidence=False)
    answers.correct(aid2, {"value": 9}, actor="ana", note="found it in the BOQ schedule")
    topics = sorted(n["topic"] for n in _corrections("template"))
    assert topics == ["correction_missing_evidence", "correction_wrong_revision"]
    miss = next(n for n in _corrections() if n["topic"] == "correction_missing_evidence")
    assert miss["scope_kind"] == "template" and "Evidence that misled" not in miss["content"]


def test_memory_off_or_switch_off_learns_nothing(case, h):
    aid = case.answer(200)
    answers.correct(aid, {"value": 100}, actor="ana")
    assert _corrections() == []
    h.set_memory(enabled=True, copilot={"learn_from_corrections": False})
    aid = case.answer(200)
    answers.correct(aid, {"value": 100}, actor="ana")
    assert _corrections() == []


def test_memory_failure_never_fails_or_rolls_back_the_correction(case, memory_on, monkeypatch):
    from eidos.db.models import EngineeringAnswer, HitlApproval

    def boom(*a, **k):
        raise RuntimeError("memory store down")

    monkeypatch.setattr(m, "remember", boom)
    aid = case.answer(200)
    out = answers.correct(aid, {"value": 100}, actor="ana", note="double")
    assert out["status"] == "approved" and out["corrected_value"]["value"] == 100
    with session_scope() as s:
        a = s.get(EngineeringAnswer, uuid.UUID(aid))
        assert a.status == "approved" and a.corrected_value["value"] == 100
        assert s.scalars(select(HitlApproval).where(HitlApproval.target_id == a.id)).all()
    assert _corrections() == []


def test_refused_note_is_logged_not_raised(case, memory_on, monkeypatch, caplog):
    from eidos.copilot import learning

    monkeypatch.setattr(learning, "correction_note", lambda **kw: "the value is 12 kg")  # a value-bearing note
    aid = case.answer(200)
    with caplog.at_level("INFO", logger="eidos.copilot.learning"):
        out = answers.correct(aid, {"value": 100}, actor="ana")
    assert out["status"] == "approved" and _corrections() == []
    assert "refused" in caplog.text
