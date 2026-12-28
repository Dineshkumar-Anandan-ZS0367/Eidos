# Eidos — engineering document cognition engine

Eidos reads large engineering document packs (10,000+ pages) and organises them, starting from the pack's own
Table of Contents. It does not hand a whole PDF to an AI and ask for a summary.

1. **Stage 1, TOC backbone.** The printed TOC is read with Docling and parsed into a tree: pack → section →
   document → page range. Each entry is checked against the page it points to.
2. **Stage 2, page-wise extraction inside each TOC document.** Rules and Docling do most of the work. The
   remote VLM is only called for routed diagram regions. Every fact keeps its page, box and evidence.
3. **Query, coarse to fine.** A question is first routed to TOC documents, then searched inside their pages.
   It follows references, falls back to a whole-pack search when routing is unsure, and cites page and box.

4. **Graph, without losing information (Phase 2).** Every result is a typed node, and every relationship is
   a typed edge with evidence, method, tier (EXTRACTED / INFERRED / AMBIGUOUS) and status. One drawing sheet
   that holds several drawings is split into its views. Every word, Docling item and patch of ink is accounted
   for, and anything not read into a structured object is kept as searchable residual text and flagged.

Design and ownership: [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md); Phase 2 graph contracts:
[docs/PHASE2_CONTRACTS.md](docs/PHASE2_CONTRACTS.md).
Full requirements: [docs/engineering_document_intelligence_graph_rag_master_prompt.md](docs/engineering_document_intelligence_graph_rag_master_prompt.md).

## Run

With make (run `make` to list every command):

```bash
make up                                                   # postgres, qdrant, docling (waits until ready)
make setup                                                # first time: packages, tables, config
make register FILE=data/input/afcon_pack_p0001-0200.pdf   # remembers this document
make toc                                                  # Stage 1 (TOC)
make process                                              # all stages
make ui                                                   # http://localhost:8501
make ask Q="What is the minimum pipe wall thickness?"
make export                                               # manifests, nodes/edges, evidence, coverage, review queue
```

**Docling on another, faster GPU machine:** run `deploy/docling` there with `docker compose up -d`. Then set
`EIDOS_DOCLING_URL` and `EIDOS_DOCLING_API_KEY` in `.env` and run `make docling-check`. See
[deploy/docling/README.md](deploy/docling/README.md).

Upgrading a database created before Phase 2: run `make migrate` then `make seed-force`, which overwrites
Admin edits. Then re-process the document with every stage forced: `make retry`. Ids are now deterministic,
so later re-runs keep every link stable.

Or directly with the CLI:

```bash
cd Eidos
cp .env.example .env                       # infrastructure only; domain config lives in PostgreSQL
docker compose up -d postgres qdrant docling
uv sync
uv run eidos db-init                       # tables + search indexes
uv run eidos seed                          # providers, profile, rulesets, taxonomies, prompts → PostgreSQL

# register a pack (or a slice of one) and process it
uv run eidos register data/input/afcon_pack_p0001-0200.pdf          # prints VERSION_ID
uv run eidos stages                                                 # list stages in order
uv run eidos process VERSION_ID                                     # all stages
uv run eidos process VERSION_ID --stages register_pages,render,triage,toc,toc_assign   # Stage 1 only
uv run eidos process VERSION_ID --stages triage --pages 1-50 --force                   # retry a stage/pages
uv run eidos status VERSION_ID
uv run eidos ask "What is the minimum pipe wall thickness?" --version VERSION_ID

# explore the outcome
uv run streamlit run ui/app.py
```

A slice cut from the middle of a pack can be mapped back to pack page numbers. It reads the `Page X of N`
stamps automatically, or you can pass `--page-offset 1000`.

## Stages

| Order | Stage | What it does |
|---|---|---|
| 10–30 | register_pages, render, triage | Page manifest: pack stamp, printed page label, render, page family |
| 40–45 | toc, toc_assign | Printed TOC, then the section tree, `toc_entry` objects and page membership (`page_sections`) |
| 50 | docling_extract | Text, spec and table documents. Items that span pages, lists, captions, footnotes, table groups and picture classes; every Docling item is accounted for |
| 55 | drawing_extract | Drawings and datasheets. **Sheet segmentation** into views; links between views; ink and word accounting |
| 57 | toc_refine | Nested contents pages and heading-based subsections |
| 60 | vlm_diagrams | Remote VLM, run per schematic view and split into tiles when large. The only AI call in extraction |
| 70–75 | references, entities | Document references; entities with mentions, views they appear in, aliases, same-entity candidates and specification conflicts |
| 80 | toc_enrich | Summaries and key terms per TOC node |
| 85 | coverage | Word accounting on every page, `residual_text` objects, per-page coverage and review items |
| 90–95 | index, validate | Embeddings, then consistency, coverage and graph checks |

## The graph

- **Storage:**
  - Typed rows (pages, regions, objects, tables, entities…) are the nodes.
  - `graph_edges` holds every stored edge with its evidence.
  - The SQL view `graph_edges_all` adds the edges implied by foreign keys (page → section, region → page,
    cell → row, next page…), so they are never duplicated as stored rows.
- **Multi-drawing sheets:**
  - The sheet is split into `view` regions: plan, section, elevation, detail, schematic, SLD, key plan, legend,
    schedule, notes, panel.
  - Links between views: `HAS_VIEW`, `CHILD_VIEW_OF`, `IN_VIEW`, `APPLIES_TO`, `REFERENCES_NOTE`,
    `SECTION_CUT_IN`, `REFERENCES_VIEW` (also across sheets, through the TOC document number), `CONTINUES_TO`
    and `LOCATES`.
  - The VLM reads one view at a time, and its components link back with `CROPPED_FROM` and `IN_VIEW`.
- **Nothing silently dropped:**
  - `page_coverage` records, per page and stage, word coverage, Docling item coverage, ink coverage and gaps.
  - Text not read into a structured object becomes `residual_text`, which is searchable.
  - AMBIGUOUS edges and low coverage create `review_items`. The Quality tab is where a person confirms or
    rejects them.
- **Explore and export:**
  - The UI **Knowledge graph** tab is a click-to-expand canvas. Nothing is loaded up front: start from the TOC
    or a search hit, then double-click a node to load its links. Each relationship loads 12 at a time, with a
    "+N more" node for the rest. Click a node for its details and page crop, and a link for its evidence.
  - Questions follow allowed edge types up to two hops and mark uncertain links.
  - `make export` writes every output the target model requires as JSON or JSONL, plus an optional Neo4j Cypher file.

## BOQ Copilot: row-level BOQ agent (electrical)

A BOQ sheet approved with `--workflow boq_agent` is filled one row at a time. Every column is answered from cited
evidence:
- Qty, Scope of Supply and Remarks.
- Unit Rate, Rate in Words, Total Amount and Contingency, taken **only** from documents approved as commercial
  sources.

Each field gets one of the statuses FOUND / CALCULATED / NOT_FOUND (with an absence proof) / AMBIGUOUS /
CONFLICTING / NEEDS_REVIEW / NOT_APPLICABLE.

```bash
uv run eidos copilot-approve WB --workflow boq_agent && uv run eidos copilot-normalize WB
uv run eidos copilot-commercial-source VERSION_ID            # only for a priced source (rates come only from these)
uv run eidos copilot-run WB --wait
uv run eidos copilot-eval WB --key docs/Accuracy-Enrich/keys/electrical_key.csv --metrics boq --out report.md
uv run eidos copilot-boq-bench WB --key docs/Accuracy-Enrich/keys/electrical_key.csv   # offline optimisation round
```

Details: [docs/Accuracy-Enrich/Electrical/boq_agent.md](docs/Accuracy-Enrich/Electrical/boq_agent.md). Results:
[docs/Accuracy-Enrich/Electrical/eval_report.md](docs/Accuracy-Enrich/Electrical/eval_report.md). The critic and the
RAGAS judge use the `verifier_llm` provider (`EIDOS_VERIFIER_*`).

## Configuration (no code changes needed)

Configuration lives in PostgreSQL and is seeded from `config/seed/**/*.yaml`. It is versioned and can be
edited in the Streamlit **Admin** page. It covers:

- **Providers** (`model_providers`): the VLM/LLM endpoint and model (OpenAI-compatible), the Docling Serve URL,
  and the embedding model. Secrets are stored only as a `secret_ref`; the value comes from the environment
  variable `EIDOS_SECRET_<REF>`.
- **Processing profile** `generic`: DPI policy, thresholds, VLM limits, collections and concurrency.
- **Rulesets**: TOC detection, columns and sections, page triage, routing, title-block and tag patterns,
  reference patterns and query intents. They use a safe declarative matcher (`eidos.registry.rules`), with
  no code execution.
- **Taxonomies**: page families, document kinds, disciplines, object, entity and relationship types.
- **Prompts**: every AI prompt is a versioned database row. Editing one creates a new version; finished
  runs keep the version they used.

## Layout

```
src/eidos/
  db/            canonical schema (PostgreSQL = source of truth)
  registry/      DB config access + safe rule engine + seed loader
  pipeline/      stage contract, registry, runner (independently retryable stages, per-page isolation)
  ingest/        register, page manifest, render, triage
  docling/       Docling Serve HTTP adapter + DoclingDocument helpers
  toc/           Stage 1: printed/derived TOC → toc_nodes, verification, page assignment
  extract/       Stage 2: Docling reader, drawing/datasheet readers, sheet segmentation (segment/), VLM, entities
  index/         TOC enrichment, embeddings → Qdrant, validation
  graph/         graph_edges API, graph_edges_all view, bounded traversal, review items, coverage
  coverage/      word accounting + residual text + per-page coverage roll-up
  export/        manifests, nodes/edges JSONL, evidence ledger, Cypher
  query/         TOC-first retrieval + graph expansion + cited answers
  providers/     OpenAI-compatible VLM/LLM client
ui/              Streamlit explorer
config/seed/     YAML seeds for all DB-managed configuration
```

## Notes

- PyMuPDF (AGPL) is used for page parsing and rendering, as in the earlier galvion project. Check the licence
  before distributing the product commercially. `pypdfium2` + `pdfplumber` are permissive alternatives.
- Poppler hangs on the full Afcon pack (a malformed annotation on page 956). Eidos uses PyMuPDF and pikepdf
  and isolates failures per page.
