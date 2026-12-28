"""Ingest configuration resolved from the registry (profile + rulesets). Nothing domain-specific in code."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from eidos.db.models import DocumentVersion, ProcessingProfile
from eidos.registry import get_profile, get_ruleset
from eidos.registry.rules import evaluate


class IngestConfigError(RuntimeError):
    pass


@dataclass
class IngestConfig:
    profile_key: str
    render: dict
    triage: dict  # merged: ruleset triage_params <- profile.triage
    toc: dict
    page_triage_rules: list[dict] = field(default_factory=list)
    size_class_rules: list[dict] = field(default_factory=list)
    stamp_rules: list[dict] = field(default_factory=list)  # [{id, regex, flags, then}]
    label_rules: list[dict] = field(default_factory=list)  # printed page labels (document's own counter)


def _profile_for_version(s: Session, version_id: uuid.UUID) -> dict:
    v = s.get(DocumentVersion, version_id)
    if v is None:
        raise IngestConfigError(f"document version {version_id} not found")
    if v.processing_profile_id:
        p = s.get(ProcessingProfile, v.processing_profile_id)
        if p is not None:
            return {"key": p.profile_key, **(p.settings or {})}
    prof = get_profile("generic", s)
    if not prof:
        raise IngestConfigError("no processing profile found - run `eidos seed`")
    return prof


def stamp_rules_from(rules: list[dict]) -> list[dict]:
    """page_stamp / printed_label rules are single-regex conditions; flatten them for the workers (finditer on
    all matches)."""
    out = []
    for r in rules:
        w = r.get("when") or {}
        if "regex" not in w:
            continue
        out.append({"id": r.get("id", "stamp"), "regex": w["regex"], "flags": w.get("flags", ""),
                    "then": r.get("then", {})})
    return out


def load_config(s: Session, version_id: uuid.UUID) -> IngestConfig:
    prof = _profile_for_version(s, version_id)
    params_rules = get_ruleset("triage_params", s)
    if not params_rules:
        raise IngestConfigError("ruleset 'triage_params' missing - run `eidos seed` (config/seed/ingest)")
    params: dict = {}
    for out in evaluate(params_rules, {"profile_key": prof.get("key")}):
        params.update({k: v for k, v in out.items() if k != "_rule"})
    params.update(prof.get("triage") or {})
    page_triage = get_ruleset("page_triage", s)
    size_class = get_ruleset("size_class", s)
    if not page_triage or not size_class:
        raise IngestConfigError("rulesets 'page_triage'/'size_class' missing - run `eidos seed`")
    render = dict(prof.get("render") or {})
    if not render.get("dpi_by_long_side") or not render.get("thumb_px"):
        raise IngestConfigError(f"profile {prof.get('key')!r} has no render.dpi_by_long_side/thumb_px")
    return IngestConfig(
        profile_key=prof.get("key", "generic"),
        render=render,
        triage=params,
        toc=dict(prof.get("toc") or {}),
        page_triage_rules=page_triage,
        size_class_rules=size_class,
        stamp_rules=stamp_rules_from(get_ruleset("page_stamp", s)),
        label_rules=stamp_rules_from(sorted(get_ruleset("printed_label", s),
                                            key=lambda r: int(r.get("priority", 100)))),
    )
