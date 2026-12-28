"""config/seed/copilot/boq_agent.yaml and the code defaults agree (rulesets and prompts), and the seeded DB serves
them."""

from __future__ import annotations

from pathlib import Path

import yaml

from eidos.copilot.boq_agent import config, prompts

SEED = Path(__file__).resolve().parents[2] / "config" / "seed" / "copilot" / "boq_agent.yaml"


def test_seed_yaml_matches_code_defaults():
    body = yaml.safe_load(SEED.read_text())
    seeded = {r["ruleset_key"]: r["rules"][0]["then"] for r in body["rulesets"]}
    assert seeded == {k: cfg for k, _d, cfg in config.SEED_RULESETS}
    sp = {p["prompt_key"]: p for p in body["prompts"]}
    for p in prompts.seed_prompts():
        got = sp[p["prompt_key"]]
        assert got["system_prompt"] == p["system_prompt"] and got["user_prompt_template"] == p["user_prompt_template"]
        assert got["output_schema"] == p["output_schema"]


def test_seeded_db_serves_the_rulesets(db):
    acfg, version = config.agent_settings()
    assert version == 1 and acfg == config.AGENT_DEFAULTS
    qcfg, qv = config.query_settings("Electrical")
    assert qv == 1 and qcfg["sections"] == config.ELECTRICAL_SECTIONS
    variables = {v: "x" for v in prompts.PROMPTS[prompts.CRITIC]["input_variables"]}
    system, _user, schema, pv = prompts.get(prompts.CRITIC, variables)
    assert pv == 1 and schema == prompts.CRITIC_SCHEMA and system
