# Piping MTO answer key (COT sheet): independent, hand-prepared

**File:** `4118-020-PP-MT-MTO-001_Rev-1_FD1_ANSWER_KEY.xlsx`

**How it was prepared:** by hand (Claude, 2026-12-04) from the processed evidence pack, document version `38ef30e8-9839-44bf-90df-b5f2e2d86748`. The sources were the page text, the extracted tables, the line schedules, the PMS, and the raster P&IDs, rendered from the stored PDF and viewed directly. **The Eidos Copilot was not used to fill or evaluate it.**

The original workbook is unchanged (sha256 `05e06432…`). The key is a copy:
- **COT:** key values are written into empty R-0/R-1 cells and highlighted yellow; formulas and existing values are untouched.
- **Answer key:** one line per row, giving the key value, status, basis, pages, confidence and reasoning.
- **Attribute key:** the 16 attribute conflicts with the PMS, each verified by hand against the PMS rows.
- **Key notes:** how to use the key and its limits.

Note that openpyxl drops the cover page's WMF logo in the copy.

## Result

| Status | Rows | Cells (R-0 + R-1) |
|---|---|---|
| Value from evidence (spectacle blinds / spacer & blind pairs) | 14 | 28 |
| Existing contractor value kept | 21 | 42 |
| Not in evidence | 311 | 622 |

### Values from evidence (P&IDs pp. 7379–7389, line schedules pp. 7550–7573, PMS class A1A)

| Row | Item | Key | Confidence |
|---|---|---|---|
| 301 | SB (fig. 8) A3K 2" | 13 | high |
| 302 | SB A1A 1" | 14 | medium |
| 303 | SB A1A 2" | 26 | high |
| 304 | SB A1A 4" | 103 | medium (includes ×4 from Note 10; drawn symbols alone give 31) |
| 305 | SB A1A 6" | 3 | high |
| 306 | SB A1A 8" | 8 | medium (one drawn as a spacer; it is a figure-8 by the PMS) |
| 308 | Spacer & blind 12" 150# | 2 | high |
| 309 | Spacer & blind 16" 150# | 3 | high |
| 310 | Spacer & blind 24" 150# | 3 | high |
| 311 | Spacer & blind 30" 150# | 25 | high (one drawn as a figure-8; it is a spacer & blind by the PMS) |
| 312 | Spacer & blind 30" 300# | 0 | low (none drawn) |
| 313 | Spacer & blind 48" 300# | 0 | low (none drawn) |
| 314 | Spacer & blind 48" 150# | 25 | high |
| 315 | Spacer & blind 8" 300# | 0 | low (none drawn) |

Rows 307 and 316 (A93A) are **not in evidence**: there are no A93A lines on the COT P&IDs.

### Calibration: blind flanges visible on the P&IDs vs the contractor's existing values

- **Large bore:** for 10", 12", 16", 18", 30" and the 24" manway, the blinds visible on the P&IDs equal the contractor's R-0 exactly. So the P&ID take-off is a good proxy for large bore, and rows 308–314 should be close to the final MTO.
- **Small bore:** P&ID counts are a lower bound, because vents, drains and isolations are added at the GAD and isometric stage. For example, 4" is 25 on the P&IDs against 36/63 in the sheet, and 6" is 2 against 27.

### Why 311 rows are "not in evidence"

The pack has no isometrics or BOMs, no piping GADs or plot plan for COT, no MTO, and no line lengths. Every "MTO", "isometric" or "material take-off" mention in the pack is a contractor deliverable requirement, for example on pp. 925, 1041, 1242 and 7916. The P&IDs are not to scale. So pipe lengths, fittings, flanges, gaskets and bolts cannot be derived.

**Using the key to judge a system:**
- A value in a "not in evidence" cell is a guess.
- Existing cells must stay untouched.
- "Value from evidence" cells should match within the stated confidence.

**Evidence crops:** every counted instance is in `piping_key_evidence/`:
- `crops/`, with one PNG per instance;
- per-page overviews, plus crops of the notes and legend;
- `instances.csv`, `summary.json` and `line_schedule.tsv`.

## Version 2: raw PDF only, no Eidos (`…_ANSWER_KEY_v2.xlsx`)

Prepared from the stored `source.pdf` alone. The page text was extracted with PyMuPDF and the drawings were rendered and read directly. Nothing from the Eidos database, search, models or Copilot was used. The Attribute key sheet of v1 is left out, because it started from the Eidos spec check.

**Result:** 16 rows filled from evidence, 21 existing values kept, 309 rows not in evidence.

**Differences from v1:**
- **Row 307** (SB fig-8, A93A 3"): **2**, high confidence. One on each OWS transfer pump sheet (pp. 1000, 1001), on `3"-OWS-020-1x05-A93A` to the ETP. These are COT utility P&IDs that v1 did not cover.
- **Row 316** (spacer & blind, A93A 3"): **0**, medium confidence. No spacer is drawn on any A93A line (pp. 995–1004). PMS A93A (p. 1348) offers spacer & blind only at 10–20", so a 3" A93A spacer & blind is not a PMS item.
- **Calibration notes for the A93A/A94A blinds** (rows 286–290): the utility P&IDs explain only 2 of the sheet's 8 3" A93A blinds. Row 288's 48 matches P&ID 1111 Note 10: 4 siphon drains per tank × 12 tanks.
- **Raw-PDF sweep of all 10,706 pages:**
  - There is no isometric, BOM, MTO, line-length or piping-layout table.
  - 1,486 pages have no text layer. They were identified through the pack index; the largest block (pp. 9011–9812) is A4 report scans.
  - **Correction to my earlier audit:** the COT overall plot plan is in the pack (pp. 988 and 1005, 1:3500). Its Note 4 reads "PIPE SLEEPER SHOWN ARE INDICATIVE, REFER PIPING LAYOUT FOR ACTUAL DETAILS", so no pipe lengths can be taken from it.

**Evidence files:**
- `piping_key_evidence/utility/`: crops and overviews of the utility P&IDs, `instances.csv` and `summary.json`.
- `piping_key_evidence/raw_pdf_sweep.json`: the hits of the sweep and the list of pages without a text layer.
