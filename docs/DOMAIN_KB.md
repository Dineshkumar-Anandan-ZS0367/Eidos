# Domain classification, knowledge base and evaluation (Evidence RAG, package D)

Both stages are **background** add-ons (preset `evidence`): they never change `version.status`, never block
chat, return `ok=True`, and never modify evidence rows or their `discipline` columns. Both can be re-run at any
time; a re-run replaces the stage's own rows for the version (stable ids, no duplicates).

```
eidos process VID --stages domain_classify,kb_build      # or POST /api/documents/{vid}/runs {preset: "evidence"}
eidos domain-status VID [--json]
eidos kb-list VID [--conflicts] [--kind legend_symbol|abbreviation|term] [--json]
eidos kb-lookup TERM --version VID [--other-versions] [--json]
eidos rag-eval --set eval.yaml --version VID [--modes lexical,text,visual,graph,combined,agent] [--k 10] [--json] [--out r.json]
```

## Domain classification (stage 97 `domain_classify`, `src/eidos/domain`)

**Taxonomy** `engineering_domain`: `piping`, `instrumentation`, `civil`, `electrical`, `shared`, `unknown`
(`unknown` only marks "no label"; it is never a forced label).

**Units** (one batched query per level): TOC nodes (section / document / subsection), pages with a title-block
classification or title-block object, drawing views (`regions.region_type = view`), tagged objects
(`finding`, `diagram_component` with `structured_content.tag`), entities.

**Rules first** (ruleset `domain_rules`, `config/seed/domain/domain.yaml`; no vocabulary in code). All
matching `label` rules contribute (multi-label):

| Signal | Examples |
|---|---|
| discipline column | `process` -> piping + instrumentation; `civil`, `civil_structural` -> civil; `instrumentation`/`instrument` -> instrumentation; `electrical` -> electrical; `mechanical`, `hvac`, `safety`, `quality`, `general` -> no label |
| doc kind / drawing type | `pid` -> piping + instrumentation; `pfd`, `isometric`, `plot_plan` -> piping; `sld` -> electrical; `civil_detail` -> civil |
| titles (TOC, title block, view label) | CABLE SCHEDULE -> electrical; INSTRUMENT INDEX / LOOP DIAGRAM -> instrumentation; FOUNDATION / RCC -> civil |
| title-block codes | `-EL-`, `-IN-`, `-PI-`, `-CV-` segments in the drawing number; title-block `discipline` field |
| tags | FT/PT/LT/TT/FV/PSV... -> instrumentation; line numbers -> piping; CBL-/EC- cables, MCC/TR -> electrical; ISMB/ISMC members -> civil |
| tag category / entity type | instrument types, line / valve, cable / motor / transformer, structure / foundation |

`weak: true` rules (e.g. a generic instrument-like tag) only count when no strong rule matched; such a unit is
`ambiguous`. Statuses: `classified` (one label), `multi_domain`, `ambiguous`, `unclassified`. TOC nodes,
pages and views without labels get an `unknown/unclassified` row; objects and entities without labels get no
row (they inherit).

**Optional model.** Units still `unclassified`/`ambiguous` go to the Admin role `classifier` (provider
`classifier_llm`, declared `params.model_size_b <= 9`) **only if that provider is active**; absent or inactive
means zero calls. At most `profile.domain.max_model_calls` (default 500) calls per run; prompt
`domain_classification` with constrained JSON `{labels, cues, abstain[, confidence]}`; labels outside the
taxonomy are dropped; abstain keeps the rule result. A model confidence is stored only when returned and is
marked `model confidence is uncalibrated` in `cues`. Model answers are cached by input hash: a re-run does not
call the model again for unchanged units.

**Rows** (`domain_assignments`): id `stable_id("domain_assignment", target_kind, target_id, domain, method,
taxonomy_version)`, method `rule | small_model` (this stage) or `human_review` (kept across re-runs and
preferred by the lookup), rule id, provider / model / prompt version, input hash, cues, evidence refs.

**Inheritance at query time** - `eidos.domain.lookup.effective_domains(s, version_ids, refs)`:
own labels win; otherwise the first labelled ancestor of
`row -> table -> object -> view (-> parent regions) -> page -> TOC node -> parent TOC nodes`
is returned with `method: inherited` and `inherited_from: {kind, id, method}`. Entities use only their own
labels. Unlabelled references map to `[]`; retrieval uses labels as a soft boost and never hides unclassified
evidence.

Profile keys (`profile.domain`, same defaults in code): `enabled: true`, `classifier_provider: classifier_llm`,
`max_model_calls: 500`. The stage always processes the whole version (a `--pages` filter is ignored).

## Knowledge base (stage 98 `kb_build`, `src/eidos/kb`)

Sources (ruleset `kb_rules`, `config/seed/kb/kb.yaml`):

- `legend_entry` objects -> `legend_symbol` (symbol / label split from `structured_content`, else from the
  text by the `split` rules, e.g. `FT - FLOW TRANSMITTER`; a purely graphical entry keeps its text as label),
- `abbreviation` objects -> `abbreviation` (`abbr` / `expansion`),
- `definition` objects -> `term`,
- body rows of tables whose title / headers say LEGEND, SYMBOL or ABBREVIATION (unless the Docling stage already
  turned those rows into abbreviation objects).

Each definition is a `kb_sources` row with the exact text, definition, normalized definition, page, region,
bbox, object and extraction method. Concepts are scoped to the document version (`scope=document_version`,
`scope_id=version id`), id `stable_id("kb", scope, scope_id, kind, normalized_label)`, applicability
`{document_version_id, document_id, version_label, revision, doc_number, doc_numbers}`, domains from
`effective_domains` of the source objects (when classified). **The same normalized label with different
normalized definitions in one version is `conflicting`: all sources are kept, nothing is merged or resolved.**
A `reviewed` status survives a re-run when the concept is reproduced without conflict.

`eidos.kb.lookup.kb_lookup(term, version_ids, include_other_versions=False, limit=10)` matches the normalized
label exactly, then label substrings, then definition text; entries of the given versions come first. With
`include_other_versions=True` entries of other versions are returned only with `candidate_reference: True`
and their applicability - never as this document's definition.

## Evaluation harness (`src/eidos/rag/eval.py`, `eidos rag-eval`)

Gold set (YAML; a synthetic example is `tests/rag_domain/eval_sample.yaml`):

```yaml
questions:
  - id: q1                                   # optional, defaults to q<n>
    question: "Which transmitter measures the drum level?"
    gold_pages: [3]                          # 1-based page numbers inside the version file
    gold_regions: [{page: 3, bbox: {x0: 0.1, y0: 0.2, x1: 0.4, y1: 0.5}}]   # norm_tl (optional)
    gold_objects: ["<information_object uuid>"]                              # optional
    expect_insufficient: false               # true: the documents cannot answer -> abstention expected
    domains: [instrumentation]               # optional; recall is also broken down per domain
```

Modes: `lexical` (`hybrid(channels=("lexical",))`), `text` (`search_text`), `visual` (`search_visual`; not
available without a visual index), `graph` (hybrid lexical+text+identifier, then one-hop
`get_graph_neighbors` of the top 5), `combined` (`hybrid`), `agent` (`eidos.rag.agent.answer_question`).
Modules are imported lazily; a missing module makes that mode `not available`.

Metrics per mode (questions with `expect_insufficient` are excluded from ranking metrics):

| Metric | Definition |
|---|---|
| Recall@k, MRR, nDCG@k | binary page relevance over distinct result pages in rank order |
| region_recall | share of gold regions with a top-k result on the same page and IoU >= 0.5 |
| object_recall | share of gold objects among the top-k result ids |
| citation_correctness / citation_precision | all cited pages within the gold pages / share of cited pages in gold |
| unsupported_claim_rate | answer sentences (>= 4 words) without a `[n]` citation marker |
| abstention_accuracy | agent abstained (insufficient evidence or no citations) == `expect_insufficient` |
| latency_ms_mean / p50 / p95, model_calls, errors | per question; a failing question counts as an error with no results |

The harness never runs on client documents by itself: you choose the version and the question set.
