"""Shared fake VLM client + canned responses for the extract-drawing tests (no network)."""

from __future__ import annotations

import json
import re
import threading

from eidos.providers.openai_compat import ChatResult, OpenAICompatClient

VALID = {
    "diagram_type": "pid", "diagram_type_confidence": 0.9,
    "components": [
        {"id": "c1", "type": "pump", "tag": "P-8213A", "label": "crude charge pump", "bbox": [100, 200, 300, 400],
         "confidence": 0.9, "evidence": "observed",
         "attributes": [{"name": "size", "value": "6\"", "unit": None, "evidence": "observed"}]},
        {"id": "c2", "type": "pump", "tag": "P-8213B", "label": None, "bbox": [400, 200, 600, 400],
         "confidence": 0.85, "evidence": "observed"},
        {"id": "c3", "type": "transmitter", "tag": "LT-101", "label": "level transmitter", "bbox": [700, 100, 800, 200],
         "confidence": 0.7, "evidence": "observed"},
        {"id": "c4", "type": "strange_widget", "tag": None, "label": "unreadable symbol", "bbox": [5, 5, 50, 50],
         "confidence": 0.2, "evidence": "inferred"},
    ],
    "connections": [
        {"source_id": "c1", "target_id": "c2", "relationship_type": "FEEDS", "direction": "forward",
         "line_label": "6\"-P-1001-A1A", "confidence": 0.8, "evidence": "observed"},
        {"source_id": "c3", "target_id": "c2", "relationship_type": "SIGNALS_TO", "direction": "forward",
         "line_label": None, "confidence": 0.6, "evidence": "inferred"},
        {"source_id": "c1", "target_id": "c9", "relationship_type": "FEEDS", "direction": "forward",
         "confidence": 0.5, "evidence": "observed"},  # unknown component -> dropped
        {"source_id": "c2", "target_id": "c1", "relationship_type": "RECIRCULATES", "direction": "reverse",
         "confidence": 0.4, "evidence": "inferred"},  # unknown type -> ASSOCIATED_WITH, reversed
    ],
    "summary": "Two crude charge pumps in parallel with a level transmitter.",
    "uncertainties": ["c4 symbol unreadable"],
}
INVALID = {"diagram_type": "pid", "components": [{"id": "c1", "type": "pump"}], "summary": 3}


class FakeChat:
    """Replaces OpenAICompatClient.chat: initial (image) calls pop from `initial`; repair calls from `repair`."""

    def __init__(self, initial: list, repair: list, by_tile: bool = False):
        """by_tile: tiles are analysed concurrently, so answer an image call "(tile k of n)" with initial[k-1]
        instead of popping in call order."""
        self.initial, self.repair, self.calls = list(initial), list(repair), []
        self.by_tile, self._lock = by_tile, threading.Lock()

    def install(self, monkeypatch):
        def chat(client, messages, *, json_schema=None, schema_name="output", **kw):
            return self(client, messages, json_schema=json_schema, schema_name=schema_name, **kw)

        monkeypatch.setattr(OpenAICompatClient, "chat", chat)

    def __call__(self, client, messages, *, json_schema=None, schema_name="output", **kw):
        is_image = isinstance(messages[-1]["content"], list)
        with self._lock:
            self.calls.append({"image": is_image, "schema_name": schema_name, "schema": json_schema,
                               "system": messages[0]["content"], "user": messages[-1]["content"]})
            m = re.search(r"\(tile (\d+) of \d+\)", messages[-1]["content"][0]["text"]) if is_image else None
            if self.by_tile and m:
                obj = self.initial[int(m.group(1)) - 1]
            else:
                queue = self.initial if is_image else self.repair
                obj = queue.pop(0) if queue else VALID
        content = obj if isinstance(obj, str) else json.dumps(obj)
        parsed = None
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            pass
        return ChatResult(content, parsed, {"choices": [{"message": {"content": content}}]}, "Qwen-test", 0.01, 1)
