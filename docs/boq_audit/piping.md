# PIPING audit: 4118-020-PP-MT-MTO-001_Rev-1_FD1.xlsx vs the Afcon pack (version 38ef30e8…)

Method: openpyxl (`data_only=False`), SQL on `pages`/`toc_nodes`, `words.json`, and page renders that I looked at myself.
The evidence-search API on :8600 was **not running** (connection refused). Only the staging ports 8610/8620 were listening, and those are isolated copies, so I did not use them. All evidence lookups below use SQL full-text, words.json or rendered images.

## 1. Workbook

| Item | Measured |
|---|---|
| Sheets | `Cover Page` (A1:M74), `Revision log` (A1:O31), `COT` (A1:BK458, 5,152 merged ranges) |
| Header block | Repeated **14×** (one per printed page), at rows 8, 38, 69, 99, 129, 171, 204, 239, 271, 300, 332, 368, 406, 450. Page footers say "Page n of 16" and mix Rev 1 (15-12-2023) and Rev 0 (02-09-2023) dates |
| Material rows | **346**: every row with an SR. NO. and an ITEM. All 346 are in sections 1–12. The brief's "~359" was an estimate; 346 is the exact count |
| Attribute columns | C item, H material description, V pipe class, Y size (inch), AB size (mm), AE face/finish/end, AI rating/schedule, AM dim std, AZ unit, BE remark |
| Target columns | **AQ = QUANTITY (R-0)** and **AT = QUANTITY (R-1)**. AW "CONT." (contingency) = 0 on all 346 rows. BK = `=ATn-AQn` (437 formulas, including on blank and header rows) |
| Target cells | 346 rows × 2 = **692 cells**. In practice this is one quantity per row (the current revision): **346 values** |
| Value meaning | Unit `MTR` (41 rows: pipe length in metres) and `NOS` (305 rows: piece count, including stud-bolt counts) |
| Item mix | STUD BOLTS 59, WN FLANGE 54, GASKET 47, PIPE 34, ELBOW 90° 27, BLIND FLANGE 20 (+1 with davit arm), ELBOW 45° 19, EQ TEE 16, ECC RED 16, CONC RED 10, SPCR & BLIND 9, HALF CPLG 7, SB (FIG 8) 7, CONC SWAGE 6, RED TEE 4, SO FLANGE 4, M/C BOLTS 4, FULL CPLG 1, CAP 1 |
| Classes | A1A 239 rows, A93A 64, A3K 17, A94A 15, A3A 6, A33A 5 |
| Existing values | **21 rows** (272–292, all BLIND FLANGE). AQ has 21 numbers. AT has 17 numbers and 4 formulas (`=0+27` r276, `=AQ288`, `=0+12` r289, `=AQ290`). Keep these and the BK formulas |
| Remarks | HOLD/HOLD (OWS)/HOLD (FF) 20 rows; "Transferred to U/G crws/ows" 16; "WITH JACK SCREW" 11; "REST QTY TO BE U/G CBD LINED PIPE/ITEM" 2; "Comp Flgs/GSK for valves I/S pit…" 4 |
| Internal inconsistencies | **39 rows** where inch ≠ mm or the bolt size in Y ≠ the bolt size in AB, plus r22 `20 (H)` vs 450 mm. Examples: r30 1″/20 mm, r53 6″/200, r225–229 WN 0.5/0.75/2/3″ all 25 mm, r246 30″/450, r356 gasket 30″/1200, r316 3″/200, r432–435 four different 1-3/8″ bolts all with AB "1-7/8″ x 385 LG" |

## 2. Evidence inventory (piping)

| Doc / pages | Kind | Use for this MTO |
|---|---|---|
| **B224-6-44-0005-9900 Piping Material Specification**, pp. 1261–1395 (131 pp., text layer, tables). Classes in pack: A1A 1284–1291, A33A 1314–1321, A3A 1322–1330, A3K 1331–1335, A93A 1345–1351, A94A 1352–1359 (+ 15 other classes) | Spec tables per class: item, size range, schedule, material, rating, face, dim std | **All 6 workbook classes are covered.** This defines WHAT each row should be (attributes). It gives no quantities |
| B224-000-79-41-WSC-01 Welding spec charts, pp. 8090–8151 (the "piping class charts") | Welding/material family per class group | Base-material check only (A1A/A93A/A94A on p. 8094, A3A/A33A p. 8095, A3K p. 8126). No quantities |
| Process line schedules B068-020-02-LS-1111…1123 (COT), pp. 7549–7573. RT: B224-010-02-LS-1111/1112/1113, pp. 7720–7724 | Data-sheet tables: line no., service, size, class, from/to, design P/T | About 208 COT lines parsed (A1A 197, A3K 11) plus about 45 on rotated LS-1111 pages (7550–7553). RT lines are AA1A. **No line lengths.** No A93A/A94A/A3A/A33A lines: utility, OWS and CRWS line lists are absent |
| P&IDs B068-02-42-020-1111… COT, pp. 7377–7389 (index p. 7376). RT P&IDs around p. 7680 | **Raster** (4–23 words per page). Clean line art, readable by vision | Can count valves, spectacle blinds, end blinds and manways, and read line sizes. Not to scale: no lengths, elbows or most tees/reducers |
| Equipment Layout COT RT (p. 1068, 1:200), Approach Drawing (p. 1034, 1:2000) | Vector drawings | RT pipeline receipt area only. A few line numbers (48″-P-010-1104-AA1A, 30″-P-031-3101-AA1A). Not COT piping |
| "Sample Piping GADs", pp. 7643–7651 | Vector GADs | **Another job** ("REFER A849-085-83-41-10985", dated 2016). Not this project, so excluded |
| SOW/3D-modelling specs (pp. 926, 1040–1050, 1241–1255, 1414–1421, 7927–7939) | Text | Say that GADs, isometrics and MTO are **Contractor deliverables** extracted from the 3D model, i.e. the documents that would feed this sheet do not exist at tender stage |
| EIL standards 6-44-*/7-44-* (supports, flanges, gaskets; pp. 4148–6433) | Mostly scanned | Generic. No quantities |

**Not in the pack:** piping GADs/plot plan for COT, isometrics with BOM, an MTO or line list with lengths, a utility/OWS/CRWS line list, underground drainage layouts, and tie-in lists. I searched full text for "isometric" (43 pages): every hit is a requirement for the contractor to produce isometrics, never an actual isometric. The 13 "Bill of Material" hits on pp. 77–476 are contract-clause text.

## 3. Row sample (24 rows)

| row | item | needed | evidence found | type | fillable? | how | conf. |
|---|---|---|---|---|---|---|---|
| 9 | PIPE ½″ A1A S160 PE (m) | total length | PMS p.1287 "PIPE .5 .75 S160 … A106 GR.B PE" (attributes ✓) | spec | No | not in pack | – |
| 12 | PIPE 1½″ A1A XS **BE** (m) | length | PMS p.1287 "PIPE 1 1.5 XS … PE, SEAMLESS". **End type mismatch (BE vs PE)** | spec | No (attribute flag) | validate only | high (flag) |
| 22 | PIPE 20″(H) A1A STD, HOLD | length | PMS 16–28″ STD A672 ✓. No 20″ A1A line in the COT LS (sizes found: ¾–18, 24, 30, 46, 48). mm=450 wrong | spec + LS | No | not in pack | – |
| 25 | PIPE 46″ A1A XS, HOLD | length | PMS 40–48″ XS ✓. LS lists 1 A1A 46″ line, with no length | LS | No | not in pack | – |
| 30 | PIPE 1″ A3K **SCH 80S**, 20 mm | length | PMS p.1333 "PIPE 1 1.5 40S … A312 TP304". **Schedule and mm both wrong** | spec | No (flag) | validate only | high (flag) |
| 41 | PIPE 1½″ A93A XS PE | length | PMS p.1348 "PIPE 1 1.5 XS … PE" ✓. A93A = "AG & UG CBD, OWS…", no line list | spec | No | not in pack | – |
| 60 | ELBOW 45° 30″ A1A | count | none (needs GAD/iso) | – | No | not in pack | – |
| 100 | ELBOW 90° 46″ XS, HOLD | count | none | – | No | not in pack | – |
| 140 | RED TEE 48×30 A1A | count | P&ID p.7379: 30″ headers branch off the 48″ manifold (topology only) | raster P&ID | Partly | vision count of branch points | low |
| 160 | ECC RED 12×6 A1A | count | pump suctions on P&IDs, sizes not always shown | raster P&ID | Partly | vision count | low |
| 190 | WN FLANGE ¾″ 150# A1A | count | P&ID shows ¾″ PSV/vent connections, but most flanged joints come from GAD/iso | raster P&ID | Partly | count + rules (flanges per valve) | low |
| 215 | WN FLANGE 46″ 150#, HOLD | count | none | – | No | not in pack | – |
| 245 | WN FLANGE 18″ 300#, HOLD | count | PMS A1A has 300# WN 2–24″ (FLG/300) ✓ attribute | spec | No | not in pack | – |
| 260 | SO FLANGE 8″ A33A, HOLD (FF) | count | PMS A33A pp.1314–1321. No A33A line list | spec | No | not in pack | – |
| 276 | BLIND 6″ A1A (27 / `=0+27`, HOLD) | keep/check | none specific | – | Keep existing | – | – |
| **285** | BLIND W/ DAVIT ARM 24″ A1A (12/12) | count | p.7379 note 11: "MANHOLE … ON PIPE TOP AT THE END OF MANIFOLD" + "24″ MANWAY". 12 tanks 020-T-1001…1012 | raster P&ID note + tag list | **Yes (derived)** | 1 manway per tank manifold × 12 = **12 = matches R0/R1** | medium |
| **288** | BLIND 4″ A93A (48 / `=AQ288`) | count | p.7379 note 10: "4 NOS. OF 4″ SIPHON DRAIN WITH SUMP … FOR EACH TANK" | raster P&ID note | Plausible | 4 × 12 tanks = **48 = matches R0**. Link to blinds is my inference | low–med |
| 301 | SB (FIG 8) 2″ A3K **RF** | count | PMS p.1333 "FLNG.FIG.8 .5 8 … 150, FF". **Face mismatch** | spec | No (flag) | validate | high (flag) |
| 303 | SB (FIG 8) 2″ A1A FF | count | spectacle-blind symbols visible on P&IDs pp.7377–7389 | raster P&ID | Partly | vision count by size | low–med |
| 316 | SPCR & BLIND 3″ A93A, 200 mm | count | PMS p.1348 3″ in A93A is FLNG.FIG.8 (SPCR&BLND only 10–20″). **Item type and mm wrong** | spec | No (flag) | validate | high (flag) |
| 320 | GASKET 1½″ 150# A1A | count | derived from flanged-joint count, which is absent | – | No | not in pack | – |
| 380 | STUD BOLT ½″×55 A1A | count | needs flange count × bolts per B16.5 | – | No | not in pack | – |
| 433 | STUD BOLT 1-3/8″×210, AB "1-7/8″×385" | count | Y and AB disagree (also rows 432/434/435) | workbook | No (flag) | – | high (flag) |
| 454 | STUD BOLT ¾″×110 A94A | count | PMS A94A pp.1352–1359. No A94A lines anywhere | spec | No | not in pack | – |

## 4. Estimate (whole workbook, from the sample plus the inventory)

**Quantities (AQ/AT, 346 rows / 692 cells)**
- **Stated in the pack: 0 %.** No MTO, isometric BOM, line lengths, or project GADs.
- **Computable from drawings (vision count on raster P&IDs and notes): ~3–5 % of rows (≈10–18 rows).** These are the item families that P&IDs fix 1:1: davit-arm blinds, tank drain blinds, spectacle blinds/spacers (16 rows), some end blinds. Expected correctness against the contractor's MTO: **~50–60 %**. Two derived counts (r285 = 12, r288 = 48) reproduce existing values. The rest suffer because P&IDs omit the high-point vents and low-point drains, tie-ins and U/G scope that the contractor added at GAD/iso stage.
- **Absent: ≥ 95 % → `not_found`.** That covers all 41 MTR rows (pipe length), every elbow, tee, reducer, swage, coupling and cap (≈106 rows), WN/SO flanges (58), gaskets (47) and bolts (63). All of these require GADs/isometrics/3D-model MTO.
- The 21 existing rows (42 cells, including 4 formulas) should be kept untouched. They are useful as a regression check (2 of them are reproducible from P&ID notes).

**What the pipeline can do well instead: validate attributes (a different deliverable)**
- The PMS (pp. 1261–1395) covers all 6 classes. For the ~283 rows that are not bolts, item + class + size can be checked against the PMS for material grade, schedule, rating, face/end and dim std. Expected coverage **~90 %** of those rows, with high correctness: the PMS is a clean text table, so checks are deterministic.
- In my 24-row sample this found **4 PMS conflicts** (r12 end type, r30 schedule, r301 face, r316 item type). The workbook also has **40 rows** with internal inch/mm or bolt-size disagreement. Stud-bolt lengths need ASME B16.5 bolt tables, which are not in the pack: the pipeline could apply them as built-in rules.

## 5. Risks / pitfalls

1. **The workbook is the contractor's own MTO (R0/R1).** Its quantities come from the 3D model. A tender pack cannot reproduce them, and filling R0/R1 with P&ID-derived numbers would mix revisions and overwrite or contradict contractor data. Write only to an empty "pipeline" column, or report as a check.
2. **Raster P&IDs.** The text layer has only 4–23 words per sheet, so counts need vision. Symbols are clean, but sizes on small items (vents/drains marked "H") are often implied.
3. **Two projects in the pack.** Job B068 (COT basic design, unit 020) and B224 (RT, unit 010, class prefix "AA1A"). The PMS is titled Rajasthan Refinery/Pachpadra (same job B224). The "Sample Piping GADs" belong to job A849 and must be excluded.
4. **Scope split:** remarks "Transferred to U/G ows/crws" and "REST QTY TO BE U/G CBD LINED" mean part of each quantity sits in another MTO, so double counting is likely if P&ID totals are used directly.
5. **HOLD rows (20):** the value is intentionally undecided, so they should stay `not_found` even where evidence exists.
6. **Units:** MTR vs NOS. For bolts, NOS = studs, not sets. Bolt quantities = Σ(flanged joints × bolts per joint), which is absent.
7. **Line schedule LS-1111 (pp. 7550–7553) is rotated/scrambled text**, which needs a re-extraction with a rotation fix.

**To raise accuracy, request from the client/contractor:** piping GADs and plot plan for COT; the isometric index plus isometrics with BOM (or the 3D-model MTO report); the utility/OWS/CRWS/CBD line list; U/G piping layouts; and the tie-in list. **Pipeline features:** a PMS-driven attribute validator (high value, feasible now); vision symbol counting on P&IDs (spectacle blinds, valves → flange/gasket/bolt sets); a rotated-table fix for LS-1111.
