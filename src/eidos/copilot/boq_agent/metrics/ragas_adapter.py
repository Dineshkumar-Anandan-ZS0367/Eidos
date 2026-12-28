"""RAGAS 0.4 (collections API) over the BOQ agent's answers - the ONLY module importing ragas.

The judge model is the `verifier_llm` role (EIDOS_VERIFIER_*), falling back to `default_llm` with a warning in the
report (a judge from the same model as the answerer is less independent). Samples are built from key cells and what
the run persisted:

    user_input          "<serial> <description> - <field> (unit <unit>)"
    response            the answer value + unit ("NOT_FOUND" for an abstention)
    reference           the key's expected value + unit (value cells) / "not stated in the documents"
    retrieved_contexts  the cited evidence texts of the answer

A metric whose inputs or models are missing is reported as {"computed": false, "reason": ...} - never as 0.
Multimodal metrics need page images and agent / tool-call metrics need message traces: both are reported as not
computed with that reason unless their inputs exist.
"""

from __future__ import annotations

import asyncio
import logging
import statistics

log = logging.getLogger(__name__)

TEXT_METRICS = {
    # name -> (class, needs reference, needs contexts, needs response, needs embeddings)
    "context_precision": ("ContextPrecisionWithReference", True, True, False, False),
    "context_recall": ("ContextRecall", True, True, False, False),
    "context_entity_recall": ("ContextEntityRecall", True, True, False, False),
    "noise_sensitivity": ("NoiseSensitivity", True, True, True, False),
    "faithfulness": ("Faithfulness", False, True, True, False),
    "response_groundedness": ("ResponseGroundedness", False, True, True, False),
    "answer_correctness": ("AnswerCorrectness", True, False, True, False),
    "factual_correctness": ("FactualCorrectness", True, False, True, False),
    "answer_accuracy": ("AnswerAccuracy", True, False, True, False),
    "response_relevancy": ("AnswerRelevancy", False, False, True, True),
}
NOT_COMPUTED_ALWAYS = {
    "multimodal_faithfulness": "page images are not passed to the judge (the run stores image references only)",
    "multimodal_relevance": "page images are not passed to the judge (the run stores image references only)",
    "tool_call_accuracy": "the agent graph does not record tool-call messages (its nodes call retrieval directly)",
    "agent_goal_accuracy": "the agent graph does not record a multi-turn message trace",
}


def judge_llm(role: str = "verifier", fallback: str = "default_llm"):
    """(ragas llm, info) for the verifier role (fallback with a warning); (None, info) when unusable."""
    from eidos.providers.resolve import ROLES, api_key_for, api_style_of
    from eidos.registry import get_provider

    info: dict = {"role": role}
    key = ROLES.get(role, role)
    p = get_provider(key)
    if p is None or not getattr(p, "base_url", None) or not getattr(p, "model_name", None):
        log.warning("RAGAS judge: provider %s not configured; falling back to %s (less independent judge)", key,
                    fallback)
        info["fallback"] = True
        key, p = fallback, get_provider(fallback)
    info["provider"] = key
    if p is None or not getattr(p, "base_url", None) or not getattr(p, "model_name", None):
        return None, {**info, "reason": f"no judge provider configured ({role} / {fallback})"}
    style = api_style_of(p)
    info.update(model=p.model_name, api_style=style)
    try:
        from ragas.llms import llm_factory

        if style == "openai_chat":
            from openai import AsyncOpenAI

            client = AsyncOpenAI(base_url=p.base_url, api_key=api_key_for(p) or "none",
                                 timeout=float(getattr(p, "timeout_s", 120) or 120))
            return llm_factory(p.model_name, provider="openai", client=client), info
        if style == "anthropic_messages":
            try:
                from anthropic import AsyncAnthropic
            except ImportError:
                return None, {**info, "reason": "judge provider uses the Anthropic API; the anthropic SDK is not "
                                                "installed"}
            client = AsyncAnthropic(api_key=api_key_for(p), base_url=p.base_url or None)
            return llm_factory(p.model_name, provider="anthropic", client=client), info
        return None, {**info, "reason": f"judge provider style {style} is not a chat API"}
    except Exception as e:  # noqa: BLE001
        return None, {**info, "reason": f"RAGAS judge init failed: {type(e).__name__}: {e}"[:300]}


def _fmt(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def samples(rows: list[dict], max_contexts: int = 6, max_chars: int = 1500) -> list[dict]:
    """RAGAS samples from judged key cells (custom.judge_cells rows)."""
    out = []
    for r in rows:
        if r.get("outcome") in ("unmatched", "not_run"):
            continue
        k = r["key"]
        ctx = [" ".join(str(e.get("text") or "").split())[:max_chars] for e in r.get("evidence") or []
               if e.get("text")][:max_contexts]
        unit = k.get("unit") or ""
        ref = (f"{_fmt(k.get('expected'))} {unit}".strip() if k["status"] == "value" else
               "The value is not stated in the documents." if k["status"] == "not_in_evidence" else
               "Not applicable to this item.")
        resp = (f"{_fmt(r.get('value'))} {r.get('unit') or ''}".strip() if r.get("filled") else
                "NOT_FOUND: the documents do not state this value.")
        desc = k.get("description") or ""
        out.append({"cell": r.get("cell"), "field": r.get("field"), "key_status": k["status"],
                    "user_input": f"{desc} - {r.get('field') or 'value'}".strip(" -"), "response": resp,
                    "reference": ref, "retrieved_contexts": ctx})
    return out


async def _score_all(metric, kind: tuple, ss: list[dict], concurrency: int) -> list[float | None]:
    need_ctx = kind[2]
    sem = asyncio.Semaphore(concurrency)

    async def one(s: dict):
        if need_ctx and not s["retrieved_contexts"]:
            return None
        kw = {}
        import inspect

        params = inspect.signature(metric.ascore).parameters
        for name in ("user_input", "response", "reference", "retrieved_contexts"):
            if name in params:
                kw[name] = s[name]
        async with sem:
            try:
                res = await metric.ascore(**kw)
                v = getattr(res, "value", res)
                return float(v) if v is not None else None
            except Exception as e:  # noqa: BLE001 - one sample never fails the metric
                log.debug("ragas %s failed on %s: %s", type(metric).__name__, s.get("cell"), e)
                return None
    return await asyncio.gather(*(one(s) for s in ss))


def evaluate(rows: list[dict], *, metrics: list[str] | None = None, concurrency: int = 4,
             llm=None, embeddings=None) -> dict:
    """{metric: {computed, mean, n, scored, reason}} + judge info. `llm` overrides the judge (tests)."""
    info: dict = {}
    if llm is None:
        llm, info = judge_llm()
    ss = samples(rows)
    want = metrics or list(TEXT_METRICS)
    out: dict = {"judge": info, "samples": len(ss), "metrics": {}}
    for name, why in NOT_COMPUTED_ALWAYS.items():
        out["metrics"][name] = {"computed": False, "reason": why}
    if llm is None:
        for m in want:
            out["metrics"][m] = {"computed": False, "reason": info.get("reason") or "no judge model"}
        return out
    try:
        import ragas.metrics.collections as mc
    except Exception as e:  # noqa: BLE001
        for m in want:
            out["metrics"][m] = {"computed": False, "reason": f"ragas not importable: {e}"[:200]}
        return out
    for m in want:
        spec = TEXT_METRICS.get(m)
        if spec is None:
            out["metrics"][m] = {"computed": False, "reason": "unknown metric"}
            continue
        cls = getattr(mc, spec[0], None)
        if cls is None:
            out["metrics"][m] = {"computed": False, "reason": f"{spec[0]} not in this ragas version"}
            continue
        if spec[4] and embeddings is None:
            out["metrics"][m] = {"computed": False, "reason": "needs an embedding model for RAGAS (not configured)"}
            continue
        mine = [s for s in ss if not (spec[1] and s["key_status"] != "value")] if m in (
            "context_precision", "context_recall", "context_entity_recall", "noise_sensitivity") else ss
        if not mine:
            out["metrics"][m] = {"computed": False, "reason": "no sample has the inputs this metric needs"}
            continue
        try:
            kw = {"llm": llm}
            if m == "answer_correctness":
                kw.update(embeddings=embeddings, weights=[1.0, 0.0] if embeddings is None else [0.75, 0.25])
            if spec[4]:
                kw["embeddings"] = embeddings
            metric = cls(**kw)
            scores = asyncio.run(_score_all(metric, spec, mine, concurrency))
        except Exception as e:  # noqa: BLE001
            out["metrics"][m] = {"computed": False, "reason": f"{type(e).__name__}: {e}"[:300]}
            continue
        vals = [v for v in scores if v is not None]
        out["metrics"][m] = ({"computed": True, "mean": round(statistics.mean(vals), 4), "n": len(vals),
                              "skipped": len(mine) - len(vals)} if vals else
                             {"computed": False, "reason": f"every sample failed or lacked inputs ({len(mine)})"})
    return out


__all__ = ["NOT_COMPUTED_ALWAYS", "TEXT_METRICS", "evaluate", "judge_llm", "samples"]
