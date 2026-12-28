"""Chat logic behind the OpenAI-compatible endpoint: question extraction, the follow-up heuristic, Open WebUI
background tasks, and the markdown answer with its Sources list.

Follow-up heuristic (kept deliberately simple): when there is an earlier user question and the new one is
short (<= FOLLOWUP_MAX_WORDS words) or refers back (one of the words it / its / they / them / their /
this / these / those / same, or it starts with "and", "also", "plus", "what about", "how about"), the
retrieval question is "<previous user question> <new question>". Otherwise the new question is used alone.

Open WebUI tasks: Open WebUI sends its own background requests (title, tags, follow-up suggestions, search
queries, autocomplete) to the chat model as ordinary chat.completions whose message holds a "### Task:"
template. They never reach retrieval: detect_task() recognises them and task_reply() answers with the JSON the
template asks for. All the patterns live in TASK_PATTERNS.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from urllib.parse import urlencode

log = logging.getLogger("eidos.api.chat")

FOLLOWUP_MAX_WORDS = 6
_REFERS_BACK = re.compile(r"\b(it|its|it's|they|them|their|theirs|this|these|those|same|former|latter)\b",
                          re.IGNORECASE)
_STARTS_BACK = re.compile(r"^\s*(and|also|plus|what about|how about|and what about)\b", re.IGNORECASE)


# ------------------------------------------------------------------------------------------------ messages
def message_text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, list):  # OpenAI content parts
        return "\n".join(p.get("text") or "" for p in c if isinstance(p, dict) and p.get("type") == "text").strip()
    return str(c or "").strip()


def user_questions(messages: list[dict]) -> list[str]:
    return [t for m in messages if isinstance(m, dict) and m.get("role") == "user" and (t := message_text(m))]


def is_followup(question: str) -> bool:
    return len(question.split()) <= FOLLOWUP_MAX_WORDS or bool(_REFERS_BACK.search(question)) \
        or bool(_STARTS_BACK.match(question))


def question_for(previous: list[str], question: str) -> str:
    """The text sent to eidos.query.ask: the previous user question is prepended to a follow-up."""
    previous = [q for q in previous if q and q.strip()]
    if previous and is_followup(question):
        return f"{previous[-1]} {question}"
    return question


def retrieval_question(messages: list[dict]) -> tuple[str, str]:
    """(question as asked, text sent to eidos.query.ask) for an OpenAI-style message list."""
    qs = user_questions(messages)
    if not qs:
        return "", ""
    return qs[-1], question_for(qs[:-1], qs[-1])


# ------------------------------------------------------------------------------------------------ tasks
# (task name, pattern) matched against the template text OUTSIDE its <chat_history> block (so a user message
# that mentions "tags" or "follow up" cannot change the task). The patterns are the JSON keys each Open WebUI
# v0.13.5 template asks for. "### Task:" without a known key -> "unknown" (answered with {}).
TASK_MARKER = "### Task:"
TASK_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("title", re.compile(r"\"title\"\s*:")),
    ("tags", re.compile(r"\"tags\"\s*:")),
    ("follow_ups", re.compile(r"\"follow_ups\"\s*:")),
    ("queries", re.compile(r"\"queries\"\s*:")),
    ("autocomplete", re.compile(r"autocompletion system|\"text\"\s*:", re.IGNORECASE)),
]
_OWUI_TASKS = {"title_generation": "title", "tags_generation": "tags", "follow_up_generation": "follow_ups",
               "query_generation": "queries", "autocomplete_generation": "autocomplete"}
_HISTORY = re.compile(r"<chat_history>(.*?)</chat_history>", re.DOTALL)
_TURN = re.compile(r"^(USER|ASSISTANT|SYSTEM):[ \t]?", re.MULTILINE)


def detect_task(body: dict) -> tuple[str, str] | None:
    """(task, template text) for an Open WebUI background task, else None."""
    meta = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    named = _OWUI_TASKS.get(str(meta.get("task") or body.get("task") or ""))
    msgs = [m for m in body.get("messages") or [] if isinstance(m, dict)]
    for m in reversed(msgs):
        if m.get("role") not in ("user", "system"):
            continue
        t = message_text(m)
        if TASK_MARKER in t:
            if named:
                return named, t
            outside = _HISTORY.sub("", t)
            for name, pat in TASK_PATTERNS:
                if pat.search(outside):
                    return name, t
            return "unknown", t
    if named:
        return named, message_text(msgs[-1]) if msgs else ""
    return None


def history_user_turns(template: str) -> list[str]:
    """USER turns of the <chat_history> block (Open WebUI renders it as 'ROLE: text' lines)."""
    m = _HISTORY.search(template or "")
    if not m:
        return []
    block = m.group(1)
    parts = _TURN.split(block)
    # split -> ['', 'USER', 'text', 'ASSISTANT', 'text', ...]
    return [" ".join(parts[i + 1].split()) for i in range(1, len(parts) - 1, 2) if parts[i] == "USER"
            and parts[i + 1].strip()]


def auto_title(text: str, max_words: int = 6) -> str:
    words = re.sub(r"[\"'`*#\[\]{}]", "", text).split()
    t = " ".join(words[:max_words]).rstrip("?.!,;:")
    return t or "Eidos question"


def task_reply(task: str, template: str, doc_stem: str | None, messages: list[dict]) -> str:
    users = history_user_turns(template) or [q for q in user_questions(messages) if TASK_MARKER not in q]
    if task == "title":
        out: dict = {"title": auto_title(users[0]) if users else "Eidos question"}
    elif task == "tags":
        out = {"tags": ["Eidos", *([doc_stem] if doc_stem else [])]}
    elif task == "follow_ups":
        out = {"follow_ups": []}
    elif task == "queries":
        out = {"queries": [users[-1]] if users else []}
    elif task == "autocomplete":
        out = {"text": ""}
    else:
        out = {}
    return json.dumps(out, ensure_ascii=False)


# ------------------------------------------------------------------------------------------------ answer
def ask(question: str, version_id: str | None, use_llm: bool | None = None, **kw) -> dict:
    """eidos.query.ask; use_llm=None = the profile / query config default. kw: version_ids (multi-document
    scope), instructions (project instructions) - only passed when set. Tests monkeypatch this one function."""
    from eidos.query import ask as _ask

    return _ask(question, version_id=version_id, use_llm=use_llm, **kw)


ENGINES = ("toc", "evidence")


def evidence_ask(question: str, version_id: str | None, *, on_step: Callable | None = None, **kw) -> dict:
    """The Evidence engine (eidos.rag.agent.answer_question); same result shape as ask(). kw: version_ids,
    instructions. Tests monkeypatch this one function."""
    from eidos.rag.agent import answer_question

    return answer_question(question, version_id, on_step=on_step, **kw)


def drawing_answer(question: str, version_id: str | None, version_ids: list[str] | None, engine: str | None,
                   on_step: Callable | None = None) -> dict | None:
    """eidos.rag.drawing_lookup.answer for an explicit drawing / image request ("show me the drawing of X"), else
    None. Runs before either engine: the TOC engine has no visual channel and must not answer such a request with
    text about another drawing. The vision title check (sheets without a text layer only) uses the Evidence
    engine's vision provider. Tests monkeypatch this one function."""
    from eidos.rag import drawing_lookup

    if drawing_lookup.detect(question) is None:
        return None

    def vision():
        from eidos.providers import get_chat_client
        from eidos.rag.agent import rag_settings

        return get_chat_client(rag_settings().get("vision_provider") or "default_vlm")

    return drawing_lookup.answer(question, version_ids, version_id=version_id, engine=engine or "toc",
                                 on_step=on_step, vision_client=vision)


def default_engine() -> str:
    """profile query.default_engine (Settings > default chat engine), else toc."""
    try:
        from eidos.registry import get_profile

        e = str(((get_profile("generic") or {}).get("query") or {}).get("default_engine") or "toc").strip().lower()
    except Exception:  # noqa: BLE001
        return "toc"
    return e if e in ENGINES else "toc"


def _section_titles(c: dict) -> list[str]:
    out = []
    for p in c.get("section_path") or []:
        t = (" ".join(x for x in (p.get("doc_number"), p.get("title")) if x) if isinstance(p, dict) else str(p))
        if t:
            out.append(t)
    return out


def _section(c: dict) -> str | None:
    if c.get("section"):
        return str(c["section"])
    path = [(p.get("doc_number") or p.get("title")) if isinstance(p, dict) else str(p)
            for p in c.get("section_path") or []]
    path = [t for t in path if t]
    if path:
        return " › ".join(path)
    node = c.get("toc_node") or {}
    return " ".join(x for x in (node.get("doc_number"), node.get("title")) if x) or None


def _doc_number(c: dict) -> str | None:
    node = c.get("toc_node") or {}
    if node.get("doc_number"):
        return node["doc_number"]
    for p in reversed(c.get("section_path") or []):
        if isinstance(p, dict) and p.get("doc_number"):
            return p["doc_number"]
    return None


def _graph_target(c: dict) -> tuple[str, str] | None:
    if c.get("object_id"):
        return "object", str(c["object_id"])
    if c.get("entity_id"):
        return "entity", str(c["entity_id"])
    if (c.get("toc_node") or {}).get("id"):
        return "toc_node", str(c["toc_node"]["id"])
    if c.get("page_id"):
        return "page", str(c["page_id"])
    return None


def _bbox(c: dict) -> dict | None:
    b = c.get("bbox")
    if isinstance(b, dict) and all(k in b for k in ("x0", "y0", "x1", "y1")):
        return {k: round(float(b[k]), 4) for k in ("x0", "y0", "x1", "y1")}
    return None


def build_source(c: dict, i: int, vid: str | None) -> dict:
    """ask() citation -> the contract's Source object (links as structured objects)."""
    from eidos.api.common import crop_url

    bbox = _bbox(c)
    label = c.get("view_label") or c.get("printed_label") or c.get("object_type")
    extra: dict = {}
    if c.get("evidence_kind") or c.get("basis") or c.get("channels"):  # Evidence engine citation
        extra = {"evidence_kind": c.get("evidence_kind"), "basis": c.get("basis"),
                 "channels": sorted((c.get("channels") or {}).keys()), "handle": c.get("handle"),
                 "status": c.get("status"), "image_url": c.get("image_url"),
                 "thumb_url": crop_url(c.get("page_id"), c.get("bbox"), max_side=320)
                 or (f"/api/pages/{c['page_id']}/image?max_side=320" if c.get("page_id") else None)}
    page_link = None
    if vid and c.get("page_number"):
        page_link = {"vid": vid, "page": c["page_number"], **(bbox or {}),
                     **({"label": str(label)[:80]} if label else {})}
    tgt = _graph_target(c)
    return {"n": c.get("n") or i, "title": _section(c) or c.get("location") or c.get("object_type") or "source",
            "doc_number": _doc_number(c), "section_path": _section_titles(c), "page_number": c.get("page_number"),
            "printed_label": c.get("printed_label"), "view_label": c.get("view_label"),
            "object_type": c.get("object_type"), "snippet": c.get("snippet"), "uncertain": bool(c.get("uncertain")),
            "page_link": page_link, "graph_link": {"vid": vid, "kind": tgt[0], "id": tgt[1]} if vid and tgt else None,
            "crop_url": crop_url(c.get("page_id"), c.get("bbox")), **extra}


def link_path(route: str, params: dict | None) -> str | None:
    return f"/eidos/{route}?" + urlencode(params) if params else None


def source_line(src: dict) -> str:
    bits = []
    if src.get("title"):
        bits.append(src["title"])
    if src.get("page_number"):
        page = f"p.{src['page_number']}"
        if src.get("printed_label"):
            page += f" (printed \"{src['printed_label']}\")"
        bits.append(page)
    if src.get("view_label"):
        bits.append(f"view {src['view_label']}")
    links = [f"[page]({u})" for u in [link_path("page", src.get("page_link"))] if u]
    links += [f"[graph]({u})" for u in [link_path("graph", src.get("graph_link"))] if u]
    line = " · ".join(bits) + (" — " + " · ".join(links) if links else "")
    return line + (" (unconfirmed link)" if src.get("uncertain") else "")


def sources_markdown(sources: list[dict]) -> str:
    if not sources:
        return ""
    return "\n".join(["**Sources**", "", *(f"{s['n']}. {source_line(s)}" for s in sources)])


def answer_parts(res: dict, version_of) -> dict:
    """{content (answer markdown, inline [n] kept), sources (Source objects), meta} from an ask() result."""
    content = str(res.get("answer") or "").strip() or "No answer could be produced for this question."
    cites = [c for c in res.get("citations") or [] if isinstance(c, dict)]
    sources = [build_source(c, i, version_of(c)) for i, c in enumerate(cites, 1)]
    meta = {"intent": res.get("intent"), "latency_ms": res.get("latency_ms"),
            "uncertain": [s["n"] for s in sources if s["uncertain"]], "answer_mode": res.get("answer_mode")}
    if res.get("answer_mode") == "evidence_agent":
        plan = res.get("plan") or {}
        meta["evidence"] = {"mode": plan.get("mode"), "steps": [{k: st.get(k) for k in ("n", "tool", "summary")}
                                                                for st in plan.get("steps") or []][:40],
                            "gate_ok": (plan.get("gate") or {}).get("ok"), "turns": plan.get("turns"),
                            "forced_final": plan.get("forced_final"),
                            "insufficient_evidence": plan.get("insufficient_evidence")}
        if plan.get("pipeline"):
            meta["evidence"]["pipeline"] = plan["pipeline"]
        if (plan.get("memory") or {}).get("enabled"):  # memory on: what the agent read / proposed (audit)
            mem = plan["memory"]
            meta["evidence"]["memory"] = {k: mem.get(k) for k in ("version", "files", "proposals", "carried",
                                                                   "conversation")}
    if (res.get("plan") or {}).get("drawing_ui"):  # drawing request / workbook row: the verified image(s) for the UI
        meta["drawing"] = res["plan"]["drawing_ui"]
    return {"content": content, "sources": sources, "meta": meta}


def citation_version(c: dict, default: str | None) -> str | None:
    """Version of a citation: the chat scope, else looked up from its page / object / TOC node / entity."""
    if default:
        return default
    if c.get("document_version_id"):  # Evidence engine citations carry their version
        return str(c["document_version_id"])
    from eidos.ui_data.read import _scalar

    for sql, key in (("SELECT document_version_id FROM pages WHERE id = :id", c.get("page_id")),
                     ("SELECT document_version_id FROM information_objects WHERE id = :id", c.get("object_id")),
                     ("SELECT document_version_id FROM toc_nodes WHERE id = :id", (c.get("toc_node") or {}).get("id")),
                     ("SELECT document_version_id FROM entities WHERE id = :id", c.get("entity_id"))):
        if key:
            try:
                v = _scalar(sql, id=str(key))
            except Exception:  # noqa: BLE001
                v = None
            if v:
                return str(v)
    return None


def answer(question: str, previous: list[str], version_id: str | None, use_llm: bool | None = None,
           ask_fn: Callable | None = None, *, version_ids: list[str] | None = None,
           instructions: str | None = None, engine: str | None = None, on_step: Callable | None = None,
           memory: dict | None = None, pipeline: str | None = None, workbook_ids: list[str] | None = None) -> dict:
    """Shared by /v1 and /api/chats: follow-up heuristic -> ask() -> {ok, content, sources, meta}.
    version_ids: several document versions (chat attachments + project files); instructions: the project's
    custom instructions. engine: toc (default, ask()) | evidence (eidos.rag.agent; any failure falls back to ask()
    with meta.engine_fallback); on_step({n, tool, summary}) gets the Evidence agent's steps. memory: the chat's
    memory context {thread_id, user} (/api/chats with memory.enabled only), passed to the Evidence agent as
    options.memory together with the question as asked; never used by the TOC engine. pipeline: v1 | v2 for the
    Evidence engine (options.pipeline; None = the profile's rag.pipeline), for evaluation per message.
    Before either engine: a question about a row of the chat's linked Copilot workbooks (workbook_ids) is answered
    from the stored Copilot answer and evidence (eidos.copilot.chat_context.row_answer), and an explicit drawing /
    image request from the verified drawing lookup (drawing_answer, meta.drawing).
    A failure gives ok False, a friendly content and meta.error (never raises)."""
    from eidos.api import persona

    chit = persona.small_talk(question)
    if chit is not None:  # greetings / "who are you" / "which model": the persona answers, no document search
        return {"ok": True, "content": chit, "sources": [],
                "meta": {"intent": "small_talk", "answer_mode": "persona", "uncertain": [], "question_used": question}}
    used = question_for(previous, question)
    if workbook_ids:  # a row of the chat's linked Copilot workbooks: answered from its stored answer + evidence
        from eidos.copilot import chat_context

        try:
            wr = chat_context.row_answer(question, workbook_ids, previous=previous)
        except Exception as e:  # noqa: BLE001 - the engines still answer
            log.warning("workbook row answer failed: %s", e)
            wr = None
        if wr is not None:
            out = answer_parts(wr, lambda c: citation_version(c, version_id))
            out["meta"]["question_used"] = question
            out["meta"]["workbook_row"] = (wr.get("plan") or {}).get("workbook_row")
            if engine is not None:
                out["meta"]["engine"] = engine if engine in ENGINES else "toc"
            return {"ok": True, **out}
    try:
        dl = drawing_answer(question, version_id, version_ids, engine, on_step)
    except Exception as e:  # noqa: BLE001 - the engines still answer
        log.warning("drawing lookup failed: %s", e)
        dl = None
    if dl is not None:  # explicit drawing / image request: one verified lookup for both engines
        out = answer_parts(dl, lambda c: citation_version(c, version_id))
        out["meta"]["question_used"] = question
        if engine is not None:
            out["meta"]["engine"] = engine if engine in ENGINES else "toc"
        return {"ok": True, **out}
    kw: dict = {}
    if version_ids:
        kw["version_ids"] = list(version_ids)
    instr = "\n\n".join(x for x in (persona.persona_instructions(), (instructions or "").strip()) if x)
    kw["instructions"] = instr
    given, engine = engine is not None, engine if engine in ENGINES else "toc"
    fallback = None
    try:
        res = None
        if engine == "evidence" and ask_fn is None:
            try:
                opts: dict = {"memory": {**memory, "question": question}} if memory else {}
                if pipeline:
                    opts["pipeline"] = pipeline
                ekw = {**kw, "options": opts} if opts else kw
                res = evidence_ask(used, version_id, on_step=on_step, **ekw)
            except Exception as e:  # noqa: BLE001 - the Evidence engine never breaks the chat: TOC engine
                log.warning("evidence engine failed, falling back to ask(): %s", e)
                fallback = f"{type(e).__name__}: {str(e).splitlines()[0][:200] if str(e) else 'no details'}"
                res = None
        if res is None:
            res = (ask_fn or ask)(used, version_id, use_llm, **kw)
        out = answer_parts(res if isinstance(res, dict) else {}, lambda c: citation_version(c, version_id))
    except Exception as e:
        log.exception("answer failed")
        detail = f"{type(e).__name__}: {str(e).splitlines()[0][:200] if str(e) else 'no details'}"
        return {"ok": False, "content": "Sorry, Eidos could not answer this question right now. Check that the "
                f"document is fully processed and the search index is up. ({detail})", "sources": [],
                "meta": {"error": detail, "question_used": used}}
    out["meta"]["question_used"] = used
    if given:  # /api/chats (the /v1 endpoint keeps its meta unchanged)
        out["meta"]["engine"] = engine
    if fallback:
        out["meta"]["engine_fallback"] = fallback
    return {"ok": True, **out}


# ------------------------------------------------------------------------------------------------ workspace scope
def pending_notice(pending: list[dict], any_ready: bool) -> str:
    """The note put in front of an answer while files in the chat's scope are still processing."""
    if not pending:
        return ""
    names = ", ".join(str(p.get("filename") or p.get("version_id")) for p in pending[:5])
    more = f" and {len(pending) - 5} more" if len(pending) > 5 else ""
    n = len(pending)
    head = f"{n} file{'s' if n != 1 else ''} still processing: {names}{more}."
    if any_ready:
        return f"_{head} This answer uses only the files that are ready._"
    return (f"_{head} No file in this chat is ready yet, so there is nothing to answer from. Ask again when "
            "processing has finished._")


# ------------------------------------------------------------------------------------------------ verification
VERIFIER_PROVIDER = "verifier_llm"
VERDICTS = ("supported", "partial", "unsupported")


def verification_enabled() -> bool:
    """Admin > Processing > cross-model confirmation for chat (generic profile cross_model_confirmation.chat)."""
    try:
        from eidos.registry import get_profile

        return bool(((get_profile("generic") or {}).get("cross_model_confirmation") or {}).get("chat"))
    except Exception:  # noqa: BLE001
        return False


def _sources_text(sources: list[dict], max_chars: int = 700) -> str:
    lines = []
    for s in sources:
        loc = " · ".join(x for x in (s.get("title"), f"p.{s['page_number']}" if s.get("page_number") else None,
                                     f"view {s['view_label']}" if s.get("view_label") else None) if x)
        lines.append(f"[{s.get('n')}] ({loc}) {str(s.get('snippet') or '')[:max_chars]}")
    return "\n\n".join(lines)


def verify_answer(question: str, content: str, sources: list[dict]) -> dict:
    """Cross-model confirmation of a chat answer: the verifier model (provider verifier_llm, prompt
    answer_verification) judges the answer against its sources.
    -> {verdict: supported|partial|unsupported|skipped, notes, model, latency_ms}. Never raises."""
    from eidos.providers import get_chat_client
    from eidos.registry import get_prompt, get_provider

    def skipped(notes: str, model: str | None = None) -> dict:
        return {"verdict": "skipped", "notes": notes, "model": model, "latency_ms": None}

    try:
        p = get_provider(VERIFIER_PROVIDER)
    except Exception as e:  # noqa: BLE001
        return skipped(f"verifier unavailable: {type(e).__name__}")
    if p is None:
        return skipped("the cross-model confirmation model is not enabled (Admin > Models)")
    if not sources:
        return skipped("no sources to check the answer against", p.model_name)
    prompt = get_prompt("answer_verification", {"question": question, "answer": content,
                                                "sources": _sources_text(sources)})
    if prompt is None:
        return skipped("prompt 'answer_verification' is not configured", p.model_name)
    try:
        res = get_chat_client(p).chat([{"role": "system", "content": prompt.system_prompt},
                                       {"role": "user", "content": prompt.user_prompt}],
                                      json_schema=prompt.output_schema or None, schema_name="answer_verification")
    except Exception as e:  # noqa: BLE001 - verification is an extra; the answer stands
        log.warning("answer verification failed: %s", e)
        return skipped(f"verifier failed: {type(e).__name__}: {str(e)[:160]}", p.model_name)
    d = res.parsed if isinstance(res.parsed, dict) else {}
    verdict = str(d.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        return skipped("the verifier gave no usable verdict", res.model or p.model_name)
    return {"verdict": verdict, "notes": str(d.get("notes") or "").strip(), "model": res.model or p.model_name,
            "latency_ms": int((res.latency_s or 0) * 1000)}
