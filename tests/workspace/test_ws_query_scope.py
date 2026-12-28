"""eidos.query.ask over several versions (version_ids) and project instructions in the answer prompt.
Synthetic graph versions (tests/export/graph_synth); no embedding model (fake embedder, missing collections),
no remote LLM (fake client)."""

from __future__ import annotations

import pytest

from eidos.providers.openai_compat import ChatResult


class FakeEmbedder:
    def embed_query(self, text):
        return [0.0] * 384


OPTS = {"embedder": FakeEmbedder(), "index": {"text_collection": "ws_test_none", "toc_collection": "ws_test_none"}}


@pytest.fixture(scope="module")
def three_versions(ws_db):
    from graph_synth import build_graph_version, delete_graph_version

    vs = [build_graph_version(f"ws{i}") for i in range(3)]
    yield [str(v["version_id"]) for v in vs]
    for v in vs:
        delete_graph_version(v)


def test_ask_filters_to_version_ids(three_versions):
    from eidos.query import ask

    v1, v2, v3 = three_versions
    only3 = ask("P-101A pump suction strainer", version_ids=[v3], use_llm=False, options=OPTS)
    assert {r.get("document_version_id") for r in only3["results"]} == {v3}  # the third copy matches too
    res = ask("P-101A pump suction strainer", version_ids=[v1, v2], use_llm=False, options=OPTS)
    got = {r.get("document_version_id") for r in res["results"]}
    assert got and got <= {v1, v2}
    assert res["version_id"] is None and sorted(res["version_ids"]) == sorted([v1, v2])
    assert sorted(res["plan"]["version_ids"]) == sorted([v1, v2])
    one = ask("P-101A pump suction strainer", version_ids=[v2], use_llm=False, options=OPTS)
    assert one["version_id"] == v2 and one["version_ids"] is None
    assert {r.get("document_version_id") for r in one["results"]} <= {v2}
    # list / count questions (structured path) honour the filter as well
    lst = ask("list all tags", version_ids=[v1, v3], use_llm=False, options=OPTS)
    assert {r.get("document_version_id") for r in lst["results"] if r.get("document_version_id")} <= {v1, v3}


def test_project_instructions_reach_the_answer_prompt(three_versions, monkeypatch):
    from eidos.providers.openai_compat import OpenAICompatClient
    from eidos.query import ask

    seen: list[dict] = []

    def fake_chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        seen.append({"system": messages[0]["content"], "schema_name": schema_name})
        content = '{"answer": "Basket strainer [1].", "citations": [1], "insufficient_evidence": false}'
        return ChatResult(content, {"answer": "Basket strainer [1].", "citations": [1],
                                    "insufficient_evidence": False}, {}, "fake-llm", 0.01, 1)

    monkeypatch.setattr(OpenAICompatClient, "chat", fake_chat)
    v1, v2, _ = three_versions
    res = ask("P-101A pump suction strainer", version_ids=[v1, v2], use_llm=True, options=OPTS,
              instructions="Answer in exactly one sentence.")
    assert res["answer_mode"] == "llm" and res["answer"].startswith("Basket strainer")
    sysmsg = seen[-1]["system"]
    assert "Project instructions: Answer in exactly one sentence." in sysmsg
    assert res["plan"]["llm"]["prompt"]["version"] >= 3
    ask("P-101A pump suction strainer", version_ids=[v1], use_llm=True, options=OPTS)
    assert "Project instructions: none" in seen[-1]["system"]
