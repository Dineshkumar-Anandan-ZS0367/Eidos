"""EidosChatModel: a LangChain chat model over an Eidos provider (eidos.providers.get_chat_client).

The served models usually do NOT return native tool calls (vLLM without a tool parser: Gemma writes
`call:fn{...}` as text, Qwen answers in prose), but they do honour a JSON-schema `response_format`. So:

- `bind_tools(tools)` stores the OpenAI-format tool schemas on the bound model;
- with `params.native_tools: true` on the provider (or `native_tools=True`) the schemas are sent as native `tools`
  and `choices[0].message.tool_calls` is read back;
- otherwise ("JSON-action mode") the tools are described in an extra system message and the reply is constrained
  with one JSON-schema object `{action: tool|final, tool: <enum>, args: {...}, final: <final schema>}`;
- the reply is parsed leniently: the JSON object (raw or fenced), Gemma-style `call:name{...}` text (also with
  `<|"|>` quotes and bare keys), `{name, arguments}` objects; plain prose is taken as a final answer;
- an unusable reply (empty, unknown tool, missing required args) gets ONE repair round; a second failure gives a
  final message explaining it (additional_kwargs.eidos_error) instead of raising.

A shared `StepBudget` (max model turns + wall clock) forces the final action when it is exhausted: the schema then
only allows `action: final`. Works with deepagents `create_deep_agent` and LangGraph / LangChain `create_agent`.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Sequence
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration
from langchain_core.outputs import ChatResult as LCChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ConfigDict, PrivateAttr

log = logging.getLogger(__name__)

DEFAULT_FINAL_SCHEMA: dict = {"type": "object", "properties": {"answer": {"type": "string"}},
                              "required": ["answer"]}


# ---------------------------------------------------------------------------------------------- budget
class StepBudget:
    """Model turns + wall clock shared by the main agent and its sub-agents (thread-safe enough: one request)."""

    def __init__(self, max_steps: int = 8, wall_clock_s: float = 120.0):
        self.max_steps = max(1, int(max_steps))
        self.wall_clock_s = float(wall_clock_s)
        self.t0 = time.monotonic()
        self.turns = 0
        self.forced = 0

    @property
    def elapsed_s(self) -> float:
        return time.monotonic() - self.t0

    def time_left(self) -> float:
        return self.wall_clock_s - self.elapsed_s

    def exhausted(self) -> bool:
        return self.turns >= self.max_steps or self.time_left() <= 0

    def tick(self) -> bool:
        """Count one model turn; True when this turn must be the final answer."""
        force = self.exhausted()
        self.turns += 1
        if force:
            self.forced += 1
        return force


# ---------------------------------------------------------------------------------------------- parsing
_FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)
_GEMMA_CALL = re.compile(r"call\s*:\s*([A-Za-z_][\w.\-]*)\s*(\{.*\})", re.DOTALL)
_BARE_KEY = re.compile(r"([{,]\s*)([A-Za-z_][\w\-]*)\s*:")
_GEMMA_QUOTE = re.compile(r"<\|\"\|>|<\|'\|>")


class ActionError(ValueError):
    pass


def _loads_lenient(text: str) -> Any:
    """JSON, else JSON with bare keys / single quotes / Gemma quote tokens fixed. Raises ValueError."""
    t = _GEMMA_QUOTE.sub('"', text.strip())
    for cand in (t, _BARE_KEY.sub(r'\1"\2":', t)):
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            pass
    try:
        return json.loads(_BARE_KEY.sub(r'\1"\2":', t.replace("'", '"')))
    except json.JSONDecodeError as e:
        raise ValueError(f"not JSON: {e}") from e


def _balanced(text: str, start: int) -> str | None:
    """The {...} block starting at text[start] (string-aware brace matching)."""
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def extract_json(text: str) -> Any:
    """The first JSON object in a reply: raw, fenced or embedded in prose. None when there is none."""
    t = (text or "").strip()
    if not t:
        return None
    cands = [t] + [m.group(1).strip() for m in _FENCE.finditer(t)]
    i = t.find("{")
    if i >= 0:
        blk = _balanced(t, i)
        if blk:
            cands.append(blk)
    for c in cands:
        try:
            return json.loads(c)
        except (json.JSONDecodeError, TypeError):
            continue
    return None


def gemma_calls(text: str) -> list[tuple[str, dict]]:
    """`call:name{...}` tool calls written as text (Gemma without a vLLM tool parser)."""
    out = []
    t = _GEMMA_QUOTE.sub('"', text or "")
    for m in re.finditer(r"call\s*:\s*([A-Za-z_][\w.\-]*)\s*\{", t):
        blk = _balanced(t, m.end() - 1)
        if not blk:
            continue
        try:
            args = _loads_lenient(blk)
        except ValueError:
            continue
        out.append((m.group(1), args if isinstance(args, dict) else {"value": args}))
    return out


def _tool_index(tools: Sequence[dict]) -> dict[str, dict]:
    out = {}
    for t in tools or []:
        fn = t.get("function") if isinstance(t, dict) and "function" in t else t
        if isinstance(fn, dict) and fn.get("name"):
            out[fn["name"]] = fn
    return out


def _check_args(name: str, args: Any, index: dict[str, dict]) -> dict:
    if name not in index:
        raise ActionError(f"unknown tool {name!r}; available: {', '.join(sorted(index))}")
    if isinstance(args, str):
        try:
            args = _loads_lenient(args) if args.strip() else {}
        except ValueError as e:
            raise ActionError(f"arguments of {name} are not a JSON object") from e
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ActionError(f"arguments of {name} must be a JSON object")
    params = index[name].get("parameters") or {}
    missing = [k for k in params.get("required") or [] if k not in args]
    if missing:
        raise ActionError(f"tool {name} is missing required arguments: {', '.join(missing)}")
    return args


def parse_action(text: str, tools: Sequence[dict], parsed: Any = None) -> dict:
    """-> {"type": "tool", "calls": [(name, args)]} | {"type": "final", "final": dict|str}.
    Raises ActionError for an unusable reply."""
    index = _tool_index(tools)
    d = parsed if isinstance(parsed, dict) else extract_json(text)
    if isinstance(d, dict):
        if isinstance(d.get("tool_call"), dict):
            d = {"action": "tool", **d["tool_call"]}
        action = str(d.get("action") or "").lower()
        name = d.get("tool") or d.get("name") or d.get("tool_name")
        if action in ("tool", "call", "tool_call") or (not action and name and name in index):
            if not name:
                raise ActionError("action 'tool' needs a tool name")
            args = d.get("args", d.get("arguments", d.get("parameters", {})))
            return {"type": "tool", "calls": [(str(name), _check_args(str(name), args, index))]}
        if action in ("final", "answer", "finish") or "final" in d or "answer" in d:
            final = d.get("final", d if "answer" in d else None)
            if isinstance(final, str):
                final = {"answer": final}
            if final in (None, "", {}):
                raise ActionError("action 'final' needs a final answer object")
            return {"type": "final", "final": final}
        if action:
            raise ActionError(f"unknown action {action!r}; use 'tool' or 'final'")
    calls = gemma_calls(text)
    if calls:
        return {"type": "tool", "calls": [(n, _check_args(n, a, index)) for n, a in calls]}
    t = (text or "").strip()
    if not t:
        raise ActionError("empty reply")
    if isinstance(d, dict) or t.startswith("{"):
        raise ActionError("reply is JSON but neither a tool call nor a final answer")
    return {"type": "final", "final": {"answer": t}}  # prose (e.g. Qwen without a tool parser) = final answer


# ---------------------------------------------------------------------------------------------- schemas
def action_schema(tools: Sequence[dict], final_schema: dict | None, *, force_final: bool = False) -> dict:
    final = final_schema or DEFAULT_FINAL_SCHEMA
    if force_final or not tools:
        return {"type": "object", "properties": {"action": {"type": "string", "enum": ["final"]}, "final": final},
                "required": ["action", "final"]}
    return {"type": "object",
            "properties": {"action": {"type": "string", "enum": ["tool", "final"]},
                           "tool": {"type": "string", "enum": sorted(_tool_index(tools))},
                           "args": {"type": "object"},
                           "final": final},
            "required": ["action"]}


def tools_instruction(tools: Sequence[dict], *, force_final: bool = False) -> str:
    lines = ["You work in steps. Reply with exactly ONE JSON object and nothing else:",
             '- to call a tool: {"action": "tool", "tool": "<tool name>", "args": {...}}',
             '- to finish: {"action": "final", "final": {...}}',
             "", "Tools:"]
    for name, fn in sorted(_tool_index(tools).items()):
        props = (fn.get("parameters") or {}).get("properties") or {}
        req = set((fn.get("parameters") or {}).get("required") or [])
        args = ", ".join(f"{k}{'' if k in req else '?'}: {v.get('type', 'any') if isinstance(v, dict) else 'any'}"
                         for k, v in props.items())
        lines.append(f"- {name}({args}): {' '.join(str(fn.get('description') or '').split())[:400]}")
    if force_final:
        lines += ["", ("The step budget is used up: do not call any tool. Reply now with "
                      '{"action": "final", "final": {...}} using only the evidence gathered so far.')]
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- messages
def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for p in content or []:
        if isinstance(p, str):
            parts.append(p)
        elif isinstance(p, dict) and p.get("type") == "text":
            parts.append(str(p.get("text") or ""))
    return "\n".join(parts)


def _content_parts(content: Any) -> Any:
    """Text, or OpenAI content parts (images kept as image_url)."""
    if isinstance(content, str):
        return content
    out = []
    for p in content or []:
        if isinstance(p, str):
            out.append({"type": "text", "text": p})
        elif isinstance(p, dict) and p.get("type") in ("text", "image_url"):
            out.append(p)
    return out


def to_openai_messages(messages: Sequence[BaseMessage], *, native: bool) -> list[dict]:
    """LangChain messages -> OpenAI chat messages. JSON-action mode: assistant tool calls become their JSON action
    text and tool results become user turns; system messages are merged at the top and consecutive same-role
    turns are merged (strict user/assistant alternation for chat templates such as Gemma's)."""
    system: list[str] = []
    out: list[dict] = []
    for m in messages:
        if isinstance(m, SystemMessage):
            system.append(_content_text(m.content))
        elif isinstance(m, ToolMessage):
            text = _content_text(m.content)
            if native:
                out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": text})
            else:
                out.append({"role": "user", "content": f"Tool result ({m.name or 'tool'}):\n{text}"})
        elif isinstance(m, AIMessage):
            calls = list(m.tool_calls or [])
            if native and calls:
                out.append({"role": "assistant", "content": _content_text(m.content) or None,
                            "tool_calls": [{"id": c.get("id") or f"call_{i}", "type": "function",
                                            "function": {"name": c["name"],
                                                         "arguments": json.dumps(c.get("args") or {})}}
                                           for i, c in enumerate(calls)]})
            elif calls:
                c = calls[0]
                out.append({"role": "assistant", "content": json.dumps(
                    {"action": "tool", "tool": c["name"], "args": c.get("args") or {}}, ensure_ascii=False)})
            else:
                out.append({"role": "assistant", "content": _content_text(m.content)})
        else:  # HumanMessage / ChatMessage
            out.append({"role": "user", "content": _content_parts(m.content)})
    if not native:
        merged: list[dict] = []
        for m in out:
            if merged and merged[-1]["role"] == m["role"] and isinstance(m["content"], str) \
                    and isinstance(merged[-1]["content"], str):
                merged[-1] = {**merged[-1], "content": merged[-1]["content"] + "\n\n" + m["content"]}
            else:
                merged.append(m)
        out = merged
    if system:
        out.insert(0, {"role": "system", "content": "\n\n".join(s for s in system if s)})
    return out


def _call_id() -> str:
    return f"call_{uuid.uuid4().hex[:16]}"


# ---------------------------------------------------------------------------------------------- the model
class EidosChatModel(BaseChatModel):
    """LangChain chat model over an Eidos provider. `provider`: a provider key ("default_llm") or provider row;
    `client`: any object with the Eidos `.chat(messages, json_schema=, schema_name=, **overrides)` interface
    (tests pass a scripted fake). `final_schema`: JSON schema of the `final` object in JSON-action mode."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    provider: Any = None
    client: Any = None
    native_tools: bool | None = None
    final_schema: dict | None = None
    budget: Any = None
    repair_rounds: int = 1
    model_name: str = "eidos"
    _client: Any = PrivateAttr(default=None)

    # -- LangChain plumbing
    @property
    def _llm_type(self) -> str:
        return "eidos"

    @property
    def _identifying_params(self) -> dict:
        return {"model_name": self.model_name}

    def _get_ls_params(self, stop: list[str] | None = None, **kwargs: Any) -> dict:
        return {"ls_provider": "eidos", "ls_model_name": self.model_name, "ls_model_type": "chat"}

    def bind_tools(self, tools: Sequence[Any], *, tool_choice: Any = None, **kwargs: Any):
        formatted = [convert_to_openai_tool(t) for t in tools]
        return self.bind(tools=formatted, tool_choice=tool_choice)

    # -- provider
    def _chat_client(self):
        if self.client is not None:
            return self.client
        if self._client is None:
            from eidos.providers import get_chat_client

            self._client = get_chat_client(self.provider or "default_llm")
        return self._client

    def _native(self) -> bool:
        if self.native_tools is not None:
            return bool(self.native_tools)
        c = self._chat_client()
        p = getattr(c, "p", None) or (self.provider if not isinstance(self.provider, str) else None)
        return bool((getattr(p, "params", None) or {}).get("native_tools"))

    def _chat(self, msgs: list[dict], **kw):
        return self._chat_client().chat(msgs, **kw)

    # -- generation
    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None,
                  **kwargs: Any) -> LCChatResult:
        tools = [t for t in (kwargs.get("tools") or []) if isinstance(t, dict)]
        if not tools:
            res = self._chat(to_openai_messages(messages, native=bool(self.native_tools)))
            return self._result(AIMessage(content=res.content or ""), res)
        force = bool(self.budget.tick()) if self.budget is not None else False
        if self._native() and not force:
            return self._native_turn(messages, tools, kwargs.get("tool_choice"))
        return self._json_turn(messages, tools, force)

    def _result(self, msg: AIMessage, res: Any = None) -> LCChatResult:
        if res is not None:
            msg.response_metadata = {**(msg.response_metadata or {}), "model_name": getattr(res, "model", None),
                                     "latency_s": getattr(res, "latency_s", None)}
        return LCChatResult(generations=[ChatGeneration(message=msg)])

    def _native_turn(self, messages, tools, tool_choice) -> LCChatResult:
        over: dict = {"tools": tools}
        if tool_choice in ("auto", "none", "required"):
            over["tool_choice"] = tool_choice
        res = self._chat(to_openai_messages(messages, native=True), **over)
        raw = getattr(res, "raw", None) or {}
        try:
            native_calls = (raw.get("choices") or [{}])[0].get("message", {}).get("tool_calls") or []
        except (AttributeError, IndexError):
            native_calls = []
        index = _tool_index(tools)
        calls = []
        for c in native_calls:
            fn = c.get("function") or {}
            try:
                args = _check_args(fn.get("name") or "", fn.get("arguments") or "{}", index)
            except ActionError:
                continue
            calls.append({"name": fn["name"], "args": args, "id": c.get("id") or _call_id(), "type": "tool_call"})
        if not calls:  # a model that writes the call as text despite native tools
            calls = [{"name": n, "args": a, "id": _call_id(), "type": "tool_call"}
                     for n, a in gemma_calls(res.content or "") if n in index]
        if calls:
            return self._result(AIMessage(content="", tool_calls=calls), res)
        return self._result(AIMessage(content=res.content or ""), res)

    def _json_turn(self, messages, tools, force: bool) -> LCChatResult:
        msgs = to_openai_messages(messages, native=False)
        instr = tools_instruction(tools, force_final=force)
        if msgs and msgs[0]["role"] == "system":
            msgs[0] = {**msgs[0], "content": msgs[0]["content"] + "\n\n" + instr}
        else:
            msgs.insert(0, {"role": "system", "content": instr})
        schema = action_schema(tools, self.final_schema, force_final=force)
        last_err = None
        res = None
        for attempt in range(1 + max(0, int(self.repair_rounds))):
            res = self._chat(msgs, json_schema=schema, schema_name="agent_action")
            try:
                act = parse_action(res.content or "", [] if force else tools, getattr(res, "parsed", None))
                if force and act["type"] != "final":
                    raise ActionError("the step budget is used up; only a final answer is allowed")
                return self._result(self._action_message(act), res)
            except ActionError as e:
                last_err = str(e)
                log.info("agent action invalid (attempt %d): %s", attempt + 1, e)
                msgs = [*msgs, {"role": "assistant", "content": res.content or ""},
                        {"role": "user", "content": f"Your reply could not be used: {e}. Reply again with exactly "
                                                    "one valid JSON object as described."}]
        final = {"answer": f"The model did not produce a usable step ({last_err}).", "claims": [],
                 "insufficient_evidence": True, "unresolved": [], "conflicts": []}
        msg = AIMessage(content=json.dumps(final), additional_kwargs={"eidos_error": last_err})
        return self._result(msg, res)

    @staticmethod
    def _action_message(act: dict) -> AIMessage:
        if act["type"] == "tool":
            return AIMessage(content="", tool_calls=[{"name": n, "args": a, "id": _call_id(), "type": "tool_call"}
                                                     for n, a in act["calls"][:1]])
        final = act["final"]
        return AIMessage(content=json.dumps(final, ensure_ascii=False) if isinstance(final, dict) else str(final),
                         additional_kwargs={"eidos_final": True})

    # -- direct structured call (citation repair, forced final outside the agent)
    def structured(self, system: str, user: str, schema: dict, schema_name: str = "output") -> dict | None:
        res = self._chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                         json_schema=schema, schema_name=schema_name)
        d = getattr(res, "parsed", None)
        if not isinstance(d, dict):
            d = extract_json(res.content or "")
        return d if isinstance(d, dict) else None


__all__ = [
    "ActionError",
    "EidosChatModel",
    "HumanMessage",
    "StepBudget",
    "action_schema",
    "extract_json",
    "gemma_calls",
    "parse_action",
    "to_openai_messages",
]
