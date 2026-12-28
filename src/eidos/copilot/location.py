"""Location resolution (package Q): a workbook dimension label ("ADMIN BLDG", "COT Area", "WARE HOUSE") -> the
parts of the processed corpus that belong to it.

Three levels (review §7), each only when the previous found nothing:
1. exact: the normalized label as a whole phrase in TOC titles, document titles, title-block objects and
   drawing-view / region labels;
2. aliases: W's alias registry (eidos.copilot.aliases.location_aliases), the retrieval policy's alias table and
   the plan's aliases, matched the same way;
3. semantic: text search for the label (RetrievalService.search_text); weakest, flagged as such.

The result is a retrieval *preference* (TOC scope, pages) - never proof that something is absent: retrieval relaxes
it when it yields too little. All SQL is read-only and version-isolated."""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import asdict, dataclass, field

from sqlalchemy import text

log = logging.getLogger(__name__)

DEFAULTS: dict = {
    "sources": ["toc_title", "document_title", "title_block", "region_label"],
    "title_block_object_types": ["title_block"],
    "region_types": ["view", "detail", "inset", "key_plan", "schedule", "panel", "title_block", "sheet"],
    "max_matches": 50,
    "semantic_top_k": 5,
    "semantic_min_score": 0.0,
    "aliases": {},  # {"ADMIN BLDG": ["ADMINISTRATION BUILDING"], ...} (normalized lookup)
    "min_term_chars": 2,
}

_NON_ALNUM = re.compile(r"[^A-Z0-9]+")


def norm_phrase(value) -> str:
    """Upper case, every non-alphanumeric run as one space: "Admin. Bldg-2" -> "ADMIN BLDG 2"."""
    return _NON_ALNUM.sub(" ", str(value or "").upper()).strip()


def mentions(haystack, term: str) -> bool:
    """Whole-phrase match of a normalized term in a text (word boundaries)."""
    t = norm_phrase(term)
    if not t:
        return False
    return f" {t} " in f" {norm_phrase(haystack)} "


@dataclass
class LocationResolution:
    label: str | None
    terms: list[str] = field(default_factory=list)  # label + aliases (as given)
    method: str | None = None  # exact | alias | semantic | None (unresolved)
    toc_node_ids: list[str] = field(default_factory=list)
    page_ids: list[str] = field(default_factory=list)
    version_ids: list[str] = field(default_factory=list)  # versions whose document title names the location
    matches: list[dict] = field(default_factory=list)  # [{source, kind, id, text, term, method}]

    @property
    def resolved(self) -> bool:
        """Resolved by metadata (exact / alias). A semantic match is only a weak scope."""
        return self.method in ("exact", "alias") and bool(self.toc_node_ids or self.page_ids or self.version_ids)

    @property
    def has_scope(self) -> bool:
        return bool(self.toc_node_ids or self.page_ids or self.version_ids)

    def to_dict(self) -> dict:
        return asdict(self)


def alias_terms(label: str, *, plan_aliases=(), cfg: dict | None = None) -> list[str]:
    """Aliases of a label: W's registry, the policy table, the plan (deduplicated, label excluded)."""
    cfg = cfg or DEFAULTS
    out: list[str] = []
    try:
        from eidos.copilot.aliases import location_aliases  # package W

        out += list(location_aliases(label) or [])
    except Exception:  # noqa: BLE001, S110 - W not installed yet
        pass
    table = {norm_phrase(k): v for k, v in (cfg.get("aliases") or {}).items()}
    out += list(table.get(norm_phrase(label)) or [])
    out += [a for a in plan_aliases or [] if a]
    seen = {norm_phrase(label)}
    res = []
    for a in out:
        n = norm_phrase(a)
        if n and n not in seen:
            seen.add(n)
            res.append(str(a).strip())
    return res


def _like(term: str) -> str:
    """ILIKE prefilter: the longest token of the normalized term (verified by `mentions` afterwards)."""
    toks = sorted(norm_phrase(term).split(), key=len, reverse=True)
    tok = toks[0] if toks else term
    return "%" + tok.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _exact(s, terms: list[str], vids: list[uuid.UUID], cfg: dict, method: str) -> list[dict]:
    out: list[dict] = []
    lim = int(cfg.get("max_matches") or 50)
    srcs = set(cfg.get("sources") or [])
    min_chars = int(cfg.get("min_term_chars") or 2)
    for term in terms:
        if len(norm_phrase(term).replace(" ", "")) < min_chars:
            continue
        p = {"v": vids, "p": _like(term), "n": lim * 4}

        def rows(sql, p=p):
            try:
                with s.begin_nested():
                    return s.execute(text(sql), p).all()
            except Exception as e:  # noqa: BLE001
                log.debug("location query failed: %s", e)
                return []
        if "toc_title" in srcs:
            for nid, title, dno in rows("SELECT id, title, doc_number FROM toc_nodes WHERE document_version_id = "
                                        "ANY(:v) AND (title ILIKE :p OR coalesce(summary, '') ILIKE :p) LIMIT :n"):
                if mentions(title, term):
                    out.append({"source": "toc_title", "kind": "toc_node", "id": str(nid), "toc_node_id": str(nid),
                                "text": f"{dno or ''} {title}".strip(), "term": term, "method": method})
        if "document_title" in srcs:
            for vid, title in rows("SELECT v.id, coalesce(d.title, d.filename) FROM document_versions v "
                                   "JOIN documents d ON d.id = v.document_id WHERE v.id = ANY(:v) "
                                   "AND coalesce(d.title, d.filename) ILIKE :p LIMIT :n"):
                if mentions(title, term):
                    out.append({"source": "document_title", "kind": "document_version", "id": str(vid),
                                "text": title, "term": term, "method": method})
        if "title_block" in srcs:
            p["ot"] = list(cfg.get("title_block_object_types") or ["title_block"])
            for oid, pid, nid, body in rows(
                    "SELECT o.id, o.page_id, coalesce(o.toc_node_id, pg.toc_node_id), "
                    "concat_ws(' ', o.title, o.content_text, o.structured_content::text) FROM information_objects o "
                    "JOIN pages pg ON pg.id = o.page_id WHERE o.document_version_id = ANY(:v) "
                    "AND o.object_type = ANY(:ot) AND (o.content_text ILIKE :p OR o.title ILIKE :p "
                    "OR o.structured_content::text ILIKE :p) LIMIT :n"):
                if mentions(body, term):
                    out.append({"source": "title_block", "kind": "object", "id": str(oid), "page_id": str(pid),
                                "toc_node_id": str(nid) if nid else None, "text": (body or "")[:200], "term": term,
                                "method": method})
        if "region_label" in srcs:
            p["rt"] = list(cfg.get("region_types") or [])
            for rid, pid, nid, label in rows(
                    "SELECT r.id, r.page_id, coalesce(r.toc_node_id, pg.toc_node_id), r.label FROM regions r "
                    "JOIN pages pg ON pg.id = r.page_id WHERE r.document_version_id = ANY(:v) "
                    "AND r.label ILIKE :p AND (cardinality(CAST(:rt AS text[])) = 0 OR r.region_type = ANY(:rt)) "
                    "LIMIT :n"):
                if mentions(label, term):
                    out.append({"source": "region_label", "kind": "region", "id": str(rid), "page_id": str(pid),
                                "toc_node_id": str(nid) if nid else None, "text": label, "term": term,
                                "method": method})
    return out[: lim * 2]


def _semantic(service, label: str, cfg: dict) -> list[dict]:
    if service is None:
        return []
    try:
        cands = service.search_text(label, top_k=int(cfg.get("semantic_top_k") or 5))
    except Exception as e:  # noqa: BLE001
        log.debug("semantic location search failed: %s", e)
        return []
    out = []
    floor = float(cfg.get("semantic_min_score") or 0.0)
    for c in cands or []:
        if float(getattr(c, "fused_score", 0.0) or 0.0) < floor:
            continue
        node = ((getattr(c, "extra", None) or {}).get("toc_node") or {})
        nid = node.get("id") if isinstance(node, dict) else None
        if c.ref.kind == "toc_node":
            nid = str(c.ref.id)
        out.append({"source": "semantic", "kind": c.ref.kind, "id": str(c.ref.id), "page_id": c.page_id,
                    "toc_node_id": nid, "text": (c.text or "")[:200], "term": label, "method": "semantic"})
    return out


def _descendants(s, node_ids: list[str]) -> list[str]:
    if not node_ids:
        return []
    rows = s.execute(text("""
        WITH RECURSIVE d AS (SELECT id FROM toc_nodes WHERE id = ANY(:ids)
                             UNION SELECT t.id FROM toc_nodes t JOIN d ON t.parent_id = d.id)
        SELECT id FROM d"""), {"ids": [uuid.UUID(x) for x in node_ids]}).all()
    return [str(r[0]) for r in rows]


def resolve_location(label: str | None, *, version_ids, plan_aliases=(), service=None,
                     cfg: dict | None = None) -> LocationResolution:
    """Label -> LocationResolution (exact -> aliases -> semantic). Unresolved labels return method None."""
    from eidos.db.session import session_scope

    cfg = {**DEFAULTS, **(cfg or {})}
    if not label or not str(label).strip():
        return LocationResolution(label=None)
    aliases = alias_terms(label, plan_aliases=plan_aliases, cfg=cfg)
    res = LocationResolution(label=str(label).strip(), terms=[str(label).strip(), *aliases])
    vids = []
    for v in version_ids or []:
        try:
            vids.append(uuid.UUID(str(v)))
        except ValueError:
            continue
    if not vids:
        return res
    with session_scope() as s:
        matches = _exact(s, [res.label], vids, cfg, "exact")
        method = "exact" if matches else None
        if not matches and aliases:
            matches = _exact(s, aliases, vids, cfg, "alias")
            method = "alias" if matches else None
        if not matches:
            matches = _semantic(service, res.label, cfg)
            method = "semantic" if matches else None
        res.matches, res.method = matches, method
        nodes = [m["toc_node_id"] for m in matches if m.get("toc_node_id")]
        res.toc_node_ids = _descendants(s, list(dict.fromkeys(nodes)))
        res.page_ids = list(dict.fromkeys(m["page_id"] for m in matches if m.get("page_id")))
        if res.toc_node_ids:
            res.page_ids = list(dict.fromkeys(res.page_ids + [str(r[0]) for r in s.execute(text(
                "SELECT id FROM pages WHERE toc_node_id = ANY(:ids) LIMIT 5000"),
                {"ids": [uuid.UUID(x) for x in res.toc_node_ids]})]))
        res.version_ids = list(dict.fromkeys(m["id"] for m in matches if m["kind"] == "document_version"))
    return res


def location_match(item_text: str, page_id, toc_node_id, version_id, loc: LocationResolution | None) -> dict | None:
    """How a piece of evidence relates to the resolved location: {label, match, method}. match is True when the
    evidence lies in a matched document / page / version or names the label or an alias; None when unknown (never
    False - an unmatched location is a preference, not a contradiction)."""
    if loc is None or not loc.label:
        return None
    in_scope = (toc_node_id and str(toc_node_id) in loc.toc_node_ids) or (page_id and str(page_id) in loc.page_ids) \
        or (version_id and str(version_id) in loc.version_ids)
    if in_scope and loc.resolved:
        return {"label": loc.label, "match": True, "method": loc.method}
    for t in loc.terms:
        if mentions(item_text, t):
            return {"label": loc.label, "match": True, "method": "text" if t == loc.label else "alias_text"}
    if in_scope:  # only a semantic neighbourhood: not a confirmation
        return {"label": loc.label, "match": None, "method": "semantic_scope"}
    return {"label": loc.label, "match": None, "method": None}


__all__ = ["DEFAULTS", "LocationResolution", "alias_terms", "location_match", "mentions", "norm_phrase",
           "resolve_location"]
