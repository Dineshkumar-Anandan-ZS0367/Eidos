# Evidence RAG: build contracts (staging copy `Eidos-rag/`)

This is the shared contract for the four parallel work packages: **A** evidence and retrieval, **V** visual (ColQwen), **C** agent and chat, **D** domain, knowledge base and evaluation. The full plan is in `~/.claude/plans/piped-mapping-dijkstra-of-12553662-f21c-4e13-b0c3-b6b32feb7db1.md`.

## Ground rules (every agent)

- **Workspace.**
  - Work only in `~/Workspace/Intics/Invest/drawing-analysis/Eidos-rag/`.
  - Never read or modify `~/Workspace/Intics/Invest/drawing-analysis/Eidos/`; that is the user's live app, with a run in progress.
  - Never touch the `eidos` database, `Eidos/data/**` or `~/Workspace/Intics/Clients/**` (client documents).
- **Test isolation.**
  - Tests use synthetic PDFs and images only.
  - Your test database: `EIDOS_TEST_DATABASE_URL=postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_rag_<a|v|c|d>`.
  - Your Qdrant collections must be prefixed `test_rag_<a|v|c|d>_`. Only ever delete collections with your own prefix. Never touch `eidos_text`, `eidos_toc` or `eidos_visual` on the shared Qdrant (localhost:6333).
  - Your own test folder: `tests/rag_evidence` (A), `tests/rag_visual` (V), `tests/rag_agent` (C), `tests/rag_domain` (D), each with its own `conftest.py`. Copy fixture patterns from `tests/index_query/conftest.py`, `tests/extract_drawing/conftest.py` and `tests/export/graph_synth.py`.
- **Model calls.**
  - Tests never call real model endpoints. Use fakes and `httpx.MockTransport`.
  - Only V may make a few live smoke calls to the ColQwen endpoint, with synthetic text and images.
  - Never print secrets or API keys.
- **Frozen foundation files** (already done; do not edit; if you need a change, describe it in your final report):
  - `db/models.py`, `pipeline/stages.py`, `pipeline/runner.py`, `pipeline/all_stages.py`, `runs/service.py`
  - `cli.py`, `api/app.py`, `config/seed/profiles.yaml`, `pyproject.toml`, `uv.lock`
- **No dependency changes.** Do not run `uv add`, `npm install` or `npm run build`. `npx svelte-check --threshold error` is allowed (V and C).
- **Quality.** `uv run ruff check src tests` must be clean. Run your own tests plus the existing test folders you touch.
- **Reuse before writing new code:**
  - `query/retrieval.py`: signals, `fuse`, `graph_expand`, `hydrate`, `section_paths`, `_region_results`, `build_scope`
  - `graph/api.py`: `neighbors`, `upsert_coverage`
  - `index/qdrant_store.py`: `point_id`, `get_client`, `make_filter`
  - `index/indexer.py`: `TocIndex`
  - `extract/vlm_stage.py`: `make_crop`, `page_drawing_type`
  - `extract/readers/_persist.py`: `PdfCache`, `source_path`
  - `providers/openai_compat.py`: `_SEMAPHORES`, `image_part`, `ProviderError`, `ChatResult`
  - `query/answer.py`: `synthesize`, `evidence_block`, `_citation`, `validate_citations_llm`
  - `api/common.py`: `crop_url`
  - `audit.py`: `record`
  - `ids.py`: `stable_id`

## Foundation already in place

- **`vector_index_references` ledger columns:** `document_version_id`, `page_id`, `region_id`, `unit_kind` (`page_image|view_crop`; `None` for text rows), `attempts`, `last_error`, `config_hash`, `vector_count`, `vector_dim`, `source_asset_uri`, `updated_at`. `indexing_status` values: `indexed | failed | skipped | not_applicable | stale`.
- **`chat_sessions.engine`:** `toc` (default) or `evidence`.
- **New tables** `domain_assignments`, `kb_concepts`, `kb_sources` (see `db/models.py` for the columns).
- **Background stages:** `@stage(name, order, label, background=True)`.
  - Excluded from the default, `full` and `retry` runs; run by preset `evidence` (`runs/service.resolve_stages`, API `POST /api/documents/{vid}/runs {preset:"evidence"}`).
  - They never change `version.status`.
  - Their failed pages don't make the version `needs_review`.
  - A background stage returns `ok=True` and lists failures in `failed_pages`.
- **Stage modules auto-loaded if present:** `eidos.rag.visual_stage` (96 `visual_index`), `eidos.domain.stage` (97 `domain_classify`), `eidos.kb.stage` (98 `kb_build`).
- **CLI plug-ins:** each module defines `register(app: typer.Typer)`. Loaded: `eidos.rag.commands` (A), `eidos.rag.visual_commands` (V), `eidos.rag.eval_commands` (D), `eidos.domain.commands` (D), `eidos.kb.commands` (D).
- **Router plug-in:** `eidos.api.routers.evidence` (A) is included if present.
- **Profile defaults** in `config/seed/profiles.yaml` → `visual`, `evidence`, `rag`, `domain`, `kb`. Code must apply the **same defaults when a key is missing** (existing DB profile rows do not have them).

## Interfaces

### A: `eidos.rag.evidence`
```python
@dataclass(frozen=True)
class EvidenceRef: kind: str; id: uuid.UUID   # kind: object|row|entity|page|region|toc_node|table

@dataclass
class Candidate:
    ref: EvidenceRef
    document_id: str | None; document_version_id: str; doc_number: str | None; document_title: str | None
    page_id: str | None; page_number: int | None; pack_page_number: int | None; printed_label: str | None
    region_id: str | None; bbox: dict | None; coordinate_system: str = "norm_tl"
    section_path: list[str] = []; object_type: str | None = None; title: str | None = None; text: str = ""
    evidence_ref: str | None = None          # object_evidence id / asset uri
    origin: str = "direct"                   # direct | graph_expanded | visual | visual_grounded | vision_observation
    via: list[dict] = []                     # graph edge path [{edge_id, rel_type, tier, status, method}]
    channels: dict = {}                      # {channel: {"rank": int, "raw": float}}
    fused_score: float = 0.0
    status: str = "observed"                 # observed | normalized | inferred | needs_review
    uncertain: bool = False
    models: dict = {}                        # {text_model, visual_model}
    image_url: str | None = None             # /api/pages/{id}/image or /api/pages/{id}/crop?... (for UI + vision)
    def key(self) -> tuple[str, str]: ...    # (kind, id) for dedupe
def resolve(s, refs: list[EvidenceRef]) -> list[Candidate]
```

### A: `eidos.rag.retrieval_service`
All operations are read-only and bounded. `filters = {toc_node_ids, page_range: [a, b], unit_kinds, domains, object_types}`. Domains are only a soft boost unless `strict_domains=True`.
```python
class RetrievalService:
    def __init__(self, version_ids: list[str], *, options: dict | None = None): ...
    def search_text(self, query, filters=None, top_k=10, representation_types=None) -> list[Candidate]
    def search_exact_identifier(self, identifier, filters=None, top_k=10) -> list[Candidate]
    def search_visual(self, query, filters=None, top_k=10, text_page_ids=None) -> list[Candidate]  # via V; [] if no visual index
    def hybrid(self, query, filters=None, top_k=20, channels=("lexical","text","identifier","visual")) -> tuple[list[Candidate], dict]  # (fused, trace)
    def get_graph_neighbors(self, ref, relationship_types=None, depth=1, limits=None) -> dict  # {nodes:[Candidate], edges:[...], truncated: str|None}
    def get_object_evidence(self, ref) -> dict
    def get_page_or_crop(self, page_id, region_id=None, query=None) -> dict  # {page, image_url, crop_url, objects:[Candidate]}
    def get_section_pages(self, section_id, page_window=None) -> dict
    def get_coverage(self, scope=None) -> dict
```
A also provides `eidos.rag.coverage.get_coverage(version_id, scope=None) -> dict` (text, visual, crops, failed, skipped, stale counts and per-page lists; SQL only) and the router `eidos.api.routers.evidence`:
- `POST /api/evidence/search` (channels and traces, for debugging)
- `GET /api/versions/{vid}/evidence-coverage`

### V: `eidos.rag.visual_store`
```python
def visual_available(version_ids: list[str]) -> bool   # collection exists and >=1 indexed unit for these versions
def search_visual(query_text: str, *, version_ids: list[str], filters: dict | None = None, top_k: int = 10,
                  text_page_ids: list[str] | None = None) -> list[dict]
# hit = {point_id, unit_kind, page_id, region_id, document_version_id, page_number, score, rank, payload}
```
`eidos.providers.colqwen.ColQwenClient(provider)` has `embed_query(text) -> np.ndarray[n,320]`, `embed_image(png_bytes) -> np.ndarray[m,320]` and `pooled(vecs) -> np.ndarray[320]`.

**Admin roles:**
- `visual_embedding` (provider `colqwen`, style `colqwen_pooling`)
- `classifier` (provider `classifier_llm`, style `openai_chat`, `params.model_size_b <= 9`)

**Settings fields:** `visual_indexing` (`profile.visual.enabled`), `default_chat_engine` (`profile.query.default_engine`, `toc|evidence`), `visual_embedding_concurrency`, `classifier_concurrency`.

### C: agent and chat
- `eidos.rag.agent.answer_question(question, version_id=None, *, version_ids=None, instructions=None, options=None, on_step=None) -> dict`. It returns the same shape as `eidos.query.ask()`: `{answer, citations: [answer._citation-compatible dicts + evidence_kind, basis, channels, image_url], intent, latency_ms, answer_mode: "evidence_agent", plan: {...}}`.
- `on_step({n, tool, summary})` is called for each step and streamed to the chat as SSE `event: step`.
- `eidos.api.chat.answer(..., engine=None, on_step=None)` dispatches on the chat's engine. Any failure falls back to `ask()` and records `meta.engine_fallback`.
- `chats.py`:
  - `engine` on create, patch, message and regenerate bodies and in the `session_out` output;
  - `POST /api/chats/{id}/evidence-index` starts the `evidence` run for the chat's processed documents.

### D: domain classification and knowledge base
- `eidos.domain.lookup.effective_domains(s, version_ids, refs: list[EvidenceRef]) -> dict[(kind,id), list[{domain, status, method, inherited_from}]]`
- `eidos.kb.lookup.kb_lookup(term, version_ids, include_other_versions=False, limit=10) -> list[dict]`. Each entry includes `{concept, kind, definitions: [{text, source: {version, page_id, page_number, region_id, bbox, object_id}}], status, applicability, candidate_reference: bool}`.
- `eidos.rag.eval`: `eidos rag-eval --set eval.yaml --version VID --modes lexical,text,visual,graph,combined,agent`.
