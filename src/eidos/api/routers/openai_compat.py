"""OpenAI-compatible chat for Open WebUI: GET /v1/models, POST /v1/chat/completions (optional bearer key).

Each processed version (status ready / needs_review) is a model `eidos-<vid>`, plus `eidos-all`. The reply is
eidos.query.ask's answer (eidos.api.chat.answer) in markdown followed by a **Sources** list with relative /eidos/page and /eidos/graph
links (see eidos.api.chat). Failures become a friendly assistant message, never a 500."""

from __future__ import annotations

import json
import logging
import secrets
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from eidos.api import chat
from eidos.api.settings import get_api_settings
from eidos.ui_data import read

log = logging.getLogger("eidos.api.chat")
MODEL_PREFIX = "eidos-"
ALL_MODEL = "eidos-all"
CHAT_STATUSES = ("ready", "needs_review")
CHUNK_CHARS = 40


def require_key(request: Request) -> None:
    key = get_api_settings().api_key
    if not key:
        return
    auth = request.headers.get("authorization") or ""
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(token.strip().encode(), key.encode()):
        raise HTTPException(401, "invalid or missing API key", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/v1", tags=["openai"], dependencies=[Depends(require_key)])


# ---------------------------------------------------------------------------------------------- models
@router.get("/models")
def models() -> dict:
    data = []
    for v in read.list_versions():
        if v["status"] not in CHAT_STATUSES:
            continue
        created = v.get("created_at")
        data.append({"id": f"{MODEL_PREFIX}{v['version_id']}", "object": "model", "owned_by": "eidos",
                     "created": int(created.timestamp()) if created else 0,
                     "name": f"Eidos · {v['filename']}"})
    data.append({"id": ALL_MODEL, "object": "model", "owned_by": "eidos", "created": 0,
                 "name": "Eidos · all documents"})
    return {"object": "list", "data": data}


# ---------------------------------------------------------------------------------------------- chat
def _version_for_model(model: str) -> tuple[str | None, str | None]:
    """(version id or None for all, error message)."""
    if not model or model == ALL_MODEL:
        return None, None
    if not model.startswith(MODEL_PREFIX):
        return None, f"Unknown model `{model}`. Pick an Eidos document model (eidos-<id>) or `eidos-all`."
    try:
        vid = str(uuid.UUID(model[len(MODEL_PREFIX):]))
    except ValueError:
        return None, f"Unknown model `{model}`."
    if not read.version(vid):
        return None, "This document is no longer in Eidos (it may have been deleted). Pick another model."
    return vid, None


def _doc_stem(vid: str | None) -> str | None:
    if not vid:
        return None
    v = read.version(vid) or {}
    return Path(v.get("filename") or "").stem or None


def answer_for(body: dict) -> str:
    messages = [m for m in body.get("messages") or [] if isinstance(m, dict)]
    model = str(body.get("model") or "")
    try:
        vid, err = _version_for_model(model)
    except Exception as e:
        log.exception("model lookup failed")
        return f"Sorry, Eidos is not available right now ({str(e).splitlines()[0][:200]})."
    task = chat.detect_task(body)
    if task:
        return chat.task_reply(task[0], task[1], None if err else _doc_stem(vid), messages)
    if err:
        return err
    qs = chat.user_questions(messages)
    if not qs:
        return "Ask a question about the document, for example: *What is the design pressure of P-101A?*"
    out = chat.answer(qs[-1], qs[:-1], vid)  # shared with /api/chats (follow-up heuristic, ask, sources)
    if not out["ok"]:
        return out["content"]
    md = chat.sources_markdown(out["sources"])
    return out["content"] + ("\n\n" + md if md else "")


def _completion(model: str, content: str) -> dict:
    return {"id": f"chatcmpl-{uuid.uuid4().hex}", "object": "chat.completion", "created": int(time.time()),
            "model": model, "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}


def _sse(model: str, content: str):
    cid, created = f"chatcmpl-{uuid.uuid4().hex}", int(time.time())

    def chunk(delta: dict, finish: str | None = None) -> str:
        return "data: " + json.dumps({"id": cid, "object": "chat.completion.chunk", "created": created,
                                      "model": model, "choices": [{"index": 0, "delta": delta,
                                                                   "finish_reason": finish}]},
                                     ensure_ascii=False) + "\n\n"

    yield chunk({"role": "assistant", "content": ""})
    for i in range(0, len(content), CHUNK_CHARS):
        yield chunk({"content": content[i:i + CHUNK_CHARS]})
    yield chunk({}, "stop")
    yield "data: [DONE]\n\n"


@router.post("/chat/completions")
async def chat_completions(request: Request):
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "request body must be JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "request body must be a JSON object")
    from starlette.concurrency import run_in_threadpool

    content = await run_in_threadpool(answer_for, body)
    model = str(body.get("model") or ALL_MODEL)
    if body.get("stream"):
        return StreamingResponse(_sse(model, content), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    return _completion(model, content)
