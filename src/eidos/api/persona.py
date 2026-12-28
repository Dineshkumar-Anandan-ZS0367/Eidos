"""The assistant persona ("Roddy" by default; .env EIDOS_ASSISTANT_NAME or profile assistant.name).

- small_talk(question): greetings, "who are you / what is your name / which model are you", thanks, "what can you
  do" are answered directly by the persona - no document search, and the underlying model is never named.
- persona_instructions(): prepended to the LLM answer instructions so generated answers speak as the persona.
- upload_ack(files) / ready_ack(file, stats): ChatGPT-style acknowledgements when files arrive / finish processing.
"""

from __future__ import annotations

import os
import re

DEFAULT_NAME = "Roddy"


def assistant_name() -> str:
    env = (os.environ.get("EIDOS_ASSISTANT_NAME") or "").strip()
    if env:
        return env
    try:
        from eidos.registry import get_profile

        name = ((get_profile("generic") or {}).get("assistant") or {}).get("name")
        if name and str(name).strip():
            return str(name).strip()
    except Exception:  # noqa: BLE001 - config not available: use the default name
        return DEFAULT_NAME
    return DEFAULT_NAME


_W = r"[\s,.!?]*"
_GREETING = re.compile(r"^\s*(hi+|hello+|hey+|hiya|yo|greetings|good\s+(morning|afternoon|evening|day)|namaste|"
                       r"vanakkam)\b[\s\w,.!?']{0,25}$", re.IGNORECASE)
_IDENTITY = re.compile(r"\b(who\s+are\s+you|what('?s|\s+is)\s+your\s+name|your\s+name\??$|introduce\s+yourself|"
                       r"which\s+(ai\s+|llm\s+)?model|what\s+(ai\s+|llm\s+)?model|model\s+name|"
                       r"are\s+you\s+(chat\s*gpt|gpt|gemma|claude|qwen|llama|an?\s+ai|a\s+bot|human)|"
                       r"what\s+are\s+you)\b", re.IGNORECASE)
_THANKS = re.compile(r"^\s*(thanks|thank\s+you|thx|ty|great|awesome|perfect|cool|ok(ay)?|nice)\b[\s\w,.!']{0,30}$",
                     re.IGNORECASE)
_HELP = re.compile(r"\b(what\s+can\s+you\s+do|how\s+can\s+you\s+help|help\s+me\s+with|what\s+do\s+you\s+do)\b", re.IGNORECASE)


def _capabilities(name: str) -> str:
    return (f"I'm **{name}**, your engineering-document assistant in Eidos. I can:\n\n"
            "- answer questions from your processed documents, citing the page, drawing view and box;\n"
            "- find specifications, tags, equipment and references across thousands of pages;\n"
            "- walk you through a drawing sheet and its views, notes and title block;\n"
            "- tell you which files are still processing, and use the ready ones meanwhile.\n\n"
            "Attach PDFs or images with **+**, or open a project to chat over its files.")


def small_talk(question: str) -> str | None:
    """A direct persona reply for chit-chat, or None when this is a real question for the documents."""
    q = (question or "").strip()
    if not q or len(q) > 160:
        return None
    name = assistant_name()
    if _IDENTITY.search(q):
        return (f"Hi, I'm **{name}**, your assistant. I read your engineering document packs - specs, "
                f"drawings, datasheets - and answer with the exact page and region as evidence.\n\n"
                f"Ask me anything about your documents, or attach files with **+**.")
    if _HELP.search(q):
        return _capabilities(name)
    if _GREETING.match(q):
        return f"Hi, I'm **{name}**, your assistant. What would you like to find in your documents today?"
    if _THANKS.match(q):
        return f"You're welcome! I'm here whenever you need something from your documents. - {name}"
    return None


def persona_instructions() -> str:
    name = assistant_name()
    return (f"You are {name}, the Eidos engineering-document assistant. Speak as {name}. If asked your name or "
            f"which model you are, say you are {name}, the Eidos assistant; never name the underlying model.")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def upload_ack(files: list[dict]) -> str:
    """files: [{filename, pages, status}] just received in this chat."""
    name = assistant_name()
    if not files:
        return f"I didn't receive a file. Use **+** to attach PDFs or images. - {name}"
    lines = [f"- **{f.get('filename') or 'file'}**" + (f" · {_plural(int(f['pages']), 'page')}" if f.get("pages")
                                                        else "") for f in files]
    one = len(files) == 1
    return (f"Got it - I received {'this file' if one else _plural(len(files), 'file')}:\n\n" + "\n".join(lines) +
            "\n\nThe document is now **frozen** (its input is locked) and is being processed in the background: "
            "Docling reads every page, drawings are split into their views, and everything is linked into the "
            "knowledge graph. You can pause, resume or stop the run from **Activity**.\n\n"
            "You can ask me questions right away - I'll answer from whatever is ready and tell you what is "
            f"still processing. I'll post a note here when {'it is' if one else 'they are'} done. - {name}")


def ready_ack(filename: str, state: str, stats: dict | None = None) -> str:
    name = assistant_name()
    if state != "completed":
        return (f"Processing of **{filename}** stopped ({state}). You can resume it from **Activity** or the file "
                f"menu; finished pages are kept. - {name}")
    st = stats or {}
    parts = [f"{_plural(st[k], w)}" for k, w in (("pages", "page"), ("sections", "section"), ("tables", "table"),
                                                  ("views", "drawing view"), ("entities", "tag/entity"))
             if st.get(k)]
    return (f"**{filename}** is ready" + (f": {', '.join(parts)}" if parts else "") +
            ". Ask me anything about it - for example the scope, a specification value, or what a drawing shows. "
            f"- {name}")
