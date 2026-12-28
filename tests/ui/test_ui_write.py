from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from eidos.db.models import (
    ConfigAudit,
    ConfigRuleSet,
    InformationObject,
    ModelProvider,
    ProcessingProfile,
    PromptTemplate,
    ReviewAction,
    TaxonomyType,
    TocNode,
)
from eidos.db.session import session_scope
from eidos.registry import get_profile, get_ruleset, get_taxonomy
from eidos.ui_data import read, write


def test_review_correct_keeps_original(data_db):
    oid = data_db["obj_title_block"]
    rid = write.record_review("information_objects", oid, "correct", comment="rev is 3",
                              correction={"content_text": "DRG NO B224-020-81-41-34213 REV 3"})
    with session_scope() as s:
        o = s.get(InformationObject, uuid.UUID(oid))
        assert o.verification_status == "corrected"
        assert o.content_text.endswith("REV 2")  # original extraction untouched
        ra = s.get(ReviewAction, uuid.UUID(rid))
        assert ra.before["content_text"].endswith("REV 2") and ra.after["content_text"].endswith("REV 3")
        assert ra.after["verification_status"] == "corrected" and ra.comment == "rev is 3"
    objs = {o["object_id"]: o for o in read.page_objects(data_db["page1"])}
    assert objs[oid]["correction"]["content_text"].endswith("REV 3")
    assert read.review_history(oid)[0]["action"] == "correct"


def test_review_actions_status_mapping(data_db):
    rel = data_db["rel_partof"]
    write.record_review("relationships", rel, "flag", comment="check")
    assert read.relationship(rel)["verification_status"] == "needs_review"
    write.record_review("relationships", rel, "annotate", comment="just a note")
    assert read.relationship(rel)["verification_status"] == "needs_review"  # comment does not change status
    write.record_review("toc_nodes", data_db["doc_a"], "confirm")
    with session_scope() as s:
        assert s.get(TocNode, uuid.UUID(data_db["doc_a"])).verification_status == "accepted"
    write.record_review("entities", data_db["ent_line"], "flag", comment="entities have no verification status")


def test_review_rejects_bad_input(data_db):
    with pytest.raises(ValueError):
        write.record_review("pages", data_db["page1"], "confirm")
    with pytest.raises(ValueError):
        write.record_review("information_objects", data_db["obj_pump"], "delete")
    with pytest.raises(ValueError):
        write.record_review("information_objects", data_db["obj_pump"], "correct")
    with pytest.raises(ValueError):
        write.record_review("information_objects", str(uuid.uuid4()), "confirm")


def test_update_provider_audited_and_secret_ref_only(data_db):
    with session_scope() as s:
        p = s.scalar(select(ModelProvider).where(ModelProvider.provider_key == "default_llm"))
        pid = str(p.id)
    after = write.update_provider(pid, {"timeout_s": 77.0, "secret_ref": "MY_KEY"}, actor="tester")
    assert after["timeout_s"] == 77.0 and after["secret_ref"] == "MY_KEY"
    with session_scope() as s:
        a = s.scalar(select(ConfigAudit).where(ConfigAudit.row_id == uuid.UUID(pid), ConfigAudit.action == "update"))
        assert a.actor == "tester" and a.before["timeout_s"] != 77.0 and a.after["timeout_s"] == 77.0
    with pytest.raises(ValueError):
        write.update_provider(pid, {"secret_ref": "sk-live abc/123"})  # looks like a value, not a name
    with pytest.raises(ValueError):
        write.update_provider(pid, {"provider_key": "x"})


def test_profile_new_version_and_rollback(data_db):
    before = get_profile("generic")
    r = write.new_profile_version("generic", {**{k: v for k, v in before.items() if k not in ("id", "key", "version")},
                                              "ui_test_flag": True})
    assert r["version"] == before["version"] + 1
    assert get_profile("generic")["ui_test_flag"] is True
    with session_scope() as s:
        old = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == "generic",
                                                       ProcessingProfile.version == before["version"]))
        assert old.active is False and "ui_test_flag" not in old.settings  # never overwritten
        old_id = str(old.id)
    write.activate_version("processing_profiles", old_id)
    assert get_profile("generic")["version"] == before["version"]
    with pytest.raises(TypeError):
        write.new_profile_version("generic", ["not", "a", "dict"])


def test_rules_validation():
    assert write.validate_rules([{"id": "a", "when": {"field": "x", "in": ["y"]}, "then": {"r": 1}}]) == []
    assert write.validate_rules({"not": "a list"}) == ["rules must be a JSON list"]
    errs = write.validate_rules([
        {"id": "a", "when": {"field": "x", "regex": "("}},
        {"id": "a", "when": {"field": "x"}},
        {"id": "b", "when": {"all": {"field": "x"}}},
        {"id": "c", "when": {"field": "x", "eq": 1, "gt": 2}},
        {"id": "d", "bogus": 1, "then": [1]},
    ])
    joined = " | ".join(errs)
    for frag in ("invalid pattern", "duplicate id", "exactly one operator", "must be a list", "unknown keys",
                 "then: must be an object"):
        assert frag in joined, frag


def test_ruleset_new_version(data_db):
    rules = [{"id": "r1", "when": {"field": "page_family", "in": ["datasheet"]}, "then": {"reader": "datasheet"}}]
    r = write.new_ruleset_version("ui_test_rules", rules, description="v2")
    assert r["version"] == 2 and get_ruleset("ui_test_rules") == rules
    with session_scope() as s:
        v1 = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == "ui_test_rules",
                                                  ConfigRuleSet.version == 1))
        assert v1.rules[0]["then"] == {"reader": "drawing"} and v1.active is False
    with pytest.raises(ValueError):
        write.new_ruleset_version("ui_test_rules", [{"id": "bad", "when": {"field": "x", "regex": "["}}])


def test_taxonomy_versioning(data_db):
    write.new_taxonomy_version("page_family", "drawing", label="Drawing sheet", attributes={"synonyms": ["dwg"]})
    items = {t["key"]: t for t in get_taxonomy("page_family")}
    assert items["drawing"]["label"] == "Drawing sheet" and items["drawing"]["synonyms"] == ["dwg"]
    with session_scope() as s:
        rows = s.scalars(select(TaxonomyType).where(TaxonomyType.taxonomy == "page_family",
                                                    TaxonomyType.key == "drawing")).all()
        assert sorted((r.version, r.active) for r in rows) == [(1, False), (2, True)]
    write.new_taxonomy_version("page_family", "cover", label="Cover page")
    assert "cover" in {t["key"] for t in get_taxonomy("page_family")}


def test_prompt_versioning(data_db):
    d = write.new_prompt_version("ui_test_prompt", {"system_prompt": "You read P&IDs."}, status="draft")
    assert d["version"] == 2
    with session_scope() as s:
        rows = {r.version: r for r in s.scalars(select(PromptTemplate)
                                                .where(PromptTemplate.prompt_key == "ui_test_prompt"))}
        assert rows[1].status == "active" and rows[1].system_prompt == "You read diagrams."
        assert rows[2].status == "draft" and rows[2].user_prompt_template == "Read {region_label}"
    write.set_prompt_status(d["id"], "active")
    with session_scope() as s:
        rows = {r.version: r.status for r in s.scalars(select(PromptTemplate)
                                                       .where(PromptTemplate.prompt_key == "ui_test_prompt"))}
        assert rows == {1: "retired", 2: "active"}
    with pytest.raises(ValueError):
        write.new_prompt_version("ui_test_prompt", {"version": 9})
    assert read.config_audit(5, "prompt_templates")[0]["action"] == "status"
