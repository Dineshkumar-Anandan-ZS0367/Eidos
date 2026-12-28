# Electrical BOQ answer key (`electrical_key.csv`): DRAFT, NOT VERIFIED

- **Status:** drafted by Claude Code from the pack audit (`docs/boq_audit/electrical.md`). **Every row has
  `verified=false`.** An engineer must check each row against the cited pages and set `verified=true`, or correct the
  row.
- **Effect while any row is unverified:**
  - every report (`copilot-eval --metrics boq`, `copilot-boq-bench`) prints a provisional warning;
  - `copilot-boq-promote` refuses to activate a configuration.

## Contents

- **Rows:** 52 BOQ rows of `Electrical BOQ_MTO.xlsx` / `Sheet1`, 261 cells:
  - the 25 rows the audit examined;
  - two more rows per section profile, sampled with seed 20261208.
- **Cells:**
  - **256 `not_in_evidence`:** the audit found no source in the 10,706-page pack. There are no cable schedules,
    layouts or MTOs. There is no priced schedule: "unit rate" appears only in the contract definitions (p325) and the
    blank bid forms (p882), and no page prints "Rupees".
  - **5 `value`:**
    - D16 = 1 (LCP, assumption);
    - D24 = 108 (earth pits, derived from std 7-51-0108 Table A × tank connections);
    - D272 = 1 (LDB per substation);
    - D305 = 1 (illuminated SLD board);
    - K45 = "33 kV incomer;battery limit". For text fields, every `;`-separated term must appear in the answer.
- **Columns:**
  - `sheet, cell, row, column, description, field, expected, status, tolerance, unit, pages, basis, domain,
    confidence` (the shared copilot key format);
  - plus `section, modality, complexity, split, verified`.
- **Split:** `electrical_split.json`, stratified by section profile, 30% held out per section, seed 42.
  - 36 dev rows: used by the benchmark to tune the configuration.
  - 16 held-out rows: only checked for regressions.

## What the engineer should check first

1. **The four derived Qty values** (`complexity=derived` / `confidence=low`). They rest on stated assumptions in
   `basis`.
2. **Scope of Supply (E) and Remarks (K).** These are mostly `not_in_evidence` because the pack does not word them
   per row. If the engineer expects a specific scope or remark, add it as a `value` with the terms that must appear.
3. **Any rate.** If a priced schedule exists outside this pack:
   - flag it with `eidos copilot-commercial-source`;
   - change G–J of the affected rows to `value`.
