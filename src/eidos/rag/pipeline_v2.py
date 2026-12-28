"""Evidence pipeline v2 (profile rag.pipeline = "v2", or options["pipeline"] per request; v1 stays the default):

    understand -> fanout_retrieve -> consolidate -> agent -> citation_gate -> END

- understand (eidos.rag.understand): the v1 rule intent / question type (for the deterministic fallback and the
  agent's hints) + ONE JSON-schema plan call, validated against the documents;
- fanout_retrieve (eidos.rag.fanout): every sub-question x every channel (graph / identifier, text, visual) in
  parallel lanes, plus the subject's sheets and, for count / list of tagged items, the census;
- consolidate (eidos.rag.consolidate): deterministic merge / dedupe / corroboration / conflicts / gaps -> an
  evidence brief registered as handles;
- agent: the same deepagents tool loop as v1 (eidos.rag.agent._Run), answering from the brief (prompt rag_agent
  unchanged; the brief fills its {evidence} slot and V2_RULE is appended to the user turn), tools kept for
  follow-ups;
- citation_gate: unchanged (v1).

Query time only: documents are never re-processed. Each node emits ctx.step events for the chat's steps panel."""

from __future__ import annotations

import logging
import re
from typing import Any

from eidos.rag.agent import AgentState, _Run, _slim
from eidos.rag.tools import describe

log = logging.getLogger(__name__)

PIPELINES = ("v1", "v2")

# Defaults of the rag.v2 block (eidos.rag.agent.DEFAULTS["v2"] is this dict).
V2_DEFAULTS: dict = {
    "census_intents": ["count", "list"],
    "understand": {"provider": None, "thinking": False, "thinking_budget_tokens": 1024, "max_tokens": 1800,
                   "max_sub_questions": 5, "max_identifiers": 12, "cache": True},
    "fanout": {"top_k": {"graph": 6, "text": 8, "visual": 6}, "graph_seeds": 2, "graph_per_seed": 3,
               "parallel": True, "timeout_s": 90},
    "consolidate": {"max_handles": 20, "min_per_sub": 3, "sheet_handles": 3, "census_pages": 5},
    # the visual channel READS, not only finds: one vision read (zoomed into the matching region) per sub-question
    # of the named subject sheet or the top drawing hit, before the agent (bounded by vision_inspect_max)
    "visual_read": {"enabled": True, "max_reads": 2, "skip_intents": ["count"]},
}

# appended to the agent's user message (the DB prompt rag_agent is not changed)
V2_RULE = ("The evidence above is an evidence brief: the question was split into sub-questions, each searched in "
           "every source (graph / identifiers, text, drawings), merged and checked. Answer EVERY sub-question. "
           "For a count, use the census number when the brief has one (it is exhaustive; never count handles "
           "instead) and cite its page handles. Prefer evidence marked corroborated. State every conflict the "
           "cited evidence confirms (who says what) in conflicts, and every gap (a sub-question without evidence) "
           "in unresolved, with insufficient_evidence true when the main question stays open. Cite a handle for "
           "every claim. Use tools only to fill a gap or verify a value: inspect_visual to read a drawing / "
           "schedule, kb_lookup for legend symbols and abbreviations.")


def pipeline_of(cfg: dict, options: dict | None) -> str:
    """options["pipeline"] (per request) > rag.pipeline (profile / ruleset) > v1."""
    p = str((options or {}).get("pipeline") or cfg.get("pipeline") or "v1").strip().lower()
    return p if p in PIPELINES else "v1"


def _merged(cfg: dict) -> dict:
    from eidos.index.config import deep_merge

    return deep_merge(V2_DEFAULTS, cfg.get("v2") or {})


class RunV2(_Run):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.v2 = _merged(self.cfg)
        self.uplan: dict = {}
        self.fan = None
        self.brief = None

    # -- nodes
    def understand(self, st: AgentState) -> dict:
        from eidos.rag.understand import understand

        base = self.plan(st)  # rule intent + question type (deterministic fallback answer, agent hints)
        ucfg = {**(self.v2.get("understand") or {}), "census_intents": self.v2.get("census_intents")}
        conv = None
        if self.memory is not None and self.memory.summary:
            conv = self.memory.summary.get("content")
        self.uplan = understand(self.question, self.vids, ucfg, client=self._understand_client(ucfg),
                                service=self.service, conversation=conv)
        p = self.uplan
        sq = " | ".join(s["question"][:80] for s in p["sub_questions"])
        src = {"cache": " (cached plan)", "fallback": " (fallback plan: model unavailable)"}.get(p.get("source"), "")
        self.ctx.step("understand", f"{p['intent']} · {len(p['sub_questions'])} sub-question(s): {sq}{src}")
        v = p.get("validation") or {}
        bits = []
        ids = v.get("identifiers") or {}
        if ids.get("kept") or ids.get("dropped"):
            bits.append(f"identifiers {len(ids.get('kept') or [])} found"
                        + (f", {len(ids['dropped'])} not in the documents" if ids.get("dropped") else ""))
        if v.get("sheets"):
            bits.append("sheets " + ", ".join(f"{s['name']} (p.{','.join(map(str, s['pages'][:3]))})"
                                              for s in v["sheets"][:3]))
        if v.get("unmatched_names"):
            bits.append(f"{len(v['unmatched_names'])} name(s) not on a sheet title")
        if p.get("census"):
            c = p["census"]
            bits.append("census " + (f"skipped: {c['skipped']}" if c.get("skipped") else
                                     f"spec ok, units {', '.join(c.get('units') or []) or 'all'}"))
        if bits:
            self.ctx.step("understand", "validated: " + "; ".join(bits))
        # sheet-title subjects of the question and of the named subject (look-alike sheets of others set aside)
        if self.cfg.get("sheet_title_match", True):
            try:
                from eidos.rag.tools import named_subjects

                subj = p.get("subject") or {}
                names = " ".join([*subj.get("sheets", []), *subj.get("buildings", []), *subj.get("equipment", [])])
                self.ctx.subjects = named_subjects(self.vids, f"{self.question} {names}".strip())
            except Exception as e:  # noqa: BLE001 - a hint
                log.warning("named subjects failed: %s", e)
        return base

    def fanout_retrieve(self, st: AgentState) -> dict:
        from eidos.rag.fanout import fanout

        self.fan = fanout(self.uplan, self.service, self.vids, self.v2.get("fanout") or {}, question=self.question)
        for s in self.fan.subs:
            self.ctx.step("fanout_retrieve", f"sub-question {s.index} → "
                          + " · ".join(_label(c) for c in s.channels.values()))
        c = self.fan.census
        if c is not None:
            if c.get("applied"):
                self.ctx.step("census", f"census → {c.get('count', 0)} instrument(s) on {len(c.get('by_page') or [])}"
                              f" page(s); {c.get('excluded_total', 0)} excluded (status)"
                              + (f"; spec adjusted: {len(c['grounding'])}" if c.get("grounding") else ""))
            else:
                self.ctx.step("census", f"census not used: {c.get('skipped')}")
        if self.fan.sheets:
            self.ctx.step("fanout_retrieve", f"subject sheets → {len(self.fan.sheets)} page(s)")
        if self.fan.timed_out:
            self.ctx.step("fanout_retrieve", f"timed out: {', '.join(self.fan.timed_out)}")
        self.trace = _slim(self.fan.summary())
        return {}

    def consolidate(self, st: AgentState) -> dict:
        from eidos.rag.consolidate import consolidate

        self.brief = consolidate(self.uplan, self.fan, self.ctx, self.v2.get("consolidate") or {})
        b = self.brief
        self.title_handles = list(b.sheet_handles)
        s = b.stats
        self.ctx.step("consolidate", f"merged {s['merged_in']} → {s['unique']} unique ({s['duplicates']} duplicate(s)); "
                      f"{len(b.handles)} handle(s); {s['corroborated']} corroborated; "
                      f"{len(b.conflicts)} conflict(s); {len(b.gaps)} gap(s)"
                      + (f"; {s['set_aside']} set aside (other subject)" if s.get("set_aside") else ""))
        for x in b.conflicts:
            vals = " vs ".join(f"{v['value']} {v['unit']}" for v in x["values"])
            self.ctx.step("consolidate", f"conflict in sub-question {x['sub_question']} ({x['field']}): {vals}")
        for g in b.gaps:
            self.ctx.step("consolidate", f"gap: sub-question {g['sub_question']} has no evidence")
        self._visual_reads()
        if self.memory is not None and self.memory.summary and self.cfg.get("use_deep_agent", True):
            self._carry_seeds()
        return {}

    def _visual_reads(self) -> None:
        """Read the drawings the fan-out found: for each sub-question, the named subject sheet (else the top visual
        hit that is a drawing view / page image) is inspected once with that sub-question. The observation joins
        the brief as a citable handle, so image-only evidence (schedules, notes, title blocks) does not depend on
        the agent deciding to look."""
        vcfg = self.v2.get("visual_read") or {}
        if not vcfg.get("enabled", True) or self.fan is None or self.brief is None:
            return
        if (self.uplan or {}).get("intent") in (vcfg.get("skip_intents") or []):
            return
        from eidos.rag.citations import evidence_kind
        from eidos.rag.tools import build_tools

        try:
            inspect = build_tools(self.ctx)["inspect_visual"]
        except Exception as e:  # noqa: BLE001
            log.warning("visual read unavailable: %s", e)
            return
        budget = min(int(vcfg.get("max_reads", 2)), max(0, self.ctx.vision_max - self.ctx.vision_used))
        done: set = set()
        notes: list[str] = []
        for s in self.fan.subs:
            if budget <= 0:
                break
            target = None
            for h in self.title_handles:  # the named subject's own sheet first
                if h not in done:
                    target = h
                    break
            if target is None:
                for c in (s.channels.get("visual").hits if s.channels.get("visual") else [])[:3]:
                    if evidence_kind(c) in ("drawing_view", "page_image"):
                        h = self.registry.register(c)
                        if h and h not in done:
                            target = h
                            break
            if target is None:
                continue
            obs = inspect.invoke({"handle": target, "question": s.question})
            done.add(target)
            budget -= 1
            notes.append(f"Vision read of {target} for sub-question {s.index} ({s.question[:90]}):\n{obs}")
        if notes:
            self.brief.text = (self.brief.text or "") + "\n\nDrawing reads (vision, zoomed):\n" + "\n".join(notes)
            self.ctx.step("visual_read", f"{len(notes)} drawing read(s) added to the brief")

    def citation_gate(self, st: AgentState) -> dict:
        """v1's gate, then the count guard: when the census decided a count (exhaustive, deterministic) and the
        answer's first sentence states another total, the census number is put first with a visible note."""
        out = super().citation_gate(st)
        c = self.fan.census if self.fan is not None else None
        if not (c and c.get("applied") and isinstance(c.get("count"), int)):
            return out
        n = int(c["count"])
        ans = str(self.result.get("answer") or "")
        first = re.split(r"(?<=[.!?])\s", ans.strip(), maxsplit=1)[0]
        nums = {int(x) for x in re.findall(r"(?<![\d.-])(\d{1,6})(?![\d.])", first)}
        if n not in nums:
            self.result["answer"] = (f"Exhaustive census count: {n} (every matching tag in the documents, "
                                     f"deleted columns excluded).\n\n" + ans)
            self.result.setdefault("census_guard", {"count": n, "answer_numbers": sorted(nums)})
            self.ctx.step("census", f"answer corrected to the census count {n}")
        return out

    # -- helpers
    def _understand_client(self, ucfg: dict) -> Any:
        c = self.options.get("understand_client")
        if c is not None:
            return c
        if ucfg.get("provider"):
            try:
                from eidos.providers import get_chat_client

                return get_chat_client(ucfg["provider"])
            except Exception as e:  # noqa: BLE001 - the answer model plans instead
                log.warning("understand provider unavailable, answer model used: %s", e)
        return self.client

    def _evidence_text(self) -> str:
        if self.brief is None:
            return super()._evidence_text()
        known = set(self.brief.handles)
        more = [describe(h, self.registry.get(h)) for h in self.registry.handles() if h not in known]
        text = self.brief.text or "(none yet)"
        if more:
            text += "\n\nMore evidence (graph seeds, tool results):\n" + "\n".join(more)
        return text

    def _prompts(self, st: AgentState) -> tuple[str, str]:
        system, user = super()._prompts(st)
        return system, user + "\n\n" + V2_RULE

    def plan_info(self) -> dict:
        p = dict(self.uplan or {})
        return {"understand": p, "fanout": self.fan.summary() if self.fan is not None else None,
                "consolidation": self.brief.summary() if self.brief is not None else None}


def _label(c) -> str:
    if c.error:
        return f"{c.name} error"
    if c.skipped:
        return f"{c.name} skipped"
    n = c.count
    return f"{c.name} {n}" + (" (no visual index hits)" if c.name == "visual" and not n and c.note else "")


def build_graph_v2(run: RunV2):
    from langgraph.graph import END, START, StateGraph

    g = StateGraph(AgentState)
    g.add_node("understand", run.understand)
    g.add_node("fanout_retrieve", run.fanout_retrieve)
    g.add_node("consolidate", run.consolidate)
    g.add_node("agent", run.agent)
    g.add_node("citation_gate", run.citation_gate)
    g.add_edge(START, "understand")
    g.add_edge("understand", "fanout_retrieve")
    g.add_edge("fanout_retrieve", "consolidate")
    g.add_edge("consolidate", "agent")
    g.add_edge("agent", "citation_gate")
    g.add_edge("citation_gate", END)
    return g.compile()


__all__ = ["PIPELINES", "V2_DEFAULTS", "V2_RULE", "RunV2", "build_graph_v2", "pipeline_of"]
