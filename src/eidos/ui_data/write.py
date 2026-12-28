"""UI write paths.

Review actions: human decisions are stored as ReviewAction rows (before/after); the target only gets its
verification_status updated - original extractor output (content_text, structured_content...) is never
overwritten. Corrections live in review_actions.after and are shown next to the original.

Config edits: every change writes a ConfigAudit row. Profiles, rulesets, taxonomy items and prompts are
versioned - an edit creates a new version (never overwrite in place); providers are edited in place (no
version column) with before/after audit. Secrets are never stored - only secret_ref.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import func, select

from eidos.db.models import (
    ConfigAudit,
    ConfigRuleSet,
    DocumentReference,
    Entity,
    InformationObject,
    ModelProvider,
    ProcessingProfile,
    PromptTemplate,
    Relationship,
    ReviewAction,
    TaxonomyType,
    TocNode,
)
from eidos.db.session import session_scope

# --------------------------------------------------------------------------------------------- reviews
REVIEW_TARGETS = {
    "information_objects": InformationObject,
    "relationships": Relationship,
    "toc_nodes": TocNode,
    "entities": Entity,
    "document_references": DocumentReference,
}
ACTION_STATUS = {"confirm": "accepted", "reject": "rejected", "correct": "corrected", "flag": "needs_review",
                 "annotate": None}


def _uid(v) -> uuid.UUID:
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


def _jsonable(v: Any) -> Any:
    return json.loads(json.dumps(v, default=str))


def record_review(target_table: str, target_id: str, action: str, *, comment: str | None = None,
                  correction: dict | None = None, actor: str = "engineer") -> str:
    """Store a human review decision. Returns the ReviewAction id."""
    if target_table not in REVIEW_TARGETS:
        raise ValueError(f"unsupported review target: {target_table}")
    if action not in ACTION_STATUS:
        raise ValueError(f"unsupported action: {action}")
    if action == "correct" and not correction:
        raise ValueError("a correction needs the corrected values")
    model = REVIEW_TARGETS[target_table]
    with session_scope() as s:
        row = s.get(model, _uid(target_id))
        if row is None:
            raise ValueError(f"{target_table} {target_id} not found")
        has_status = hasattr(row, "verification_status")
        before: dict = {"verification_status": getattr(row, "verification_status", None)} if has_status else {}
        for k in (correction or {}):
            if hasattr(row, k):
                before[k] = getattr(row, k)
        after: dict = dict(correction or {})
        new_status = ACTION_STATUS[action]
        if new_status and has_status:
            after["verification_status"] = new_status
            row.verification_status = new_status
        ra = ReviewAction(target_table=target_table, target_id=row.id, action=action, before=_jsonable(before),
                          after=_jsonable(after), comment=(comment or None), actor=actor or "engineer")
        s.add(ra)
        s.flush()
        return str(ra.id)


# ---------------------------------------------------------------------------------------- review queue
REVIEW_ITEM_ACTIONS = {"confirm": "resolved", "reject": "resolved", "dismiss": "dismissed"}
EDGE_STATUS_FOR = {"confirm": "confirmed", "reject": "rejected"}
NODE_TARGETS = {"object": ("information_objects", InformationObject), "toc_node": ("toc_nodes", TocNode),
                "entity": ("entities", Entity), "reference": ("document_references", DocumentReference)}


def resolve_review_item(review_id: str, action: str, *, comment: str | None = None,
                        actor: str = "engineer") -> dict:
    """Engineer decision on a review_items row.

    - confirm / reject -> review_items.state = resolved; dismiss -> dismissed (the question was not useful);
    - for an edge target, confirm / reject also set graph_edges.status = confirmed / rejected and method =
      human_review (add_edge never downgrades a human decision on re-runs); tier / confidence are kept and the
      previous values are recorded;
    - for object / TOC node / entity / reference targets, verification_status becomes accepted / rejected;
    - every change writes a review_actions row (one for the item, one for the target)."""
    from datetime import UTC, datetime

    from eidos.db.models import GraphEdge, ReviewItem

    if action not in REVIEW_ITEM_ACTIONS:
        raise ValueError(f"unsupported action: {action}")
    with session_scope() as s:
        item = s.get(ReviewItem, _uid(review_id))
        if item is None:
            raise ValueError(f"review item {review_id} not found")
        if item.state != "open":
            raise ValueError(f"review item is already {item.state}")
        now = datetime.now(UTC).isoformat()
        before = {"state": item.state}
        item.state = REVIEW_ITEM_ACTIONS[action]
        item.resolution = {"action": action, "actor": actor or "engineer", "comment": comment or None, "at": now}
        s.add(ReviewAction(target_table="review_items", target_id=item.id, action=action, before=before,
                           after={"state": item.state}, comment=comment or None, actor=actor or "engineer"))
        target: dict = {"kind": item.target_kind, "id": str(item.target_id), "changed": False}
        if action in EDGE_STATUS_FOR and item.target_kind == "edge":
            e = s.get(GraphEdge, item.target_id)
            if e is not None:
                tb = {"status": e.status, "method": e.method, "tier": e.tier, "confidence": e.confidence}
                e.status, e.method = EDGE_STATUS_FOR[action], "human_review"
                e.attributes = {**(e.attributes or {}), "human_review": {"action": action, "before": tb,
                                                                         "actor": actor or "engineer", "at": now,
                                                                         "review_item_id": str(item.id)}}
                s.add(ReviewAction(target_table="graph_edges", target_id=e.id, action=action, before=_jsonable(tb),
                                   after={"status": e.status, "method": e.method}, comment=comment or None,
                                   actor=actor or "engineer"))
                target.update(changed=True, status=e.status, method=e.method)
        elif action in EDGE_STATUS_FOR and item.target_kind in NODE_TARGETS:
            table, model = NODE_TARGETS[item.target_kind]
            row = s.get(model, item.target_id)
            if row is not None and hasattr(row, "verification_status"):
                vs_before = row.verification_status
                row.verification_status = ACTION_STATUS[action]
                s.add(ReviewAction(target_table=table, target_id=row.id, action=action,
                                   before={"verification_status": vs_before},
                                   after={"verification_status": row.verification_status},
                                   comment=comment or None, actor=actor or "engineer"))
                target.update(changed=True, verification_status=row.verification_status)
        s.flush()
        return {"review_id": str(item.id), "state": item.state, "target": target}


# ---------------------------------------------------------------------------------------------- config
def _audit(s, table: str, row_id, action: str, before: dict | None, after: dict | None, actor: str) -> None:
    s.add(ConfigAudit(table_name=table, row_id=row_id, action=action,
                      before=_jsonable(before) if before is not None else None,
                      after=_jsonable(after) if after is not None else None, actor=actor or "admin"))


PROVIDER_EDITABLE = ("base_url", "model_name", "secret_ref", "params", "timeout_s", "max_concurrency",
                     "retry_policy", "supports_vision", "supports_json_schema", "active")


def _provider_snapshot(p: ModelProvider) -> dict:
    return {k: getattr(p, k) for k in ("provider_key", "kind", "adapter", *PROVIDER_EDITABLE)}


def update_provider(provider_id: str, changes: dict, actor: str = "admin") -> dict:
    bad = set(changes) - set(PROVIDER_EDITABLE)
    if bad:
        raise ValueError(f"not editable: {sorted(bad)}")
    sref = changes.get("secret_ref")
    if sref and not re.fullmatch(r"[A-Za-z0-9_]{1,128}", sref):
        raise ValueError("secret_ref must be a reference NAME (letters, digits, _), never the secret value")
    with session_scope() as s:
        p = s.get(ModelProvider, _uid(provider_id))
        if p is None:
            raise ValueError("provider not found")
        before = _provider_snapshot(p)
        for k, v in changes.items():
            setattr(p, k, v)
        after = _provider_snapshot(p)
        if before == after:
            return after
        _audit(s, "model_providers", p.id, "update", before, after, actor)
        return after


def _next_version(s, col_version, *where) -> int:
    return int(s.scalar(select(func.coalesce(func.max(col_version), 0)).where(*where)) or 0) + 1


def new_profile_version(profile_key: str, settings: dict, *, name: str | None = None,
                        domain: str | None = None, actor: str = "admin") -> dict:
    if not isinstance(settings, dict):
        raise TypeError("profile settings must be a JSON object")
    with session_scope() as s:
        prev = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == profile_key)
                        .order_by(ProcessingProfile.version.desc()).limit(1))
        ver = _next_version(s, ProcessingProfile.version, ProcessingProfile.profile_key == profile_key)
        for old in s.scalars(select(ProcessingProfile).where(ProcessingProfile.profile_key == profile_key,
                                                             ProcessingProfile.active.is_(True))):
            old.active = False
        row = ProcessingProfile(profile_key=profile_key, version=ver,
                                name=name or (prev.name if prev else profile_key),
                                domain=domain if domain is not None else (prev.domain if prev else None),
                                settings=settings, active=True)
        s.add(row)
        s.flush()
        _audit(s, "processing_profiles", row.id, "new_version",
               {"version": prev.version, "settings": prev.settings} if prev else None,
               {"version": ver, "settings": settings}, actor)
        return {"id": str(row.id), "version": ver}


# --- rulesets -------------------------------------------------------------------------------------------
_LEAF_OPS = {"regex", "startswith", "contains_any", "in", "exists", "eq", "ne", "gt", "gte", "lt", "lte"}
_LEAF_EXTRA = {"field", "flags", "case"}


def _check_cond(c: Any, path: str, errs: list[str]) -> None:
    if c is None:
        return
    if not isinstance(c, dict):
        errs.append(f"{path}: condition must be an object")
        return
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            errs.append(f"{path}.{k}: must be a list")
            return
        for i, sub in enumerate(c[k]):
            _check_cond(sub, f"{path}.{k}[{i}]", errs)
        return
    if "not" in c:
        _check_cond(c["not"], f"{path}.not", errs)
        return
    if "field" not in c:
        errs.append(f"{path}: needs 'field' (or all/any/not)")
        return
    ops = set(c) & _LEAF_OPS
    if len(ops) != 1:
        errs.append(f"{path}: needs exactly one operator of {sorted(_LEAF_OPS)}")
    unknown = set(c) - _LEAF_OPS - _LEAF_EXTRA
    if unknown:
        errs.append(f"{path}: unknown keys {sorted(unknown)}")
    if "regex" in c:
        from eidos.registry.rules import _rx

        try:
            _rx(str(c["regex"]), str(c.get("flags", "")))
        except re.error as e:
            errs.append(f"{path}.regex: invalid pattern ({e})")
    if "in" in c and not isinstance(c["in"], list):
        errs.append(f"{path}.in: must be a list")
    if "contains_any" in c and not isinstance(c["contains_any"], list):
        errs.append(f"{path}.contains_any: must be a list")


def validate_rules(rules: Any) -> list[str]:
    """Structural validation against the safe matcher grammar (eidos.registry.rules) + a dry run."""
    errs: list[str] = []
    if not isinstance(rules, list):
        return ["rules must be a JSON list"]
    ids = set()
    for i, r in enumerate(rules):
        p = f"rules[{i}]"
        if not isinstance(r, dict):
            errs.append(f"{p}: must be an object")
            continue
        unknown = set(r) - {"id", "when", "then", "stop", "priority", "description"}
        if unknown:
            errs.append(f"{p}: unknown keys {sorted(unknown)}")
        if r.get("id") in ids:
            errs.append(f"{p}: duplicate id {r.get('id')!r}")
        ids.add(r.get("id"))
        if "then" in r and not isinstance(r["then"], dict):
            errs.append(f"{p}.then: must be an object")
        if "priority" in r and not isinstance(r["priority"], (int, float)):
            errs.append(f"{p}.priority: must be a number")
        _check_cond(r.get("when"), f"{p}.when", errs)
    if not errs:
        from eidos.registry.rules import evaluate

        try:
            evaluate(rules, {})
        except Exception as e:  # noqa: BLE001
            errs.append(f"dry run failed: {e}")
    return errs


def new_ruleset_version(ruleset_key: str, rules: list, *, description: str | None = None,
                        actor: str = "admin") -> dict:
    errs = validate_rules(rules)
    if errs:
        raise ValueError("; ".join(errs))
    with session_scope() as s:
        prev = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == ruleset_key)
                        .order_by(ConfigRuleSet.version.desc()).limit(1))
        ver = _next_version(s, ConfigRuleSet.version, ConfigRuleSet.ruleset_key == ruleset_key)
        for old in s.scalars(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == ruleset_key,
                                                         ConfigRuleSet.active.is_(True))):
            old.active = False
        row = ConfigRuleSet(ruleset_key=ruleset_key, version=ver, rules=rules, active=True,
                            description=description if description is not None else (prev.description if prev else None))
        s.add(row)
        s.flush()
        _audit(s, "config_rulesets", row.id, "new_version",
               {"version": prev.version, "rules": prev.rules} if prev else None, {"version": ver, "rules": rules},
               actor)
        return {"id": str(row.id), "version": ver}


_VERSIONED = {"processing_profiles": (ProcessingProfile, "profile_key"),
              "config_rulesets": (ConfigRuleSet, "ruleset_key")}


def activate_version(table: str, row_id: str, actor: str = "admin") -> None:
    """Roll back / forward: make one version the active one for its key."""
    model, keycol = _VERSIONED[table]
    with session_scope() as s:
        row = s.get(model, _uid(row_id))
        if row is None:
            raise ValueError("row not found")
        key = getattr(row, keycol)
        for other in s.scalars(select(model).where(getattr(model, keycol) == key)):
            other.active = other.id == row.id
        _audit(s, table, row.id, "activate", None, {keycol: key, "version": row.version}, actor)


# --- taxonomies -------------------------------------------------------------------------------------------
def new_taxonomy_version(taxonomy: str, key: str, *, label: str, parent_key: str | None = None,
                         description: str | None = None, attributes: dict | None = None,
                         actor: str = "admin") -> dict:
    if not taxonomy or not key or not label:
        raise ValueError("taxonomy, key and label are required")
    with session_scope() as s:
        prev = s.scalar(select(TaxonomyType).where(TaxonomyType.taxonomy == taxonomy, TaxonomyType.key == key)
                        .order_by(TaxonomyType.version.desc()).limit(1))
        ver = _next_version(s, TaxonomyType.version, TaxonomyType.taxonomy == taxonomy, TaxonomyType.key == key)
        for old in s.scalars(select(TaxonomyType).where(TaxonomyType.taxonomy == taxonomy,
                                                        TaxonomyType.key == key, TaxonomyType.active.is_(True))):
            old.active = False
        row = TaxonomyType(taxonomy=taxonomy, key=key, label=label, parent_key=parent_key or None,
                           description=description or None, attributes=attributes or {}, version=ver, active=True)
        s.add(row)
        s.flush()
        snap = lambda r: {"label": r.label, "parent_key": r.parent_key, "description": r.description,
                          "attributes": r.attributes, "version": r.version}
        _audit(s, "taxonomy_types", row.id, "new_version" if prev else "insert", snap(prev) if prev else None,
               snap(row), actor)
        return {"id": str(row.id), "version": ver}


# --- prompts ----------------------------------------------------------------------------------------------
PROMPT_EDITABLE = ("name", "purpose", "system_prompt", "user_prompt_template", "output_schema", "input_variables",
                   "domain", "object_type", "stage")


def new_prompt_version(prompt_key: str, changes: dict, *, status: str = "draft", actor: str = "admin") -> dict:
    """Copy the latest version, apply changes, save as version+1 (draft or active). Older rows are never edited
    except that activating a new version retires the previously active one; completed runs keep pointing at
    the exact template version they used."""
    if status not in ("draft", "active"):
        raise ValueError("status must be draft or active")
    bad = set(changes) - set(PROMPT_EDITABLE)
    if bad:
        raise ValueError(f"not editable: {sorted(bad)}")
    with session_scope() as s:
        prev = s.scalar(select(PromptTemplate).where(PromptTemplate.prompt_key == prompt_key)
                        .order_by(PromptTemplate.version.desc()).limit(1))
        if prev is None:
            raise ValueError(f"prompt {prompt_key} not found")
        ver = prev.version + 1
        data = {k: getattr(prev, k) for k in PROMPT_EDITABLE}
        data.update(changes)
        row = PromptTemplate(prompt_key=prompt_key, version=ver, status=status, created_by=actor, **data)
        if status == "active":
            for old in s.scalars(select(PromptTemplate).where(PromptTemplate.prompt_key == prompt_key,
                                                              PromptTemplate.status == "active")):
                old.status = "retired"
        s.add(row)
        s.flush()
        _audit(s, "prompt_templates", row.id, "new_version", {"version": prev.version},
               {"version": ver, "status": status, **{k: v for k, v in changes.items()}}, actor)
        return {"id": str(row.id), "version": ver}


def set_prompt_status(template_id: str, status: str, actor: str = "admin") -> None:
    """draft -> active (retires the other active versions of the key) or -> retired."""
    if status not in ("active", "retired", "draft"):
        raise ValueError("bad status")
    with session_scope() as s:
        row = s.get(PromptTemplate, _uid(template_id))
        if row is None:
            raise ValueError("prompt not found")
        before = row.status
        if status == "active":
            for old in s.scalars(select(PromptTemplate).where(PromptTemplate.prompt_key == row.prompt_key,
                                                              PromptTemplate.status == "active",
                                                              PromptTemplate.id != row.id)):
                old.status = "retired"
        row.status = status
        _audit(s, "prompt_templates", row.id, "status", {"status": before}, {"status": status}, actor)
