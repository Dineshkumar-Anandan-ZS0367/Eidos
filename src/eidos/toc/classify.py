"""doc_kind / discipline (ruleset `toc_doc_kind`) and section (ruleset `toc_sections`) of TOC documents."""

from __future__ import annotations

import re

from eidos.registry.rules import evaluate, evaluate_first
from eidos.toc.config import TocConfig

_PLACEHOLDER = re.compile(r"^\{\w+\}$")


def clean_output(d: dict | None) -> dict:
    """Drop rule outputs whose template placeholder had no regex group ("{revision}")."""
    return {k: v for k, v in (d or {}).items() if not (isinstance(v, str) and _PLACEHOLDER.match(v))}


def classify(doc_number: str | None, doc_number_normalized: str | None, title: str | None,
             revision: str | None, cfg: TocConfig, hint_kind: str | None = None) -> dict:
    data = {"doc_number": doc_number or "", "doc_number_normalized": doc_number_normalized or "",
            "title": title or "", "revision": revision or ""}
    kind = disc = None
    kind_rule = disc_rule = None
    for out in evaluate(cfg.rules.get("toc_doc_kind") or [], data):
        if kind is None and out.get("doc_kind"):
            kind, kind_rule = out["doc_kind"], out.get("_rule")
        if disc is None and out.get("discipline"):
            disc, disc_rule = out["discipline"], out.get("_rule")
        if kind and disc:
            break
    if kind is None and hint_kind:
        kind, kind_rule = hint_kind, "hint"
    return {"doc_kind": kind, "discipline": disc, "rules": {"doc_kind": kind_rule, "discipline": disc_rule}}


def slug(s: str, max_len: int = 60) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:max_len] or "section"


def section_of(doc_kind: str | None, discipline: str | None, doc_number_normalized: str | None,
               title: str | None, printed_section: str | None, cfg: TocConfig) -> tuple[str, str]:
    """-> (section_key, section_title)."""
    data = {"doc_kind": doc_kind, "discipline": discipline, "doc_number_normalized": doc_number_normalized or "",
            "title": title or "", "printed_section": printed_section}
    out = clean_output(evaluate_first(cfg.rules.get("toc_sections") or [], data))
    if out.get("section_title"):
        t = out["section_title"]
        return "printed_" + slug(t, 55), t
    key = out.get("section_key") or cfg.p("default_section", "other")
    return key, cfg.taxonomy_label("toc_section", key) or key
