# Copilot accuracy: per-domain baseline (Phase 7 of copilot-evidence.md)

Date: 2026-12-04. This is the "before" measurement that Phases 2–5 must beat. It was produced with the new harness `eidos copilot-eval` (`src/eidos/copilot/evaluation.py`) on the runs already stored in the live database `eidos`:
- read-only: every transaction ran with `default_transaction_read_only=on` and usage recording was off;
- nothing was re-run and nothing was written.

Civil has no run, so only its key is reported.

Each baseline is labelled with the models that produced it. From 2026-12-04 both default roles point to "radon" (26B-A3B MoE, OpenAI-compatible, thinking off): `default_llm` (reasoning) and `default_vlm` (vision). `qwen9b` (Qwen3.5-9B) remains an alternative for vision. The baselines below were produced by qwen38, gemma and qwen9b, not by radon. An after-measurement taken with radon therefore compares models as well as pipeline changes: re-run the baseline workbooks with the same models to separate the two effects.

Per the spec, there is no single overall number: each domain is reported on its own.

## How to reproduce

```
eidos copilot-eval WB --key KEY [--domain D] [--run RUN_ID] [--out report.md] [--json result.json]
```

| Domain | Workbook | Run | Key |
|---|---|---|---|
| Instrumentation | `1e1466ca…` | B4 `f7677bfa…` (qwen38) | `docs/Accuracy-Enrich/keys/instrumentation_key.csv` |
| Piping | `4b204bb5…` | 11:54 UTC `eaafaa12…` (gemma + qwen9b) | `docs/boq_audit/4118-020-PP-MT-MTO-001_Rev-1_FD1_ANSWER_KEY_v2.xlsx` (sheet "Answer key", used as is) |
| Tank | `31931d60…` | T4 `4b847ed6…` (qwen38 + think gap) | `docs/Accuracy-Enrich/keys/tank_key.csv` |
| Civil | staging `d8ef4103…` | none | `docs/Accuracy-Enrich/keys/civil_key.csv` |

Metric definitions are in the docstring of `evaluation.py`. In brief:
- **Unsupported answer:** a value in a cell that the key marks "not in evidence".
- **NOT_FOUND precision/recall:** computed over value cells and not-in-evidence cells. A NOT_FOUND counts when there is no value and the spec status is NOT_FOUND or NEEDS_MORE_EVIDENCE.
- **Traceability:** cells with a value that have at least one support or calc-input evidence row.
- **Human-review rate:** the share of all answered cells in the workbook whose status is NEEDS_HUMAN_REVIEW, CONFLICTING_EVIDENCE or CALCULATION_ERROR.

## Baseline

| Metric | Instrumentation (B4, qwen38) | Piping (11:54, gemma + qwen9b) | Tank (T4, qwen38 + qwen38_think_gap) |
|---|---|---|---|
| Key cells (matched) | 381 (381) | 692 (692) | 49 (49) |
| Key mix: value / not in evidence / n.a. / existing | 34 / 336 / 5 / 6 | 32 / 618 / 0 / 42 | 14 / 35 / 0 / 0 |
| Cell accuracy (exact = within tolerance) | 91.9 % | 95.4 % | 67.3 % |
| Value cells: exact / wrong / missed | 14 / 3 / 17 | 0 / 0 / 32 | 0 / 0 / 14 |
| Value recall / precision | 41.2 % / 82.3 % | 0.0 % / n/a | 0.0 % / n/a |
| Unsupported-answer rate | 3.0 % (10 cells) | 0.0 % | 5.7 % (2 cells) |
| NOT_FOUND precision / recall | 95.3 % / 96.7 % | 95.1 % / 99.7 % | 70.2 % / 94.3 % |
| Existing-value preservation | 100 % (6/6) | 100 % (42/42) | n/a |
| Unit accuracy | 100 % | n/a (no values) | n/a (no values) |
| Calculation accuracy | 82.3 % (17 cells) | n/a | n/a |
| Not-applicable cells filled | 1 (G25, TFMS PT at RT = 16) | 0 | 0 |
| Applicability precision / recall | n/a (no `_applicability` yet) | n/a | n/a |
| Evidence traceability completeness | 100 % | n/a (no values) | 100 % |
| Human-review rate (workbook) | 2.6 % (12/456) | 0.3 % (2/650) | 3.1 % (2/65) |
| Spec statuses (workbook) | NOT_FOUND 423, ANSWERED 21, NEEDS_HUMAN_REVIEW 9, NOT_APPLICABLE 6, CONFLICTING_EVIDENCE 3 | NOT_FOUND 648, NOT_APPLICABLE 42, CONFLICTING_EVIDENCE 2 | NOT_FOUND 63, NEEDS_HUMAN_REVIEW 2 |

**How to read the numbers.**

The high cell accuracy is driven by abstention, because most keyed cells are "not in evidence". The rows that carry the signal are value recall and precision, the unsupported-answer rate, and NOT_FOUND precision.

**Instrumentation**
- The 3 wrong values are:
  - F12 (tuning-fork level switches): 12, key 13;
  - F17 (temperature element COT): 15, key 1;
  - F24 (TFMS radar): 30, key 28. The census adds the 2 non-TFMS radar transmitters.
- The 17 misses include the spec-text counts:
  - VHF 25 / 2, turnstiles, portable detectors;
  - 1.4 / 1.5 / 1.6 COT, 1.14.3, HC detectors COT, 11.4, 11.5, 11.7.
- The 10 unsupported values are all in sections the audit marks absent:
  - MCT 23.1–23.3 at both areas;
  - FAS 4.1.3 and 4.1.9;
  - hook-up 12.0.7;
  - skid 2.3.3.
- The root-cause report counted 13 exact / 3 wrong / 18 missed on the same 34 cells by hand. The harness finds 14 / 3 / 17 on the reconstructed key; the one-cell difference comes from reconstructing the 34-cell reference (see Keys).

**Piping**
- 0 of the 16 evidence rows (32 cells) were found.
- The not-found verdicts are right, but for the wrong reason: the strict attribute filter rejected 12,997 of 13,000 evidence items (root-cause.md). The harness can only see the verdict, not the reason.
- The 2 conflicts (WN flange 3/4" and 4", R-0) carry no value. They are scored as abstentions, not as unsupported answers.

**Tank**
- Both values are whole-tank weights in component cells, and both are unsupported:
  - SRT C6 roof platform = 77 (kg, the 77 t empty weight);
  - CWDT C5 pipe davit = 123000.
- None of the 14 computable or stated component weights was found.

**Civil** has no run, so there is no baseline. On staging, all 43 key cells match a requirement, and all 6,289 requirements are still pending (NEEDS_MORE_EVIDENCE).

## Keys

The keys are in `docs/Accuracy-Enrich/keys/` and copied to the live docs. All of them were made from the raw pack or the hand audits, never from Eidos output.

### Instrumentation (`instrumentation_key.csv`, 381 cells)
- **34 value cells.** This is the hand-checked reference, rebuilt from `docs/boq_audit/instrumentation.md` §3: every non-zero COT/RT count the audit gives, with its pages and confidence (high/medium/low).
  - The 34 are 1.1–1.7, 1.9.1 RT, 1.9.3, 1.11 RT, 1.14.1–1.14.5 COT, 3 (HC), 3.7, 9.3, 11.1, 11.2, 11.4–11.7, 24.1, 24.2 and 25.2.
  - The audit's "justified zero" cells are left out, because they are inferred from absence.
- **6 existing cells:** rows 34–36, value 1/1, which agree with the pack.
- **5 not-applicable cells:** TFMS rows 1.14.1–1.14.5 at RT, because the RT area has no tanks.
- **336 not-in-evidence cells:** the sections the audit marks absent from the tender pack (§4):
  - 1.12, 1.14.7;
  - skid internals 2.1.4–2.3.x;
  - 4, 7, 12–23, 26, 27.

### Piping (answer key v2, 692 cells)
- Used directly in its wide format, configured in ruleset `copilot_evaluation.xlsx_formats`.
- 16 rows / 32 cells are values from evidence (P&ID take-off).
- 309 rows / 618 cells are not in evidence.
- 21 rows / 42 cells are existing values.

### Tank (`tank_key.csv`, 49 cells)
- **14 value cells** from `docs/boq_audit/tank.md` §3:
  - shell, bottom, roof plate and COT deck plates, calculated from the MDS / ET dimensions. Tolerance is 2 % for shells and 10 % for bottom, roof and deck plates;
  - the 3 roof-structure weights stated in EIL standards 7-68-0668/9/0670, exact.
- **35 not-in-evidence cells:** manways, nozzles, name plates, davits, platforms, foam, anodes, vents and similar. Their detail drawings are post-order vendor deliverables, and a whole-tank weight is not a component weight.
- The rows the audit calls "computable, rough" are not keyed: wind girder, legs, rims, rafters, stairways, handrails and clean-out doors.

### Civil (`civil_key.csv`, 43 cells, new)
- Built by hand from `Afcon-File.pdf` only, using PyMuPDF text and page renders. No Eidos database, search or models were used.
- Cells by status: **13 value**, **18 not in evidence**, **12 not applicable**.
- **GATE HOUSE (column O): 16 cells** — 4 value, 9 not in evidence, 3 not applicable.
- The other cells cover FIRE STATION (6), SUBSTATION (5), CONTROL BLDG (4), FENCING (3), ROADS (2), and one each for WARE HOUSE, FIRE WATER PUMP HOUSE, cable trench, trapezoidal drain, high mast, culverts and pipe sleepers.
- **The 13 values are exact counts:**
  - doors that map cleanly to the PVC-door row;
  - WCs, urinals and wash basins.
- **Not in evidence:**
  - Structural, excavation and reinforcement quantities. Structural drawings are post-order deliverables (pp. 2209–2210) and every GA is a "guide drawing".
  - Window counts, which a sheet note defers to approved 3-D views.
  - Door types with no legend.
  - Finishes, roofing and waterproofing that the drawings do not state.
  - Fence length, which is not stated.
- **Not applicable:**
  - building finishes or fittings at the fence, road, trench, drain, mast, culvert and pipe-sleeper columns;
  - at the Gate House: cavity floor, blast door, and profiled roof sheets (the Gate House has an RCC roof).
- **Pages used:**

  | Page | Drawing |
  |---|---|
  | 3254 | Warehouse |
  | 3255 | Substation |
  | 3256 | Fire Station |
  | 3257 | Fire Water Pump House |
  | 3258 | Control Room |
  | 3259 | Gate House |
  | 2793–2794 | Architectural specification |
  | 2209–2210 | Vendor data requirements |
  | 908, 3913, 6323 | Fencing scope, specification and standard |

- **Judgement calls,** recorded in the `basis` column:
  - Gate House windows are not in evidence, even though there are 9 "W" tags.
  - The Fire Station WC is an Indian pan, so it is not keyed against the European-WC row.
  - CONTROL BLDG is taken to be the "Control Room" drawing.
