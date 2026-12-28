"""Concurrent VLM calls: pages, views and tiles run in parallel, and the vision model's "parallel API calls"
(provider max_concurrency, Admin) caps the requests in flight. Real OpenAI-compatible client, mocked HTTP."""

from __future__ import annotations

import copy
import json
import threading
import time

import httpx
import pytest
from drawing_vlm_fakes import VALID

from eidos.extract import vlm_stage
from eidos.extract.drawing_stage import run as run_drawing
from eidos.extract.vlm_stage import STAGE
from eidos.pipeline.stages import StageContext
from eidos.providers import openai_compat

N_PAGES = 4
TOC = {"sld": {"doc_number": "E-SLD-0001", "title": "KEY SINGLE LINE DIAGRAM", "doc_kind": "sld",
               "discipline": "electrical", "start_page": 1, "end_page": N_PAGES}}


class Server:
    """Mock /chat/completions: holds each request a moment and records the peak number in flight."""

    def __init__(self, hold_s: float = 0.25):
        self.hold_s, self.lock = hold_s, threading.Lock()
        self.in_flight = self.peak = self.total = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            self.in_flight += 1
            self.total += 1
            self.peak = max(self.peak, self.in_flight)
        time.sleep(self.hold_s)
        with self.lock:
            self.in_flight -= 1
        return httpx.Response(200, json={"model": "vision-test",
                                         "choices": [{"message": {"content": json.dumps(VALID)}}]})


@pytest.mark.parametrize("limit", [1, 3])
def test_vlm_calls_run_in_parallel_up_to_the_model_limit(make_version, monkeypatch, job_errors, limit):
    ids = make_version([{"kind": "sld", "toc": "sld"} for _ in range(N_PAGES)], TOC, render=True)
    vid = ids["version_id"]
    assert run_drawing(StageContext(vid, "drawing_extract")).ok
    server = Server()
    real_client = httpx.Client
    monkeypatch.setattr(openai_compat.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(server), **kw))
    real_get = vlm_stage.get_provider

    def provider_with_limit(key, s=None):
        p = real_get(key, s)
        if p is None:
            return None
        p = copy.copy(p)
        p.max_concurrency = limit
        p.base_url = p.base_url or "http://vision.test/v1"
        return p

    monkeypatch.setattr(vlm_stage, "get_provider", provider_with_limit)
    res = vlm_stage.run(StageContext(vid, STAGE))
    assert res.ok and not res.failed_pages, job_errors(vid, STAGE)
    calls = res.counts["tiles"]
    assert res.counts["pages"] == N_PAGES and calls >= N_PAGES and server.total >= calls
    assert server.peak == min(limit, calls)  # never above the configured limit, and the limit is used

