# Retrieval format audit (Evidence RAG, Phase 0)

This document describes the repository **as it is**: what evidence exists, how it is addressed, and how text, graph and visual retrieval reach it. It was written from the code and seed config. No client data was used.

Check it on a real version with `eidos audit-retrieval VID [--n 3] [--json]` (`src/eidos/rag/audit.py`) and `eidos evidence-coverage VID [--config-hash H] [--json]` (`src/eidos/rag/coverage.py`).

## 1. Entry points

- **CLI** (`pyproject.toml`: `eidos = "eidos.cli:app"`):
  - setup: `db-init`, `db-migrate`, `seed [--overwrite]`, `docling-check`;
  - processing: `register FILE`, `process VID [--stages --pages --force]`, `run-worker RUN_ID`, `status`, `stages`;
  - use: `ask QUESTION [--version]`, `export`, `api` (port 8600).
  - Plug-ins: each module defines `register(app)`.
    - `eidos.rag.commands` (A): `audit-retrieval`, `evidence-coverage`.
    - Also loaded if present: `eidos.rag.visual_commands`, `eidos.rag.eval_commands`, `eidos.domain.commands`, `eidos.kb.commands`.
- **API**: `eidos.api.app:create_app`.
  - Routers, in order: meta, documents, jobs, pages, graph, chats, openai_compat (`/v1`), runs, projects, admin, graph_classified.
  - Optional plug-in `eidos.api.routers.evidence`:
    - `POST /api/evidence/search` returns the results with a per-channel trace;
    - `GET /api/versions/{vid}/evidence-coverage`.
  - The SPA fallback router `webapp` comes last.
- **Query engines**:
  - `eidos.query.ask()` / `search()` is the TOC-first engine (`query/engine.py`).
  - `eidos.rag.retrieval_service.RetrievalService` provides typed, bounded operations for the Evidence agent.

## 2. Pipeline stages

The decorator is `@stage(name, order, label, background=False)` in `pipeline/stages.py`.

| order | stage | module |
|---|---|---|
| 10 | register_pages | ingest/stages.py |
| 20 | render | ingest/stages.py |
| 30 | triage | ingest/stages.py |
| 40 | toc | toc/stages.py |
| 45 | toc_assign | toc/stages.py |
| 50 | docling_extract | extract/docling_stage.py |
| 55 | drawing_extract | extract/drawing_stage.py |
| 57 | toc_refine | toc/refine.py |
| 60 | vlm_diagrams | extract/vlm_stage.py |
| 70 | references | extract/graph_stage.py |
| 75 | entities | extract/graph_stage.py |
| 80 | toc_enrich | index/stages.py |
| 85 | coverage | coverage/stage.py |
| 90 | index | index/stages.py |
| 95 | validate | index/stages.py |
| 96 | visual_index (background) | `eidos.rag.visual_stage` (package V) |
| 97 | domain_classify (background) | `eidos.domain.stage` (package D) |
| 98 | kb_build (background) | `eidos.kb.stage` (package D) |

- `pipeline/all_stages.py` imports stages 96–98 only if their module exists.
- Background stages:
  - are excluded from the `full`, `retry`, `toc` and `extract` presets;
  - run only under preset `evidence` (`runs/service.resolve_stages`);
  - never change `version.status`;
  - return `ok=True` and list per-page failures in `failed_pages`.

## 3. Evidence schema

There is **no separate evidence table**. The canonical record is the existing row, addressed as `(kind, id)`. The kinds are the graph node kinds:

| kind | table | location fields |
|---|---|---|
| `object` | information_objects | `page_id`, `region_id`, `bbox_normalized`, `toc_node_id`, `status` (observed / normalized / inferred / needs_review / rejected) |
| `row` | table_rows | `normalized_bbox` (+ `source_bbox`), through `extracted_tables.information_object_id` |
| `table` | extracted_tables | `page_id`, `region_id`; continued tables share a `table_group_id` |
| `entity` | entities | none of its own; located through `object_entities` (first `depicts` occurrence, else the lowest object id) |
| `region` | regions | `page_id`, `parent_region_id`, `region_type` / `region_subtype`, `label`, `bbox_normalized`, `coordinate_system`, `crop_uri` |
| `page` | pages | `page_number` (1-based in file), `pdf_page_index`, `pack_page_number`, `printed_label`, `image_uri`, `thumb_uri` |
| `toc_node` | toc_nodes | `start_page` / `end_page`, `toc_page_number`, `toc_bbox_normalized` (lies on the TOC listing page) |

- **Provenance per object:** `object_evidence` (`evidence_type` text_span | bbox | crop | table_cell | vlm_claim; `bbox_normalized`, `source_text`, `source_crop_uri`, `extraction_method`, `confidence`).
- **Edge provenance:** `graph_edge_evidence`.
- **Pack page number:** `page.pack_page_number`, else `version.page_offset + page_number`.

`eidos.rag.evidence.resolve(s, refs)` maps every kind to a `Candidate` with the exact page, bbox, region, section path and image URL.
- A missing bbox stays `None` and is listed in `Candidate.missing`.
- A page or TOC reference is whole-page evidence and has no bbox.

## 4. ID conventions

- **Row ids:** `ids.stable_id(kind, *parts)` = `uuid5(6f1c2b9e-…, "kind|part|…")`. Floats are rounded, dicts become sorted JSON, `None` becomes `""`.
  - Natural keys:
    - page: `(version, page_number)`
    - region: `(page, stage, type, subtype, bbox_key, label)`
    - object: `(page, stage, type, subtype, source_ref | bbox_key, text_key, parent)`
    - entity: `(version, type group, canonical identifier)`
  - `IdScope` adds `#2`, `#3`, … when two things share a natural key.
  - Re-running a stage reproduces the same ids.
- **Stored edge:** `stable_id("edge", rel_type, src_kind, src_id, tgt_kind, tgt_id, qualifier)`.
- **Structural edge** (view `graph_edges_all`): `md5('REL|src|tgt')::uuid`.
- **Text point:** `uuid5(point_namespace, f"{collection}:{representation}:{source_id}:{model}")`. The source id is an object, table row, entity or TOC node id.
- **Visual point:** owned by V (`eidos.rag.visual_store`). Its ledger row carries `document_version_id`, `page_id`, `region_id` and `unit_kind`.

## 5. Coordinates

- **Canonical bbox:** `{"x0","y0","x1","y1"}` in 0..1, top-left origin, on the page *as displayed* (rotation applied). `regions.coordinate_system` defaults to `norm_tl`.
- **`bbox_source`** keeps the producer's frame:
  - PDF readers: `pt_topleft_displayed`;
  - Docling: `docling`, plus page width/height and the page number in the slice;
  - VLM: `{}`.
- **Helpers** in `eidos/geometry.py`: `norm_bbox(..., origin)`, `to_pixels`, `union`, `valid`, `crop_to_page`.

## 6. Graph vocabulary and tiers

- **Edge types:** taxonomy `edge_type` in `config/seed/graph/edges.yaml`.
  - Families: hierarchy, content, drawing, semantics, crosslink, audit.
  - `add_edge` enforces the allowed `src` / `tgt` kinds.
  - Structural edges come from the SQL view `graph_edges_all` (`graph/sql.py`): stored edges `UNION ALL` foreign-key edges.
- **Tiers:**
  - EXTRACTED: methods deterministic, docling and human_review; confidence 1.0.
  - INFERRED: methods vlm and llm; confidence snapped to 0.95 / 0.85 / 0.75 / 0.65 / 0.55.
  - AMBIGUOUS: confidence at most 0.3.
- **Statuses:** confirmed (EXTRACTED), candidate (INFERRED), needs_review (AMBIGUOUS), rejected.
  - AMBIGUOUS and needs_review edges open a review item.
  - Human review is never downgraded by a machine re-run.
- **Traversal:** `graph.neighbors`.
  - Bounded BFS in both directions, `depth ≤ 2`, a node cap and hub skip.
  - The hub limit is the degree percentile from ruleset `query_graph_expansion`, never below `min_degree`.
- **Per-intent allowlists** (`query_graph_expansion` v2):
  - existing intents: default, identifier_lookup, semantic_question, comparison, toc_navigation;
  - new for Evidence RAG: `legend_symbol`, `cross_page_trace`, `table_continuation`, `connectivity`.
    - `connectivity` is listed in `always_uncertain_intents`.
  - Containment edges (`never_expand`) are never followed.

## 7. Text index

- **Embedding model:** `default_embedding` = fastembed `BAAI/bge-small-en-v1.5`, 384-d, Cosine.
- **Collections:** `eidos_text` (objects, table rows and entities) and `eidos_toc` (one point per TOC node).
  - `point_namespace` is `3b2f6c1e-9a4d-5e7b-8c21-0f6a7d9e4b11`; `payload_version` is 1.
  - Keyword payload indexes: document_id, document_version_id, page_id, region_id, information_object_id, entity_id, toc_node_id(s), section_key, doc_kind, object_type / subtype, discipline, extraction_method, verification_status, source_type, representation, node_type, doc_number_normalized.
  - Integer payload indexes: page_number, pack_page_number.
- **Representations** (ruleset `index_representations` v2):
  - `{object_type}`, heading, table_summary, table_row (one point per row, never per cell), title_block, datasheet, diagram_summary, diagram_component, entity;
  - fallback `text`; boilerplate is skipped.
- **Idempotence:** a content hash (text + payload + model) skips unchanged points. Stale points of the version are purged.
- **Ledger:** `vector_index_references`.
  - Text rows point at `information_object_id` / `toc_node_id` / `entity_id` and have `unit_kind = NULL`.
  - Visual rows use the ledger columns `document_version_id`, `page_id`, `region_id`, `unit_kind` (page_image | view_crop), `attempts`, `last_error`, `config_hash`, `vector_count`, `vector_dim`, `source_asset_uri`, `updated_at`.
  - Status: indexed | failed | skipped | not_applicable | stale.
- **Validation:** `index/validate.py` compares Qdrant with Postgres per collection.
  - Visual collections are included, reached through the `document_version_id` ledger column; only indexed / stale rows are compared.
  - Visual ledger rows are not counted as "refs without target".
  - The report has a `visual` section.

## 8. Lexical search

The `pg_trgm` and `unaccent` extensions are installed. Indexes (`db/session.py`):

| index | table | expression |
|---|---|---|
| `ix_io_fts` | information_objects | GIN `to_tsvector('simple', title ‖ content_text)` |
| `ix_io_trgm` | information_objects | GIN `normalized_text gin_trgm_ops` |
| `ix_toc_title_trgm` | toc_nodes | GIN `title_normalized gin_trgm_ops` |
| `ix_page_fts` | pages | GIN `to_tsvector('simple', full_text)` |
| `ix_entity_ident_trgm` | entities | GIN `canonical_identifier gin_trgm_ops` |

- `signal_table_rows` runs `to_tsvector(row_data::text)` with **no index**. It scans rows of the version.
- Signals in `query/retrieval.py`:
  - `signal_fulltext` (tsquery, prefix match for words of 4+ characters);
  - `signal_identifier` (ILIKE pattern over content, title and normalized text);
  - `signal_entity` (canonical identifier, normalized);
  - `signal_table_rows`;
  - `signal_semantic` (Qdrant).
- Fusion: weighted RRF in `fuse()`, `k = 60`.

## 9. Model roles and precedence

- **Roles** (`providers/resolve.ROLES`):
  - reasoning → `default_llm`
  - vision → `default_vlm`
  - verifier → `verifier_llm` (inactive by default)
  - docling → `docling` (docling_serve)
  - embedding → `default_embedding` (fastembed)
- **Seed models:** the LLM and VLM roles are `openai_compatible` with Qwen3.5-9B.
- **Evidence RAG roles:** `visual_embedding` (provider `colqwen`, style `colqwen_pooling`) and `classifier` (≤ 9B, inactive until set), both owned by V.
- **Precedence:** a value saved in Admin (fields recorded in `params._admin_fields`), then `.env` (`EIDOS_{LLM|VLM|VERIFIER}_{API_STYLE,BASE_URL,MODEL,API_KEY}`, `EIDOS_DOCLING_URL`), then the seed.
- **API key:** Admin `app_secrets`, then `EIDOS_<ROLE>_API_KEY`, then `EIDOS_SECRET_<REF>`.

## 10. Qdrant

- **Server:** 1.20.2 (`GET /` on the running server). `docker-compose.yml` still uses `qdrant/qdrant:latest`, which is unpinned (see risks).
- **Client:** `qdrant-client>=1.15` in `pyproject.toml`; 1.20.0 is locked in `uv.lock`.
- Multivectors with the MAX_SIM comparator and prefetch are available on this server version.

## 11. Render and crop utilities

- **Render stage:**
  - Writes `versions/{vid}/pages/{n:05d}/render.png` and `thumb.png` (`storage.keys()`) and sets `pages.image_uri` / `thumb_uri`.
  - DPI by the page's long side: up to 900 pt → 150, up to 1800 pt → 110, else 72. Capped at 40 MP. Thumbnails are 360 px.
- **Crops:** `extract/vlm_stage.make_crop(pdf: PdfCache, page, bn, storage, dpi, max_px) -> (png_bytes, meta)` crops from the PDF.
  - Drawing views have **no stored crop**: `regions.crop_uri` is `None` for `drawing_extract` views.
- **Drawing type:** `vlm_stage.page_drawing_type(page)` reads it from the title-block classification.
- **API:**
  - `GET /api/pages/{id}/image?max_side=` falls back from thumbnail to render.png to rendering the PDF.
  - `GET /api/pages/{id}/crop?x0&y0&x1&y1&max_side&pad`.
  - `api/common.crop_url(page_id, bbox)` and `image_url(page_id)` build these URLs. `Candidate.image_url` uses them.

## 12. Discipline vocabulary drift

- **TOC taxonomy** (`config/seed/toc/toc.yaml`): process, piping, mechanical, instrumentation, electrical, `civil_structural`, hvac, safety, quality, general.
- **Drawing rules** (`config/seed/extract/drawing.yaml`): `drawing_type: civil_detail` gets `discipline: civil`. Both `civil` and `civil_structural` therefore occur.
- **P&ID and PFD** are labelled `process` (toc.yaml `doc_kind: pid`; drawing.yaml `drawing_type: pid`). No `piping` or `instrumentation` label is derived for them.
- `pages` has **no discipline column**. Discipline lives on objects, regions and TOC nodes.
- Package D's domain rules map `process` → piping + instrumentation and `civil` / `civil_structural` → civil at query time. The stored values are not rewritten.

## 13. Gaps

1. **Text ledger rows have no version column.** Version membership is derived through object / TOC node / entity joins. Rows whose target was deleted lose their version (validate counts them as "refs without target").
2. **Entity points have no single location.** The payload `page_id` / `bbox` is the first occurrence. `resolve` picks the first `depicts` occurrence, else the lowest object id.
3. **TOC entries:** the bbox is on the TOC listing page, not the document page. Candidates keep it in `extra.toc_entry` and set `bbox = None`.
4. **No crops are stored for drawing views.** Visual units and the UI crop on the fly from page images (`/api/pages/{id}/crop`).
5. **Table-row full-text search has no index.** It is slow on 10K+ page versions.
6. **Structural edges carry no edge evidence.** Their provenance is the foreign key itself.
7. **`graph.neighbors` reports a single `truncated` boolean.** `RetrievalService.get_graph_neighbors` turns it into a reason string: max_nodes reached, hub skip with degree, or max_results.

## 14. Risk register

| risk | effect | mitigation |
|---|---|---|
| Qdrant image unpinned (`latest`) | an upgrade changes multivector / quantization behaviour | pin `qdrant/qdrant:v1.20.2` in docker-compose (frozen-file change, integration step) |
| Stale text points after re-extraction | orphan points (`points_without_ref`) | index stage purge; `audit-retrieval` and `validate` report them with their cause |
| Visual ledger rows without a point (failed / skipped) | false orphans | only indexed / stale rows are compared; failed units are listed with `last_error` in coverage |
| Discipline drift (civil vs civil_structural, P&ID = process) | domain filters miss evidence | domains are only a soft boost unless strict; unclassified evidence is never hidden |
| Hub nodes (general notes, legends) | graph expansion floods context | hub skip, node cap, result cap, stated truncation reason |
| Candidate / AMBIGUOUS edges | inferred links presented as fact | candidates reached through them are `uncertain`; `connectivity` is always uncertain |
| Cross-version leakage in multi-document chats | wrong document cited | every SQL / Qdrant query is version-filtered, and resolved candidates are checked again |
| Missing bbox on some objects | wrong crop | never invented: `bbox = None`, `missing: ["bbox"]`, whole-page image URL |
