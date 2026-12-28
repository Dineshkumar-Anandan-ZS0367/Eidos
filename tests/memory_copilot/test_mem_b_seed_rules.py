"""Seed / code-default agreement, the normal seed path, and the deterministic correction-reason rules."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from eidos.copilot import learning
from eidos.db.session import session_scope

SEED = Path(__file__).resolve().parents[2] / "config" / "seed" / "copilot"


def test_seed_file_equals_code_defaults():
    doc = yaml.safe_load((SEED / "memory.yaml").read_text())
    rs = [r for r in doc["rulesets"] if r["ruleset_key"] == learning.RULESET_KEY]
    assert len(rs) == 1 and rs[0]["rules"] == learning.DEFAULT_RULES


def test_seeded_by_the_eidos_seed_path_and_prompts_have_memory_variable():
    from sqlalchemy import select

    from eidos.db.models import ConfigRuleSet
    from eidos.registry import get_prompt

    with session_scope() as s:  # conftest loaded the whole config/seed tree with load_seed (= `eidos seed`)
        row = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == learning.RULESET_KEY))
        assert row is not None and row.version == 1 and row.rules == learning.DEFAULT_RULES
        cfg, reasons = learning.learning_config(s)
    assert cfg == learning.DEFAULTS
    assert [r["reason"] for r in reasons] == [r["then"]["reason"] for r in learning.DEFAULT_RULES[1:]]
    # the memory variable kept each prompt's version (plan keys unchanged); adjudication v2 (2026-12-04) added the
    # candidate scope / unit plausibility fields and the query planner v2 (2026-12-04, Phase 4) the query
    # refinement; both must still carry {memory}
    for key, version in (("copilot_query_planner", 2), ("copilot_evidence_adjudication", 2),
                         ("copilot_vlm_investigation", 1)):
        p = get_prompt(key, {})
        assert "{memory}" in p.user_prompt and p.version == version, key


@pytest.mark.parametrize("ai, cv, ai_u, cv_u, comment, action, want", [
    (200, 100, "Cum", "Cum", None, "correct", "double_count"),
    (50, 100, "Cum", "Cum", None, "correct", "double_count"),
    (101, 50, None, None, None, "correct", "double_count"),            # within the 2 % tolerance
    (2500, 2.5, "kg", "kg", None, "correct", "unit_scale"),             # x1000
    (0.025, 25, None, None, None, "correct", "unit_scale"),             # /1000
    (12, 12, "kg", "MT", None, "correct", "unit_scale"),                # the engineer changed the unit
    (37, 52, "Nos", "Nos", "took the tank from the wrong area", "correct", "wrong_location"),
    (37, 52, None, None, "LOCATION mismatch", "correct", "wrong_location"),
    (37, 52, None, None, "used an old drawing, Rev B is superseded", "correct", "wrong_revision"),
    (None, 52, None, None, None, "correct", "missing_evidence"),
    (37, 52, None, None, "no idea", "correct", "other"),
    (37, None, None, None, "this was counted twice", "reject", "double_count"),
    (37, None, None, None, "wrong building", "reject", "wrong_location"),
    (37, None, None, None, None, "reject", "other"),
    (None, None, None, None, None, "reject", "other"),                  # nothing to compare -> other
])
def test_reason_rules(ai, cv, ai_u, cv_u, comment, action, want):
    with session_scope() as s:
        _cfg, rules = learning.learning_config(s)
    got = learning.classify_reason(ai_value=ai, corrected_value=cv, ai_unit=ai_u, corrected_unit=cv_u,
                                   comment=comment, action=action, rules=rules)
    assert got == want


def test_reason_rules_come_from_the_ruleset():
    rules = [{"reason": "custom", "test": "keywords", "keywords": ["zebra"]}]
    assert learning.classify_reason(ai_value=1, corrected_value=2, comment="a Zebra crossing", rules=rules) == "custom"
    assert learning.classify_reason(ai_value=200, corrected_value=100, rules=rules) == "other"


def test_scrub_removes_values_keeps_identifiers():
    from eidos.memory import service as m

    out = learning.scrub("it is 2,468.5 kg not 4937, see 020-T-1001 p.3 and TFA1; mix 1:4:8 for 2468.50", m.DEFAULTS,
                         learning.DEFAULTS, values=[2468.5, 4937], strip_numbers=True)
    assert "2468" not in out.replace(",", "") and "4937" not in out and "468" not in out
    assert "020-T-1001" in out and "p.3" in out and "TFA1" in out
    assert m.value_like(out, m.DEFAULTS) is None
