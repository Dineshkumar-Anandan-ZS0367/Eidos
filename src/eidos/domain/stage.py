"""Background stage 97 `domain_classify`: engineering-domain labels for TOC nodes, pages (title-block
classification), drawing views, tagged objects and entities.

1. Rules first (ruleset `domain_rules`), all units read with a few batched queries per level.
2. Units the rules leave unclassified / ambiguous go to the optional small model (provider from profile
   domain.classifier_provider, default `classifier_llm`) only when that provider is active, at most
   domain.max_model_calls per run. Model results are cached by input hash: a re-run reuses them.
3. Rows replace this stage's previous rows of the version (methods rule / small_model) in one transaction;
   human_review rows are kept. Ids are stable: stable_id("domain_assignment", kind, id, domain, method,
   taxonomy_version). Evidence rows and their discipline columns are never written.

Inherited labels (object -> view -> page -> TOC node -> parents) are not stored; see eidos.domain.lookup.
The stage always processes the whole version (it is cheap SQL); a --pages filter is ignored.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property

from sqlalchemy import delete, insert, select

from eidos.db.models import DomainAssignment, Entity, ExtractionRun, InformationObject, Page, Region, TocNode
from eidos.domain.classifier import UNCALIBRATED_CUE, DomainClassifier, ModelOutcome, classifier_provider
from eidos.domain.rules import (
    LEVELS,
    DomainRules,
    RuleOutcome,
    classify_unit,
    load_rules,
    profile_section,
    status_for,
)
from eidos.ids import stable_id
from eidos.pipeline.stages import StageContext, StageResult, stage

log = logging.getLogger(__name__)

STAGE = "domain_classify"
STAGE_METHODS = ("rule", "small_model")
PROFILE_DEFAULTS = {"enabled": True, "classifier_provider": "classifier_llm", "max_model_calls": 500}
_INSERT_BATCH = 2000


@dataclass
class Unit:
    kind: str
    id: uuid.UUID
    data: dict
    page_id: uuid.UUID | None = None
    bbox: dict | None = None
    title: str = ""
    context: str = ""
    text: str = ""
    outcome: RuleOutcome = field(default_factory=RuleOutcome)
    model: ModelOutcome | None = None
    model_note: str | None = None

    @cached_property
    def input_hash(self) -> str:
        blob = json.dumps({"kind": self.kind, "data": self.data, "text": self.text}, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()


def _clip(t: str | None, n: int) -> str:
    t = " ".join((t or "").split())
    return t[:n]


# ------------------------------------------------------------------------------------------------ units
def collect_units(s, vid: uuid.UUID, rules: DomainRules) -> list[Unit]:
    p = rules.params
    n_text = int(p.get("model_text_max_chars") or 1500)
    units: list[Unit] = []

    for r in s.execute(select(TocNode.id, TocNode.title, TocNode.doc_kind, TocNode.discipline, TocNode.doc_number,
                              TocNode.summary, TocNode.node_type)
                       .where(TocNode.document_version_id == vid,
                              TocNode.node_type.in_(p.get("toc_node_types") or ["document"]))
                       .order_by(TocNode.depth, TocNode.order_index, TocNode.id)):
        data = {"title": r.title or "", "doc_kind": r.doc_kind, "drawing_type": r.doc_kind,
                "discipline": r.discipline, "doc_number": r.doc_number, "node_type": r.node_type}
        units.append(Unit("toc_node", r.id, data, title=r.title or "",
                          context=f"doc number {r.doc_number or '-'}; kind {r.doc_kind or '-'}",
                          text=_clip(r.summary or r.title, n_text)))

    tb_by_page: dict = {}
    for r in s.execute(select(InformationObject.page_id, InformationObject.structured_content)
                       .where(InformationObject.document_version_id == vid,
                              InformationObject.object_type == "title_block")):
        tb_by_page.setdefault(r.page_id, r.structured_content or {})
    for r in s.execute(select(Page.id, Page.page_number, Page.page_family, Page.page_classifications, Page.summary)
                       .where(Page.document_version_id == vid).order_by(Page.page_number)):
        cls = next((c for c in (r.page_classifications or []) if isinstance(c, dict)
                    and c.get("source") == "title_block"), None)
        tb = tb_by_page.get(r.id)
        if cls is None and tb is None:
            continue  # no page-level signal: the page inherits its TOC node's labels at query time
        cls, tb = cls or {}, tb or {}
        data = {"drawing_type": cls.get("drawing_type"), "discipline": cls.get("discipline"),
                "title": tb.get("title") or "", "doc_number": tb.get("drawing_number"),
                "title_block_discipline": tb.get("discipline"), "page_family": r.page_family}
        units.append(Unit("page", r.id, data, page_id=r.id, title=data["title"],
                          context=f"page {r.page_number}; drawing type {data['drawing_type'] or '-'}",
                          text=_clip(r.summary or data["title"], n_text)))

    view_types = p.get("view_region_types") or ["view"]
    views = list(s.execute(select(Region.id, Region.page_id, Region.region_type, Region.region_subtype, Region.label,
                                  Region.discipline, Region.bbox_normalized)
                           .where(Region.document_version_id == vid, Region.region_type.in_(view_types))
                           .order_by(Region.page_id, Region.id)))
    tags_in: dict = {}
    if views:
        tag_col = InformationObject.structured_content["tag"].astext
        max_tags = int(p.get("view_tags_max") or 200)
        for r in s.execute(select(InformationObject.region_id, tag_col)
                           .where(InformationObject.document_version_id == vid,
                                  InformationObject.region_id.is_not(None),
                                  InformationObject.structured_content.has_key("tag"))
                           .order_by(InformationObject.region_id, InformationObject.id)):
            lst = tags_in.setdefault(r.region_id, [])
            if r[1] and len(lst) < max_tags:
                lst.append(r[1])
    for r in views:
        tags = " ".join(tags_in.get(r.id, []))
        data = {"title": r.label or "", "region_type": r.region_type, "region_subtype": r.region_subtype,
                "discipline": r.discipline, "tags": tags}
        units.append(Unit("region", r.id, data, page_id=r.page_id, bbox=r.bbox_normalized, title=r.label or "",
                          context=f"drawing view ({r.region_subtype or r.region_type})",
                          text=_clip(f"{r.label or ''} {tags}", n_text)))

    types = p.get("object_types") or []
    if types:
        q = (select(InformationObject.id, InformationObject.page_id, InformationObject.object_type,
                    InformationObject.object_subtype, InformationObject.title, InformationObject.content_text,
                    InformationObject.discipline, InformationObject.structured_content,
                    InformationObject.bbox_normalized)
             .where(InformationObject.document_version_id == vid, InformationObject.object_type.in_(types)))
        if p.get("object_require_tag", True):
            q = q.where(InformationObject.structured_content.has_key("tag"))
        for r in s.execute(q.order_by(InformationObject.page_id, InformationObject.id)):
            sc = r.structured_content or {}
            data = {"object_type": r.object_type, "object_subtype": r.object_subtype, "category": sc.get("category"),
                    "entity_type": sc.get("entity_type"), "tag": sc.get("tag") or "", "title": r.title or "",
                    "discipline": r.discipline}
            units.append(Unit("object", r.id, data, page_id=r.page_id, bbox=r.bbox_normalized,
                              title=sc.get("tag") or r.title or "",
                              context=f"{r.object_type}; {sc.get('label') or sc.get('category') or ''}".strip(),
                              text=_clip(sc.get("evidence") or r.content_text or r.title, n_text)))

    for r in s.execute(select(Entity.id, Entity.entity_type, Entity.canonical_identifier, Entity.canonical_name,
                              Entity.discipline, Entity.description)
                       .where(Entity.document_version_id == vid).order_by(Entity.id)):
        data = {"entity_type": r.entity_type, "tag": r.canonical_identifier or "", "title": r.canonical_name or "",
                "discipline": r.discipline}
        units.append(Unit("entity", r.id, data, title=r.canonical_identifier or r.canonical_name or "",
                          context=f"entity type {r.entity_type}",
                          text=_clip(r.description or r.canonical_name, n_text)))
    return units


# ------------------------------------------------------------------------------------------------ model
def _model_cache(s, vid) -> dict:
    """(kind, id, input_hash, provider, model) -> ModelOutcome of the previous run (labelled units only)."""
    out: dict = {}
    for r in s.scalars(select(DomainAssignment).where(DomainAssignment.document_version_id == vid,
                                                      DomainAssignment.method == "small_model")):
        key = (r.target_kind, r.target_id, r.input_hash, r.provider_key, r.model_name)
        m = out.setdefault(key, ModelOutcome(abstain=False, provider_key=r.provider_key, model_name=r.model_name,
                                             prompt_version=r.prompt_version, confidence=r.confidence))
        m.labels = sorted({*m.labels, r.domain})
        m.cues = [c for c in (r.cues or []) if c != UNCALIBRATED_CUE]
    return out


def run_model(units: list[Unit], rules: DomainRules, provider, cap: int, ctx: StageContext,
              cache: dict) -> Counter:
    """Classify the unresolved units (rule order of levels), at most `cap` calls. Returns counters."""
    c: Counter = Counter()
    levels = rules.params.get("model_levels") or list(LEVELS)
    order = {lv: i for i, lv in enumerate(LEVELS)}
    todo = [u for u in units if not u.outcome.resolved and u.kind in levels and (u.text or u.title).strip()]
    todo.sort(key=lambda u: order.get(u.kind, 99))
    if not todo:
        return c
    clf = DomainClassifier(provider, rules.allowed)
    prompt_version = None
    for u in todo:
        hit = cache.get((u.kind, u.id, u.input_hash, getattr(provider, "provider_key", None),
                         getattr(provider, "model_name", None)))
        if hit is not None:
            u.model, u.model_note = hit, "cached"
            c["model_reused"] += 1
            continue
        if clf.calls >= cap:
            c["model_capped"] += 1
            continue
        ctx.checkpoint()
        try:
            u.model = clf.classify(u.kind, u.title, u.context, u.text)
            prompt_version = u.model.prompt_version
        except Exception as e:  # noqa: BLE001 - per-unit isolation: the rule result stays
            log.warning("domain classifier failed for %s %s: %s", u.kind, u.id, e)
            u.model_note = "model_failed"
            c["model_failed"] += 1
    c["model_calls"] = clf.calls
    if prompt_version is not None:
        c["prompt_version"] = prompt_version
    return c


# ------------------------------------------------------------------------------------------------ rows
def build_rows(units: list[Unit], rules: DomainRules, vid: uuid.UUID) -> list[dict]:
    tv = rules.taxonomy_version
    store_unclassified = set(rules.params.get("store_unclassified_levels") or [])
    rows: list[dict] = []

    def row(u: Unit, domain: str, method: str, status: str, **kw) -> dict:
        return {"id": stable_id("domain_assignment", u.kind, u.id, domain, method, tv), "document_version_id": vid,
                "target_kind": u.kind, "target_id": u.id, "domain": domain, "status": status, "method": method,
                "taxonomy_version": tv, "input_hash": u.input_hash, "inherited_from": None,
                "evidence_refs": [{"kind": u.kind, "id": str(u.id), "page_id": str(u.page_id) if u.page_id else None,
                                   "bbox": u.bbox}],
                "confidence": kw.get("confidence"), "rule_id": kw.get("rule_id"), "provider_key": kw.get("provider_key"),
                "model_name": kw.get("model_name"), "prompt_version": kw.get("prompt_version"),
                "cues": kw.get("cues") or []}

    for u in units:
        o, m = u.outcome, u.model
        if m is not None and not m.abstain and m.labels:
            status = status_for(m.labels, weak_only=False)
            cues = list(m.cues) + ([UNCALIBRATED_CUE] if m.confidence is not None else [])
            for d in m.labels:
                rows.append(row(u, d, "small_model", status, confidence=m.confidence, cues=cues,
                                provider_key=m.provider_key, model_name=m.model_name,
                                prompt_version=m.prompt_version))
            continue
        note = ["model abstained"] if (m is not None) else (["model call failed"] if u.model_note else [])
        if o.domains:
            for d in o.domains:
                rows.append(row(u, d, "rule", o.status, rule_id=(o.rule_ids.get(d) or [None])[0],
                                cues=[*o.cues.get(d, []), *[f"rule:{r}" for r in o.rule_ids.get(d, []) if r]]
                                + (note if o.status == "ambiguous" else [])))
        elif u.kind in store_unclassified:
            rows.append(row(u, "unknown", "rule", "unclassified", cues=["no rule matched", *note]))
    return rows


def write_rows(s, vid: uuid.UUID, rows: list[dict]) -> None:
    s.execute(delete(DomainAssignment).where(DomainAssignment.document_version_id == vid,
                                             DomainAssignment.method.in_(STAGE_METHODS)))
    s.flush()
    for i in range(0, len(rows), _INSERT_BATCH):
        s.execute(insert(DomainAssignment), rows[i:i + _INSERT_BATCH])


# ------------------------------------------------------------------------------------------------ stage
@stage(STAGE, order=97, label="Classifying engineering domains", background=True)
def run(ctx: StageContext) -> StageResult:
    vid = ctx.document_version_id
    with ctx.session() as s:
        cfg = profile_section(s, vid, "domain", PROFILE_DEFAULTS, ctx.options)
        if not cfg.get("enabled", True):
            return StageResult(ok=True, counts={"skipped": 1}, message="domain classification disabled (profile)")
        rules = load_rules(s)
        units = collect_units(s, vid, rules)
        cache = _model_cache(s, vid)
    ctx.checkpoint()
    for u in units:
        u.outcome = classify_unit(rules, u.kind, u.data)

    counts: Counter = Counter()
    provider = classifier_provider(cfg.get("classifier_provider"))
    cap = max(0, int(cfg.get("max_model_calls", 500) or 0))
    if provider is not None and any(not u.outcome.resolved for u in units):
        counts.update(run_model(units, rules, provider, cap, ctx, cache))
    else:
        counts["model_calls"] = 0
    ctx.checkpoint()

    rows = build_rows(units, rules, vid)
    with ctx.session() as s:
        write_rows(s, vid, rows)
        if counts.get("model_calls"):
            ver = ctx.version(s)
            s.add(ExtractionRun(document_id=ver.document_id, document_version_id=vid, stage=STAGE,
                                provider=f"llm:{provider.provider_key}", model_name=provider.model_name,
                                configuration_snapshot={"max_model_calls": cap, "taxonomy_version":
                                                        rules.taxonomy_version},
                                status="done", completed_at=datetime.now(UTC),
                                metrics={k: v for k, v in counts.items() if isinstance(v, int)}))

    unit_status: Counter = Counter()
    for u in units:
        if u.model is not None and not u.model.abstain and u.model.labels:
            unit_status[status_for(u.model.labels, weak_only=False)] += 1
        else:
            unit_status[u.outcome.status] += 1
    by_domain = Counter(r["domain"] for r in rows)
    by_level = Counter(u.kind for u in units)
    out = {"units": len(units), "rows": len(rows), "classifier": "active" if provider is not None else "inactive",
           **{f"domain:{k}": v for k, v in sorted(by_domain.items())},
           **{f"status:{k}": v for k, v in sorted(unit_status.items())},
           **{f"level:{k}": v for k, v in sorted(by_level.items())}, **counts}
    msg = (f"{len(units)} units: " + ", ".join(f"{k} {v}" for k, v in sorted(unit_status.items()))
           + f"; {counts.get('model_calls', 0)} model calls")
    return StageResult(ok=True, counts=out, message=msg)
