# Eidos - Build Plan (TOC-first)

Source of requirements: `docs/engineering_document_intelligence_graph_rag_master_prompt.md` (master prompt).
This plan organises it around the user's **TOC-first** approach:

1. **Stage 1 - TOC backbone.** Build an organised TOC with Docling (printed TOC pages -> tables -> entries ->
   page ranges -> tree: pack -> section -> document). Verify entries against the pages they point to.
   Fallback when there is no printed TOC: derive one from title blocks / page headers / page-count stamps.
2. **Stage 2 - page-wise extraction inside each TOC group.** The TOC entry tells us what each document is
   (P&ID, datasheet, spec, ITP ...), which selects the reader. Deterministic first (text/vector layer, Docling
   layout), remote VLM only for routed diagram regions.
3. **Query: coarse -> fine.** Route the question to TOC nodes (doc number / fuzzy title / semantic over
   enriched TOC summaries), take the top-k documents' pages, then search again inside that scope (PostgreSQL
   structured + full-text, Qdrant filtered by toc_node_id/page), follow references. Safety nets: several nodes
   not one; global fallback when routing confidence is low; cross-document "list all X" questions go straight
   to structured queries.

UI for now: **Streamlit** (no Next.js), with caching, to inspect backend outcomes.

---

## Architecture (now)

```
Streamlit UI (ui/)  ──reads──>  PostgreSQL (truth)  <──writes── Pipeline CLI (eidos process ...)
                                Qdrant (index)                    │  stages (independently retryable)
                                File storage (data/store)         ├── Docling Serve (HTTP, own container)
                                                                  └── Remote VLM/LLM (OpenAI-compatible, DB config)
```

Run: `docker compose up -d postgres qdrant docling` → `uv run eidos db-init` → `uv run eidos seed` →
`uv run eidos register data/input/afcon_pack_p0001-0200.pdf` → `uv run eidos process <version_id>` →
`uv run streamlit run ui/app.py`.

## Stages (names are a contract - see `src/eidos/pipeline/all_stages.py`)

| order | stage | owner module | what |
|---|---|---|---|
| 10 | register_pages | `eidos.ingest.stages` | page manifest: sizes, rotation, "Page X of N" stamp → pack_page_number; per-page isolation of broken pages |
| 20 | render | `eidos.ingest.stages` | page PNG (DPI policy from profile by page size) + thumbnail; `page_assets` |
| 30 | triage | `eidos.ingest.stages` | words+bboxes saved (words.json), text-layer quality, scan detection, image/vector stats, page_family via `page_triage` ruleset, boilerplate (repeated text across pages) |
| 40 | toc | `eidos.toc.stages` | detect TOC pages (ruleset `toc_detection`), Docling on those pages, parse table rows (merge wrapped rows), entries → toc_nodes, sections via `toc_sections` ruleset, doc_kind/discipline via `toc_doc_kind` ruleset; derived TOC fallback |
| 45 | toc_assign | `eidos.toc.stages` | page ranges → `pages.toc_node_id`; verify entry vs first page (doc number / title fuzzy match on page text) → verification_status |
| 50 | docling_extract | `eidos.extract.docling_stage` | per TOC document with text/spec/table families: Docling convert (slice), map items → regions + information_objects (+ evidence), tables → extracted_tables/rows/cells, clause numbering hierarchy |
| 55 | drawing_extract | `eidos.extract.drawing_stage` | drawings + datasheets from words.json: title block (ruleset), notes, legend, REF DWG table, revision table, datasheet key-value pairs, view labels; regions + objects |
| 60 | vlm_diagrams | `eidos.extract.vlm_stage` | routing ruleset picks diagram regions → crop → prompt from DB → schema-validated components/connections → objects, entity + relationship candidates |
| 70 | references | `eidos.extract.graph_stage` | identifiers in text (doc no., spec no., standards - patterns from ruleset) → document_references, resolved to toc_nodes |
| 75 | entities | `eidos.extract.graph_stage` | entity candidates (tags, equipment, doc numbers, standards) via ruleset patterns; relationships from structure (REFERENCES, PART_OF, HAS_SPECIFICATION...); conservative resolution |
| 80 | toc_enrich | `eidos.index.stages` | per TOC node: key_terms (top identifiers/tags/headings), stats, short summary (rules; optional LLM via DB prompt) |
| 90 | index | `eidos.index.stages` | embeddings (fastembed, provider `default_embedding`) → Qdrant `eidos_text` (+ `eidos_toc`), payload incl. toc_node_id; idempotent point ids; vector_index_references |
| 95 | validate | `eidos.index.stages` | coverage + consistency report → version.stage_status["validate"] |

Query layer: `eidos.query` (`ask()` = TOC route → scoped search → evidence; optional LLM answer with citations).

## Ownership (parallel build) - one owner per path

| agent | owns (create/edit only these) |
|---|---|
| foundation (lead) | `src/eidos/{settings,storage,geometry,cli}.py`, `src/eidos/db/*`, `src/eidos/pipeline/*`, `src/eidos/registry/*`, `src/eidos/providers/openai_compat.py`, `src/eidos/docling/{client,doc}.py`, `pyproject.toml`, `docker-compose.yml`, `config/seed/providers.yaml`, this file |
| ingest | `src/eidos/ingest/**`, `config/seed/ingest/**`, `tests/ingest/**` |
| toc | `src/eidos/toc/**`, `config/seed/toc/**`, `tests/toc/**` |
| extract-docling | `src/eidos/extract/docling_stage.py`, `src/eidos/extract/common.py`, `config/seed/extract/docling*.yaml`, `tests/extract_docling/**` |
| extract-drawing | `src/eidos/extract/{drawing_stage,vlm_stage,graph_stage}.py`, `src/eidos/extract/readers/**`, `config/seed/extract/{drawing,vlm,graph,taxonomy}*.yaml`, `config/seed/prompts/**`, `tests/extract_drawing/**` |
| index-query | `src/eidos/index/**`, `src/eidos/query/**`, `config/seed/index/**`, `config/seed/query/**`, `tests/index_query/**` |
| ui | `ui/**`, `src/eidos/ui_data/**`, `tests/ui/**` |

`src/eidos/extract/common.py` (owned by extract-docling) holds shared persistence helpers for regions /
information objects / evidence; extract-drawing may import it but not edit it (until it exists, write local
helpers inside your own module).

## Rules for every agent

1. **Do not run anything on the user's real documents** (`/home/.../Clients/Afcon/**`, `Eidos/data/input/**`).
   They are reference only - the user will run the app. Tests use **small synthetic PDFs generated in the
   test** (pymupdf: insert_text / draw_line / tables drawn with lines) and synthetic DoclingDocument JSON.
2. **Never call the remote VLM/LLM endpoint from tests** - mock `httpx` / the client.
3. Tests: `EIDOS_DATABASE_URL=postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test`, storage in a tmp
   dir, Qdrant collections prefixed `test_<agent>_`. Create your own documents; never delete other data.
   Postgres + Qdrant are already running (docker). Do not stop/recreate containers.
4. Do not edit files you do not own. If a foundation change is needed (schema column, dependency), make it
   work with what exists (e.g. JSONB `metadata`), and list the request in your final report.
5. **No domain logic, prompts, thresholds or vocabularies hardcoded in code.** Put them in seed YAML under
   your `config/seed/<area>/` (top-level keys: `providers`, `profiles`, `taxonomies`, `rulesets`, `prompts` -
   see `eidos.registry.load_seed`). Rules use the safe matcher in `eidos.registry.rules`.
6. Stages follow `eidos.pipeline.stages` contract: idempotent, per-page fault isolation (`ctx.page_job`),
   ExtractionRun for extractor output, bbox_normalized = top-left 0..1 (use `eidos.geometry`).
7. Run `uv run pytest tests/<yours> -q` and `uv run ruff check <your paths>` before finishing.
8. Final report: files created, how to run, test results, known gaps, requests to the lead.

## Reference observations from the Afcon tender pack (do not process - use to design rules)

- Full pack: 10,705 pages, 582 MB, **no PDF bookmarks**. Poppler hangs on it (malformed page 956
  annotations); qpdf/pikepdf open it. Every page has a red stamp `Page X of 10705` (pack page number).
- **Printed master TOC on pages 2–29**, each page headed "Click on the Document Title to go to that section of
  the document" / "Table of Contents", table columns: `Document Number | Rev. | Document Title | Page Number`.
  ~1,100+ entries. Document numbers wrap over 2–3 lines (`B224-020-81-41-` / `34213`, `B224-020-16-50-SP-` /
  `9902`), titles wrap too. Page Number = the pack page where that document starts (= PDF page index).
  Entries are mostly ascending by page but not strictly. Titles contain typos ("falme arrestor",
  "DISTRIBUTN", "DISPOSA") and "(Deleted) ..." entries. TOC rows are probably link annotations to target pages.
- Document number families seen: `B224-020-81-41-34213` (unit-area-discipline-serial), `B224-020-81-41-DS-8210`
  (datasheet), `B224-020-83-41-LL-...` (list), `B224-020-16-50-SP-9902` (job spec), `6-52-0014` (EIL standard
  spec), `6-81-0133` (ITP), `7-75-0097` (standard drawing), `3-78-0003` (format).
- Page families in a 50-page slice: drawing sheets A3/A1/A0 (P&ID, civil detail, GA, layout, plot plan) with
  vector text + title block bottom-right (drawing no., title, rev, client "HPCL RAJASTHAN REFINERY LTD", EIL
  logo, revision table, REF. DWG. NO. table top-right, NOTES column right); equipment **datasheets** (form grid,
  yellow-filled cells, "PROJECT / CLIENT / ITEM NO / SERVICE" headers); **standard spec** A4 pages that are
  **300-dpi scans with an existing OCR text layer** (body ok, logo text garbled, header "STANDARD SPECIFICATION
  No. 6-52-0014 Rev. 4", "Page X of 14"), numbered clauses (1.0, 2.1.3, a), b)), abbreviations list, CONTENTS
  page; digital A4 scope-of-work with tables; list-of-drawings tables; cover pages; Hindi+English bilingual
  titles. Repeated boilerplate: EIL ownership disclaimer text on drawings, logos, page stamps.
- An earlier system needed 813 s/page with 677 s OCR on a vector sheet - avoid OCR when the text layer is good.
- Example of the per-page detail the user expects (from an earlier system): drawingType, drawingNumber, title,
  revision, revisionPurpose, discipline, project, client, scale, summary, zones[{bbox,kind,label}],
  views[{bbox,name}], scopeNotes[{bbox,text}], findings[{tag,label,category,evidence,bbox,confidence}].
