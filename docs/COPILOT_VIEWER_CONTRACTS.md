# Cell-level evidence, diagnosis and the workbook viewer: build contract

This is the binding contract for two parallel packages:
- **P**, the backend: provenance, diagnosis, review, export.
- **V**, the frontend workbook viewer.

The plan addendum is in `~/.claude/plans/piped-mapping-dijkstra-of-12553662-f21c-4e13-b0c3-b6b32feb7db1.md` (the last section). The general rules in `docs/COPILOT_CONTRACTS.md` still apply.

## Ground rules

- **Workspace.** Work only in `~/Workspace/Intics/Invest/drawing-analysis/Eidos-copilot/`. Never touch `.../Eidos/`, `.../Eidos-rag/`, or the `eidos` / `eidos_rag_dev` databases.
- **Real workbooks.** You may read `~/Workspace/Intics/Clients/Afcon/HRRL_BOQ Template/**`, read-only. Never modify them; work on copies in temp dirs.
- **Test isolation.**
  - P: `EIDOS_TEST_DATABASE_URL=postgresql+psycopg://eidos:eidos@localhost:5432/eidos_test_cop_p`, tests in `tests/copilot_viewer/`.
  - V: `npx svelte-check --threshold error` only. No `npm install` and no `npm run build`.
- **No hardcoding.** Labels, colours, status groups, fill-method mapping, review decisions per status, the default traceability flag and the cache size all come from ruleset `copilot_viewer`. It is seeded in `config/seed/copilot/viewer.yaml` (P owns the file), and the code holds identical defaults. Nothing may branch on discipline or client.
- **Frozen files:** `db/models.py` (foundation done: `CellProvenance` table `copilot_cell_provenance` and `AnswerEvidence.details` JSONB), `pyproject.toml`, `uv.lock`, `cli.py`, `api/app.py`, every rag/domain/kb file, and W's and Q's copilot files except where this contract allows an edit.
- **P may edit:** `src/eidos/copilot/{answers,calc,validation,graph,writeback,xlsx_patch,report,commands}.py` and `src/eidos/api/routers/copilot.py`. Add new modules `src/eidos/copilot/{provenance,viewer,dependents}.py` and `config/seed/copilot/viewer.yaml`. Keep all existing tests green, updating them only where behaviour changes on purpose.
- **V may edit:** `frontend/src/lib/api/copilot.ts`, `frontend/src/routes/copilot/**` and `frontend/src/lib/components/copilot/**`. Add the new components there.

## Fill-time provenance (P)

`answers.persist(answer)` must, in the same transaction as the answer and its evidence, **upsert one `CellProvenance` row** per requirement target cell:
- `id = stable_id("cell_provenance", workbook_id, sheet, cell)`;
- `field_name` comes from `requirement.target.field`;
- `value` / `original_ai_value` = the answer value (None means no value, never 0);
- `fill_method` comes from the ruleset mapping of (basis, status, investigate/inferred flags), for example direct_extraction → extracted, aggregated → aggregated, calculated → calculated, inferred → inferred, not_found → not_found;
- `status`;
- `evidence_ids` are the `AnswerEvidence` IDs (support, calc_input and conflict rows; rejected rows are listed separately in `details` of the diagnosis);
- `calculation`, normalized to `{expression, operation, inputs:[{name, value, unit, converted_value, evidence_id}], result}`;
- `validation`, normalized to named checks `{unit_check, source_support, arithmetic_check, location_check, revision_check, quantity_check, conflict_check}` with values `passed | failed | not_applicable`, plus `issues[]`;
- `model = {provider, model_name, run_id, prompt_versions}`;
- `review` empty, `version = 1`, and the first `history` entry `{action: "ai_fill"}`.

A forced re-run increments `version` and appends to `history`, keeping `original_ai_value` of the new AI result.

**Evidence.** Fill `AnswerEvidence.details` with:
- `extracted`;
- `document`: `{version_id, filename, title, doc_number}`, looked up from documents and document_versions;
- `page_url`: `/api/pages/{page_id}/image`;
- `crop_url`: `crop_url(page_id, bbox)` from `api/common.py`;
- `locator`: `{page_number, printed_label, region_id, bbox, sheet/row if the source is a spreadsheet}`;
- `rejection_reasons` and the raw non-UUID ref ids.

The evidence ID is the `AnswerEvidence.id`.

**Arithmetic.** For calculated or aggregated answers, the calculator recomputes the result from its inputs deterministically and sets `validation.arithmetic_check`.

## Viewer and diagnosis API (P, under `/api/copilot`)

```
GET  /viewer/config
  -> the copilot_viewer ruleset, resolved: {status_groups, status_styles:{status:{label, bg, fg, border}},
     fill_methods:{method:{label, description}}, review_decisions:{status:[decisions]}, dependent_style,
     traceability_default, page_size}

GET  /workbooks/{id}/sheets
  -> [{name, index, max_row, max_col, hidden, filled_cells, needs_review, by_status:{...}}]

GET  /workbooks/{id}/sheets/{sheet}/cells?r0=1&r1=200&c0=1&c1=80
  -> {sheet, max_row, max_col, freeze?: "A5",
      columns:[{col, letter, width_px, hidden}], rows:[{row, height_px, hidden}],
      merges:[{ref:"B96:B97", r0, c0, r1, c1}],
      cells:[{r, c, a:"B7", t:"display text", v:raw value, f?:formula, k:"s|n|b|e|f",
              st?:{b, i, u, fg:"#RRGGBB", bg:"#RRGGBB", ha:"left|center|right", va, wrap, indent,
                   bd?:{t,r,b,l}}}],
      overlay:[{a:"J63", status, fill_method, value:{value, unit}, original_ai_value, edited:bool,
                needs_recheck:bool, provenance_id, version}]}
  The window is clamped to the sheet. The original workbook is read with openpyxl (data_only for cached values plus
  formulas) and the parsed sheet is cached per workbook sha256; styles are translated to CSS-ready values. A Copilot
  cell's displayed text is its current value (formatted with the cell's number format) when it has one.

GET  /workbooks/{id}/cells/{sheet}/{address}/diagnosis
  -> {cell:{sheet, address, field_name, header, row_label, description, item_code, parent_context, dimension,
            unit_expected, original_cell_value, original_formula},
      value:{value, unit}|null, original_ai_value, fill_method, fill_method_label, status, status_label, edited,
      confidence, reasoning,
      evidence:[{evidence_id, role, document:{filename, title, doc_number, version_id}, revision, page_number,
                 printed_label, region_id, bbox, source_type, excerpt, retrieval_method, score, page_url, crop_url,
                 extracted}],
      rejected_evidence:[... same shape plus rejection_reasons],
      no_usable_evidence: bool,
      calculation:{expression, operation, inputs:[{name, value, unit, converted_value, evidence_id}], result}|null,
      validation:{checks:{unit_check:..., ...}, issues:[...]},
      model:{provider, model_name, run_id},
      review:{decision, reviewer, comment, at}, allowed_decisions:[...],
      history:[{version, at, actor, action, value, status, comment}],
      dependents:[{sheet, cell, formula, needs_recheck}], precedents_changed: bool,
      provenance_id, version}
  404 when the cell has no provenance; the response then carries {cell, original_cell_value} so the UI can show
  "not filled by Copilot". Cached by (provenance_id, version).

POST /workbooks/{id}/cells/{sheet}/{address}/review
  body {decision: "approve"|"edit"|"flag"|"reject", value?, unit?, comment?}
  - approve → answers.approve
  - edit → answers.correct (value required, never blank-as-zero). The current value changes; original_ai_value is
    kept; dependents (formula cells referencing this cell, transitively and across sheets, parsed from the original
    workbook's formulas by `dependents.py`) get needs_recheck = true on their provenance rows, when they have one, and
    are returned.
  - flag → status needs_review with the comment, plus a HitlApproval action "flag"
  - reject → answers.reject
  Every decision appends to history, bumps version and writes HitlApproval and an audit record. A decision not in
  allowed_decisions → 409. Returns the new diagnosis.

GET  /workbooks/{id}/export?approved_only=true&traceability=<ruleset default>   (file download; POST stays)
  The surgical patch writes the reviewed values (an edit wins). When traceability is on, a "Traceability" worksheet
  (name from the ruleset) is ADDED INSIDE the package by xlsx_patch.add_sheet: a new worksheet part, a workbook.xml
  <sheet>, workbook.xml.rels, [Content_Types].xml and docProps/app.xml titles, all edited as text, with every other
  part byte-identical. Columns: sheet, cell, field, value, unit, fill method, status, sources
  (filename p.N region), calculation, validation summary, reviewer, decision, comment, version. The companion
  evidence file stays. The integrity check allows exactly the patched parts plus the added sheet's parts.
```

## Viewer UI (V)

- New **Workbook** tab in `/copilot/[id]` (after Results; `?tab=workbook&sheet=…&cell=…` deep link).
- **Sheet tabs** from `GET sheets`, with filled / needs-review counts.
- **Virtualized grid:**
  - fetches cell windows (rows × columns) as you scroll;
  - draws column letters and row numbers, column widths and row heights, merges (spanning), hidden rows and columns (collapsed), basic styles and number-formatted text;
  - freeze panes when given;
  - sticky headers;
  - keyboard arrows, Enter opens the diagnosis, Esc closes it;
  - no layout shift when windows load.
- **Overlay:** Copilot cells get a status style from `/viewer/config` (no colours in code), with a small corner marker for fill method, an "edited" mark and a "needs recheck" mark for dependents. A legend comes from the config. A filter shows only Copilot cells / needs review.
- **Diagnosis panel** (right side; reuse patterns from the existing `EvidenceDrawer`):
  - **Value:** address, field, value and unit, fill-method label, status label, edited badge with the original AI value;
  - **Evidence:** document filename, page or sheet/row, excerpt, lazy-loaded crop thumbnail, "Open page" (existing page viewer with bbox highlight); rejected evidence collapsible;
  - **"No usable source evidence"** shown plainly when `no_usable_evidence`;
  - **Calculation:** expression, inputs each linked to its evidence card, result, conversions;
  - **Validation:** checks with passed / failed / not applicable;
  - **Review:** the allowed decisions as buttons, value and unit inputs for edit, comment, history timeline, dependents list (clicking one jumps to that cell).
- **Export from the tab:** a download button with a traceability toggle (default from the config).
- **Shapes:** handle 404s (cell not filled by Copilot shows "not filled by Copilot" plus its original value) and empty states.
