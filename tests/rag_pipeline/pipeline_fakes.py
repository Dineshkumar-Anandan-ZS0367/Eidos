"""Fakes for the pipeline v2 tests: a RetrievalService whose answers depend on the query (per channel), plan replies
and synthetic census data-sheet words (layout as in tests/copilot_census)."""

from __future__ import annotations

from rag_fakes import FakeService


class ChannelService(FakeService):
    """text: {substring of the query: [candidates]}; ident: {identifier: [candidates]}; visual: [candidates] for
    every visual query (or {substring: [...]}); neighbors: {str(ref.id): [candidates]}."""

    def __init__(self, *, text: dict | None = None, ident: dict | None = None, visual=None,
                 neighbors: dict | None = None):
        super().__init__([], neighbors=neighbors or {})
        self.text_map = text or {}
        self.ident_map = ident or {}
        self.visual_map = visual if visual is not None else []

    @staticmethod
    def _pick(mapping: dict, query: str) -> list:
        out = []
        for k, v in mapping.items():
            if k.lower() in (query or "").lower():
                out += [c for c in v if c not in out]
        return out

    def hybrid(self, query, filters=None, top_k=20, channels=()):
        self.calls.append(("hybrid", query, tuple(channels), filters))
        if tuple(channels) == ("identifier",):
            return self._pick(self.ident_map, query)[:top_k], {"channels": list(channels)}
        return [], {}

    def search_text(self, query, filters=None, top_k=10, representation_types=None):
        self.calls.append(("search_text", query, filters))
        return self._pick(self.text_map, query)[:top_k]

    def search_exact_identifier(self, identifier, filters=None, top_k=10):
        self.calls.append(("search_exact_identifier", identifier, filters))
        return list(self.ident_map.get(identifier, []))[:top_k]

    def search_visual(self, query, filters=None, top_k=10, text_page_ids=None):
        self.calls.append(("search_visual", query, filters))
        if isinstance(self.visual_map, dict):
            return self._pick(self.visual_map, query)[:top_k]
        return list(self.visual_map)[:top_k]


def sub(question: str, *, field: str = "", keywords=(), semantic: str = "", visual: str = "", identifiers=(),
        form: str = "value_unit", pages=()) -> dict:
    return {"question": question, "field": field,
            "graph": {"identifiers": list(identifiers), "entity_types": []},
            "text": {"keywords": list(keywords), "semantic": semantic or question},
            "visual": {"description": visual}, "scope": {"doc_kinds": [], "page_hints": list(pages)},
            "answer_form": form}


def plan_reply(subs: list[dict], *, intent: str = "lookup", form: str = "value_unit", tags=(), numbers=(),
               area=None, census=None, **subject) -> dict:
    return {"subject": {"sheets": subject.get("sheets", []), "buildings": subject.get("buildings", []),
                        "equipment": subject.get("equipment", []), "tags": list(tags),
                        "drawing_numbers": list(numbers), "area": area},
            "intent": intent, "answer_form": form, "sub_questions": subs, "census": census}


# ---------------------------------------------------------------------------------------------- census words
def w(x0, y0, text, block, line=0, width=40, h=7):
    return [x0, y0, x0 + width, y0 + h, text, block, line, 0]


def sheet(number: str, columns: list[tuple[str, list[str]]], page_w=595, page_h=841) -> dict:
    """A data-sheet page: a row of tag columns, each with the words printed below it."""
    words = [w(400, 40, number, 1, width=110)]
    for c, (tag, below) in enumerate(columns):
        x = 225 + 118 * c
        words.append(w(x, 113, tag, 40 + c * 10, width=45))
        for k, txt in enumerate(below):
            words.append(w(x, 125 + 12 * k, txt, 41 + c * 10 + k))
    return {"page_w": page_w, "page_h": page_h, "coord": "pt_topleft_displayed", "words": words}


def tag_index(C, version_id: str, pages: dict[int, tuple[str, dict]], cfg: dict):
    """A census TagIndex built like census.tag_index() from synthetic pages {page_number: (page_id, words)}."""
    import re

    idx = C.TagIndex(version_id=version_id)
    rx = re.compile(cfg["sheet_number_pattern"])
    texts: dict[str, list[str]] = {}
    for pn, (pid, words) in pages.items():
        idx.pages_read += 1
        text = " ".join(str(x[4]) for x in words["words"])
        m = rx.search(text)
        sh = m.group(0) if m else "toc:t1"
        texts.setdefault(sh, []).append(text)
        for h in C.page_tags(words, cfg, pn):
            h.page_id, h.toc_node_id, h.sheet = pid, "t1", sh
            idx.hits.append(h)
    idx.doc_text = {k: C._norm_text(" ".join(v)) for k, v in texts.items()}
    return idx
