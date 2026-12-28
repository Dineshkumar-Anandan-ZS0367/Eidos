# Phase 2: graph engine contracts and agent ownership

Approved plan: `~/.claude/plans/piped-mapping-dijkstra-of-12553662-f21c-4e13-b0c3-b6b32feb7db1.md`.
Target model: `Clients/Afcon/Docling-Docs/document_digitalization_engine_prompt.md`. **Read the model only.**
Never process client files.

## Hard rules (every agent)

1. **No real documents.**
   - Never read, render, convert or send anything under `~/Workspace/Intics/Clients/**` or `Eidos/data/input/**`.
   - Never call the remote VLM/LLM (`demo.intics.ai`). Use fakes such as `tests/extract_drawing/drawing_vlm_fakes.py`.
   - Local Docling Serve (`localhost:5001`) may be used **only** with synthetic PDFs, and only in optional tests marked
     `@pytest.mark.docling_live` that skip when the service is down.
2. **Do not edit the foundation:** `src/eidos/db/models.py`, `src/eidos/db/session.py`, `src/eidos/ids.py`,
   `src/eidos/graph/**`, `config/seed/graph/edges.yaml`.
   - Extra per-row data goes into existing JSONB (`metadata`, `structured_content`, `attributes`).
   - If you are blocked without a schema change, stop and report the exact need.
3. **Every new relationship goes through `eidos.graph.add_edge`.** Never create ad-hoc link tables. New edge codes go in
   your own seed file under `taxonomies: edge_type:`, using the same attribute style as `edges.yaml`. Never redefine
   an existing code: the first definition wins.
4. **Ids are deterministic** (`eidos.ids`).
   - Region and object ids come from `extract.common.add_region` / `add_object` (natural key or `key=`).
   - For anything else use `stable_id(kind, *natural_key)`. Never `uuid4` for extracted data.
5. **Idempotent stages.**
   - A re-run first clears what the stage wrote. `clear_stage_outputs` / `readers._persist.delete_stage_outputs`
     already clear the stage's regions, objects, edges and open review items for those pages.
   - A stage that writes edges without objects calls `eidos.graph.clear_edges` and `clear_review_items` itself.
6. **Per-page fault isolation** through `ctx.page_job(page)`. One bad page never fails the stage.
7. **Behaviour lives in DB config,** in the YAML seeds you own: rulesets, taxonomies and prompts. Do not hardcode
   thresholds or patterns.
8. **Tests are synthetic only** and go in your own test directory.
   - Run with your own database: `EIDOS_TEST_DATABASE_URL=postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_<x>`.
   - Before finishing, run the **full** suite (`uv run pytest -q`) and `uv run ruff check src ui tests`.
   - If an unrelated suite fails only because another agent is mid-edit, re-run once and report it. Do not "fix"
     files you do not own.

## Foundation API (built by the lead)

| Piece | Where | Notes |
|---|---|---|
| `stable_id(kind, *parts)`, `bbox_key`, `text_key`, `IdScope` | `eidos/ids.py` | `uuid5`; digits preserved |
| `add_region(..., key=)`, `add_object(..., key=, observed_type=, status=, type_candidates=)` | `eidos/extract/common.py` | deterministic ids; `object_type` = normalised type |
| `add_edge(s, version_id, rel_type, src=(kind,id), tgt=(kind,id), stage, method, tier, confidence, status, qualifier, page_id, run_id, attributes, evidence=EdgeEvidence(...), review_summary)` | `eidos/graph/api.py` | Tiers EXTRACTED/INFERRED/AMBIGUOUS. INFERRED is snapped to 0.95/0.85/0.75/0.65/0.55. AMBIGUOUS is capped at 0.3 and creates a review item automatically. Duplicates collapse into `also_seen`. |
| `clear_edges`, `clear_review_items`, `prune_dangling_edges` | same | ownership is by `stage` |
| `add_review_item(s, version_id, issue_type, target_kind, target_id, summary, stage, page_id, severity, details)` | same | id = (issue_type, target); human-resolved items keep their state |
| `upsert_coverage(s, version_id, page_id, stage, state, expected_kinds, detected_counts, metrics, gaps, review_count)` | same | one row per (page, stage) |
| `neighbors(s, seeds=[(kind,id)], version_id, rel_types, depth, max_nodes, statuses, hub_max_degree)` | same | bounded BFS over `graph_edges_all`, with hub-skip |
| View `graph_edges_all` | `eidos/graph/sql.py` | stored edges plus FK-implied edges (see below) |

**Node kinds:** `document_version`, `toc_node`, `page`, `region`, `object`, `table`, `table_group`, `row`, `cell`,
`formula`, `entity`, `reference`, `run`, `coverage`, `review`.

**Structural edges that come from the view, so do not store them:**

| Edge | Comes from |
|---|---|
| `CHILD_SECTION_OF` | toc parent |
| `BELONGS_TO_SECTION` | `pages.toc_node_id` |
| `PAGE_OF_DOCUMENT` | page's version |
| `REGION_OF_PAGE` | region's page |
| `CHILD_REGION_OF` | `parent_region_id` |
| `ON_PAGE` | object's page |
| `IN_REGION` | object's region |
| `PART_OF_OBJECT` | `parent_object_id` |
| `IN_SECTION` | object's `toc_node_id` |
| `TABLE_OF_OBJECT` | table's object |
| `FRAGMENT_OF_TABLE` | `extracted_tables.table_group_id` |
| `ROW_OF_TABLE`, `CELL_OF_ROW` | table rows and cells |
| `FORMULA_OF_OBJECT` | formula's object |
| `MENTIONED_IN` / `DEPICTED_IN` | `object_entities.association_type` mentions / depicts |
| `relationships` rows | entity→entity |
| `SAME_ENTITY_AS` | `entity_resolution` |
| `REFERENCES_DOCUMENT` | resolved `document_references` |

**New tables:**
- `graph_edges` / `graph_edge_evidence`
- `page_sections`: page ↔ toc_node with role primary/ancestor/nested/derived
- `page_coverage`: unique per (page, stage); metrics `word_coverage`, `ink_coverage`, `docling_item_coverage`, residuals
- `table_groups`, plus `extracted_tables.table_group_id`, `fragment_index`, `repeated_header`
- `review_items`

**New columns:**
- `information_objects`: `observed_type`, `normalized_type`, `type_candidates`, `taxonomy_version`, `status`
- `pages.printed_label`

## Stage order (after Phase 2)

| Order | Stage | Owner |
|---|---|---|
| 10 / 20 / 30 | register_pages / render / triage (+ printed page labels) | C |
| 40 / 45 | toc / toc_assign (+ `page_sections`) | C |
| 50 | docling_extract (lossless: prov fragments, lists, captions, footnotes, table groups, picture classes, item accounting) | B |
| 55 | drawing_extract (sheet segmentation, views, bindings, ink/word accounting for drawing pages) | A |
| 57 | **toc_refine** (new: nested TOCs inside documents, heading-derived subsections) | C |
| 60 | vlm_diagrams (per view, tiled, figures from text pages, legend binding) | A |
| 70 / 75 | references / entities (mentions, `DEPICTED_IN`, aliases, `SAME_ENTITY_AS`, VLM rewire, specifications) | C |
| 80 | toc_enrich | unchanged |
| 85 | **coverage** (new: word accounting on every page, `residual_text` objects, page_coverage roll-up, review items) | B |
| 90 | index (residual_text objects get indexed too) | unchanged; B adjusts it only if needed |
| 95 | validate (new graph/coverage checks) | B |

## Cross-agent contracts

- **B → A (figures on text pages).**
  - The Docling stage writes `Region(region_type="figure", route="vlm_candidate")` for pictures whose Docling picture
    class is in the `diagram_picture_classes` list in `docling.yaml`.
  - It stores `metadata.picture_class` and `metadata.picture_confidence`.
  - The figure object is `object_type="figure"`, with `structured_content.picture_class`.
  - A's `vlm_diagrams` also selects these regions.
- **B → C (headings).**
  - Heading objects carry `structured_content.level` (from Docling `do_pdf_heading_hierarchy`) and
    `structured_content.section_path`, as in Phase 1.
  - C's `toc_refine` builds provisional subsection `toc_nodes` (source `headings`) and links each heading with
    `HEADING_OF_SECTION`.
- **A → C (views and components).**
  - View regions have `region_type="view"`, `region_subtype` (plan/section/elevation/detail/schematic/sld/
    wiring/typical/isometric/key_plan/inset/legend/schedule/notes/panel) and `label`.
  - The parent of a view region is the drawing area.
  - Each view also has an object `drawing_view` with `structured_content.view_id`, `scale` and `label`.
  - Every finding, tag or VLM component inside a view has an `IN_VIEW` edge (object → view region).
  - C turns entity mentions in those objects into `DEPICTED_IN` (entity → view region).
- **A/B → coverage (B).**
  - A writes `upsert_coverage(stage="drawing_extract", metrics={"ink_coverage", "residual_ink_share",
    "word_coverage"})` per drawing page.
  - B's `coverage` stage rolls all stages up into `stage="coverage"`.
- **Everyone → D.** D reads only tables, views and the foundation API, and tests with rows it inserts itself.

## Ownership

| Agent | Owns (write) |
|---|---|
| **A: sheets** | `src/eidos/extract/segment/**` (new), `src/eidos/extract/readers/**`, `extract/drawing_stage.py`, `extract/vlm_stage.py`, `config/seed/extract/{drawing,vlm}.yaml`, `config/seed/prompts/diagram.yaml`, `tests/extract_drawing/**` except `test_graph_stages.py`, plus the opencv dependency in `pyproject.toml` |
| **B: lossless** | `src/eidos/docling/**`, `extract/docling_stage.py`, `extract/common.py` (extend only; keep signatures and deterministic ids), `src/eidos/coverage/**` (new), `src/eidos/index/validate.py`, `src/eidos/index/indexer.py` (only if residual objects need it), `config/seed/extract/docling.yaml`, `config/seed/profiles.yaml`, `tests/extract_docling/**`, `tests/coverage/**` (new) |
| **C: structure + semantics** | `src/eidos/toc/**`, `src/eidos/ingest/**`, `extract/graph_stage.py`, `config/seed/toc/**`, `config/seed/ingest/**`, `config/seed/extract/graph.yaml`, `config/seed/extract/taxonomy.yaml`, `tests/toc/**`, `tests/ingest/**`, `tests/extract_drawing/test_graph_stages.py`, `tests/semantics/**` (new) |
| **D: access** | `src/eidos/export/**` (new), `src/eidos/query/**`, `src/eidos/ui_data/**`, `ui/**`, `src/eidos/cli.py` (add `export` only), `Makefile` (add `export` only), `config/seed/query/**`, `config/seed/index/**`, `tests/index_query/**`, `tests/ui/**`, `tests/export/**` (new) |
| **Lead** | foundation, `pipeline/**` (all_stages already imports `eidos.toc.refine` (C) and `eidos.coverage.stage` (B); a module that does not exist yet is skipped), docs, integration, synthetic end-to-end |
