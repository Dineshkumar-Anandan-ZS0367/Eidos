"""Read-only aggregations for the usage dashboard (GET /api/usage/*). Contract: docs/USAGE_CONTRACTS.md.

Every section runs in its own session and degrades to {"error": "..."} instead of failing the whole summary
(e.g. `usage_events` missing before `eidos db-migrate`). Values that no table records yet are reported as
`tracked: false` / None, never as zero."""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import text

from eidos.db.session import session_scope

log = logging.getLogger(__name__)

MODEL_KINDS = ("llm_call", "embedding")
ROLE_ORDER = ("reasoning", "vision", "verifier", "classifier", "visual_embedding", "embedding")
CHANNELS = ("lexical", "text", "identifier", "visual", "graph", "sheet_title")
NON_QUESTION_MODES = ("upload_ack", "pending", "persona", "ready_ack")
_ARROW_COUNT = re.compile(r"→\s*(\d+)")


# ------------------------------------------------------------------------------------------- range / filters
class Range:
    def __init__(self, start: datetime, end: datetime, version_id: str | None = None):
        self.start, self.end, self.version_id = start, end, version_id

    @property
    def params(self) -> dict:
        return {"f": self.start, "t": self.end, "vid": self.version_id}

    def to_dict(self) -> dict:
        return {"from": self.start.isoformat(), "to": self.end.isoformat(), "version_id": self.version_id,
                "days": max(1, round((self.end - self.start).total_seconds() / 86400))}


def _day(v: str | None) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValueError(f"invalid date {v!r} (use YYYY-MM-DD)") from None


def make_range(date_from: str | None, date_to: str | None, version_id: str | None = None, *,
               default_days: int = 30, max_days: int = 366, now: datetime | None = None) -> Range:
    """[from 00:00 UTC, to + 1 day 00:00 UTC). Defaults: the last `default_days` days up to today."""
    today = (now or datetime.now(UTC)).date()
    d_to = _day(date_to) or today
    d_from = _day(date_from) or (d_to - timedelta(days=default_days - 1))
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    if (d_to - d_from).days + 1 > max_days:
        d_from = d_to - timedelta(days=max_days - 1)
    start = datetime.combine(d_from, time.min, tzinfo=UTC)
    end = datetime.combine(d_to + timedelta(days=1), time.min, tzinfo=UTC)
    return Range(start, end, version_id or None)


def _section(fn, rng: Range) -> dict:
    try:
        with session_scope() as s:
            return fn(s, rng)
    except Exception as e:  # noqa: BLE001 - one broken section never hides the others
        log.warning("usage section %s failed: %s", fn.__name__, e)
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


def _num(v, nd: int = 1):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() and nd == 0 else round(f, nd)


def _rows(s, sql: str, params: dict) -> list[dict]:
    return [dict(r._mapping) for r in s.execute(text(sql), params)]


def _usage_table(s) -> bool:
    return bool(s.execute(text("SELECT to_regclass('public.usage_events') IS NOT NULL")).scalar())


def _vf_usage(rng: Range) -> str:
    return " AND version_id = :vid" if rng.version_id else ""


def _vf_msg(rng: Range, alias: str = "m") -> str:
    if not rng.version_id:
        return ""
    return (f" AND ({alias}.meta->>'scope_version_id' = :vid OR "
            f"coalesce({alias}.meta->'scope_version_ids', '[]'::jsonb) ? :vid)")


def pct(values: list[float], q: float) -> float | None:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (k - lo), 1)


# ------------------------------------------------------------------------------------------- tracking
def tracking(s, rng: Range) -> dict:
    if not _usage_table(s):
        return {"usage_events": False, "first_event_at": None, "events_in_range": 0,
                "note": "usage_events table missing: run `eidos db-migrate`"}
    r = s.execute(text("SELECT min(at), count(*) FILTER (WHERE at >= :f AND at < :t) FROM usage_events"),
                  rng.params).one()
    return {"usage_events": True, "first_event_at": r[0].isoformat() if r[0] else None, "events_in_range": r[1]}


# ------------------------------------------------------------------------------------------- 1. AI usage
def ai_usage(s, rng: Range) -> dict:
    if not _usage_table(s):
        return {"tracked": False, "totals": None, "by_role": [], "by_model": [], "by_source": []}
    base = (f"FROM usage_events WHERE kind IN ('llm_call', 'embedding') AND at >= :f AND at < :t"
            f"{_vf_usage(rng)}")
    agg = """count(*) AS calls, count(*) FILTER (WHERE NOT ok) AS errors,
             sum(prompt_tokens) AS prompt_tokens, sum(completion_tokens) AS completion_tokens,
             count(*) FILTER (WHERE prompt_tokens IS NOT NULL OR completion_tokens IS NOT NULL) AS with_tokens,
             percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50_ms,
             percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms,
             sum(count) AS units"""

    def clean(r: dict) -> dict:
        out = {**r}
        for k in ("p50_ms", "p95_ms"):
            out[k] = _num(r.get(k))
        for k in ("prompt_tokens", "completion_tokens", "units"):
            out[k] = int(r[k]) if r.get(k) is not None else None
        out["tokens_tracked"] = bool(r.get("with_tokens"))
        return out

    totals = clean(_rows(s, f"SELECT {agg} {base}", rng.params)[0])
    by_role = {r["role"]: clean(r) for r in _rows(
        s, f"SELECT coalesce(role, 'unknown') AS role, min(kind) AS kind, {agg} {base} GROUP BY 1", rng.params)}
    roles = [by_role.pop(k, {"role": k, "calls": 0, "errors": 0, "prompt_tokens": None, "completion_tokens": None,
                              "with_tokens": 0, "p50_ms": None, "p95_ms": None, "units": None,
                              "tokens_tracked": False, "kind": "embedding" if "embedding" in k else "llm_call"})
             for k in ROLE_ORDER] + sorted(by_role.values(), key=lambda r: -r["calls"])
    by_model = [clean(r) for r in _rows(
        s, f"SELECT coalesce(role, 'unknown') AS role, provider, coalesce(model, '?') AS model, {agg} {base} "
           "GROUP BY 1, 2, 3 ORDER BY count(*) DESC LIMIT 30", rng.params)]
    by_source = _rows(s, f"SELECT coalesce(source, 'other') AS source, count(*) AS calls, "
                         f"sum(prompt_tokens) AS prompt_tokens, sum(completion_tokens) AS completion_tokens "
                         f"{base} GROUP BY 1 ORDER BY 2 DESC", rng.params)
    for r in by_source:
        r["prompt_tokens"] = int(r["prompt_tokens"]) if r["prompt_tokens"] is not None else None
        r["completion_tokens"] = int(r["completion_tokens"]) if r["completion_tokens"] is not None else None
    return {"tracked": True, "totals": totals, "by_role": roles, "by_model": by_model, "by_source": by_source}


# ------------------------------------------------------------------------------------------- 2. analytics
def _answers(s, rng: Range) -> list[dict]:
    return _rows(s, f"""
        SELECT m.created_at, coalesce(m.meta->>'engine', 'toc') AS engine,
               CASE WHEN jsonb_typeof(m.meta->'latency_ms') = 'number' THEN (m.meta->>'latency_ms')::float END
                   AS latency_ms,
               m.meta->>'answer_mode' AS mode, m.meta->>'engine_fallback' AS fallback, m.meta->>'error' AS error,
               m.meta->'evidence'->>'insufficient_evidence' AS insufficient,
               CASE WHEN jsonb_typeof(m.meta->'evidence'->'steps') = 'array' THEN m.meta->'evidence'->'steps' END
                   AS steps,
               m.meta->'evidence'->>'turns' AS turns, m.meta->'evidence'->>'forced_final' AS forced_final,
               m.meta->'verification'->>'verdict' AS verdict, m.meta->>'scope_mode' AS scope_mode,
               CASE WHEN jsonb_typeof(m.sources) = 'array' THEN jsonb_array_length(m.sources) ELSE 0 END AS n_sources,
               m.id::text AS id
        FROM chat_messages m
        WHERE m.role = 'assistant' AND m.created_at >= :f AND m.created_at < :t{_vf_msg(rng)}""", rng.params)


def analytics(s, rng: Range) -> dict:
    rows = [r for r in _answers(s, rng) if (r["mode"] or "") not in NON_QUESTION_MODES]
    eng = Counter(r["engine"] for r in rows)
    by_engine = {}
    for e in ("toc", "evidence"):
        rs = [r for r in rows if r["engine"] == e]
        lat = [r["latency_ms"] for r in rs if r["latency_ms"] is not None]
        if e == "evidence":
            insuff = sum(1 for r in rs if (r["insufficient"] or "").lower() == "true")
            basis = "evidence.insufficient_evidence"
        else:
            insuff = sum(1 for r in rs if not r["n_sources"] and not r["error"])
            basis = "answers without sources"
        by_engine[e] = {"answers": len(rs), "p50_ms": pct(lat, 0.5), "p95_ms": pct(lat, 0.95),
                        "errors": sum(1 for r in rs if r["error"]), "insufficient": insuff,
                        "insufficient_rate": round(insuff / len(rs), 3) if rs else None, "insufficient_basis": basis,
                        "fallbacks": sum(1 for r in rs if r["fallback"])}
    lat_all = [r["latency_ms"] for r in rows if r["latency_ms"] is not None]
    verdicts = Counter(r["verdict"] for r in rows if r["verdict"])
    insuff_total = sum(v["insufficient"] for v in by_engine.values())
    q = s.execute(text(f"""SELECT count(*) FROM chat_messages m WHERE m.role = 'user' AND m.created_at >= :f
                           AND m.created_at < :t{_vf_msg(rng)}"""), rng.params).scalar() or 0
    chats = s.execute(text(f"""SELECT count(DISTINCT m.session_id) FROM chat_messages m WHERE m.created_at >= :f
                               AND m.created_at < :t{_vf_msg(rng)}"""), rng.params).scalar() or 0
    top_docs = _rows(s, f"""
        SELECT x.vid, coalesce(d.title, d.filename, x.vid) AS title, count(*) AS citations,
               count(DISTINCT x.mid) AS answers
        FROM (SELECT m.id AS mid, src->'page_link'->>'vid' AS vid
              FROM chat_messages m, jsonb_array_elements(CASE WHEN jsonb_typeof(m.sources) = 'array'
                                                         THEN m.sources ELSE '[]'::jsonb END) src
              WHERE m.role = 'assistant' AND m.created_at >= :f AND m.created_at < :t{_vf_msg(rng)}) x
        LEFT JOIN document_versions v ON v.id::text = x.vid
        LEFT JOIN documents d ON d.id = v.document_id
        WHERE x.vid IS NOT NULL
        GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 8""", rng.params)
    scopes = Counter(r["scope_mode"] or "unknown" for r in rows)
    return {"questions": int(q), "answers": len(rows), "chats": int(chats),
            "engine_split": {"toc": eng.get("toc", 0), "evidence": eng.get("evidence", 0)},
            "latency": {"p50_ms": pct(lat_all, 0.5), "p95_ms": pct(lat_all, 0.95)},
            "by_engine": by_engine,
            "insufficient_rate": round(insuff_total / len(rows), 3) if rows else None,
            "errors": sum(1 for r in rows if r["error"]),
            "verification": dict(verdicts),
            "top_documents": top_docs,
            "top_scopes": [{"scope": k, "answers": v} for k, v in scopes.most_common()]}


# ------------------------------------------------------------------------------------------- 3. retrieval
def retrieval(s, rng: Range) -> dict:
    channels: list[dict] = []
    tracked = _usage_table(s)
    by_engine: list[dict] = []
    if tracked:
        got = {r["channel"]: r for r in _rows(s, f"""
            SELECT name AS channel, count(*) AS calls, count(*) FILTER (WHERE count > 0) AS nonempty,
                   sum(count) AS results, count(*) FILTER (WHERE NOT ok) AS errors,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50_ms
            FROM usage_events WHERE kind = 'retrieval' AND at >= :f AND at < :t{_vf_usage(rng)}
            GROUP BY 1""", rng.params)}
        for ch in (*CHANNELS, *sorted(k for k in got if k not in CHANNELS)):
            r = got.get(ch)
            channels.append({"channel": ch, "calls": int(r["calls"]) if r else 0,
                             "nonempty": int(r["nonempty"]) if r else 0,
                             "results": int(r["results"] or 0) if r else 0, "errors": int(r["errors"]) if r else 0,
                             "hit_rate": round(r["nonempty"] / r["calls"], 3) if r and r["calls"] else None,
                             "p50_ms": _num(r["p50_ms"]) if r else None,
                             "tracked": ch != "sheet_title"})
        by_engine = _rows(s, f"""
            SELECT coalesce(extra->>'engine', 'other') AS engine, name AS channel, count(*) AS calls
            FROM usage_events WHERE kind = 'retrieval' AND at >= :f AND at < :t{_vf_usage(rng)}
            GROUP BY 1, 2 ORDER BY 1, 3 DESC""", rng.params)
    # sheet-title matching is an Evidence-agent step (no retrieval event): counted from the stored steps
    st_calls = st_hits = st_results = 0
    for r in _answers(s, rng):
        for st in r["steps"] or []:
            if isinstance(st, dict) and st.get("tool") == "sheet_titles" and "→" in str(st.get("summary") or ""):
                st_calls += 1
                m = _ARROW_COUNT.search(str(st.get("summary") or ""))
                n = int(m.group(1)) if m else 0
                st_results += n
                st_hits += 1 if n else 0
    for c in channels:
        if c["channel"] == "sheet_title":
            c.update(calls=st_calls, nonempty=st_hits, results=st_results, tracked=True, basis="agent steps",
                     hit_rate=round(st_hits / st_calls, 3) if st_calls else None)
    if not tracked:
        channels = [{"channel": "sheet_title", "calls": st_calls, "nonempty": st_hits, "results": st_results,
                     "hit_rate": round(st_hits / st_calls, 3) if st_calls else None, "tracked": True,
                     "basis": "agent steps"}]
    # Standard engine history: the query log keeps per-signal hit counts of every search (before usage_events)
    signals = _rows(s, f"""
        SELECT key AS signal, count(*) AS searches,
               count(*) FILTER (WHERE (CASE WHEN jsonb_typeof(value) = 'number' THEN value::text::int END) > 0)
                   AS nonempty,
               sum(CASE WHEN jsonb_typeof(value) = 'number' THEN value::text::int ELSE 0 END) AS results
        FROM query_logs q, jsonb_each(CASE WHEN jsonb_typeof(q.plan->'retrieval'->'hits') = 'object'
                                      THEN q.plan->'retrieval'->'hits' ELSE '{{}}'::jsonb END)
        WHERE q.created_at >= :f AND q.created_at < :t
              {"AND q.document_version_id::text = :vid" if rng.version_id else ""}
        GROUP BY 1 ORDER BY 2 DESC""", rng.params)
    for r in signals:
        r["results"] = int(r["results"] or 0)
    return {"tracked": tracked, "channels": channels, "by_engine": by_engine, "query_log_signals": signals,
            "copilot_cache": copilot_cache(s, rng)}


def copilot_cache(s, rng: Range) -> dict:
    p = s.execute(text("""SELECT count(*) AS entries, coalesce(sum(hits), 0) AS hits,
                                 count(*) FILTER (WHERE approved) AS approved,
                                 count(*) FILTER (WHERE created_at >= :f AND created_at < :t) AS new_in_range,
                                 count(*) FILTER (WHERE last_used_at >= :f AND last_used_at < :t) AS used_in_range
                          FROM copilot_query_plan_cache"""), rng.params).one()._mapping
    r = s.execute(text("""SELECT count(*) AS entries,
                                 count(*) FILTER (WHERE created_at >= :f AND created_at < :t) AS new_in_range
                          FROM copilot_retrieval_cache"""), rng.params).one()._mapping
    plan_hits, plan_entries = int(p["hits"]), int(p["entries"])
    plan = {**dict(p), "hits": plan_hits,
            # every entry was one miss (it was planned once); hits = later lookups served from the cache
            "hit_rate": round(plan_hits / (plan_hits + plan_entries), 3) if plan_hits + plan_entries else None,
            "basis": "lifetime: hits / (hits + entries)"}
    events = {}
    if _usage_table(s):
        events = {x["name"]: x for x in _rows(s, """
            SELECT name, count(*) AS lookups, count(*) FILTER (WHERE count > 0) AS hits
            FROM usage_events WHERE kind = 'cache' AND at >= :f AND at < :t GROUP BY 1""", rng.params)}
    ret = {**dict(r), "lookups": None, "hits": None, "hit_rate": None, "tracked": False}
    ev = events.get("retrieval_cache")
    if ev and ev["lookups"]:
        ret.update(lookups=ev["lookups"], hits=ev["hits"], hit_rate=round(ev["hits"] / ev["lookups"], 3),
                   tracked=True)
    pe = events.get("plan_cache")
    if pe and pe["lookups"]:
        plan.update(range_lookups=pe["lookups"], range_hits=pe["hits"],
                    range_hit_rate=round(pe["hits"] / pe["lookups"], 3))
    return {"plan_cache": plan, "retrieval_cache": ret}


# ------------------------------------------------------------------------------------------- 4. agents
def agents(s, rng: Range) -> dict:
    ev = [r for r in _answers(s, rng) if r["engine"] == "evidence" and r["steps"] is not None]
    steps = [len(r["steps"] or []) for r in ev]
    tools: Counter = Counter()
    for r in ev:
        for st in r["steps"] or []:
            if isinstance(st, dict) and st.get("tool"):
                tools[st["tool"]] += 1
    turns = [float(r["turns"]) for r in ev if (r["turns"] or "").replace(".", "", 1).isdigit()]
    out = {"evidence_answers": len(ev),
           "steps_per_answer": {"avg": round(sum(steps) / len(steps), 1) if steps else None,
                                "p50": pct(steps, 0.5), "p95": pct(steps, 0.95), "max": max(steps) if steps else None},
           "turns_avg": round(sum(turns) / len(turns), 1) if turns else None,
           "forced_final": sum(1 for r in ev if (r["forced_final"] or "").lower() == "true"),
           "tools": [{"tool": k, "count": v} for k, v in tools.most_common()],
           "vision_inspections": tools.get("inspect_visual", 0),
           "tokens_per_answer": None, "step_events": None}
    if _usage_table(s):
        tok = _rows(s, f"""
            SELECT coalesce(m.meta->>'engine', 'toc') AS engine, count(*) AS answers,
                   avg(u.pt) AS prompt_tokens, avg(u.ct) AS completion_tokens, avg(u.calls) AS calls
            FROM (SELECT message_id, sum(prompt_tokens) AS pt, sum(completion_tokens) AS ct, count(*) AS calls
                  FROM usage_events WHERE kind = 'llm_call' AND message_id IS NOT NULL AND at >= :f AND at < :t
                  GROUP BY 1) u
            JOIN chat_messages m ON m.id::text = u.message_id
            WHERE true{_vf_msg(rng)}
            GROUP BY 1""", rng.params)
        out["tokens_per_answer"] = [{"engine": r["engine"], "answers": r["answers"],
                                     "prompt_tokens": _num(r["prompt_tokens"], 0),
                                     "completion_tokens": _num(r["completion_tokens"], 0),
                                     "llm_calls": _num(r["calls"])} for r in tok]
        out["step_events"] = _rows(s, f"""
            SELECT name AS tool, count(*) AS count, count(*) FILTER (WHERE NOT ok) AS failed
            FROM usage_events WHERE kind = 'agent_step' AND at >= :f AND at < :t{_vf_usage(rng)}
            GROUP BY 1 ORDER BY 2 DESC""", rng.params)
    out["copilot"] = copilot(s, rng)
    return out


def copilot(s, rng: Range) -> dict:
    runs = _rows(s, """SELECT state, count(*) AS runs,
                              sum(CASE WHEN progress->>'done' ~ '^[0-9]+$' THEN (progress->>'done')::int ELSE 0 END)
                                  AS done,
                              sum(CASE WHEN progress->>'failed' ~ '^[0-9]+$' THEN (progress->>'failed')::int ELSE 0
                                  END) AS failed
                       FROM copilot_runs WHERE created_at >= :f AND created_at < :t GROUP BY 1 ORDER BY 2 DESC""",
                 rng.params)
    events = _rows(s, """SELECT kind, count(*) AS count FROM copilot_run_events WHERE ts >= :f AND ts < :t
                         GROUP BY 1 ORDER BY 2 DESC LIMIT 12""", rng.params)
    usage_rows = []
    if _usage_table(s):
        usage_rows = _rows(s, """SELECT kind, count(*) AS events, sum(prompt_tokens) AS prompt_tokens,
                                        sum(completion_tokens) AS completion_tokens
                                 FROM usage_events WHERE source = 'copilot' AND at >= :f AND at < :t
                                 GROUP BY 1 ORDER BY 2 DESC""", rng.params)
        for r in usage_rows:
            for k in ("prompt_tokens", "completion_tokens"):
                r[k] = int(r[k]) if r[k] is not None else None
    return {"runs": sum(r["runs"] for r in runs), "by_state": runs,
            "requirements_processed": sum(int(r["done"] or 0) for r in runs),
            "requirements_failed": sum(int(r["failed"] or 0) for r in runs),
            "events": events, "usage": usage_rows}


# ------------------------------------------------------------------------------------------- 5. pipeline
def pipeline(s, rng: Range) -> dict:
    vf = " AND r.document_version_id::text = :vid" if rng.version_id else ""
    runs = _rows(s, f"""SELECT r.state, count(*) AS runs FROM pipeline_runs r
                        WHERE r.created_at >= :f AND r.created_at < :t{vf} GROUP BY 1 ORDER BY 2 DESC""",
                 rng.params)
    pages = s.execute(text(f"""
        SELECT coalesce(sum(mx), 0) FROM (
            SELECT r.id, max(CASE WHEN st.value->>'done' ~ '^[0-9]+$' THEN (st.value->>'done')::int ELSE 0 END) AS mx
            FROM pipeline_runs r
            LEFT JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(r.progress->'stages') = 'object'
                                         THEN r.progress->'stages' ELSE '{{}}'::jsonb END) st ON true
            WHERE r.created_at >= :f AND r.created_at < :t{vf} GROUP BY r.id) x"""), rng.params).scalar() or 0
    stages = _rows(s, f"""
        WITH st AS (
            SELECT e.run_id, e.stage, min(e.at) FILTER (WHERE e.event = 'stage_started') AS s0,
                   max(e.at) FILTER (WHERE e.event = 'stage_finished') AS s1,
                   bool_and(coalesce((e.detail->>'ok')::boolean, true)) FILTER (WHERE e.event = 'stage_finished')
                       AS ok
            FROM run_events e JOIN pipeline_runs r ON r.id = e.run_id
            WHERE e.stage IS NOT NULL AND e.at >= :f AND e.at < :t{vf}
            GROUP BY 1, 2)
        SELECT stage, count(*) AS runs, count(*) FILTER (WHERE ok IS FALSE) AS failed,
               avg(extract(epoch FROM s1 - s0)) AS avg_s,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM s1 - s0)) AS p95_s,
               max(extract(epoch FROM s1 - s0)) AS max_s
        FROM st WHERE s0 IS NOT NULL AND s1 IS NOT NULL AND s1 >= s0
        GROUP BY 1 ORDER BY avg(extract(epoch FROM s1 - s0)) DESC""", rng.params)
    for r in stages:
        for k in ("avg_s", "p95_s", "max_s"):
            r[k] = _num(r[k])
    vvf = " AND document_version_id::text = :vid" if rng.version_id else ""
    units = _rows(s, f"""SELECT unit_kind, indexing_status AS status, count(*) AS units,
                                count(*) FILTER (WHERE indexed_at >= :f AND indexed_at < :t) AS in_range
                         FROM vector_index_references WHERE unit_kind IS NOT NULL{vvf}
                         GROUP BY 1, 2 ORDER BY 1, 3 DESC""", rng.params)
    xvf = " AND document_version_id::text = :vid" if rng.version_id else ""
    extraction = _rows(s, f"""SELECT stage, count(*) AS runs, count(*) FILTER (WHERE status = 'failed') AS failed,
                                     avg(extract(epoch FROM completed_at - started_at)) AS avg_s
                              FROM extraction_runs WHERE started_at >= :f AND started_at < :t{xvf}
                              GROUP BY 1 ORDER BY 2 DESC LIMIT 15""", rng.params)
    for r in extraction:
        r["avg_s"] = _num(r["avg_s"])
    return {"runs": sum(r["runs"] for r in runs), "by_state": runs, "pages_processed": int(pages),
            "stages": stages, "visual_units": units,
            "visual_units_total": sum(r["units"] for r in units if r["status"] == "indexed"),
            "extraction_runs": extraction}


# ------------------------------------------------------------------------------------------- summary
def summary(rng: Range) -> dict:
    return {"range": rng.to_dict(), "tracking": _section(tracking, rng), "ai": _section(ai_usage, rng),
            "analytics": _section(analytics, rng), "retrieval": _section(retrieval, rng),
            "agents": _section(agents, rng), "pipeline": _section(pipeline, rng),
            "generated_at": datetime.now(UTC).isoformat()}


# ------------------------------------------------------------------------------------------- time series
METRICS = {
    "questions": "Answers per bucket by engine (chat_messages)",
    "latency": "Answer latency p50 by engine, ms (chat_messages)",
    "llm_calls": "Model calls by role (usage_events)",
    "tokens": "Prompt / completion tokens (usage_events)",
    "retrieval": "Retrieval channel runs by channel (usage_events)",
    "agent_steps": "Evidence-agent steps by tool group (chat_messages)",
    "pipeline": "Pipeline runs by final state (pipeline_runs)",
}


def _buckets(rng: Range, bucket: str) -> list[datetime]:
    step = timedelta(hours=1) if bucket == "hour" else timedelta(days=1)
    out, t = [], rng.start
    while t < rng.end:
        out.append(t)
        t += step
    return out


def timeseries(metric: str, rng: Range, bucket: str = "day") -> dict:
    if metric not in METRICS:
        raise ValueError(f"unknown metric {metric!r}; one of {', '.join(METRICS)}")
    bucket = "hour" if bucket == "hour" else "day"
    if bucket == "hour" and rng.end - rng.start > timedelta(days=14):
        bucket = "day"
    p = {**rng.params, "b": bucket}
    tracked = True
    rows: list[dict] = []
    with session_scope() as s:
        if metric in ("llm_calls", "tokens", "retrieval") and not _usage_table(s):
            tracked = False
        elif metric == "questions":
            rows = _rows(s, f"""SELECT date_trunc(:b, m.created_at, 'UTC') AS t, coalesce(m.meta->>'engine', 'toc') AS k,
                                       count(*) AS v FROM chat_messages m
                                WHERE m.role = 'assistant' AND m.created_at >= :f AND m.created_at < :t
                                  AND coalesce(m.meta->>'answer_mode', '') NOT IN
                                      ('upload_ack', 'pending', 'persona', 'ready_ack'){_vf_msg(rng)}
                                GROUP BY 1, 2""", p)
        elif metric == "latency":
            rows = _rows(s, f"""SELECT date_trunc(:b, m.created_at, 'UTC') AS t, coalesce(m.meta->>'engine', 'toc') AS k,
                                       percentile_cont(0.5) WITHIN GROUP (ORDER BY (m.meta->>'latency_ms')::float) AS v
                                FROM chat_messages m
                                WHERE m.role = 'assistant' AND m.created_at >= :f AND m.created_at < :t
                                  AND jsonb_typeof(m.meta->'latency_ms') = 'number'
                                  AND coalesce(m.meta->>'answer_mode', '') NOT IN
                                      ('upload_ack', 'pending', 'persona', 'ready_ack'){_vf_msg(rng)}
                                GROUP BY 1, 2""", p)
        elif metric == "llm_calls":
            rows = _rows(s, f"""SELECT date_trunc(:b, at, 'UTC') AS t, coalesce(role, 'unknown') AS k, count(*) AS v
                                FROM usage_events WHERE kind IN ('llm_call', 'embedding') AND at >= :f AND at < :t
                                {_vf_usage(rng)} GROUP BY 1, 2""", p)
        elif metric == "tokens":
            rows = _rows(s, f"""SELECT t, k, v FROM (
                                  SELECT date_trunc(:b, at, 'UTC') AS t, 'prompt' AS k, sum(prompt_tokens) AS v
                                  FROM usage_events WHERE kind = 'llm_call' AND at >= :f AND at < :t{_vf_usage(rng)}
                                  GROUP BY 1
                                  UNION ALL
                                  SELECT date_trunc(:b, at, 'UTC'), 'completion', sum(completion_tokens)
                                  FROM usage_events WHERE kind = 'llm_call' AND at >= :f AND at < :t{_vf_usage(rng)}
                                  GROUP BY 1) x WHERE v IS NOT NULL""", p)
        elif metric == "retrieval":
            rows = _rows(s, f"""SELECT date_trunc(:b, at, 'UTC') AS t, name AS k, count(*) AS v
                                FROM usage_events WHERE kind = 'retrieval' AND at >= :f AND at < :t{_vf_usage(rng)}
                                GROUP BY 1, 2""", p)
        elif metric == "agent_steps":
            groups = {"search_text": "search", "search_visual": "search", "search_exact_identifier": "search",
                      "hybrid_retrieve": "search", "sheet_titles": "search", "inspect_visual": "vision",
                      "get_graph_neighbors": "graph", "plan": "reasoning", "final": "reasoning",
                      "citation_gate": "reasoning", "citation_repair": "reasoning"}
            acc: dict = defaultdict(float)
            for r in _answers(s, rng):
                if r["engine"] != "evidence":
                    continue
                t = r["created_at"].astimezone(UTC)
                t = t.replace(minute=0, second=0, microsecond=0) if bucket == "hour" else \
                    t.replace(hour=0, minute=0, second=0, microsecond=0)
                for st in r["steps"] or []:
                    if isinstance(st, dict):
                        acc[(t, groups.get(str(st.get("tool")), "lookup"))] += 1
            rows = [{"t": t, "k": k, "v": v} for (t, k), v in acc.items()]
        elif metric == "pipeline":
            vf = " AND r.document_version_id::text = :vid" if rng.version_id else ""
            rows = _rows(s, f"""SELECT date_trunc(:b, r.created_at, 'UTC') AS t, r.state AS k, count(*) AS v
                                FROM pipeline_runs r WHERE r.created_at >= :f AND r.created_at < :t{vf}
                                GROUP BY 1, 2""", p)
    ticks = _buckets(rng, bucket)
    series: dict[str, dict] = {}
    for r in rows:
        t = r["t"].astimezone(UTC) if r["t"].tzinfo else r["t"].replace(tzinfo=UTC)
        series.setdefault(str(r["k"]), {})[t] = float(r["v"] or 0)
    keys = sorted(series, key=lambda k: -sum(series[k].values()))
    return {"metric": metric, "label": METRICS[metric], "bucket": bucket, "range": rng.to_dict(),
            "tracked": tracked, "buckets": [t.isoformat() for t in ticks],
            "series": [{"key": k, "values": [round(series[k].get(t, 0.0), 1) for t in ticks]} for k in keys]}


__all__ = ["METRICS", "Range", "make_range", "summary", "timeseries"]
