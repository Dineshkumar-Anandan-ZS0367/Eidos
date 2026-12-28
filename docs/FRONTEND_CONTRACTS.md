# Eidos web frontend and Eidos API: contracts

> **CHANGE (2026-12-02, user):** "I don't want Open WebUI installed on my system; I just run my frontend alone."
> - **No Open WebUI.** No backend, no Docker image and no forked source code.
> - `Eidos/frontend` is a **standalone SvelteKit 2 + Svelte 5 + Tailwind 4 app** (adapter-static) whose only
>   backend is the **Eidos API**. It has an Open WebUI-*like* look: a left sidebar with "New chat", chat
>   history grouped by date, and an Eidos navigation section; a ChatGPT-style chat.
> - It is written from scratch. **Do not copy Open WebUI source code**; `~/.claude/skills/open-webui` is a visual
>   and UX reference only.
> - **Chat sessions and messages are stored by the Eidos API in PostgreSQL** (see "Chat sessions" below).
> - **Run:** `make web-dev` (Vite on :5173, calls the API on :8600), or `make web-build`, after which `make api`
>   serves the built app at http://localhost:8600/ together with the API (one process).
> - Sections below that mention Open WebUI (docker `webui` service, `/v1` connection, sidebar edits in the
>   fork) are **obsolete**. The `/v1` OpenAI-compatible endpoints may stay, but the app does not use them.


The user's decisions (2026-12-02):
- **Fork Open WebUI** as the Eidos frontend. Chat, history, login and uploads come from Open WebUI, and the
  Eidos screens are new pages.
- **Port the key screens now:** Chat, Upload, Processing and Graph. TOC Explorer, Page Workspace, Knowledge,
  Quality and Admin stay in Streamlit, linked from the new sidebar ("Classic screens").

## Runtime layout

| Piece | Where | Port |
|---|---|---|
| Eidos API (FastAPI): uploads, processing jobs, graph, page images, OpenAI-compatible chat | `src/eidos/api/` (`uv run eidos api` / `make api`) | 8600 |
| Open WebUI backend: stock image `ghcr.io/open-webui/open-webui:v0.13.5-slim`, unmodified | docker-compose service `webui` | 3000 → 8080 |
| Open WebUI frontend: **our fork**, `Eidos/frontend/` (v0.13.5 source), built to `frontend/build` and mounted into the container at `/app/build` | `make web-build` | (served by webui) |
| Streamlit (classic screens) | `make ui` | 8501 |
| PostgreSQL / Qdrant / Docling | as before | 5432 / 6333 / 5001 |

- **Chat:** Open WebUI calls the Eidos API as an "OpenAI API connection" (`http://host.docker.internal:8600/v1`).
  Each processed document is a model. Open WebUI stores the chat history.
- **Eidos pages:** the browser calls the Eidos API directly (`http://<host>:8600/api/...`), with CORS allowed for
  the frontend origins.

**Licence:** Open WebUI branding (name, logo) must stay unchanged; the licence allows this for 50 or fewer
users per 30 days. Our changes are additions: new routes, components, an API client and sidebar entries.

## Hard rules (every agent)

1. **No client documents.** Never read or process anything under `~/Workspace/Intics/Clients/**` or
   `Eidos/data/input/**`, and never call the remote VLM/LLM. Use synthetic PDFs and images, fakes, and
   `use_llm=False` in tests.
2. **Do not edit** the pipeline, stages, graph foundation, `db/models.py` or the seeds. Read and reuse them only.
   If you are blocked, report it.
3. **Configuration** comes from the environment (`EIDOS_API_*`) or the existing DB config. No hard-coded hosts:
   the frontend computes the API URL as described below.
4. **Tests are synthetic.** API tests use their own database: `EIDOS_TEST_DATABASE_URL=postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_api`.
   Before finishing, run `uv run pytest -q` (the whole suite) and `uv run ruff check src ui tests`.

## Eidos API v1 (`src/eidos/api`, FastAPI)

**Settings (env):**

| Variable | Default | Meaning |
|---|---|---|
| `EIDOS_API_PORT` | 8600 | port |
| `EIDOS_API_KEY` | unset | when set, required as `Authorization: Bearer <key>` on `/v1/*`, i.e. the chat endpoints used by Open WebUI |
| `EIDOS_API_CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173` | origins allowed for `/api/*` |
| `EIDOS_STREAMLIT_URL` | `http://localhost:8501` | where the classic screens live |
| `EIDOS_WEBUI_URL` | `http://localhost:3000` | used in chat links |

All ids are UUID strings. Errors look like `{"detail": "..."}` with 4xx/5xx status codes.

### Meta

- `GET /api/health` → `{ok, db: bool, qdrant: bool, docling: {url, ok}, version}`
- `GET /api/config` → `{streamlit_url, webui_url, stages: [{name, order, label}], presets: {full: [...stages], toc: [...], extract: [...]}, upload: {accept: [".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"], max_mb}}`

### Documents and upload

- `GET /api/documents` lists newest first:
  ```
  [{version_id, document_id, filename, title, pages, status, created_at,
    progress: {done_stages, total_stages, current_stage, failed_stages: [...], pct},
    job: {id, state} | null}]
  ```
- `POST /api/documents` (multipart):
  - fields: `files` (one or many; pdf / png / jpg / jpeg / tif / tiff); `combine_images` (bool, default false:
    several images become ONE document, one page each, in upload order); `title` (optional);
    `process` (`none` | `toc` | `full`, default `full`); `page_offset` (int, default 0).
  - Images are converted to PDF with PyMuPDF. A multi-page TIFF gives one page per frame.
  - The file is stored under the storage root, then `eidos.ingest.register_document`. A duplicate
    (same checksum) returns the existing version with `duplicate: true`.
  - Response: `{documents: [{version_id, filename, pages, duplicate}], jobs: [{id, version_id}]}`
- `GET /api/documents/{vid}` returns the detail used by the processing screen:
  ```
  {version_id, filename, title, pages, status, created_at,
   stages: [{name, order, label, state: pending|running|done|failed|stale, counts, seconds,
             pages_done, pages_failed, message}],
   coverage: {complete, partial, failed, words_total, residual_words} | null,
   review_open: int, graph: {stored_edges, structural_edges} | null, job: {...} | null}
  ```
  A stage is `running` when the version status equals that stage and a job is alive.
  `pages_done` / `pages_failed` come from `processing_jobs`.
- `POST /api/documents/{vid}/process` with body `{preset?: full|toc|extract|retry, stages?: [..], pages?: "1-50",
  force?: bool, workers?: int}` → `{job_id}`. A background run, through `eidos.ui_data.jobs.launch`, of
  `eidos process`. One running job per version (409 if busy). `retry` = all stages with `force`.
- `DELETE /api/documents/{vid}` → 204. Removes the version and its document rows (cascade). Files stay on disk.

### Jobs

- `GET /api/jobs?version_id=` and `GET /api/jobs/{id}` →
  `{id, version_id, label, state: running|done|failed|cancelled, started_at, finished_at, exit_code, command,
  log_tail: [last 200 lines]}`
- `POST /api/jobs/{id}/cancel` → `{ok}`

### Pages

- `GET /api/documents/{vid}/pages?offset=0&limit=60` →
  `[{page_id, page_number, printed_label, family, toc_title, thumb_url}]`
- `GET /api/pages/{page_id}` → `{page_id, version_id, page_number, printed_label, width, height, family,
  toc_path: [{id, title, doc_number}], regions: [{id, region_type, region_subtype, label, bbox, parent_id}]}`
  (bbox is normalised top-left: `{x0, y0, x1, y1}`)
- `GET /api/pages/{page_id}/image?max_side=1600` → PNG (the render, downscaled)
- `GET /api/pages/{page_id}/crop?x0=&y0=&x1=&y1=&max_side=700` → PNG

### Graph (wraps `eidos.ui_data.kg` and `graph_explorer`; never the whole graph)

- `GET /api/graph/{vid}/start` → `{nodes, edges, more}`: the TOC backbone (`kg.start_nodes`)
- `GET /api/graph/{vid}/search?q=` → `[{kind, id, label, detail, page_number}]`
- `POST /api/graph/{vid}/expand` with body `{node_id, kind, mode: "primary"|"group", rel_type?, dir?, limit=12,
  offset=0, families?: [..]}` → `{nodes, edges, more}`. `primary` = `kg.primary_groups` + `kg.expand`;
  `group` = one (rel_type, dir) page.
- `GET /api/graph/{vid}/node/{kind}/{id}` → the `kg.node_card` (fields, text, relations, page_id, bbox,
  image urls)
- `GET /api/graph/edge/{edge_id}` → `graph_explorer.edge_detail`, with evidence crop URLs
- `GET /api/graph/families` → `{family: [rel types]}`

Node: `{id, kind, group, name, full_name, detail, page_number, page_id, bbox}`.
Edge: `{id, source, target, rel_type, tier, status, confidence, origin, family}`.
More: `{rel_type, dir, remaining, offset, other_kind}`.

### Chat (OpenAI-compatible, for Open WebUI)

- `GET /v1/models` → `{object: "list", data: [{id: "eidos-<vid>", object: "model", owned_by: "eidos",
  name: "Eidos · <filename>"}]}`, one per version with status ready / needs_review, plus
  `{id: "eidos-all", name: "Eidos · all documents"}`.
- `POST /v1/chat/completions` with `{model, messages, stream}`:
  - The question is the last user message. Short follow-ups ("and its material?") get the previous user
    question as retrieval context.
  - Calls `eidos.query.ask(question, version_id, use_llm=<profile default>)`.
  - Reply: the answer in markdown, then a **Sources** list. Each source gives its section path, page (printed
    label), view label and a link to the page viewer (`/eidos/page?...`) and to the graph
    (`/eidos/graph?...`). Context reached through a candidate or ambiguous link is marked "unconfirmed".
  - `stream: true` sends SSE `chat.completion.chunk` events (the answer in pieces), then `data: [DONE]`.
    Otherwise it returns a normal `chat.completion` object.
  - Links are relative paths; Open WebUI renders them as in-app links.

## Frontend routes (fork: `frontend/src`)

All new code lives in:
- `src/routes/(app)/eidos/**`
- `src/lib/apis/eidos/**`
- `src/lib/components/eidos/**`

The only edit to existing Open WebUI files is the Eidos group in the sidebar
(`src/lib/components/layout/Sidebar.svelte`). Follow Open WebUI's Svelte 5 + Tailwind 4 conventions and its
dark/light theme classes.

| Route | Screen |
|---|---|
| `/eidos/documents` | **Upload + library.** Drag-and-drop zone (single or many PDFs/images; "combine images into one document"; process preset). Document list with status, progress bar and actions: Process (full / TOC only / retry), Processing, Graph, Chat (opens a new chat with model `eidos-<vid>`: `/?models=eidos-<vid>`), Delete |
| `/eidos/documents/[vid]` | **Processing.** Stage timeline with live state, counts, seconds and per-page done/failed; live log tail of the job (polls every 2 s while running); coverage and review summary; buttons for Process / TOC only / Retry / Cancel |
| `/eidos/graph?vid=&kind=&id=` | **Knowledge graph.** Click-to-expand Cytoscape canvas (port of `ui/views/graph.py` + `ui/kgcanvas/frontend/index.html`: groups, colours, shapes, tiers, "+N more" nodes, tidy links (port `kg.tidy_edges` to TS), new nodes placed around the expanded node). Right panel: node card (fields, page crop, relations with Show/More) or edge evidence. Search box, "Start from TOC". Query params preselect a node |
| `/eidos/page?vid=&page=&x0=&y0=&x1=&y1=&label=` | **Page viewer.** Page image with region boxes (views, title block, notes…), the highlighted bbox and prev/next page |
| `/eidos/classic` | **Classic screens.** Cards that open the Streamlit screens in a new tab: TOC Explorer `/toc`, Page Workspace `/workspace`, Knowledge `/knowledge`, Quality `/quality`, Admin `/admin`, from `config.streamlit_url` |

**API base URL in the browser:** use `localStorage['eidos.apiUrl']` if set, else
`${location.protocol}//${location.hostname}:8600`. The Eidos layout has a small settings popover to change it.


## Chat sessions (NEW, used by the standalone app)

**Tables** (added to db/models.py by the API agent):
- `chat_sessions`: id, title, scope_version_id (nullable = all documents), pinned, archived, created_at,
  updated_at.
- `chat_messages`: id, session_id (FK, cascade), role (user|assistant), content (markdown), sources (JSONB
  list), meta (JSONB: intent, latency_ms, uncertain, error, question_used), created_at.

**Endpoints:**
- `GET /api/chats?q=&archived=false` → `[{id, title, scope_version_id, scope_name, pinned, archived,
  created_at, updated_at, last_message_preview}]`, newest first
- `POST /api/chats` `{title?, scope_version_id?}` → session
- `GET /api/chats/{id}` → `{...session, messages: [{id, role, content, sources, meta, created_at}]}`
- `PATCH /api/chats/{id}` `{title?, pinned?, archived?, scope_version_id?}` → session
- `DELETE /api/chats/{id}` → 204
- `POST /api/chats/{id}/messages` `{content, scope_version_id?, use_llm?}`:
  - Stores the user message, answers with eidos.query.ask, using the same follow-up heuristic and sources
    formatting as the /v1 chat.
  - Stores the assistant message, then **streams SSE**:
    - `event: start` → `{user_message_id, assistant_message_id}`
    - `event: delta` → `{text}` (repeated)
    - `event: sources` → `{sources: [...]}`
    - `event: done` → `{message, title}` (`title` is set when it was auto-generated from the first question)
    - `event: error` → `{detail}`
  - With `?stream=false` it returns `{user_message, assistant_message, title}`.
- `POST /api/chats/{id}/messages/{mid}/regenerate` → the same stream, which replaces that assistant message
- **Source object:** `{n, title, doc_number, section_path: [..], page_number, printed_label, view_label,
  object_type, snippet, uncertain, page_link: {vid, page, x0, y0, x1, y1, label}, graph_link: {vid, kind, id},
  crop_url}`

**Static app:** when `frontend/build/index.html` exists, the API serves it at `/` with SPA fallback (unknown
non-`/api`, non-`/v1` paths → index.html).

## Standalone app routes

| Route | Screen |
|---|---|
| `/` | New chat (the composer, plus a document scope picker: all documents, or one document) |
| `/c/[id]` | A chat session: messages with markdown, streaming, Stop, Copy, Regenerate, source cards linking to `/eidos/page?…` and `/eidos/graph?…` |
| sidebar | New chat; search chats; history grouped Today / Yesterday / Previous 7 days / Older, with pin, rename and delete. Eidos nav: Documents, Knowledge graph, Classic screens; settings (API URL, theme) |
| `/eidos/documents`, `/eidos/documents/[vid]`, `/eidos/graph`, `/eidos/page`, `/eidos/classic` | as specified above |
