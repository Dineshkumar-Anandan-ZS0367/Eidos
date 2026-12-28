"""Reading memory: the planner / adjudication / investigation prompts and the plan-cache key. Memory off -> every
prompt and key is byte-identical to the memory-less code; memory on -> template + pack + global notes in the
prompts (marked not evidence) and memory_version in the plan key (and so the retrieval key)."""

from __future__ import annotations

import json
import uuid

import pytest

from eidos.copilot import caches, learning, planner
from eidos.copilot.contracts import AdjudicationResult, EvidenceItem
from eidos.copilot.workbook import schema_agent as sa
from eidos.db.session import session_scope
from eidos.memory import service as m

PLAN_REPLY = {"intent": "volume", "normalized_description": "pcc", "sub_questions": ["find the PCC schedule"],
              "expected_fields": ["volume", "unit"], "strategy": ["lexical", "text"]}

# The user-prompt templates as seeded before memory existed (config/seed/copilot/query.yaml, version 1).
FROZEN = {
    "copilot_query_planner": "Requirement:\n{requirement}\n\nAlready extracted deterministically (keep them):\n"
                             "{deterministic}\n",
    "copilot_evidence_adjudication": (
        "Requirement:\n{requirement}\n\nPlan: intent {intent}; expected fields {expected_fields}; unit {unit}; "
        "location {location};\nattribute constraints {attributes}\n\nEvidence ({n_evidence} handles; same-record "
        "duplicates are already merged):\n{evidence}\n\nReturn {{\"candidates\": [...], \"conflicts\": [...], "
        "\"insufficient\": false, \"missing_fields\": []}}.\n"),
    "copilot_vlm_investigation": (
        "Requirement: {description} (unit {unit}; location {location}; constraints {attributes})\nMissing fields: "
        "{missing_fields}\nWhat this image is: {context}\n\nReturn {{\"found\": true|false, \"values\": [{{\"field\": "
        "\"...\", \"value\": ..., \"unit\": \"...\", \"text_seen\": \"...\"}}],\n\"observation\": \"...\", "
        "\"confidence\": 0..1}}.\n"),
}
HEADER = learning.DEFAULTS["reading"]["header"]


def _approved_reqs(stored, salt: str):
    from eidos.copilot.requirements import normalize

    wb = stored("civil", salt)
    sa.approve_schema(wb.id, sa.propose_schema(wb.id, use_llm=False), "ana", None)
    reqs = [r for r in normalize(wb.id) if r.sheet_name == "General Civil" and r.status == "pending"
            and (r.dimension or {}).get("label")]
    return wb, reqs


def _old_key(req, client) -> str:
    """The plan-cache key exactly as computed before memory existed."""
    settings = caches.copilot_settings()
    cfg, cfg_version = planner.planner_settings()
    return caches.plan_key(planner.plan_inputs(req, settings),
                           planner.plan_versions(settings, cfg, cfg_version, client))


@pytest.fixture
def capture(monkeypatch):
    """Records the variables of every get_prompt call: {prompt_key: [variables]}."""
    import eidos.registry as reg

    seen: dict[str, list[dict]] = {}
    real = reg.get_prompt

    def spy(key, variables, **kw):
        if variables:  # caches.prompt_version asks with {} for the version only
            seen.setdefault(key, []).append(dict(variables))
        return real(key, variables, **kw)

    monkeypatch.setattr(reg, "get_prompt", spy)
    return seen


def _frozen(key: str, variables: dict) -> str:
    vals = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
            for k, v in variables.items() if k != "memory"}
    return FROZEN[key].format_map(vals)


def test_second_workbook_with_same_signature_sees_the_notes_in_the_planner_prompt(stored, memory_on, fake_chat):
    wb1, _ = _approved_reqs(stored, "first")
    wb2, reqs = _approved_reqs(stored, "second")
    with session_scope() as s:
        assert learning.header_signature(s, wb1.id) == learning.header_signature(s, wb2.id)
    client = fake_chat(default=PLAN_REPLY)
    p = planner.plan(reqs[0], client=client)
    user = client.user()
    assert HEADER in user and "NOT evidence" in user
    assert "Sheet 'General Civil' is a location matrix table" in user and "D (ADMIN BLDG)" in user
    assert p.versions["memory"] == learning.context_for(reqs[0]).version != "none"
    assert p.plan_key != _old_key(reqs[0], client)


def test_plan_key_unchanged_when_memory_off_or_empty_and_changes_with_memory(stored, fake_chat, h, capture):
    from eidos.copilot import retrieval

    _wb, reqs = _approved_reqs(stored, "keys")  # memory off: nothing learned
    req = reqs[0]
    client = fake_chat(default=PLAN_REPLY)
    off = planner.plan(req, client=client, use_cache=False)
    assert off.plan_key == _old_key(req, client) and "memory" not in off.versions
    user_off = client.user()
    assert user_off == _frozen("copilot_query_planner", capture["copilot_query_planner"][-1])
    assert capture["copilot_query_planner"][-1]["memory"] == ""
    rkey_off, _ = retrieval.retrieval_cache_key(off, [])

    h.set_memory(enabled=True)  # on, but no active note yet -> nothing changes
    empty = planner.plan(req, client=client, use_cache=False)
    assert empty.plan_key == off.plan_key and "memory" not in empty.versions and client.user() == user_off

    with session_scope() as s:
        sig = learning.header_signature(s, req.workbook_id)
        m.remember(s, m.Scope("template", sig), "Item numbers in column A are displayed text, not floats.",
                   topic="numbering", source={"kind": "hitl_schema"})
    learning.clear_memo()
    on1 = planner.plan(req, client=client, use_cache=False)
    assert on1.plan_key != off.plan_key and on1.versions["memory"] != "none"
    assert "column A are displayed text" in client.user()
    assert retrieval.plan_hash(on1) != retrieval.plan_hash(off)
    assert retrieval.retrieval_cache_key(on1, [])[0] != rkey_off  # the plan feeds the retrieval key

    with session_scope() as s:
        m.remember(s, m.Scope("global", "global"), "Schedules list one row per tag.", topic="tables")
    learning.clear_memo()
    on2 = planner.plan(req, client=client, use_cache=False)
    assert on2.plan_key not in (on1.plan_key, off.plan_key)

    h.set_memory(enabled=False)
    back = planner.plan(req, client=client, use_cache=False)
    assert back.plan_key == off.plan_key and client.user() == user_off
    h.set_memory(enabled=True, copilot={"plan_hints": False})
    assert planner.plan(req, client=client, use_cache=False).plan_key == off.plan_key


def _evidence(req, value=12) -> EvidenceItem:
    return EvidenceItem(ref_kind="page", ref_id=str(uuid.uuid4()), document_version_id=str(uuid.uuid4()),
                        doc_number="020-C-2001", page_id=str(uuid.uuid4()), page_number=4, source_type="table",
                        source_text=f"{req.description_raw} ADMIN BLDG {value} {req.unit_raw or ''}",
                        retrieval_method="lexical", score=0.9,
                        extracted={"location": {"label": "ADMIN BLDG", "match": True}})


def _run_adjudication_and_investigation(req, fake_chat):
    from eidos.copilot import adjudication, investigate

    plan = planner.deterministic_plan(req, planner.planner_settings()[0])
    llm = fake_chat(default={"candidates": [], "insufficient": True, "missing_fields": ["volume"]})
    adj = adjudication.adjudicate_detailed(req, plan, [_evidence(req)], client=llm)
    vision = fake_chat(default={"found": False, "observation": "nothing legible"})
    insufficient = AdjudicationResult(requirement_id=req.id, candidates=[], insufficient=True,
                                      missing_fields=["volume"])
    inv = investigate.investigate_detailed(req, plan, insufficient, evidence=[_evidence(req)], vision_client=vision,
                                           image_loader=lambda *a, **k: b"\x89PNG fake")
    return llm, vision, adj, inv


def test_adjudication_and_investigation_prompts(stored, fake_chat, h, capture):
    _wb, reqs = _approved_reqs(stored, "adj")
    req = reqs[0]
    llm, vision, _adj, inv = _run_adjudication_and_investigation(req, fake_chat)
    assert llm.calls and vision.calls and inv.calls == 1
    for key, client in (("copilot_evidence_adjudication", llm), ("copilot_vlm_investigation", vision)):
        assert client.user() == _frozen(key, capture[key][-1]), key  # byte-identical with memory off
        assert capture[key][-1]["memory"] == ""

    h.set_memory(enabled=True)
    with session_scope() as s:
        m.remember(s, m.Scope("template", learning.header_signature(s, req.workbook_id)),
                   "BOQ volumes for this sheet come from the concrete schedule, not the GA drawing.",
                   topic="sources", source={"kind": "hitl_correction"})
    learning.clear_memo()
    llm2, vision2, adj2, _inv2 = _run_adjudication_and_investigation(req, fake_chat)
    for client in (llm2, vision2):
        u = client.user()
        assert HEADER in u and "concrete schedule, not the GA drawing" in u
    assert adj2.llm.get("memory") == learning.context_for(req).version


def test_memory_rendered_once_per_batch(stored, fake_chat, memory_on, monkeypatch):
    _wb, reqs = _approved_reqs(stored, "batch")
    calls = {"render": 0, "version": 0}
    real_render, real_version = m.render, m.memory_version

    def render(*a, **k):
        calls["render"] += 1
        return real_render(*a, **k)

    def version(*a, **k):
        calls["version"] += 1
        return real_version(*a, **k)

    monkeypatch.setattr(m, "render", render)
    monkeypatch.setattr(m, "memory_version", version)
    learning.clear_memo()
    client = fake_chat(default=PLAN_REPLY)
    for r in reqs[:4]:
        planner.plan(r, client=client, use_cache=False)
        learning.context_for(r)  # what adjudication / investigation read
    assert len(client.calls) == 4 and all(HEADER in client.user(i) for i in range(4))
    assert calls == {"render": 1, "version": 1}


def test_pack_scope_from_evidence_versions(stored, memory_on, fake_chat):
    from test_mem_b_corrections import _doc

    from eidos.db.models import Workbook

    wb, reqs = _approved_reqs(stored, "pack")
    doc_id, ver_id = _doc("pack-drawings")
    with session_scope() as s:
        s.get(Workbook, wb.id).evidence_version_ids = [ver_id]
        m.remember(s, m.Scope("pack", doc_id), "Tank drawings of this pack are numbered 020-T-1xxx.",
                   topic="numbering")
    learning.clear_memo()
    ctx = learning.context_for(reqs[0])
    assert {sc.kind for sc in ctx.scopes} == {"template", "pack", "global"}
    assert "020-T-1xxx" in ctx.text
    assert "020-T-1xxx" not in learning.context_for(reqs[0], version_ids=[]).text  # explicit (empty) evidence set


def test_with_memory_appends_for_an_old_template():
    assert learning.with_memory("A\n{x}\n", "") == "A\n{x}\n"
    assert learning.with_memory("A\n", "\nM\nnote\n") == "A\n\nM\nnote\n"
    assert learning.with_memory("A\n\nM\nnote\n", "\nM\nnote\n") == "A\n\nM\nnote\n"
