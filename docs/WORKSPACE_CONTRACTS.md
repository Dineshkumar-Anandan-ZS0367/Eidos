# Eidos workspace (ChatGPT-style): contracts, round 3

This document builds on `docs/FRONTEND_CONTRACTS.md`, which describes the standalone app and the Eidos API
(the app's only backend). Everything here is **additional**.

## What the user asked (2026-12-02)

1. **ChatGPT-style workspace.**
   - Projects: create a project, upload files into it, and chat inside it.
   - New chats: upload a PDF or image *inside the chat* (the "+" button), which processes it.
   - The complete ChatGPT interface look and flow.
2. **Admin screen for the AI models.** Settings for each role: reasoning (chat answers), vision extraction
   (diagrams), cross-model confirmation (a second model verifies), and the Docling URL. Each role accepts an
   **OpenAI chat-completions** endpoint or an **Anthropic Messages** endpoint. Everything can also be set in `.env`.
3. **Runs.**
   - Uploading and triggering extraction **freezes** the document version and **processes it in the background**.
   - Runs can be **paused, resumed and killed**, reliably.
   - All of this is stored in the data model.
4. **Graph after Docling processing.**
   - A graph of the whole document with meta information.
   - Clicking a **page** shows *everything* Docling and the AI models found on it, as classified child nodes with
     their relationships, following the user's `meta-graph.png` and `classification-graph.png` (described below).
   - "More classified, not simple." The right-hand panel shows **every piece of information linked to the
     selected node**.

**Reference images**, described here so agents don't need to open client folders:

- `classification-graph.png`: ENQUIRY DOCUMENT → Cover page, Table of Contents, and numbered sections
  (1. Tender Information, 2. Engineering Requirements, 3. Technical Drawings, 4. Commercial Requirements).
  - Under each section: subsections (2.1, 2.2, …) and a nested table of contents.
  - Below those: subsubsections, then **Page 31 / Page 32 …**.
  - Each page then holds: heading, equipment specification table, notes and warnings, equipment diagram,
    legend, piping diagram, material table.
  - Drawings (P&ID Drawing 001) → diagram region → component observations, connection candidates, legend
    entries, diagram notes.
- `meta-graph.png`: PDF Document → Page → four category nodes:
  - **Text Objects** → Header, Paragraph, Section Heading, Note / Instruction, Numbered or Lettered List,
    Text Label, Footer / Page Number.
  - **Table Objects** → Table Title, Column Header, Table Row (→ Table Cell), Revision Table.
  - **Drawing Objects** → Drawing Region (→ Symbol / Equipment Symbol, Equipment Tag, Line / Pipe,
    Connection / Junction, Legend / Symbol Key, Dimension / Level Annotation, Drawing Grid,
    Callout / Reference Marker).
  - **Document Metadata Objects** → Title Block (→ Project / Client Fields, Drawing Number / Revision
    Fields, Prepared / Checked / Approved Fields) and Reference to Another Drawing.

## Hard rules (every agent)

- Synthetic data only. Never read or process `~/Workspace/Intics/Clients/**` or `Eidos/data/input/**`, and
  never call real remote models. Tests use fakes, mocked HTTP transports (httpx MockTransport) and monkeypatches.
- Each agent tests against its own database: `EIDOS_TEST_DATABASE_URL=postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_<r|p|g>`.
  Finish with the full `uv run pytest -q` and `uv run ruff check src ui tests` green.
- **Frontend agents:**
  - Only the shell agent (F1) may run `npm run build`. The graph agent (F2) verifies with `npx svelte-check` only.
  - Nobody runs `npm install`. `cytoscape-dagre` and `@types/cytoscape-dagre` are already installed. If you need
    another package, stop and report it.
  - Write all new code from scratch; ChatGPT is a UX reference only.
- **The data model is done by the lead** (in `db/models.py`; `eidos db-migrate` creates it). Use it as is and don't
  edit `models.py`. If you need a field, use the existing JSONB fields or report it.

## Data model (already in `db/models.py`)

- `projects`: name, description, instructions, color, icon, archived.
- `project_documents`: project ↔ document_version, with `source` = upload | chat | link.
- `chat_sessions.project_id`: nullable.
- `chat_attachments`: session_id, message_id, document_version_id, filename.
- `pipeline_runs`:
  - document_version_id, project_id, preset, stages, pages, force, workers;
  - `state` (queued | running | pausing | paused | killing | killed | completed | failed);
  - `control_request` (pause | kill), current_stage, completed_stages;
  - `progress` {stages: {name: {done, failed, total, state}}, pct};
  - pid, job_id, attempt, config_snapshot, error;
  - created_at, started_at, paused_at, finished_at, heartbeat_at.
- `run_events`: run_id, event, stage, detail, at.
- `document_versions.frozen_at` and `.frozen_run_id`.
- `app_secrets`: name → Fernet-encrypted API keys entered in Admin.

## Agent R: background runs with pause, resume and kill (backend)

**Owns:** `src/eidos/runs/**` (new), `src/eidos/pipeline/stages.py` (only the run hooks), `src/eidos/pipeline/runner.py`,
`src/eidos/api/routers/runs.py` (new), `src/eidos/api/routers/documents.py` (only the process endpoint, which
becomes "create run", and the delete guard), `src/eidos/registry/__init__.py` (only the snapshot hook),
`src/eidos/cli.py` (`run-worker` command), `tests/runs/**`.

**Worker.** `eidos run-worker RUN_ID` is started detached through `eidos.ui_data.jobs.launch`, with env
`EIDOS_RUN_ID`. It:
- runs the run's remaining stages, in order (stages in `completed_stages` are skipped);
- sends a heartbeat every few seconds;
- updates current_stage, progress and events;
- ends in completed, failed, paused or killed.

**Checkpoints.** StageContext gains `run_id` and `checkpoint()`:
- `checkpoint()` reads `control_request`, cached for at most about 1 second, and raises
  `RunInterrupt(BaseException)` when pause or kill was requested. It derives from BaseException, not Exception,
  so the stages' `except Exception` blocks cannot swallow it, and futures re-raise it.
- `page_job()` calls `checkpoint()` before each page. The runner calls it before each stage.
- When the runner catches RunInterrupt: on pause → state paused (the interrupted stage stays not completed; pages
  finished inside it stay done); on kill → state killed.

**Kill.** Request kill, mark state killing, send SIGTERM to the worker's process group, then SIGKILL after a
grace period. Then mark killed, and mark the run's leftover `processing_jobs` running → failed with
`{"error": "killed"}`.

**Resume.**
- Allowed from paused, killed or failed.
- Starts a new worker (attempt + 1) without force, so already-done pages are skipped by the stages: render,
  docling_extract and vlm already skip done pages.
- Stages that are not page-incremental simply re-run from the start of the interrupted stage.

**Freeze.** When a run is created:
- set `version.frozen_at` / `frozen_run_id` (the first freeze is kept);
- make the stored source file read-only (chmod 0444);
- capture `config_snapshot`: providers (no secrets, with `has_key` instead), the processing profile, and
  prompt template ids and versions.

`registry.get_provider` / `get_profile` return the snapshot values when `EIDOS_RUN_ID` is set, i.e. in the
worker. So Admin edits only affect new runs.

**Guards.**
- One active run per version (409).
- A version cannot be deleted while a run is active (409).
- A heartbeat older than 90 s with a dead pid → the run is marked failed ("worker lost") on read.

**API:**
- `POST /api/documents/{vid}/runs` with `{preset: full|toc|extract|retry, stages?, pages?, force?, workers?}`
  → Run (201). The old `POST /api/documents/{vid}/process` stays and creates a run, returning `{job_id, run_id}`.
- `GET /api/runs?state=&version_id=&project_id=&active=true` → [Run], newest first.
- `GET /api/runs/{id}` → Run plus `events` (the last 200) and `log_tail` (the last 200 lines of the current
  worker's log).
- `POST /api/runs/{id}/pause` | `/resume` | `/kill` → Run (409 when the transition is not allowed).
- **Run object:**
  ```
  {id, version_id, filename, project_id, preset, stages, state, control_request, current_stage,
   completed_stages, progress: {pct, stages: {name: {label, state, done, failed, total}}}, attempt,
   created_at, started_at, paused_at, finished_at, error,
   can: {pause, resume, kill}, frozen_at}
  ```
- `GET /api/documents` and `GET /api/documents/{vid}` gain `run` (the latest run, as above) and `frozen_at`.

**As built (Agent R, 2026-12-02):**
- Package `eidos.runs`: `service` (create_run / pause / resume / kill / refresh_stale / get_run / list_runs /
  latest_runs / live_run; errors `RunNotFound` 404, `RunConflict` 409, `RunInvalid` 422), `worker`, `tracker`
  (heartbeat, progress, events; used by the runner), `snapshot`, `proc` (process-group helpers).
  `create_run(version_id, *, preset, stages, pages, force, workers, project_id)` returns the Run object.
- **States:** queued → running | paused (pause while queued) | killing | failed; running → pausing | killing |
  completed | failed; pausing → paused | killing | completed | failed; paused → queued (resume) | killing;
  killing → killed | completed | failed; killed / failed → queued (resume); completed is final.
  `can`: pause = queued|running, resume = paused|killed|failed, kill = queued|running|pausing|paused|killing.
  "Open" (one per version, `active=true`) = queued, running, pausing, paused, killing; the delete guard
  uses the live states (paused excluded: no process).
- Worker command: `eidos run-worker RUN_ID --attempt N`. It sets `EIDOS_RUN_ID` itself (jobs.launch has no env
  parameter). Every worker write is guarded by `attempt`, so a stale worker can never touch a resumed run.
  SIGTERM sets a flag that the next checkpoint turns into a kill. `EIDOS_RUN_EXTRA_STAGES` (comma-separated
  modules) is imported by the worker (tests register a synthetic stage this way).
- page_job records `input_reference.run_id`; a RunInterrupt inside a page marks its job failed ("interrupted").
- Lost worker: its job recorded an exit code (immediately), or heartbeat older than `EIDOS_RUN_STALE_S` (90) with
  a dead process group → failed {"error": "worker lost" | "worker exited"} (killing → killed); running jobs
  are cleaned up. Tunables: `EIDOS_RUN_HEARTBEAT_S` (5), `EIDOS_RUN_KILL_GRACE_S` (10),
  `EIDOS_RUN_CHECKPOINT_TTL_S` (1).
- Snapshot: `{providers: {key: columns + has_key + extra}, profiles: {key: settings}, prompts: {templates:
  {key: {template_id, version}}, assignments}}`; inside a worker `get_provider` / `get_profile` / `get_prompt`
  read it (keys missing from the snapshot fall back to the live config). Secrets are never stored.
- Upload (`POST /api/documents`) now creates runs too; its `jobs[]` entries gain `run_id`. Run objects also carry
  `pages, force, workers, job_id, heartbeat_at`.
- Limits: stages that do not use page_job (register_pages, render, triage, toc …) only stop at stage
  boundaries (or by SIGKILL); a resume of a forced run is not forced, so pages done before the run are kept.

## Agent P: projects, chat attachments, Admin models, adapters, cross-model confirmation (backend)

**Owns:** `src/eidos/api/routers/projects.py`, `routers/admin.py` (both new); `routers/chats.py` and
`src/eidos/api/chat.py` (extend); `src/eidos/providers/**` (the Anthropic Messages adapter and a client factory);
`src/eidos/secrets.py` (new; Fernet); `src/eidos/query/**` (only multi-version scope and project instructions);
`src/eidos/extract/vlm_stage.py` (only the confirmation hook); `config/seed/prompts/confirm.yaml` (new);
`tests/workspace/**`.

**Projects:**
- `GET /api/projects` → `[{id, name, description, color, icon, files_count, chats_count, updated_at}]`
- `POST /api/projects` `{name, description?, instructions?, color?, icon?}` → project
- `GET /api/projects/{id}` → project + `files` + `chats` (sorted newest first)
- `PATCH /api/projects/{id}`; `DELETE /api/projects/{id}` → 204. This deletes the project and its chats; the
  documents themselves are kept.
- `GET /api/projects/{id}/files` → `[{version_id, filename, pages, status, frozen_at, run, added_at, source}]`
- `POST /api/projects/{id}/files` takes the same multipart fields as `POST /api/documents`
  (`files[]`, `combine_images`, `title`, `process`, default full). It registers the files, links them to the
  project, and starts a run (through Agent R's run service, `eidos.runs.service.create_run`; until that exists,
  `POST /api/documents/{vid}/runs` semantics). Response: `{files: [...], runs: [...]}`.
- `DELETE /api/projects/{id}/files/{vid}` only unlinks.

**Chats** (extending FRONTEND_CONTRACTS):
- `POST /api/chats` accepts `project_id`. `GET /api/chats?project_id=…` lists that project's chats;
  `GET /api/chats?project_id=none` lists chats that are not in a project.
- The session object gains `project_id`, `project_name` and `attachments`:
  `[{id, version_id, filename, pages, status, run: {id, state, pct}}]`.
- `POST /api/chats/{id}/attachments` (multipart `files[]`, `combine_images`) registers the files, attaches them,
  links them to the chat's project if there is one, and starts runs → `{attachments, runs}`.
  `DELETE /api/chats/{id}/attachments/{aid}` removes an attachment.
- **Answer scope:**
  1. an explicit `scope_version_id`;
  2. otherwise the union of the chat's attachments and its project's documents that are processed
     (status ready or needs_review);
  3. otherwise all documents.
  `eidos.query.ask` gains `version_ids: list | None` to filter retrieval to several versions.
- **Pending files:** while files in scope are still processing, the answer says so ("2 files still processing:
  …") and uses only the ready ones. The `start` SSE event carries `pending_files`.
- **Project instructions** are added to the LLM answer prompt (a new prompt version, not an edit in place).

**Admin models** (roles map to provider keys): reasoning → `default_llm`, vision → `default_vlm`,
verifier → `verifier_llm` (new row), docling → `docling`, embedding → `default_embedding` (read-only).
- `GET /api/admin/models` → one entry per role:
  ```
  [{role, provider_key, api_style: openai_chat|anthropic_messages|docling_serve|fastembed,
    base_url, model, has_api_key, api_key_source: admin|env|none, params: {temperature, max_tokens,
    extra_body}, timeout_s, max_concurrency, enabled, supports_vision,
    sources: {field: admin|env|seed}}]
  ```
- `PUT /api/admin/models/{role}` takes the fields above plus a write-only `api_key` (or `clear_api_key: true`).
  The key is stored encrypted in `app_secrets` and referenced from the provider.
- `POST /api/admin/models/{role}/test` → `{ok, latency_ms, detail, model_reply?}`. It sends a tiny prompt (for
  docling: health, version and capabilities); for vision, a tiny generated PNG.
- `GET /api/admin/settings` / `PUT /api/admin/settings`:
  ```
  {vision_extraction: bool, cross_model_confirmation: {extraction: bool, chat: bool}, chat_use_llm: bool,
   workers: int, docling_concurrency: int}
  ```
  These are stored in the `generic` processing profile, with a `config_audit` row.
- **Precedence:** a value saved in Admin > `.env` > seed. The `.env` names are:
  - `EIDOS_LLM_API_STYLE`, `EIDOS_LLM_BASE_URL`, `EIDOS_LLM_MODEL`, `EIDOS_LLM_API_KEY`
  - `EIDOS_VLM_API_STYLE`, `EIDOS_VLM_BASE_URL`, `EIDOS_VLM_MODEL`, `EIDOS_VLM_API_KEY`
  - `EIDOS_VERIFIER_API_STYLE`, `EIDOS_VERIFIER_BASE_URL`, `EIDOS_VERIFIER_MODEL`, `EIDOS_VERIFIER_API_KEY`
  - `EIDOS_DOCLING_URL`, `EIDOS_DOCLING_API_KEY`

  One resolver serves both (`registry.get_provider` returns the effective row), and the Docling client uses it
  too. Add the new keys, commented out, to `.env.example`.
- **Adapters:** `providers.get_chat_client(provider)` returns either the OpenAI-compatible client or the new
  `AnthropicMessagesClient`. The Anthropic client:
  - sends `POST {base}/v1/messages` with headers `x-api-key` and `anthropic-version: 2023-06-01`;
  - passes the system message separately;
  - converts image parts to base64 `image` blocks;
  - handles json_schema by instruction plus JSON parsing;
  - returns the same `ChatResult` as the OpenAI-compatible client.

  Every existing call site goes through the factory.
- **Cross-model confirmation:**
  - **Chat:** when enabled, the verifier model judges the answer against the sources →
    `meta.verification {verdict: supported|partial|unsupported|skipped, notes, model}`, sent as the SSE event
    `verification` before `done`.
  - **Extraction:** in `vlm_diagrams`, the verifier checks the extracted components and connections using the
    same crop (prompt `cross_model_confirmation`). Items it confirms add `attributes.confirmed_by` and set edges
    confirmed or candidate. Items it rejects become AMBIGUOUS edges with a review item. Items it can't judge are
    left unchanged. Counts go into the stage result.

## Agent G: classified graph API (backend)

**Owns:** `src/eidos/api/routers/graph_classified.py` (new), `src/eidos/ui_data/classified.py` (new),
`config/seed/graph/classified.yaml` (new; the category mapping as a ruleset or taxonomy), `tests/graph_classified/**`.

- `GET /api/graph/{vid}/outline` returns the document node, with:
  - meta: pages, documents, coverage states, objects by category, entities, open reviews, latest run;
  - its TOC children (pack → sections → documents → subsections), each with `{id, label, doc_number, span,
    pages_count, objects_count, coverage, has_children}`.

  `?node_id=` returns the children of one TOC node; this is how the frontend loads deeper levels lazily.
- `GET /api/graph/{vid}/toc/{node_id}/pages?offset=0&limit=50` →
  `[{page_id, page_number, printed_label, family, counts_by_category, coverage_state, review_open}]`
- `GET /api/graph/page/{page_id}/tree` is the **classified page tree**, following `meta-graph.png`:
  - `page`, with these category nodes: **Text objects**, **Table objects**, **Drawing objects**,
    **Document metadata objects**, **Engineering entities**, **Residual & coverage**.
  - Then typed groups (Header, Paragraph, Section heading, Note / Instruction, List, Text label, Footer / page
    number, Table title, Column header, Table row → cells, Revision table, Drawing region / View → symbols,
    tags, lines, connections, legend, dimension, grid, callouts, Title block → field groups, Reference to
    another drawing…).
  - Then the actual items.
  - Every node is `{id, kind: category|group|object|region|table|row|cell|entity|coverage|review, ref: {kind, id}
    | null, label, subtype, count, provenance: {method: docling|rules|vlm|verified|human|derived, model?,
    stage?, run_id?, confidence?}, bbox, page_id, children: [...]}`.
  - Large groups are capped (`?limit_per_group=50`) with a `more` count.
  - The response also lists `links`: the edges among tree items (IN_VIEW, APPLIES_TO, REFERENCES_VIEW,
    CAPTION_OF, CONTINUES_ON, DEPICTED_IN …) and edges to outside nodes (other pages, documents, views),
    each `{source, target, rel_type, tier, status, outside_target: {kind, id, label, page_number} | null}`.
  - The category mapping (object_type / region_type → category / group) lives in the seed so it can be
    configured.
- `GET /api/graph/node/{kind}/{id}/info` is **everything linked to one node**, for the right-hand panel:
  - header: label, type, observed vs normalised type, status, confidence, provenance (method, model, stage,
    run, prompt version), page, printed label, bbox, `crop_url`;
  - text and structured content;
  - `ancestors`: pack → section → document → page → region chain;
  - `children`: grouped;
  - `relationships`: grouped by rel_type and direction, each with tier, status, evidence count and target
    label;
  - `evidence`: with crops;
  - `entities`;
  - `table`: if the node is a table or row, its header and rows;
  - `coverage`, and open `review` items.
- **Tests:** a synthetic page with text, table, drawing and title-block objects, regions and edges (reuse
  `tests/export/graph_synth.py` patterns). Assert the category placement, provenance, links and outside
  links, and that the info is complete.

## Agent F1: ChatGPT-style shell, projects, chat attachments, runs, Admin (frontend)

**Owns** everything in `frontend/src` except `src/lib/components/eidos/graph/**`,
`src/routes/eidos/graph/**`, `src/routes/eidos/page/**` and `src/lib/api/graph.ts` (those belong to F2).

**Layout (ChatGPT):**
- **Left sidebar:**
  - logo; **New chat**; **Search chats** (⌘K dialog); **Library** (all files);
  - **Projects** section: "New project" and the project list. Each project expands to its chats and has a
    hover menu with rename and delete.
  - **Chats** section: chats that aren't in a project, grouped by date; menu with pin, rename, move to
    project, delete;
  - bottom: **Activity** (runs, with a live badge for active runs), **Knowledge graph**, **Admin**, settings
    (theme, API URL).
- **Main header:** chat title and project breadcrumb; a model badge ("Reasoning: <model>", from Admin); scope
  chips.
- **Empty state:** a centred "What can I help you find in your documents?", the composer, and suggestion chips.
- **Composer:**
  - auto-growing textarea;
  - a **"+" menu** with "Upload files (PDF, images)" (multiple) and "Add from library";
  - drag and drop onto the chat;
  - attachment chips: file icon, name, pages, and a run state ring (queued, running %, paused, done, failed)
    with a click-through to the run;
  - Send / Stop.
- **Messages:**
  - user messages as right-aligned bubbles, with their attachment cards above the bubble;
  - assistant messages as plain markdown;
  - a **verification badge** (Supported / Partly / Unsupported, from the `verification` event);
  - source cards (as now);
  - actions: copy, regenerate, a "sources" toggle;
  - a "files still processing" notice.
- **Project page `/p/[id]`:**
  - editable title and icon;
  - a composer at the top ("New chat in <project>"), which starts a chat with project_id;
  - the list of the project's chats;
  - right column: **Files** card (upload; list with run state chips and pause/resume/kill menus; frozen lock
    icon; unlink) and **Instructions** card (edit; used in answers).
- **Library `/library`:**
  - every document, as a grid or table, with status, pages, frozen lock, latest run and actions;
  - processing screen `/library/[vid]`: the stage timeline from the run's progress, the log, events, and
    Pause / Resume / Kill / Re-run buttons. This replaces `/eidos/documents`; keep redirects from the old
    routes.
- **Activity `/runs`:** active runs first, with live progress (poll every 2 s), Pause / Resume / Kill
  (confirm dialog for kill), and a filter.
- **Admin `/admin`:**
  - **Models** tab: four cards (Reasoning, Vision extraction, Cross-model confirmation, Docling). Each has
    API style (OpenAI chat completions / Anthropic Messages), base URL, model, API key (password field;
    "stored" or "from .env" badge), temperature and max tokens, an advanced section (extra_body JSON, timeout,
    concurrency), Enable, **Test connection** (shows latency and reply), and Save.
  - **Processing** tab: the vision extraction toggle, the cross-model confirmation toggles (extraction / chat),
    chat uses LLM, workers, Docling concurrency.
  - Shows the value source (Admin / .env / default) next to each field.
- **Frozen files:** a lock icon and the tooltip "Frozen: processing in background (input locked)". Delete is
  disabled while a run is active.
- `npm run build` and `npx svelte-check` must pass. Keep the API client modules: `src/lib/api/{index,chat,projects,runs,admin}.ts`.

## Agent F2: classified knowledge graph (frontend)

**Owns:** `src/lib/components/eidos/graph/**`, `src/routes/eidos/graph/**`, `src/routes/eidos/page/**`, and
`src/lib/api/graph.ts` (new; the client for Agent G's endpoints, which may also re-export the existing kg
functions from `index.ts` without editing `index.ts`).

**Graph screen** (`/eidos/graph?vid=&kind=&id=&page=`) has two modes:
1. **Document map** (the default), a hierarchical, classified tree layout with cytoscape-dagre, top-down like
   `classification-graph.png`:
   - document → TOC sections → documents → subsections (lazy: click to expand) → pages (paged, "+N more");
   - each node shows small meta badges (pages, objects, coverage);
   - compound or grouped styling per level.
2. **Page focus.** Clicking a page, or opening with `?page=`, lays out the **classified page tree** of
   `meta-graph.png`:
   - page → category nodes → group nodes → items (cells and children collapsed until clicked);
   - link edges drawn as curved overlays with tier styles, and outside links as stub nodes ("→ DWG-100 p.4")
     that can be clicked to navigate;
   - a breadcrumb (Document › Section › Doc › Page N) to go back up;
   - a toggle between the "classified tree" and the existing "free expand" (the current kg explorer stays
     available as a third mode).

**Right panel:** `/api/graph/node/{kind}/{id}/info` rendered as sections:
- header with the crop image and a provenance chip (Docling / Rules / AI vision / Verified / Human,
  confidence);
- text and structured fields;
- "Contained in" (ancestors, clickable);
- "Contains" (grouped children with counts);
- "Relationships" (grouped by type, with tier and status, clickable targets, evidence counts);
- "Evidence" (crops + text);
- "Entities";
- table preview;
- coverage and review.

Clicking any listed item selects or reveals it in the graph.

**Style:** category colours matching the meta-graph (Text = blue, Table = orange, Drawing = green,
Metadata = amber, Entities = pink, Residual = red), rounded labelled nodes like the reference images, and a
legend. Works in dark and light themes.

Verify with `npx svelte-check` (no build). Report any shared component you need from F1.

## Evidence engine in chat (Evidence RAG, package C)

A chat answers with one of two engines, stored in `chat_sessions.engine`:

| Engine | Label | What answers |
|---|---|---|
| `toc` (default) | Standard | `eidos.query.ask()` (TOC-first search), unchanged |
| `evidence` | Evidence | `eidos.rag.agent.answer_question()`: hybrid retrieval (text, identifier, visual) + graph expansion, a bounded deepagents tool loop and a citation gate |

**API (`/api/chats`):**
- `engine` (`toc | evidence`) is accepted on `POST /api/chats` (omitted = the profile's `query.default_engine`, else `toc`), `PATCH /api/chats/{id}` (audited as `chat.engine_change`), and on the message / regenerate bodies (that answer only). Every session object includes `engine`.
- The assistant message's `meta.engine` records the engine used. When the Evidence engine fails, the Standard engine answers and `meta.engine_fallback` holds the reason. Evidence answers also carry `meta.evidence = {mode, steps, gate_ok, turns, forced_final, insufficient_evidence}`.
- SSE gets one new event, sent before the deltas for Evidence chats only: `event: step {n, tool, summary}`. Older clients ignore unknown events. While the agent works the stream also sends `: keep-alive` comments.
- A Source object from the Evidence engine adds:
  - `evidence_kind`: `drawing_view | page_image | vision_observation | table_row | text | …`
  - `basis`: `drawing_shows | text_states | inferred`
  - `channels`: retrieval channels, e.g. `["visual", "lexical"]`
  - `thumb_url` (a 320 px crop or page thumbnail), `image_url`, `handle`, `status`
- `POST /api/chats/{id}/evidence-index` → 201 `{runs: [Run], conflicts: [{version_id, detail}]}`.
  - It starts the `evidence` run preset (background stages: visual index, domains, knowledge base; nothing is re-extracted) for each processed document in the chat's scope: the explicit scope document, else the chat's attachments plus its project files.
  - It returns 409 when there is no processed document, or when every document already has an open run.
  - Audited as `chat.evidence_index_start`.
- Coverage comes from package A's `GET /api/versions/{vid}/evidence-coverage`. The UI treats a 404 as "unknown".

**UI:**
- A "Standard / Evidence" toggle next to the scope chip, saved with PATCH.
- In Evidence chats:
  - a collapsible "Evidence agent · N steps" trail on each answer (live from `step` events, else from `meta.evidence.steps`);
  - source badges "Drawing view", "Page image" or "Vision check", plus the basis, with crop thumbnails;
  - a "Build visual index" banner when the documents in scope have no visual units yet.

**Agent limits:**
- At most `rag.max_steps` model turns (default 8, hard cap 12), with the final answer forced once they are used up.
- A wall clock of `rag.wall_clock_s` (120 s).
- At most `rag.vision_inspect_max` vision checks per answer (2).
- At most 40 evidence handles per answer, `top_k` ≤ 10 per tool call, and tool output ≤ 3500 characters.

The settings come from ruleset `rag_defaults`, overridden by the profile's `rag` block. The question types come from ruleset `rag_question_types`. The prompts are `rag_agent`, `rag_citation_repair` and `rag_visual_inspect` (seeded from `config/seed/rag/agent.yaml`).
