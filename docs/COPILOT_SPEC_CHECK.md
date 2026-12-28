# BOQ Copilot: specification check

Every row of a workbook is checked against a **specification table found in the evidence pack**: item type, size range, schedule, material, rating, end/face and dimension standard. A piping material specification (PMS) is the first example. The code itself knows nothing about piping.

Code: `src/eidos/copilot/spec_check.py`.
Seed: `config/seed/copilot/spec_check.yaml`, which holds the ruleset `copilot_spec_check` and the prompt `copilot_spec_mapper`.
Tests: `tests/copilot_spec`, `tests/copilot_viewer/test_spec_check_viewer.py`.

## Flow

1. **Propose (agent).** `POST /api/copilot/workbooks/{id}/spec-check/propose`, or `eidos copilot-spec-propose WB [--reasoning P]`.
   - Code first finds candidate specification layouts: extracted tables on pages that print one of the workbook's class codes, ranked by page count.
   - The reasoning model then maps:
     - which columns hold item type, lower/upper size, schedule, material, description, standard and code;
     - the class pattern on the page heading;
     - the pipe items, used to resolve "M" ("as pipe") schedules;
     - the workbook attribute columns;
     - every workbook item name to spec item types, with `size_check: false` where the workbook size is another dimension (a bolt diameter).
   - A validator checks the mapping and sends any errors back for one repair round:
     - columns and attributes exist;
     - every item is mapped to item types that exist;
     - `pipe_items` is set when a schedule column is mapped;
     - the class pattern captures a workbook class on the layout's real page headings.
2. **Approve (HITL).** `POST …/spec-check/approve`, or `eidos copilot-spec-approve WB [--mapping FILE]`. This stores the approved mapping as a `copilot_workbook_profiles` row (kind `spec_map`) and writes a `copilot_hitl_approvals` row (stage `spec`) plus an audit record.
3. **Run (deterministic).** `POST …/spec-check/run`, or `eidos copilot-spec-check WB [--report MD] [--xlsx FILE]`.
   - For each row, the candidates are the spec rows with the same class and mapped item types whose size range covers the row's size.
   - Each candidate is compared on material (segments, with qualifiers/labels/fillers ignored), rating, schedule (with "M" resolved through the pipe rows), end/face/make tokens (by category, with equivalences such as BE = BW and SMLS = SEAMLESS) and dimension standard.
   - The closest candidate is reported, with its page and table row as evidence.
   - Status per row: `ok | mismatch | not_in_spec | not_checkable`.
   - The result is stored as kind `spec_check`. The client's cells are never written.
4. **Review.**
   - `GET …/spec-check` returns the mapping state, the summary and the display labels/colours from the ruleset.
   - `GET …/spec-check/findings?sheet=&status=` returns the findings.
   - The viewer's cell window carries `spec_rows`, which drive the row markers.
5. **Export.** `GET|POST …/export?spec_check=true|false` adds a **"Spec check"** sheet. The default comes from the ruleset `export.default` and applies only when a check exists. In the approved export the sheet is added inside the original package, and every other part stays byte-identical (checked). The response header `X-Copilot-Spec-Check` gives the sheet name.

## Configuration (ruleset `copilot_spec_check`, editable in Admin)

- Token categories:
  - end: BE, PE, PBE, SW…
  - face: RF, FF, RTJ, WAF
  - make: SMLS, EFSW, ERW, SAW
- Equivalences, rating values, schedule words, the "same as pipe" marker, the standard pattern, material fillers/labels and strip words.
- Display labels and colours per status; the export sheet name and default.

## First result: Piping MTO vs PMS B224-6-44-0005-9900 (2026-12-04)

- **Rows:** 346 rows. Result: **330 ok, 15 mismatch, 1 not in spec, 0 not checkable**.
- **Checks run:** material 345, dimension standard 345, schedule 173, rating 154, end 141, face 94, make 34.
- **Verification:** all four conflicts from the hand audit (rows 12, 30, 301, 316) were reproduced. The other twelve findings were checked against the PMS rows by hand and all hold.
- **Files:** `docs/boq_audit/piping_spec_check.{md,xlsx}` and `piping_spec_mapping.json`.
