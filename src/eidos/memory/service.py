"""Agent memory service (shared by the Evidence agent, the Copilot and the Admin API). Contract: docs/MEMORY_CONTRACTS.md.

Memory = short notes on HOW to find or read things (numbering schemes, where tables sit, what an area code means,
why an earlier answer was wrong). It is never evidence and never a value: agents read it, cannot cite it, and every
answer still comes from retrieved, cited document evidence.

Scopes (Scope.kind / Scope.key):
  pack      document_id of the processed document (survives re-processing into a new version)
  template  workbook header signature (copilot_workbook_profiles.header_signature)
  user      user key
  global    "global" (admin-curated conventions)
  thread    chat session id (one running conversation summary, topic "conversation")
Lifecycle: proposed -> active (approve) | rejected; active -> disabled -> active (enable); edit keeps the id and
bumps version. HITL-derived notes (remember()) go active directly when memory.auto_activate_from_hitl.
Settings: profile `memory` block over DEFAULTS (missing keys = defaults). All functions take an open Session and
never commit (the caller's session_scope does).
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from eidos.db.models import AgentMemoryEntry, DocumentVersion
from eidos.ids import stable_id

SCOPE_KINDS = ("pack", "template", "user", "global", "thread")
STATUSES = ("proposed", "active", "rejected", "disabled")
LONG_TERM = ("pack", "template", "user", "global")
CONVERSATION_TOPIC = "conversation"

DEFAULT_PREAMBLE = ("Notes remembered from earlier work on these documents and workbooks. They say where and how to "
                    "look; they are NOT evidence. Never cite them and never answer a value from them - verify every "
                    "fact with the tools and cite the evidence handles.")

DEFAULTS: dict = {
    "enabled": False,
    "scopes": list(LONG_TERM),
    "max_entry_chars": 600,
    "max_chars_per_scope": 4000,
    "agent_proposals": True,
    "max_proposals_per_answer": 2,
    "auto_activate_from_hitl": True,
    "preamble": DEFAULT_PREAMBLE,
    "conversation": {"enabled": True, "max_turns": 6, "summary_chars": 1200, "carry_citations": 6},
    # a proposed / learned note must not carry a quantity: number + unit (drawing numbers like 020-T-1001 are fine)
    "reject_value_patterns": [(r"(?i)\b\d+(?:[.,]\d+)?\s*(?:kg|kgs|t|mt|ton|tons|tonnes?|m|mm|cm|km|rm|rmt|mtr|m2|m3|"
                              r"sqm|sq\.?\s?m|cum|cu\.?\s?m|nos|no\.|nr|sets?|lots?|ls|l|litres?|kw|kva|bar)\b")],
    "user_header": "X-Eidos-User",           # request header naming the user scope; absent -> default_user
    "default_user": "default",
    "copilot": {"plan_hints": True, "learn_from_schema": True, "learn_from_corrections": True,
                "learn_from_aliases": True},
}

# action -> (allowed from-statuses, to-status); "edit" keeps the status
TRANSITIONS: dict[str, tuple[tuple[str, ...], str | None]] = {
    "approve": (("proposed", "rejected", "disabled"), "active"),
    "reject": (("proposed",), "rejected"),
    "disable": (("active",), "disabled"),
    "enable": (("disabled",), "active"),
    "edit": (("proposed", "active", "disabled"), None),
}


class MemoryInputError(ValueError):
    """Invalid memory input (unknown scope, empty / too long content)."""


class MemoryConflict(Exception):
    """A review action that is not allowed from the entry's current status."""


@dataclass(frozen=True)
class Scope:
    kind: str
    key: str

    def __post_init__(self):
        if self.kind not in SCOPE_KINDS:
            raise MemoryInputError(f"unknown memory scope kind {self.kind!r}")
        if not str(self.key or "").strip():
            raise MemoryInputError("memory scope key is empty")

    @property
    def dir(self) -> str:
        return f"/memories/{self.kind}"


# ------------------------------------------------------------------------------------------------ settings
def settings(s: Session | None = None, version_id=None, overrides: dict | None = None) -> dict:
    """DEFAULTS < memory_defaults ruleset < profile `memory` block < overrides."""
    from eidos.index.config import area_settings, deep_merge

    cfg: dict = {}
    if s is not None:
        try:
            vid = uuid.UUID(str(version_id)) if version_id else None
            cfg = area_settings("memory", s, version_id=vid, overrides=overrides)
        except Exception:  # noqa: BLE001 - no profile / ruleset: code defaults
            cfg = dict(overrides or {})
    else:
        cfg = dict(overrides or {})
    return deep_merge(DEFAULTS, cfg)


# ------------------------------------------------------------------------------------------------ helpers
def normalize(content: str | None) -> str:
    return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", str(content or ""))).strip()


def entry_id(scope: Scope, topic: str, content: str) -> uuid.UUID:
    if scope.kind == "thread":
        return stable_id("agent_memory", "thread", scope.key, CONVERSATION_TOPIC)
    return stable_id("agent_memory", scope.kind, scope.key, topic or "general", normalize(content).lower())


def _topic(topic: str | None) -> str:
    t = re.sub(r"[^a-z0-9_\-]+", "_", str(topic or "general").strip().lower()).strip("_")
    return t[:64] or "general"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def to_dict(e: AgentMemoryEntry) -> dict:
    return {"id": str(e.id), "scope_kind": e.scope_kind, "scope_key": e.scope_key, "topic": e.topic,
            "content": e.content, "status": e.status, "source": e.source or {}, "created_by": e.created_by,
            "reviewed_by": e.reviewed_by, "review_comment": e.review_comment, "hits": e.hits, "version": e.version,
            "history": e.history or [],
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "updated_at": e.updated_at.isoformat() if e.updated_at else None,
            "reviewed_at": e.reviewed_at.isoformat() if e.reviewed_at else None}


def _audit(s: Session, action: str, e: AgentMemoryEntry, actor: str, request=None, extra: dict | None = None) -> None:
    from eidos import audit

    audit.record(s, f"memory.{action}", "agent_memory", e.id,
                 f"memory {action}: {e.scope_kind}/{e.topic}: {e.content[:120]}",
                 {"scope_kind": e.scope_kind, "scope_key": e.scope_key, "status": e.status, "version": e.version,
                  **(extra or {})}, request=request, actor=actor)


# ------------------------------------------------------------------------------------------------ scopes
def scopes_for(s: Session, *, version_ids=(), header_signature: str | None = None, user: str | None = None,
               thread_id=None, cfg: dict | None = None) -> list[Scope]:
    """The scopes an agent reads for this request, limited to cfg['scopes'] (+ thread when thread_id is given)."""
    cfg = cfg or DEFAULTS
    kinds = set(cfg.get("scopes") or LONG_TERM)
    out: list[Scope] = []
    if "pack" in kinds and version_ids:
        vids = [uuid.UUID(str(v)) for v in version_ids if v]
        if vids:
            docs = s.scalars(select(DocumentVersion.document_id).where(DocumentVersion.id.in_(vids))).all()
            for d in sorted({str(x) for x in docs if x}):
                out.append(Scope("pack", d))
    if "template" in kinds and header_signature:
        out.append(Scope("template", str(header_signature)))
    if "user" in kinds and user:
        out.append(Scope("user", str(user)))
    if "global" in kinds:
        out.append(Scope("global", "global"))
    if thread_id:
        out.append(Scope("thread", str(thread_id)))
    return out


# ------------------------------------------------------------------------------------------------ writes
def value_like(content: str, cfg: dict | None = None) -> str | None:
    """The first quantity-looking fragment (number + unit) of a note, else None (cfg.reject_value_patterns)."""
    for pat in (cfg or DEFAULTS).get("reject_value_patterns") or []:
        mt = re.search(pat, content or "")
        if mt:
            return mt.group(0)
    return None


def _validate(content: str, cfg: dict, *, allow_values: bool = False) -> str:
    c = normalize(content)
    if not c:
        raise MemoryInputError("memory content is empty")
    limit = int(cfg.get("max_entry_chars") or DEFAULTS["max_entry_chars"])
    if len(c) > limit:
        raise MemoryInputError(f"memory note is {len(c)} characters; the limit is {limit}")
    if not allow_values and (v := value_like(c, cfg)):
        raise MemoryInputError(f"memory notes say how to find things, never values: remove {v!r}")
    return c


def _upsert(s: Session, scope: Scope, content: str, *, topic: str, source: dict | None, actor: str,
            status: str, cfg: dict, allow_values: bool = False) -> AgentMemoryEntry:
    c = _validate(content, cfg, allow_values=allow_values)
    topic = _topic(topic)
    eid = entry_id(scope, topic, c)
    e = s.get(AgentMemoryEntry, eid)
    if e is None:
        e = AgentMemoryEntry(id=eid, scope_kind=scope.kind, scope_key=scope.key, topic=topic, content=c,
                             status=status, source=source or {}, created_by=actor, hits=1, version=1,
                             history=[{"version": 1, "at": _now(), "actor": actor, "action": "create",
                                       "status": status}])
        s.add(e)
        s.flush()
        _audit(s, "create", e, actor)
        return e
    e.hits = (e.hits or 0) + 1
    if status == "active" and e.status == "proposed":  # a HITL signal confirms an earlier proposal
        e.status, e.version = "active", (e.version or 1) + 1
        e.reviewed_by, e.reviewed_at = actor, datetime.now(UTC)
        e.history = [*(e.history or []), {"version": e.version, "at": _now(), "actor": actor, "action": "confirm",
                                          "status": "active"}]
        _audit(s, "confirm", e, actor)
    s.flush()
    return e


def propose(s: Session, scope: Scope, content: str, *, topic: str = "general", source: dict | None = None,
            actor: str = "agent", cfg: dict | None = None) -> dict:
    """An agent / rule proposal: status proposed (an existing entry only counts a hit; status unchanged)."""
    cfg = cfg or DEFAULTS
    src = {"kind": "agent_proposal", **(source or {})}
    return to_dict(_upsert(s, scope, content, topic=topic, source=src, actor=actor, status="proposed", cfg=cfg))


def remember(s: Session, scope: Scope, content: str, *, topic: str = "general", source: dict | None = None,
             actor: str = "system", cfg: dict | None = None) -> dict:
    """A note derived from a human decision (approved schema, correction, confirmed alias): active when
    cfg.auto_activate_from_hitl, else proposed."""
    cfg = cfg or DEFAULTS
    status = "active" if cfg.get("auto_activate_from_hitl", True) else "proposed"
    return to_dict(_upsert(s, scope, content, topic=topic, source=source, actor=actor, status=status, cfg=cfg))


def create(s: Session, scope: Scope, content: str, *, topic: str = "general", actor: str = "admin",
           cfg: dict | None = None, request=None) -> dict:
    """An admin-written note: active immediately."""
    cfg = cfg or DEFAULTS
    e = _upsert(s, scope, content, topic=topic, source={"kind": "admin"}, actor=actor, status="active", cfg=cfg,
                allow_values=True)
    if e.status != "active":
        return review(s, e.id, "approve" if e.status in ("proposed", "rejected") else "enable", actor=actor,
                      request=request)
    return to_dict(e)


def review(s: Session, eid, action: str, *, actor: str = "admin", comment: str | None = None,
           content: str | None = None, topic: str | None = None, cfg: dict | None = None, request=None) -> dict:
    """approve | reject | disable | enable | edit. A transition not allowed from the current status -> MemoryConflict."""
    if action not in TRANSITIONS:
        raise MemoryInputError(f"unknown memory action {action!r}")
    e = s.get(AgentMemoryEntry, uuid.UUID(str(eid)))
    if e is None:
        raise LookupError(f"memory entry {eid} not found")
    allowed, to = TRANSITIONS[action]
    if e.status not in allowed:
        raise MemoryConflict(f"cannot {action} a memory entry that is {e.status}")
    h: dict = {"at": _now(), "actor": actor, "action": action}
    if action == "edit":
        c = _validate(content if content is not None else e.content, cfg or DEFAULTS, allow_values=True)
        h["previous"] = e.content
        e.content = c
        if topic:
            e.topic = _topic(topic)
    else:
        e.status = to
    e.version = (e.version or 1) + 1
    e.reviewed_by, e.reviewed_at = actor, datetime.now(UTC)
    if comment is not None:
        e.review_comment = comment
    e.history = [*(e.history or []), {**h, "version": e.version, "status": e.status,
                                      **({"comment": comment} if comment else {})}]
    s.flush()
    _audit(s, action, e, actor, request)
    return to_dict(e)


# ------------------------------------------------------------------------------------------------ reads
def get(s: Session, eid) -> dict | None:
    e = s.get(AgentMemoryEntry, uuid.UUID(str(eid)))
    return to_dict(e) if e else None


def list_entries(s: Session, *, scope_kind: str | None = None, scope_key: str | None = None,
                 status: str | None = None, q: str | None = None, limit: int = 200, offset: int = 0) -> dict:
    stmt = select(AgentMemoryEntry)
    if scope_kind:
        stmt = stmt.where(AgentMemoryEntry.scope_kind == scope_kind)
    else:
        stmt = stmt.where(AgentMemoryEntry.scope_kind != "thread")
    if scope_key:
        stmt = stmt.where(AgentMemoryEntry.scope_key == scope_key)
    if status:
        stmt = stmt.where(AgentMemoryEntry.status == status)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(AgentMemoryEntry.content.ilike(like), AgentMemoryEntry.topic.ilike(like)))
    total = s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = s.scalars(stmt.order_by(AgentMemoryEntry.updated_at.desc().nullslast(),
                                   AgentMemoryEntry.created_at.desc()).limit(limit).offset(offset)).all()
    return {"total": int(total), "items": [to_dict(e) for e in rows]}


def active_entries(s: Session, scopes: list[Scope]) -> list[AgentMemoryEntry]:
    long_term = [sc for sc in scopes if sc.kind != "thread"]
    if not long_term:
        return []
    cond = or_(*[(AgentMemoryEntry.scope_kind == sc.kind) & (AgentMemoryEntry.scope_key == sc.key)
                 for sc in long_term])
    return list(s.scalars(select(AgentMemoryEntry).where(cond, AgentMemoryEntry.status == "active")
                          .order_by(AgentMemoryEntry.scope_kind, AgentMemoryEntry.topic,
                                    AgentMemoryEntry.hits.desc(), AgentMemoryEntry.created_at, AgentMemoryEntry.id)))


def render(s: Session, scopes: list[Scope], cfg: dict | None = None) -> dict[str, str]:
    """Read-only memory files: {"/memories/<kind>/AGENTS.md": text, "/memories/<kind>/<topic>.md": text}.
    One AGENTS.md per scope kind (several keys of a kind, e.g. two packs, are merged), topics in order, up to
    max_chars_per_scope; topics that do not fit go to their own file, listed at the end of AGENTS.md.
    Kinds without active notes produce no file."""
    cfg = cfg or DEFAULTS
    cap = int(cfg.get("max_chars_per_scope") or DEFAULTS["max_chars_per_scope"])
    by_kind: dict[str, dict[str, list[str]]] = {}
    for e in active_entries(s, scopes):
        by_kind.setdefault(e.scope_kind, {}).setdefault(e.topic, []).append(e.content)
    files: dict[str, str] = {}
    for kind, topics in by_kind.items():
        head = f"# Memory ({kind})\n{cfg.get('preamble') or DEFAULT_PREAMBLE}\n"
        body, overflow = head, []
        for topic, notes in topics.items():
            block = f"\n## {topic}\n" + "\n".join(f"- {n}" for n in notes) + "\n"
            if len(body) + len(block) <= cap:
                body += block
            else:
                overflow.append(topic)
                files[f"/memories/{kind}/{topic}.md"] = f"# Memory ({kind}) - {topic}\n" + block
        if overflow:
            body += "\nMore notes (read_file when relevant): " + ", ".join(
                f"/memories/{kind}/{t}.md" for t in overflow) + "\n"
        files[f"/memories/{kind}/AGENTS.md"] = body
    return files


def memory_version(s: Session, scopes: list[Scope]) -> str:
    """Deterministic version of the active long-term memory of these scopes ("none" when empty). Goes into cache
    keys (copilot query plans) so a memory change re-plans instead of reusing a stale plan."""
    rows = sorted((str(e.id), int(e.version or 1)) for e in active_entries(s, scopes))
    if not rows:
        return "none"
    return hashlib.sha256(repr(rows).encode()).hexdigest()[:16]


# ------------------------------------------------------------------------------------------------ conversation
def thread_summary(s: Session, thread_id) -> dict | None:
    e = s.get(AgentMemoryEntry, stable_id("agent_memory", "thread", str(thread_id), CONVERSATION_TOPIC))
    return to_dict(e) if e else None


def put_thread_summary(s: Session, thread_id, content: str, *, refs: dict | None = None,
                       cfg: dict | None = None) -> dict:
    """Upsert the running conversation summary of a chat (always active; content replaced; capped at
    conversation.summary_chars, truncated rather than rejected)."""
    cfg = cfg or DEFAULTS
    limit = int((cfg.get("conversation") or {}).get("summary_chars") or 1200)
    c = normalize(content)[:limit]
    sc = Scope("thread", str(thread_id))
    eid = entry_id(sc, CONVERSATION_TOPIC, c)
    e = s.get(AgentMemoryEntry, eid)
    if e is None:
        e = AgentMemoryEntry(id=eid, scope_kind="thread", scope_key=sc.key, topic=CONVERSATION_TOPIC, content=c,
                             status="active", source={"kind": "conversation", "refs": refs or {}},
                             created_by="system", hits=1, version=1, history=[])
        s.add(e)
    else:
        e.content, e.source = c, {"kind": "conversation", "refs": refs or {}}
        e.version = (e.version or 1) + 1
    s.flush()
    return to_dict(e)


# ------------------------------------------------------------------------------------------------ purge
def purge_document(s: Session, document_id) -> int:
    """Delete the pack memory of a deleted document."""
    r = s.execute(delete(AgentMemoryEntry).where(AgentMemoryEntry.scope_kind == "pack",
                                                 AgentMemoryEntry.scope_key == str(document_id)))
    return int(r.rowcount or 0)


def purge_thread(s: Session, thread_id) -> int:
    r = s.execute(delete(AgentMemoryEntry).where(AgentMemoryEntry.scope_kind == "thread",
                                                 AgentMemoryEntry.scope_key == str(thread_id)))
    return int(r.rowcount or 0)


def scope_from(kind: str, key: Any) -> Scope:
    return Scope(str(kind), str(key))
