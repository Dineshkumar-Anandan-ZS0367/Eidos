"""Fakes for the Evidence agent tests: candidates shaped like eidos.rag.evidence.Candidate, a RetrievalService with
canned answers, and a scripted Eidos chat client (same .chat() interface and ChatResult as the real adapters)."""

from __future__ import annotations

import json
import uuid
from collections import namedtuple
from dataclasses import dataclass, field
from typing import Any

from eidos.providers.openai_compat import ChatResult
from eidos.rag.llm import extract_json

Ref = namedtuple("Ref", "kind id")


@dataclass
class FakeCandidate:
    ref: Any
    document_version_id: str = "00000000-0000-0000-0000-000000000001"
    document_id: str | None = None
    doc_number: str | None = "DOC-001"
    document_title: str | None = "Synthetic pack"
    page_id: str | None = None
    page_number: int | None = 3
    pack_page_number: int | None = None
    printed_label: str | None = None
    region_id: str | None = None
    bbox: dict | None = None
    coordinate_system: str = "norm_tl"
    section_path: list = field(default_factory=lambda: ["DOC-001 Pump datasheet"])
    object_type: str | None = "paragraph"
    title: str | None = None
    text: str = ""
    evidence_ref: str | None = None
    origin: str = "direct"
    via: list = field(default_factory=list)
    channels: dict = field(default_factory=lambda: {"lexical": {"rank": 1, "raw": 1.0}})
    fused_score: float = 0.5
    status: str = "observed"
    uncertain: bool = False
    models: dict = field(default_factory=dict)
    image_url: str | None = None

    def key(self):
        return (self.ref.kind, str(self.ref.id))


def cand(kind: str = "object", text: str = "", **kw) -> FakeCandidate:
    return FakeCandidate(ref=Ref(kind, uuid.uuid4()), text=text, page_id=kw.pop("page_id", str(uuid.uuid4())),
                         **kw)


def view(text: str = "SECTION A-A", **kw) -> FakeCandidate:
    return cand("region", text, object_type="view", title=kw.pop("title", "SECTION A-A"), origin="visual",
                region_id=str(uuid.uuid4()), bbox={"x0": 0.1, "y0": 0.1, "x1": 0.5, "y1": 0.5},
                channels={"visual": {"rank": 1, "raw": 0.8}}, **kw)


class FakeService:
    def __init__(self, first: list, *, text_hits: list | None = None, neighbors: dict | None = None,
                 visual: list | None = None):
        self.first = first
        self.text_hits = text_hits or []
        self.neighbors = neighbors or {}
        self.visual = visual or []
        self.calls: list[tuple] = []

    def hybrid(self, query, filters=None, top_k=20, channels=()):
        self.calls.append(("hybrid", query))
        return list(self.first), {"channels": list(channels)}

    def search_text(self, query, filters=None, top_k=10, representation_types=None):
        self.calls.append(("search_text", query))
        return list(self.text_hits)[:top_k]

    def search_exact_identifier(self, identifier, filters=None, top_k=10):
        self.calls.append(("search_exact_identifier", identifier))
        return list(self.text_hits)[:top_k]

    def search_visual(self, query, filters=None, top_k=10, text_page_ids=None):
        self.calls.append(("search_visual", query))
        return list(self.visual)[:top_k]

    def get_graph_neighbors(self, ref, relationship_types=None, depth=1, limits=None, **kw):
        self.calls.append(("get_graph_neighbors", ref))
        return {"nodes": list(self.neighbors.get(str(ref.id), [])), "edges": [], "truncated": None}

    def get_object_evidence(self, ref):
        return {"candidate": None, "evidence": [{"page_number": 3, "source_text": "rated 50 m3/h"}]}

    def get_page_or_crop(self, page_id, region_id=None, query=None):
        return {"page": {"page_number": 3}, "image_url": f"/api/pages/{page_id}/image", "objects": []}

    def get_section_pages(self, section_id, page_window=None):
        return {"section": None, "pages": []}

    def get_coverage(self, scope=None):
        return {"summary": {"pages_total": 3, "visual_units": 0}}


def result(content: str, parsed=None, raw: dict | None = None) -> ChatResult:
    return ChatResult(content, parsed, raw or {"choices": [{"message": {"content": content}}]}, "fake-llm", 0.01, 1)


class ScriptedClient:
    """replies: strings / dicts (JSON-dumped) / callables(messages, json_schema, kw) -> str|ChatResult, consumed in
    order; when exhausted, `default` is used."""

    def __init__(self, replies=(), default=None):
        self.replies = list(replies)
        self.default = default
        self.calls: list[dict] = []

    def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        self.calls.append({"messages": messages, "schema": json_schema, "schema_name": schema_name, "kw": kw})
        r = self.replies.pop(0) if self.replies else self.default
        if callable(r):
            r = r(messages, json_schema, kw)
        if isinstance(r, ChatResult):
            return r
        if isinstance(r, Exception):
            raise r
        content = json.dumps(r) if isinstance(r, dict) else str(r if r is not None else "")
        return result(content, extract_json(content) if json_schema is not None else None)


def tool(name: str, **args) -> dict:
    return {"action": "tool", "tool": name, "args": args}


def final(answer: str, claims: list, insufficient: bool = False, **kw) -> dict:
    return {"action": "final", "final": {"answer": answer, "claims": claims, "insufficient_evidence": insufficient,
                                         "unresolved": kw.get("unresolved", []),
                                         "conflicts": kw.get("conflicts", [])}}


def claim(text: str, *handles: str, basis: str = "text_states") -> dict:
    return {"text": text, "evidence": list(handles), "basis": basis}
