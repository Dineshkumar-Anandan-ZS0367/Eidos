"""Fill method comes from the ruleset: a value is `inferred` only when vision evidence supports it - running the
targeted VLM step alone does not make a text-stated value inferred."""

from __future__ import annotations

import types

from eidos.copilot import provenance


def _ev(method, status=None, role="support"):
    return types.SimpleNamespace(role=role, retrieval_method=method,
                                 details={"extracted": {"status": status} if status else {}})


def test_investigated_text_value_is_extracted():
    assert provenance.fill_method(basis="direct_extraction", status="needs_review", has_value=True,
                                  investigated=True, vision_evidence=False) == "extracted"


def test_vision_evidence_makes_it_inferred():
    assert provenance._vision_evidence([_ev("lexical+text"), _ev("vlm")]) is True
    assert provenance._vision_evidence([_ev("lexical"), _ev("vlm", role="rejected")]) is False
    assert provenance.fill_method(basis="direct_extraction", status="needs_review", has_value=True,
                                  vision_evidence=True) == "inferred"
    assert provenance.fill_method(basis="aggregated", status="calculated", has_value=True) == "aggregated"
    assert provenance.fill_method(basis="not_found", status="not_found", has_value=False) == "not_found"
