# Evidence engine: answer pipeline v2

The chat's Evidence engine (`eidos.rag.agent.answer_question`) can run one of two answer pipelines:

| Pipeline | Graph | Summary |
|---|---|---|
| **v1** (default) | `plan -> hybrid_retrieve -> agent -> citation_gate` | The planner only classifies the intent. One hybrid search runs over all channels. After that, the agent chooses its own searches (8 steps at most, 2 vision calls). |
| **v2** | `understand -> fanout_retrieve -> consolidate -> agent -> citation_gate` | A structured plan splits the question into sub-questions. Every sub-question runs on every channel. The results are merged deterministically into an evidence brief, and the agent answers from that brief. |

v2 works at query time only. Documents are never processed again. v2 reuses the `RetrievalService`, the tools, the agent loop and the citation gate without changes.

## Modules

| Step | Module | Model call | Purpose |
|---|---|---|---|
| understand | `src/eidos/rag/understand.py` | 1 (JSON schema, cached) | Builds the question plan and checks it against the documents. |
| fanout_retrieve | `src/eidos/rag/fanout.py` | none | Runs each sub-question on every channel in parallel lanes. Also finds the subject's sheets and runs the census. |
| consolidate | `src/eidos/rag/consolidate.py` | none | Merges, dedupes, scores and corroborates the results. Finds conflicts and gaps, then registers the evidence brief as handles. |
| agent + gate | `src/eidos/rag/pipeline_v2.py` (`RunV2`, a subclass of `agent._Run`) | the v1 loop | Answers from the brief. The tools stay available for follow-ups. |

`pipeline_v2.RunV2` also runs the v1 rule plan: the `query_intents` intent and the `rag_question_types` question type. These feed the agent's hints and the deterministic fallback answer.

## 1. understand: the plan

There is one call to the reasoning model: `rag.v2.understand.provider`, or the `rag.llm_provider` when that is not set. Prompt details:

- The DB prompt is `rag_understand` version 1, seeded from `config/seed/rag/pipeline_v2.yaml`.
- A code fallback prompt exists for when the DB prompt is missing.
- The variables are `question`, `conversation`, `classes`, `variables` and `max_sub_questions`.

Conversation context is passed only when agent memory is on and gives a thread summary.

Plan JSON schema (`understand.PLAN_SCHEMA`, schema version 1):

```json
{
  "subject": {"sheets": [str], "buildings": [str], "equipment": [str], "tags": [str],
              "drawing_numbers": [str], "area": str | null},
  "intent": "lookup | count | list | compare | locate | explain",
  "answer_form": "value_unit | list | count | page | text",
  "sub_questions": [            // 1..5 (rag.v2.understand.max_sub_questions)
    {"question": str,
     "field": str,              // the property asked, e.g. "rated capacity" (used for conflicts)
     "graph":  {"identifiers": [str], "entity_types": [str]},
     "text":   {"keywords": [str], "semantic": str},
     "visual": {"description": str},
     "scope":  {"doc_kinds": [str], "page_hints": [int]},
     "answer_form": "value_unit | list | count | page | text"}
  ],
  "census": null | {"countable": true, "devices": [str], "variables": [str], "codes": [str],
                    "differential": bool | null, "context_all": [str], "context_any": [str],
                    "context_none": [str], "reason": str}
}
```

`normalize_plan` accepts any reply shape. It clamps lists and lengths, and fills defaults: the intent comes from `fallback_intents` and the answer form follows from the intent. The code then adds `source` (`model | cache | fallback`), `cache_key`, `prompt_version` and `validation` to the plan.

### Validation against the documents (deterministic)

| Part of the plan | Rule |
|---|---|
| Identifiers | The identifiers checked are the subject tags and drawing numbers, the sub-question graph identifiers, and any identifier the question prints (ruleset `identifier_patterns`). Each one is kept only if `RetrievalService.search_exact_identifier` returns evidence for it (`validation.identifiers.kept / dropped / unverified`). At most `max_identifiers` (12) lookups are made. |
| Named sheets, buildings, equipment | These are matched to sheet title blocks with `tools.match_sheet_titles` (`validation.sheets`, `unmatched_names`). `tools.named_subjects` sets `ctx.subjects`, so evidence on look-alike sheets of another subject is set aside, the same way the v1 tools do it. |
| Page hints | A page hint is kept only if the question prints that number. |
| Census | Applies only when the intent is in `census_intents` (`count`, `list`) and the plan has a census object. The spec goes through `eidos.copilot.census.clean_spec`. The area label is mapped to tag-unit codes through the alias registry (ruleset `copilot_location_aliases`, block `tag_units`, the same rule as `census.area_units`). A bare unit code such as "020" or "Unit 020" is used as written. An area with no mapping skips the census with a reason; it is never guessed. |

### Thinking and caching

- **Thinking.** Thinking is off by default: the call uses the provider's own parameters, and the seed sets `enable_thinking: false`. Set `rag.v2.understand.thinking: true` for a bounded budget. On OpenAI-compatible endpoints this sends `chat_template_kwargs.enable_thinking=true` with `max_tokens = budget + max_tokens`. On Anthropic Messages endpoints it sends `thinking.budget_tokens`.
- **Cache.** Plans are stored in the Copilot plan cache table (`copilot_query_plan_cache`) through `eidos.copilot.caches.get_plan` and `put_plan`.
  - The key is `rag_plan:` plus a sha256 prefix, 64 characters at most.
  - The key covers the question, the conversation, the sorted scope version ids, the prompt version and hash, the model, the schema version, the thinking flag and `max_sub_questions`.
  - An in-process LRU cache (256 plans) is used when the table is not available.
  - Only model plans are cached. Validation runs on every request.
- **Failures.** If the model call fails or returns an unusable reply, the fallback plan is used. It has one sub-question (the question itself) and the intent from `fallback_intents`. Every channel still runs.

## 2. fanout_retrieve: channels

Each sub-question runs on every channel. Channels run in parallel, one thread lane per channel. Within a lane, sub-questions run in order, because the text embedder and the ColQwen client are shared per service. `RetrievalService` is not changed.

| Channel | Calls | Notes |
|---|---|---|
| `graph` | `search_exact_identifier` for each validated identifier (the sub-question's own, else the subject's; 4 at most). Without identifiers: `hybrid(keywords, channels=("identifier",))`. Then `get_graph_neighbors(depth=1)` of the top `graph_seeds` hits, `graph_per_seed` each. | Neighbours keep the hit they came from. With no identifier and no hit, the channel is reported as `skipped`. |
| `text` | `search_text` over the semantic phrasing and over the keywords, interleaved. | Covers lexical, text vectors and table rows. |
| `visual` | `search_visual(visual.description)` (ColQwen page and view units). | An empty result notes that the visual index may be missing. |
| `sheet` | `tools.title_candidates` for the validated subject names. | Runs once per request and is shared by all sub-questions. These handles drive `SHEET_RULE`. |
| `census` | `census.tag_index` for every version, then `ground_spec`, then `select`. | Only for count or list questions about tagged instruments and valves (see below). |

Page hints become `filters.page_range`. You can map document kinds to filters with `rag.v2.fanout.doc_kind_filters`; it is empty by default. Each channel records its queries, hits, linked nodes, error, skipped reason, note and time in milliseconds (`plan.fanout`). A skipped or empty source is therefore always visible. The whole fanout is bounded by `timeout_s` (90 s); a lane still running after that is reported as timed out.

### Census (exhaustive counts)

For `count` and `list` questions about tagged instruments and valves, the census of the BOQ Copilot (`eidos.copilot.census`) counts every tag of the versions in scope instead of the top-k results. It uses the tag grammar, so composite tags count as one instrument, and DELETED columns are excluded. Duplicate printings of the same tag identity count once.

- The spec comes from the plan's `census` object and is grounded in the documents by `ground_spec`.
- The result keeps `count`, `tags`, `by_page` (page, number of tags, tag list), `excluded`, `grounding` and `pages_read`.
- The census module is only imported, never edited. If a function the pipeline needs is missing, the census is reported as "not available" and normal retrieval answers.

## 3. consolidate: rules

1. **Merge and dedupe.** The same evidence (`EvidenceRegistry.key_of`: object, row, entity, page, region or table) counts once per sub-question, however many channels found it. Its best rank per channel is kept.
2. **Score.** The base score is a weighted reciprocal rank over the channels that found the item: `Σ w_ch / (rrf_k + rank)`, with `rrf_k = 60`. Three bonuses multiply it:
   - `× (1 + multi_channel_bonus · (channels − 1))`.
   - `× (1 + corroboration_bonus)` when the item's page has both text evidence (text or graph channel) and drawing evidence (visual or sheet channel, or a drawing view, page image or vision observation).
   - `× (1 + value_corroboration_bonus)` when a number and unit the item states is also printed in the drawing evidence of the same page.
3. **Registration.** Handles are registered in this order:
   1. Subject sheets: `sheet_handles` (3).
   2. Census pages: `census_pages` (5). Each one's text lists the tags counted on that page; the brief also holds the full tag list.
   3. Each sub-question's best items, in round robin: at least `min_per_sub` (3) each, `max_handles` (20) in all. The registry cap of 40 leaves room for tool follow-ups.
   - Evidence whose sheet title block names another subject is set aside.
   - Graph neighbours are registered with their seed (`from`), which satisfies the citation gate's endpoint rule.
4. **Conflicts.** Conflicts are checked only for `value_unit` sub-questions that have a `field`, and never when the intent is `compare`.
   - For each field term, the nearest number and unit printed after it (within `conflict_window_chars`, 80) is taken, and only from evidence that names the subject's identifiers.
   - Two different values in the same unit give kind `value`. Values that differ only by unit give kind `unit`, which may be a conversion.
   - Conflicts appear in the brief as "Possible conflicts", with their handles.
   - The unit spellings are listed in `rag.v2.consolidate.units` and can be extended.
5. **Gaps.** A gap is a sub-question with no registered evidence, unless it is a count or list answered by the census. The gap lists what each channel did.

The brief (`consolidate.render_brief`) fills the `{evidence}` slot of the unchanged DB prompt `rag_agent`. It holds:

- the plan header and the subject;
- the subject sheets;
- per sub-question: one sources line with per-channel counts, then each handle with its describe line and a note on which channels found it and whether it is corroborated;
- the census block;
- possible conflicts;
- gaps.

`pipeline_v2.V2_RULE` is appended to the agent's user turn in code, the same way as `SHEET_RULE`. It tells the agent to answer every sub-question, to use the census number for counts, to prefer corroborated evidence, to state confirmed conflicts and gaps, to cite every claim, and to use its tools only to fill gaps or verify values (`inspect_visual`, `kb_lookup`). Handles that the tools register later are listed under "More evidence".

## Steps (chat steps panel)

`ctx.step` events stream as SSE `step` and are stored in `meta.evidence.steps`. The existing panel renders any step kind, so no frontend change was needed for the panel itself.

| Step | Example summary |
|---|---|
| `plan` | `intent semantic_question, question type table` (the v1 rule plan) |
| `understand` | `lookup · 2 sub-question(s): Rated capacity of P-101? \| Motor power of P-101?` (`(cached plan)` or `(fallback plan …)` is appended when it applies) |
| `understand` | `validated: identifiers 1 found, 1 not in the documents; sheets GATE HOUSE (p.12); census spec ok, units 020` |
| `fanout_retrieve` | one per sub-question: `sub-question 1 → graph 1 · text 1 · visual 0 (no visual index hits)`; also `subject sheets → n page(s)` and `timed out: …` |
| `census` | `census → 31 instrument(s) on 11 page(s); 2 excluded (status)` or `census not used: <reason>` |
| `consolidate` | `merged 23 → 15 unique (8 duplicate(s)); 12 handle(s); 4 corroborated; 1 conflict(s); 1 gap(s)` |
| `consolidate` | one per conflict, then one per gap |
| tool steps, `citation_gate` | as in v1 |

`plan` in the result (and in `QueryLog.plan`) adds `pipeline`, `understand` (the validated plan), `fanout` (the per-channel summary and the census summary) and `consolidation` (handles per sub-question, conflicts, gaps and stats). Chat messages store `meta.evidence.pipeline`.

## Configuration: switching between v1 and v2

Settings precedence: the code `DEFAULTS` in `agent.py` (`pipeline: "v1"`), then the `rag_defaults` ruleset, then the profile's `rag` block, then `options["rag"]`, then `options["pipeline"]`.

- **Profile.** Set `rag.pipeline: v2`. In the UI this is **Admin > Processing settings > Evidence pipeline** (`PUT /api/admin/settings {"evidence_pipeline": "v2"}`), which writes a new profile version. You can also set it directly in the profile's `rag` block.
- **Per message, for evaluation.** `POST /api/chats/{id}/messages {"content": "...", "pipeline": "v2"}`. The `…/regenerate` body takes the same field. The value reaches the engine as `options.pipeline` and overrides the profile for that message only.
- **Python.** `answer_question(q, vid, options={"pipeline": "v2"})`, or `options={"rag": {"pipeline": "v2"}}`. `options["understand_client"]` replaces the plan model in tests.
- **v2 settings.** These go in the optional `rag.v2` block; the defaults are in `pipeline_v2.V2_DEFAULTS`:

```yaml
rag:
  pipeline: v2
  v2:
    census_intents: [count, list]
    understand: {provider: null, thinking: false, thinking_budget_tokens: 1024, max_tokens: 1800,
                 max_sub_questions: 5, max_identifiers: 12, cache: true}
    fanout: {top_k: {graph: 6, text: 8, visual: 6}, graph_seeds: 2, graph_per_seed: 3, parallel: true,
             timeout_s: 90, doc_kind_filters: {}}
    consolidate: {max_handles: 20, min_per_sub: 3, sheet_handles: 3, census_pages: 5, rrf_k: 60,
                  multi_channel_bonus: 0.25, corroboration_bonus: 0.5, value_corroboration_bonus: 0.25,
                  conflict_window_chars: 80}
```

## How to evaluate

1. **Gold set.** Run `eidos rag-eval --set eval.yaml --version VID --modes agent,agent_v2`. The new mode `agent_v2` runs the same gold set with `options.pipeline = "v2"`. Compare Recall@k, MRR, citation correctness, abstention accuracy, latency and model calls. Add count questions over tagged instruments with their known counts, and questions with two parts.
2. **Side by side in a chat.** Send the same question twice, once with `"pipeline": "v1"` and once with `"pipeline": "v2"`, or regenerate with the other pipeline. Then compare the steps panel and `meta.evidence`.
3. **Points to check in v2:**
   - every sub-question is answered or marked as a gap;
   - per-channel hit counts show which sources contribute; a visual result of 0 everywhere means the `evidence` run did not build the visual index;
   - counts match the census and not a top-k list;
   - conflicts are stated;
   - latency: one extra model call, which the cache removes for repeated questions.
4. **Switch.** Change the default only after the evaluation: Admin > Evidence pipeline = v2.

## Tests

`tests/rag_pipeline/` uses its own database (`eidos_test_rag_pipeline`, created when missing), a scripted fake LLM and a fake `RetrievalService`. No remote model is called. The tests cover:

- plan validation, caching, the fallback plan, the thinking switch and area units;
- channels per sub-question, skipped and error states, page-hint filters;
- census counts, dedupe, DELETED exclusion and skip reasons;
- consolidation: dedupe, corroboration, value conflicts, gaps, graph seeds and the handle budget;
- end to end: steps, the brief in the prompt, citations, the census count, the fallbacks, the chat and eval overrides, and v1 staying the default.
