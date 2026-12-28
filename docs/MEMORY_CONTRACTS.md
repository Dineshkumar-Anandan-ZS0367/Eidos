# Agent memory: build contract (staging copy `Eidos-copilot/`)

Three parallel packages build agent memory on top of a finished foundation:
- **A**: Evidence agent and chat;
- **B**: Copilot learning;
- **C**: API, Admin and purge.

The general rules of `docs/COPILOT_CONTRACTS.md` and `docs/RAG_CONTRACTS.md` still apply.

## What memory is (binding)

Memory is a set of short notes on **how to find or read things**. Examples:
- "tank fabrication drawings are numbered 020-T-1xxx";
- "isometric BOM tables sit bottom-right";
- "COT = Crude Oil Tank farm";
- "an earlier answer double-counted views of the same tank".

Memory is **never evidence and never a value**:
- agents read it but can never cite it;
- the citation gate accepts only E-handles;
- every answer still comes from retrieved, cited document evidence;
- `service._validate` refuses agent and HITL notes that contain a quantity (number + unit; patterns in `memory.reject_value_patterns`). Only admin notes and admin edits may contain values.

## Ground rules

- **Workspace.** Work only in `~/Workspace/Intics/Invest/drawing-analysis/Eidos-copilot/`. Never touch `.../Eidos/` (live app, run in progress), `.../Eidos-rag/`, or the `eidos`, `eidos_rag_dev` or `eidos_copilot_dev` databases. Never run `eidos seed --overwrite` against anything but your own test DB.
- **Test isolation.**
  - Your own database: `EIDOS_TEST_DATABASE_URL=postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_mem_<a|b|c>` (already created).
  - Your own tests: `tests/memory_agent` (A), `tests/memory_copilot` (B), `tests/memory_api` (C), each with its own `conftest.py` (copy the pattern from `tests/memory_core/conftest.py` and the folders you reuse).
  - Any Qdrant collection must be prefixed `test_mem_<x>_`; delete only your own.
  - No real model calls: use fakes and `httpx.MockTransport`.
  - Synthetic data only.
- **No dependency changes.** Do not run `uv add` or `npm install`, and do not run `npm run build`. C may run `npx svelte-check --threshold error`.
- **No hardcoding.** Every behaviour switch, limit and template comes from the profile `memory` block (code DEFAULTS in `eidos.memory.service.DEFAULTS`, identical to `config/seed/profiles.yaml`) or from a DB ruleset / prompt seeded from YAML. Nothing may branch on discipline, client or document name.
- **Memory off means no change.** With `memory.enabled: false` (the default) every existing behaviour and test result stays exactly the same: no memory DB reads in hot paths, unchanged prompts and unchanged cache keys.
- **Frozen files** (the foundation is done):
  - `db/models.py` (`AgentMemoryEntry`, table `agent_memory_entries`), `eidos/memory/service.py`, `config/seed/profiles.yaml`, `api/app.py` (the optional router `eidos.api.routers.memory` is already listed);
  - `pyproject.toml`, `uv.lock`, `cli.py`.
  - If you need a change to any of these, describe it in your final report instead of editing.
- **Quality.** `uv run ruff check src tests` must be clean. Run your own tests plus every existing test folder whose files you touch (e.g. `tests/rag_agent`, `tests/copilot_query`, `tests/copilot_results`, `tests/copilot_viewer`, `tests/copilot_workbook`), and keep them green.

## Foundation (done): `eidos.memory.service`

```python
Scope(kind, key)       # kind: pack(document_id) | template(header_signature) | user(user key) | global("global") | thread(chat id)
settings(s=None, version_id=None, overrides=None) -> dict          # DEFAULTS < memory_defaults ruleset < profile.memory < overrides
scopes_for(s, *, version_ids=(), header_signature=None, user=None, thread_id=None, cfg=None) -> list[Scope]
propose(s, scope, content, *, topic, source, actor, cfg) -> dict   # status proposed; same note again -> hits+1
remember(s, scope, content, *, topic, source, actor, cfg) -> dict  # HITL-derived: active (auto_activate_from_hitl) else proposed;
                                                                   # confirms an existing proposal
create(s, scope, content, *, topic, actor, cfg, request) -> dict   # admin note, active, values allowed
review(s, id, action, *, actor, comment, content, topic, cfg, request) -> dict  # approve|reject|disable|enable|edit; MemoryConflict
get / list_entries(s, *, scope_kind, scope_key, status, q, limit, offset) -> {total, items}  # threads excluded unless scope_kind="thread"
render(s, scopes, cfg) -> {"/memories/<kind>/AGENTS.md": text, "/memories/<kind>/<topic>.md": text}  # active long-term only
memory_version(s, scopes) -> str                                   # "none" when empty; goes into cache keys
thread_summary(s, thread_id) / put_thread_summary(s, thread_id, content, *, refs, cfg)
purge_document(s, document_id) / purge_thread(s, thread_id)
value_like(content, cfg) -> str | None;  MemoryInputError (bad input) / MemoryConflict (bad transition) / LookupError (unknown id)
```

Every write appends to `history` and writes an audit record (`memory.<action>`). The functions never commit; the caller's `session_scope` does.

## A: Evidence agent and conversation memory

**Files.** A may edit:
- `src/eidos/rag/agent.py`, `src/eidos/rag/tools.py`;
- `src/eidos/api/chat.py`, `src/eidos/api/routers/chats.py`;
- the `rag_agent` prompt seed (the file it lives in under `config/seed/**`).

A adds:
- `src/eidos/memory/backend.py`;
- `tests/memory_agent/`.

**1. Read-only memory backend.** `eidos.memory.backend.MemoryFilesBackend(files: dict[str, str])` implements the deepagents `BackendProtocol` (deepagents 0.7.44 is installed; read its `backends/protocol.py`, `backends/composite.py` and `middleware/memory.py`):
- `ls`, `read`, `glob` and `grep` work over the rendered files;
- every write, edit and delete returns an error result.

The agent uses `CompositeBackend(default=StateBackend(), routes={"/memories/": MemoryFilesBackend(files)})`.

**2. Agent wiring** (only when `memory.enabled`):
- `_deep_agent` passes `memory=[the AGENTS.md paths present]` to `create_deep_agent`, so `MemoryMiddleware` loads them into the system prompt;
- `read_file` is exposed only for paths under `/memories/` (use deepagents `permissions` or a narrow tool), so the agent can open overflow topic files;
- the harness profile keeps every other filesystem tool hidden;
- scopes come from `service.scopes_for(version_ids=the chat's versions, user=…, thread_id=chat id)`;
- `options["memory"]` may carry `{user, thread_id, header_signature}` from the callers;
- the deterministic fallback path ignores memory;
- `answer_question`'s result `plan` gains `memory: {enabled, version, files:[paths], proposals:[ids]}`.

**3. `propose_memory` tool** (when `memory.agent_proposals`):
- args `{note, topic, handle}`; `handle` is an evidence handle whose document becomes the pack scope;
- at most `max_proposals_per_answer` per answer;
- calls `service.propose(..., source={"kind": "agent_proposal", "refs": {question, handle, version_id, page_id}})`;
- invalid notes (values, too long) return the error text to the model; they never raise;
- proposals are never active by themselves and never alter the answer.

**4. Conversation memory** (when `memory.enabled` and `memory.conversation.enabled`):
- After each evidence-engine answer in a chat, store a running summary with `service.put_thread_summary`:
  - deterministic, no extra model call;
  - the last `max_turns` user questions plus the subjects of the last answer;
  - the citations (doc, page, label) of up to `carry_citations` sources in `refs`.
- On the next question the summary and carried citations go into the agent's user prompt as context, marked "conversation context, not evidence".
- The carried citations become retrieval seeds (`search_exact_identifier` / `get_object_evidence` on their objects), so "and its rating?" resolves to the item cited before.
- `chats.py` deleting a chat (single and bulk) calls `service.purge_thread`.
- The TOC engine (`ask()`) is unchanged.

**5. Tests:**
- memory off: prompts and tool list are identical to today;
- memory on: AGENTS.md is in the system prompt; read_file works under `/memories/` and is refused elsewhere; writes are refused;
- `propose_memory` creates a proposed entry, refuses values and respects the cap;
- the citation gate never accepts memory text (an answer citing only memory falls back or abstains);
- the conversation summary is upserted and used for a follow-up, and purged on chat delete;
- the existing `tests/rag_agent` stays green.

## B: Copilot learning

**Files.** B may edit:
- `src/eidos/copilot/{planner,retrieval,adjudication,investigate,caches,answers,provenance,aliases,api_workbook,api_query}.py`;
- `src/eidos/copilot/workbook/schema_agent.py`;
- `src/eidos/api/routers/copilot.py`;
- `config/seed/copilot/*.yaml` (prompts and rulesets).

B adds:
- `src/eidos/copilot/learning.py`;
- `config/seed/copilot/memory.yaml` (ruleset `copilot_memory_learning`: note templates and correction-reason rules);
- `tests/memory_copilot/`.

**1. Learning hooks** (only when `memory.enabled` and the matching `memory.copilot.learn_from_*`). Each is a pure function in `learning.py`, called after the human decision commits, never failing the decision (a refused note is logged).

- **Schema approved (HITL #1):**
  - scope `template` = the approved profile's `header_signature`, one `remember()` note per sheet, topic `sheet_<slug>`;
  - the text comes from ruleset templates over the approved mapping: table type, header rows, which columns are locations / areas / revisions / units / totals (formula, never filled), and the target scope.
- **Alias confirmed or edited in HITL #1:** a note on the template scope ("location header X is called Y in the drawings"), also fed to the alias registry if `aliases.py` supports user aliases.
- **Correction, edit or reject in HITL #2** (`answers.correct`, the viewer review `edit` / `reject`):
  - a **reason code** is classified deterministically by ruleset rules over (ai value, corrected value, units, the engineer's comment, the evidence used):
    - `double_count` (ratio ≈ 2 or ½, configurable tolerance);
    - `unit_scale` (ratio ≈ 10^n);
    - `wrong_location` / `wrong_revision` (comment keywords from the ruleset);
    - `missing_evidence` (no value before);
    - `other`.
  - `remember()` one note on the `template` scope, and on the `pack` scope of the evidence documents, built from the reason template: requirement family (normalized description, unit, dimension label), reason, the evidence document and page that misled, and the engineer's comment with values stripped.
  - **The corrected value is never written to memory** (test it).
- **Agent proposals** do not exist in the Copilot; it learns only from human decisions.

**2. Reading memory:**
- When `memory.enabled` and `memory.copilot.plan_hints`, the planner renders the `template` + `pack` (+ `global`) memory for the requirement's workbook and evidence versions and passes it to the planner prompt (new variable `memory` in the seeded `query_planner` prompt, empty when off).
- The adjudication and investigate prompts get the same text, marked "not evidence".
- `memory_version(scopes)` joins the query-plan cache key, and the retrieval cache key where the plan feeds it. With memory off the keys are unchanged (`version == "none"` is not added).
- Render once per run and requirement batch (cache by `memory_version`), not per call.

**3. Tests:**
- the approved synthetic schema produces template notes;
- a second workbook with the same header signature sees them in the planner prompt;
- a ×2 correction gives `double_count`, ×1000 gives `unit_scale`, and the comment keyword gives `wrong_location`;
- the corrected value never appears in memory;
- a memory change changes the plan-cache key, and the key is unchanged when memory is off;
- every existing copilot test folder stays green.

## C: API, Admin and purge

**Files.** C may edit:
- `src/eidos/api/routers/admin.py`, `src/eidos/api/routers/documents.py`;
- `frontend/src/routes/admin/+page.svelte`, `frontend/src/lib/components/admin/*`;
- `frontend/src/lib/api/*` (a new `memory.ts`, plus the admin settings types).

C adds:
- `src/eidos/api/routers/memory.py`;
- `tests/memory_api/`.

**1. Router `/api/memory`** (`router = APIRouter(prefix="/api/memory")`, auth like the other routers):

```
GET  /entries?scope_kind&scope_key&status&q&limit&offset   -> {total, items:[entry]}
GET  /entries/{id}                                         -> entry (404)
POST /entries {scope_kind, scope_key, topic, content}      -> admin note (active); 422 on MemoryInputError
POST /entries/{id}/review {action, comment?, content?, topic?} -> entry; 409 MemoryConflict; 404; 422
GET  /preview?version_id&header_signature&user             -> {scopes:[{kind,key,label}], files:{path:text}, version}
                                                              (exactly what an agent would read)
GET  /scopes                                               -> [{kind, key, label, counts:{proposed, active, disabled, rejected}}]
```

- Labels: document title / filename for `pack`, workbook filename(s) for `template`.
- Actor: the `memory.user_header` request header, else `default_user`.

**2. Admin settings:** the Processing settings in `admin.py` expose the `memory` block:
- `enabled`, `agent_proposals`, `auto_activate_from_hitl`, `conversation.enabled`;
- `max_entry_chars`, `max_chars_per_scope`, `max_proposals_per_answer`;
- the `copilot.learn_from_*` / `plan_hints` switches.

Reads use the profile with DEFAULTS; writes go to the active profile's `memory` block, the same way the other processing fields are written.

**3. Admin UI:** a new **Memory** tab in `/admin`:
- **Filters:** by scope, status and text search; a "Proposed" count badge.
- **Table:** scope label, topic, note, source kind (agent proposal / schema / correction / alias / admin), hits, status, updated.
- **Row actions:** approve, reject, disable, enable, edit (inline, with a comment), and a history drawer.
- **"Add note":** scope picker plus topic and content.
- **"Preview what the agent reads":** pick a document and/or workbook; shows the rendered files.
- **Processing settings section:** the memory switches. The status colours come from existing UI tokens; no new colour constants.

**4. Purge:** `documents.py` calls `service.purge_document(document_id)` when a document is deleted entirely (its last version), never when only one version of several is deleted.

**5. Tests:**
- API CRUD and transitions (409 / 422 / 404);
- preview equals `service.render`;
- settings round-trip through admin;
- purge on deleting the last version, kept when other versions remain;
- `npx svelte-check --threshold error` reports 0 errors.
