# Usage telemetry contracts

Package `eidos.usage` (recorder + `report.py` aggregations), table `usage_events`, read-only router
`eidos.api.routers.usage` (`/api/usage/*`), dashboard `/usage` in the web app.

## Table `usage_events` (append-only)

Added by appending `UsageEvent` to `src/eidos/db/models.py`; `uv run eidos db-migrate` creates it (no other table
changes). No foreign keys: deleting chats / runs never touches telemetry, telemetry never blocks a delete.

| column | type | meaning |
|---|---|---|
| id | uuid | |
| at | timestamptz (index) | when the event was recorded (UTC) |
| kind | varchar(24) | `llm_call` · `embedding` · `retrieval` · `cache` · `agent_step` · `copilot_step` · `other` |
| source | varchar(16) | `chat` · `copilot` · `pipeline` · `admin` · `api` · null |
| role | varchar(32) | Admin role: `reasoning` `vision` `verifier` `classifier` `visual_embedding` `embedding` |
| provider | varchar(64) | provider key (`default_llm`, `colqwen`, …) |
| model | varchar(160) | model name the server reported (else the configured one) |
| name | varchar(64) | retrieval channel / agent tool / cache name / call site |
| prompt_tokens, completion_tokens | int | null = the server did not report usage |
| latency_ms | float | wall time incl. retries |
| count | int | results returned (retrieval), vectors (ColQwen), 1/0 hit/miss (cache) |
| ok, error | bool, text | failure + message (truncated to 500 chars) |
| chat_id, message_id, run_id, version_id | varchar(64) | attribution (message_id indexed) |
| extra | jsonb | anything else (`images`, `attempts`, `api`, `signals`, `engine`, `tokens_reported`, …) |

Index `ix_usage_events_kind_at (kind, at)`.

## Recorder API (`from eidos import usage`)

```python
usage.record(kind, *, role=None, provider=None, model=None, name=None, prompt_tokens=None,
             completion_tokens=None, latency_ms=None, count=None, ok=True, error=None,
             source=None, chat_id=None, message_id=None, run_id=None, version_id=None, **extra) -> None
usage.context(source=..., chat_id=..., message_id=..., run_id=..., version_id=...)  # context manager
usage.set_default(source="pipeline", run_id=...)   # process-wide attribution (run worker)
usage.cache(name, hit: bool, **fields)             # kind=cache, count=1 hit / 0 miss
usage.record_llm(provider_row, data=response_json, latency_s=..., ok=..., error=..., **extra)
usage.record_retrieval({signal: n_results}, ms={signal: ms}, engine=..., notes=...)  # one event per channel
usage.agent_step(step_dict)                        # used by ToolContext.step
usage.usage_tokens(response_json) -> (prompt, completion)   # OpenAI / Anthropic / vLLM pooling shapes
usage.flush(timeout=5) -> rows written ; usage.stats() ; usage.discard()
```

Guarantees:
- **Never raises, never blocks on the DB.** `record()` appends to a bounded in-memory queue (20 000 events; a full
  queue drops and counts the event in `stats()["dropped"]`). A daemon thread writes batches of up to 500 rows every
  2 s with one `INSERT … VALUES` (own session). A failed batch (e.g. before `db-migrate`) is dropped and logged at
  debug level. `atexit` flushes what is left; forked processes restart the writer.
- Attribution precedence: explicit argument > innermost `usage.context(...)` > `set_default(...)`. Context vars
  follow `contextvars.copy_context()` into worker threads (the RetrievalService channel pool does this).
- `EIDOS_USAGE_DISABLED=1` turns recording off.

## Hook points (already wired)

| where | kind / name | notes |
|---|---|---|
| `providers/openai_compat.py` `OpenAICompatClient.chat` | `llm_call` | tokens from `usage`; failure after the last retry → `ok=false`. No streaming path exists in Eidos today; if one is added, pass the final chunk's `usage` to `record_llm(data=…)`. |
| `providers/anthropic_messages.py` `AnthropicMessagesClient.chat` | `llm_call` | `input_tokens` (+ cache read/creation) / `output_tokens` |
| `providers/colqwen.py` `ColQwenClient._embed` | `embedding`, role `visual_embedding` | count = vectors; `extra.input` = text / image |
| `query/engine.py` `_embed` (query-time text embedding) | `embedding`, role `embedding` | both engines |
| `query/retrieval.py` `retrieve` (Standard engine) | `retrieval`, `engine=standard` | one event per channel |
| `rag/retrieval_service.py` `_signals`, `_visual_signals`, `get_graph_neighbors` | `retrieval`, `engine=evidence` | lexical / text / identifier / visual / graph |
| `rag/tools.py` `ToolContext.step` (one line) | `agent_step`, name = tool | `ok=false` for "<tool> failed: …" steps |
| `api/routers/chats.py` `_job`, `_verify` | context `source=chat, chat_id, message_id, version_id` | |
| `api/routers/admin.py` model test | context `source=admin` | |
| `cli.py run-worker` | `set_default(source="pipeline", run_id=…)` | |

Channel mapping (`usage.SIGNAL_CHANNEL`): fulltext, table_row → lexical; semantic, subquery → text; identifier,
entity, toc_node → identifier; visual, visual_grounded → visual; graph, reference → graph. Sheet-title matching
is an agent step (`sheet_titles`); the dashboard counts it from the stored steps of Evidence answers.

## Copilot hooks for the lead (not wired: `src/eidos/copilot/**` is out of scope here)

Copilot model calls already land as `llm_call` events (they go through the provider clients) but with
`source=null`. Add:

1. **Attribution** — wrap each run / requirement:
   ```python
   from eidos import usage
   with usage.context(source="copilot", run_id=str(run.id)):   # worker main loop or per requirement
       ...
   ```
   In the Copilot worker process you can instead call `usage.set_default(source="copilot", run_id=...)` once.
   If requirements run in a thread pool, submit with `contextvars.copy_context().run(fn, ...)` (one copy per task).
2. **Caches** — at the plan-cache and retrieval-cache lookups:
   ```python
   usage.cache("plan_cache", hit=cached is not None, key=key)
   usage.cache("retrieval_cache", hit=cached is not None, key=key, plan_key=plan_key)
   ```
   The dashboard then shows the in-period retrieval-cache hit rate (today it says "not tracked yet") and an
   in-period plan-cache rate next to the lifetime one (`hits / (hits + entries)` from `copilot_query_plan_cache`).
3. **Optional steps** — `usage.record("copilot_step", name="plan"|"retrieve"|"answer"|"validate", latency_ms=…,
   ok=…, run_id=…)`.

## Endpoints (read-only)

Common query: `from`, `to` = `YYYY-MM-DD` (UTC days, `to` inclusive; default the last 30 days; max 366 days),
`version_id` (document version filter; 422 when not a UUID; invalid dates → 422).

### `GET /api/usage/summary`
`{range, generated_at, tracking, ai, analytics, retrieval, agents, pipeline}`. Each section is computed in its own
session; a failing section is `{"error": "…"}` and the others still render.

- `tracking`: `{usage_events: bool, first_event_at, events_in_range, note?}`
- `ai`: `{tracked, totals, by_role[], by_model[], by_source[]}`; an aggregate is `{calls, errors, prompt_tokens,
  completion_tokens, with_tokens, tokens_tracked, p50_ms, p95_ms, units}` (`units` = summed `count`, e.g. ColQwen
  vectors). `by_role` always lists the six roles (zero rows included).
- `analytics` (from `chat_messages`; upload acks / pending notices / persona replies excluded): `questions,
  answers, chats, engine_split{toc,evidence}, latency{p50_ms,p95_ms}, by_engine{toc,evidence}{answers, p50_ms,
  p95_ms, errors, insufficient, insufficient_rate, insufficient_basis, fallbacks}, insufficient_rate, errors,
  verification{verdict: n}, top_documents[{vid,title,citations,answers}], top_scopes[{scope,answers}]`.
  Insufficient evidence: Evidence = `meta.evidence.insufficient_evidence`; Standard = answered without sources.
- `retrieval`: `channels[{channel, calls, nonempty, results, errors, hit_rate, p50_ms, tracked, basis?}]`,
  `by_engine[]`, `query_log_signals[{signal, searches, nonempty, results}]` (Standard engine, from `query_logs`,
  covers history before telemetry), `copilot_cache{plan_cache{entries,hits,approved,new_in_range,used_in_range,
  hit_rate,basis,range_*?}, retrieval_cache{entries,new_in_range,lookups,hits,hit_rate,tracked}}`.
- `agents`: `evidence_answers, steps_per_answer{avg,p50,p95,max}, turns_avg, forced_final, tools[{tool,count}],
  vision_inspections, tokens_per_answer[{engine,answers,prompt_tokens,completion_tokens,llm_calls}] | null,
  step_events[] | null, copilot{runs, by_state[], requirements_processed, requirements_failed, events[], usage[]}`.
- `pipeline`: `runs, by_state[], pages_processed` (per run: max `done` over its stages), `stages[{stage, runs,
  failed, avg_s, p95_s, max_s}]` (first `stage_started` → last `stage_finished` per run; includes pauses),
  `visual_units[{unit_kind,status,units,in_range}]`, `visual_units_total`, `extraction_runs[]`.

Version filter: chat answers whose `scope_version_id` / `scope_version_ids` contain it; usage events with that
`version_id` (chat events carry it only for single-document scopes); `query_logs`, `pipeline_runs`,
`vector_index_references`, `extraction_runs` by their version column. Copilot sections ignore it.

### `GET /api/usage/timeseries?metric=…&bucket=day|hour`
`{metric, label, bucket, range, tracked, buckets[iso], series[{key, values[]}]}` — every bucket present (zeros
filled), series sorted by total. `hour` is only honoured for ranges ≤ 14 days. Metrics: `questions` (by engine),
`latency` (p50 by engine), `llm_calls` (by role), `tokens` (prompt / completion), `retrieval` (by channel),
`agent_steps` (search / vision / graph / reasoning / lookup), `pipeline` (runs by state). Unknown metric → 422.

### `GET /api/usage/metrics`
The metric keys and labels.

## Not tracked yet (shown as such on the dashboard)
- Tokens when the model server omits `usage` (`tokens_reported=false`; vLLM and Anthropic send it).
- Retrieval-cache hit rate and Copilot usage attribution until the Copilot hooks above are added.
- Retrieval channel runs and model calls before this table existed (Standard-engine history comes from
  `query_logs`; answer latency, engines and agent steps come from `chat_messages.meta`, so they have history).
- Sheet-title hits are parsed from the step summary ("→ N page(s)").
