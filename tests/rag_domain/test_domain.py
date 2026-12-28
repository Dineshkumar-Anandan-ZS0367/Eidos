"""Domain classification: rules, multi-label, unclassified, inheritance, optional classifier, idempotency."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from sqlalchemy import select

from eidos.db.models import DocumentVersion, DomainAssignment
from eidos.db.session import session_scope
from eidos.domain import classifier as clf_mod
from eidos.domain.lookup import effective_domains
from eidos.pipeline.runner import run_pipeline
from eidos.pipeline.stages import StageContext


def classify(vid, **options):
    from eidos.domain.stage import run

    return run(StageContext(vid, "domain_classify", options=options))


def rows(vid) -> list[DomainAssignment]:
    with session_scope() as s:
        out = list(s.scalars(select(DomainAssignment).where(DomainAssignment.document_version_id == vid)))
        s.expunge_all()
        return out


def labels_of(vid, kind, target_id) -> dict[str, str]:
    return {r.domain: r.status for r in rows(vid) if r.target_kind == kind and r.target_id == target_id}


def eff(vid, kind, target_id) -> list[dict]:
    with session_scope() as s:
        return effective_domains(s, [vid], [(kind, target_id)])[(kind, str(target_id))]


@dataclass
class FakeResult:
    parsed: dict
    content: str = ""
    model: str = "fake-classifier-8b"


class FakeClient:
    def __init__(self, calls: list, reply):
        self.calls, self.reply = calls, reply

    def chat(self, messages, json_schema=None, schema_name="output", **kw):
        user = messages[-1]["content"]
        title = next((ln.split(":", 1)[1].strip() for ln in user.splitlines() if ln.startswith("Title / label:")), "")
        self.calls.append({"title": title, "schema": json_schema, "user": user})
        return FakeResult(parsed=self.reply(title))


@pytest.fixture
def no_model(monkeypatch):
    def boom(provider):
        raise AssertionError("the classifier model must not be called")

    monkeypatch.setattr(clf_mod, "make_client", boom)


def test_rules_multi_label_electrical_and_unclassified(synth, inactive_classifier, no_model):
    ids = synth("rules")
    vid = ids["version_id"]
    res = classify(vid)
    assert res.ok and res.counts["model_calls"] == 0 and res.counts["classifier"] == "inactive"

    # P&ID TOC node and page: piping + instrumentation, multi-label
    assert labels_of(vid, "toc_node", ids["nodes"]["pid"]) == {"piping": "multi_domain",
                                                               "instrumentation": "multi_domain"}
    assert labels_of(vid, "page", ids["pages"][1]) == {"piping": "multi_domain", "instrumentation": "multi_domain"}
    # cable schedule (title rule) -> electrical
    assert labels_of(vid, "toc_node", ids["nodes"]["cable"]) == {"electrical": "classified"}
    # general discipline / no cues -> unclassified, never forced
    assert labels_of(vid, "toc_node", ids["nodes"]["misc"]) == {"unknown": "unclassified"}
    assert labels_of(vid, "page", ids["pages"][3]) == {"unknown": "unclassified"}
    assert labels_of(vid, "region", ids["regions"]["detail"]) == {"unknown": "unclassified"}
    # tags: view with an instrument tag; tagged object; equipment object gets no row; cable entity
    assert labels_of(vid, "region", ids["regions"]["plan"]) == {"instrumentation": "classified"}
    assert labels_of(vid, "object", ids["objects"]["lt101"]) == {"instrumentation": "classified"}
    assert labels_of(vid, "object", ids["objects"]["pump"]) == {}
    assert labels_of(vid, "entity", ids["entities"]["cable"]) == {"electrical": "classified"}
    assert labels_of(vid, "entity", ids["entities"]["pump"]) == {}
    # provenance on rule rows
    r = next(x for x in rows(vid) if x.target_id == ids["pages"][1] and x.domain == "piping")
    assert r.method == "rule" and r.rule_id and r.confidence is None and r.cues and r.input_hash
    assert r.evidence_refs[0]["kind"] == "page"
    assert res.counts["status:multi_domain"] >= 2 and res.counts["status:unclassified"] >= 3

    # evidence and discipline columns untouched
    from eidos.db.models import TocNode

    with session_scope() as s:
        assert s.get(TocNode, ids["nodes"]["pid"]).discipline == "process"


def test_inherited_labels_via_lookup(synth, inactive_classifier, no_model):
    ids = synth("inherit")
    vid = ids["version_id"]
    classify(vid)
    # page 2 has no own signal: inherits electrical from its TOC node
    got = eff(vid, "page", ids["pages"][2])
    assert [g["domain"] for g in got] == ["electrical"]
    assert got[0]["method"] == "inherited"
    assert got[0]["inherited_from"] == {"kind": "toc_node", "id": str(ids["nodes"]["cable"]), "method": "rule"}
    # an untagged note inside the PLAN view inherits from the view
    got = eff(vid, "object", ids["objects"]["note_in_view"])
    assert [g["domain"] for g in got] == ["instrumentation"]
    assert got[0]["inherited_from"]["kind"] == "region"
    # own labels win and carry no inherited_from
    got = eff(vid, "page", ids["pages"][1])
    assert sorted(g["domain"] for g in got) == ["instrumentation", "piping"]
    assert all(g["inherited_from"] is None and g["method"] == "rule" for g in got)
    # a legend table row -> table -> object -> page 2 -> TOC node cable
    got = eff(vid, "row", ids["row_cbl"])
    assert [g["domain"] for g in got] == ["electrical"] and got[0]["inherited_from"]["kind"] == "toc_node"
    # unclassified chain stays empty (page 3 -> misc -> section DRAWINGS -> pack)
    assert eff(vid, "page", ids["pages"][3]) == []
    # EvidenceRef-like objects work too; another version's labels are not used
    from types import SimpleNamespace

    with session_scope() as s:
        out = effective_domains(s, [ids["version_id"]], [SimpleNamespace(kind="entity", id=ids["entities"]["cable"])])
        assert out[("entity", str(ids["entities"]["cable"]))][0]["domain"] == "electrical"
        other = synth("other")["version_id"]
        assert effective_domains(s, [other], [("page", ids["pages"][1])])[("page", str(ids["pages"][1]))] == []


def test_rerun_idempotent_and_background_status(synth, inactive_classifier, no_model):
    ids = synth("idem")
    vid = ids["version_id"]
    res1 = run_pipeline(vid, stages=["domain_classify"])["domain_classify"]
    first = sorted((r.id, r.domain, r.status) for r in rows(vid))
    res2 = run_pipeline(vid, stages=["domain_classify"])["domain_classify"]
    second = sorted((r.id, r.domain, r.status) for r in rows(vid))
    assert res1.ok and res2.ok and first == second and len(first) == res1.counts["rows"]
    with session_scope() as s:
        v = s.get(DocumentVersion, vid)
        assert v.status == "ready"  # background stage never changes version.status
        assert v.stage_status["domain_classify"]["ok"] is True


def test_human_review_rows_survive_rerun(synth, inactive_classifier, no_model):
    from eidos.ids import stable_id

    ids = synth("human")
    vid = ids["version_id"]
    with session_scope() as s:
        s.add(DomainAssignment(id=stable_id("domain_assignment", "page", ids["pages"][3], "civil", "human_review", 1),
                               document_version_id=vid, target_kind="page", target_id=ids["pages"][3],
                               domain="civil", status="classified", method="human_review"))
    classify(vid)
    assert eff(vid, "page", ids["pages"][3])[0]["method"] == "human_review"
    assert any(r.method == "human_review" for r in rows(vid))


def test_disabled_by_profile_option(synth, no_model):
    ids = synth("off")
    res = classify(ids["version_id"], domain={"enabled": False})
    assert res.ok and res.counts.get("skipped") == 1 and rows(ids["version_id"]) == []


def test_classifier_only_sees_unresolved_and_respects_cap(synth, active_classifier, monkeypatch):
    calls: list = []

    def reply(title):
        if "DETAIL" in title:
            return {"labels": [], "cues": [], "abstain": True}
        return {"labels": ["civil", "bogus"], "cues": ["structural cue"], "abstain": False, "confidence": 0.7}

    monkeypatch.setattr(clf_mod, "make_client", lambda provider: FakeClient(calls, reply))
    ids = synth("model")
    vid = ids["version_id"]
    res = classify(vid, domain={"max_model_calls": 3})
    assert res.counts["classifier"] == "active"
    assert res.counts["model_calls"] == len(calls) == 3 and res.counts["model_capped"] >= 1
    resolved_titles = {"P&ID CRUDE CHARGE", "CABLE SCHEDULE UNIT 20", "PIPING & INSTRUMENTATION DIAGRAM", "PLAN",
                       "LT-101", "CBL-1001"}
    assert not {c["title"] for c in calls} & resolved_titles
    assert all(c["schema"]["required"] == ["labels", "cues", "abstain"] for c in calls)
    model_rows = [r for r in rows(vid) if r.method == "small_model"]
    assert model_rows and {r.domain for r in model_rows} == {"civil"}  # labels outside the taxonomy dropped
    m = model_rows[0]
    assert m.confidence == pytest.approx(0.7) and clf_mod.UNCALIBRATED_CUE in m.cues
    assert m.provider_key == "classifier_llm" and m.prompt_version == 1
    # a unit labelled by the model has no rule 'unknown' row any more
    for r in model_rows:
        assert labels_of(vid, r.target_kind, r.target_id) == {"civil": "classified"}

    # re-run: earlier model answers are reused from the stored rows (no new calls for them)
    calls.clear()
    res2 = classify(vid, domain={"max_model_calls": 3})
    assert res2.counts["model_reused"] == len(model_rows)
    assert not {c["title"] for c in calls} & {r for r in resolved_titles}


def test_classifier_declared_too_large_is_not_used(synth, active_classifier, no_model):
    from eidos.db.models import ModelProvider

    with session_scope() as s:
        row = s.scalar(select(ModelProvider).where(ModelProvider.provider_key == "classifier_llm"))
        row.params = {"model_size_b": 27}
    res = classify(synth("big")["version_id"])
    assert res.counts["classifier"] == "inactive" and res.counts["model_calls"] == 0
