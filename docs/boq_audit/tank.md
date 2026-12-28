# TANK MTO — evidence audit (read-only)

Workbook: `~/Workspace/Intics/Clients/Afcon/HRRL_BOQ Template/TANK MTO/Tank MTOs_TemplateE.xlsx`
Pack: version 38ef30e8 ("Afcon-File"). The evidence-search API (port 8600) did not answer (`curl` returned HTTP 000), so all lookups were done with SQL over `pages.full_text` and `information_objects`, `words.json`, and by viewing pages rendered from `source.pdf`.

## 1. Workbook

| Sheet | Range | Content | Target cells | Already filled |
|---|---|---|---|---|
| Sheet1 | A2:K77 | BID vs POST BID (NOW) weight in kg for each component, with material (D/F) and remarks (G). Three blocks: Crude oil tank 66 m × 20 m (rows 5–21, qty 12), Crude water drain tank 20 m × 12.5 m (rows 32–46, qty 1), Surge relief tank 16 m × 11.25 m (rows 57–70, qty 1). There is **no fire-water tank block**. | C (BID) and E (NOW) per component: 47 component rows | **Yes, all filled.** 45 BID values and 44 NOW values (C23 and E38 are empty). These cells are for checking, not filling. |
| COT tank weight | A1:E31 | One row per detail drawing of 020-T-1001~1012, rows 3–27; WEIGHT(kg) in column C is empty; "Total Weight" in row 28 has no formula | 25 rows + 1 total | no |
| SHEET-1 FWT | A1:C33 | Detail drawings for 020-T-4001/4002, rows 3–14 | 12 + 1 total | no |
| SHEET-2 SRT | A1:C35 | Detail drawings for 020-T-3001, rows 3–16 | 14 + 1 total | no |
| SHEET-3 CWDT | A1:C17 | Detail drawings for 020-T-2001, rows 3–16 | 14 + 1 total | no |

- **Targets:** 65 per-drawing weight cells (kg, for one tank) plus 4 "Total weight" cells. Sheet1 is filled already, so for Sheet1 the question is what evidence supports BID and NOW.
- **Formulas to keep (20):** C24, E24, C26, E26, C49, E49, C51, E51, C74, E74, C76, E76 (SUM and quantity), I23, I49, I50, I74, I75, K49 (`='SHEET-3 CWDT'!C17/1000`), K74 (`='SHEET-2 SRT'!C17/1000`), and K23 (`=#REF!/1000`). K23 is broken: by analogy with K49 and K74 it should point to `'COT tank weight'!C28`. The C17/C28 totals that K49 and K74 read are empty, so those formulas currently return 0.
- **Workbook anomalies:**
  - E12 = 2,345.6 and E13 = 660.09 for the "10 thk × 66000 dia" courses. A full course weighs about 32.6 t at 2.0 m height or about 40.7 t at 2.5 m, so these values are probably entry errors.
  - Several labels in column A disagree with the values beside them. CWDT: label "80×80×10", ET-0001 says 75×75×10. SRT: label "75×75×6", ET-0001 says 50×50×6. The BID value matches the ET-0001 size exactly (see §3), not the label.

## 2. Evidence inventory (tanks)

| Doc | Pages | Kind | Useful content |
|---|---|---|---|
| B224-020-80-43-DS-3001 rev C — MDS crude storage tank 020-T-1001~1012 | 8456–8458 | **Raster drawing** (only 20–43 words, from the title block; p.8457 has 244 words) | Shell-course table (36/30/24/24 thk × 2500; 20/16/12/10/10 × 2000), 66000 ID, annular 12 thk 1320 wide (min), bottom 10 thk, curb L100×100×10, WG-1/WG-2 details, nozzle and manway schedule, "APPROX. EMPTY WEIGHT = 1480000 KGS", and on p.8457 Table-1 of the floating roof (deck T = t = 6, rim heights h1–h8, thicknesses, leg count per radius, ISMC150 rafters) |
| DS-3002 rev D — CWDT 020-T-2001 | 3251–3252 | Raster | Courses 14/10/10/8/6/6 × 2000 + 6 × 1300 (13300 H), 20000 ID, annular 12 thk 840 wide, roof 6 thk at 1:12, curb 75×75×10, "APPROX. EMPTY WEIGHT = 123000" |
| DS-3003 rev D — SRT 020-T-3001 | 3249–3250 | Raster | Courses 12/8/6/6/6 × 2000 + 6 × 2100 (12100 H), 16000 ID, annular 800 wide, curb 50×50×6, 24 anchor chairs (M42), "EMPTY WEIGHT = 77000" |
| DS-3004 rev B — FWT 020-T-4001/4002 | 8454–8455 | Raster | Ten courses × 2000: 16/16/14/14/12/10/10/8/6/6; 22000 ID × 20000; 48 anchor chairs (M60); 3 wind girders; "EMPTY WEIGHT = 200000" |
| B224-020-80-42-ET-0001 Engineering Table | 3233–3236 | **Vector text** (433–860 words) | For each tank: ID × H, S1…Sn thicknesses, minimum course widths, curb angle, wind-girder sizes ("1000X1200X12 & 150X300X12"), and "APPROX ERECTION WEIGHT PER ITEM (Kg.)" of 1480000 / 123000 / 77000 / 200000. p.3235 adds: "ERECTION WEIGHTS … ARE APPROXIMATE AND SHALL NOT FORM BASIS OF QUOTATION" |
| Tank job specification | 3183 | Text | Unit weight in MT: 1480 / 123 / 77 / 200; qty 12 / 1 / 1 / 2 |
| B224-020-80-42-VDR-9900 Vendor Data Requirements | 3176–3177 | Text | Lists **as post-order vendor deliverables** the very drawings named in the weight sheets: "BOTTOM AND ANNULAR RING LAYOUT", "SHELL PLATE LAYOUT", "ROOF STRUCTURE … ASSEMBLY", "FLOATING ROOF ASSEMBLY", spiral stairways, wind girders |
| EIL std 7-68-0668 / 0669 / 0670 — Cone roof structural arrangement | 5131 / 5132 / 5133 | Scanned | **Stated roof-structure weights:** "WT. OF ROOF STR. FOR 17.0 m Ø TANK = 6.50 T", "20.0 m Ø TANK = 8.78 T", "23.0 m Ø TANK = 15.02 T" |
| EIL std 7-13-0040 stairway; 7-13-0013 handrail; 7-13-0016 rolling ladder; 7-13-0031 legs; 7-13-0032 pontoon manhole; 7-12-0023 pipe davit; 7-13-0012 name plate | 5096–5103, 5147–5153, 5086–5090, 5219, 5154, 6644–6646, 5146 | Scanned | Dimensioned details only; no weight boxes on the stairway pages I checked (5096–5099). A take-off is possible but rough. |
| BDEP process data sheets B068-020-02-DS-1701… | 7348–7356 | Text | Process data only, no weights |

**Not in the pack (that the rows need):**
- None of the 65 drawings named in the weight sheets is in the pack: the per-component layout and detail drawings ("SHELL PLATE LAYOUT AND DETAILS", "ROOF RAFTER LAYOUT", "BULK HEAD AND DECK RIM", "GAUGER'S PLATFORM", and the rest). "020-T-1001~1012" and the like are **item tags**, not drawing numbers. In the pack these tags appear only on the MDS, the ET, the job spec, the P&IDs and the BDEP sheets. A full-text search finds 0 hits for "BOTTOM PLATE LAYOUT", "DECK RIM", "GAUGER" and "WEIGHT BREAK"; the only "SHELL PLATE LAYOUT" hit is the VDR list on p.3177.
- The contractor's post-bid GAD that the NOW column cites ("Shell plate width changed as per latest GAD") is not in the pack. The pack is the tender set: every MDS is "REVISED & ISSUED FOR BIDS" and stamped "THIS MDS IS ISSUED ONLY FOR INFORMATION PURPOSE".
- No nozzle, manway or COD weight tables (API 650 tables are not in the pack), and no foam, spray-ring, anode or vent details.
- Pipeline gap: on p.8456 and p.3251 only `rules` (title-block) objects were extracted; the shell-course table and the empty weight on those raster sheets were not captured. They can be read only by vision or from ET-0001's text layer.

## 3. Row sample (24 rows)

Calculation used throughout: weight = π × (ID + t) × h × t × 7850 kg/m³ for each shell course; disc and ring areas × t × 7850 for plates; a 50–60 mm projection was assumed. All "calc" numbers are my own arithmetic on the stated dimensions.

| Sheet / row | Item | What is needed | Evidence found | Type | Fillable? | How | Conf. |
|---|---|---|---|---|---|---|---|
| COT r4 | Shell plate | Weight of 9 courses | DS-3001 p.8456 "THK. OF SHELL COURSES": 2500 × 36/30/24/24, 2000 × 20/16/12/10/10; ET p.3233 "S1=36, S2=30,S3=24…" | raster MDS + vector ET | yes | calc: **685.5 t** (36-thk course 146.6 t vs BID 148.4; 30-thk course 122,130 = NOW 122,129.7) | high (pack basis) |
| COT r3 | Bottom plate | Annular + bottom plates | p.8456 "12 THK. ANNULAR PLATE 1320 WIDE(MIN.)", "10THK.BOTTOM PLT." | raster MDS | yes | calc **274.7 t** (NOW 290.4, BID 340.2) | medium (±10%; laps and sketch plates not modelled) |
| COT r20 | Top deck plate | Deck area × 6 mm | p.8457 Table-1 "TOP DECK PLATE T 6", "RIM GAP g 200" | MDS text layer | yes | calc **159.2 t** | medium-high |
| COT r21 | Bottom deck plate | Deck area × 6 mm | p.8457 "BOTTOM DECK PLATE t 6" | MDS text | yes | calc **159.2 t** | medium-high |
| COT r18 | Bulk head and deck rim | Rims and bulkheads | p.8457 h1..h7 = 976…820, outer rim 12 thk, inner rims 5 thk, radii 32.8/27.8…2.8 | MDS text | partly | calc rims ≈ 37.1 t; bulkhead count unclear ("COMPARTMENTS … 28 / 20 / 16") | low-medium |
| COT r19 | Roof rafter | ISMC150 rafters | p.8457 "No. OF RAFTERS (ISMC-150)" counts 84/80/64/48/32 | MDS text | partly | ≈ 308 × 5 m × 16.4 kg/m ≈ 25 t (rafter lengths assumed) | low |
| COT r17 | Leg support | 4" SCH80 legs | p.8457 legs per radius 3/10/16/24/28/36/42 (= 159), "PIPE LEG SIZE = 4'' SCH80", sleeve 5" SCH40 | MDS text | partly | ≈ 10.6 t (leg length assumed to be 2 m) | low |
| COT r10 | Walkway / wind girder | WG-1 + WG-2 | ET "2 NO. OF WIND GIRDERS (1000X1200X12 & 150X300X12)"; p.8456 detail WG-1 L80×80×10 @1000 | vector + raster | partly | ≈ 36.5 t (NOW 39.3) | medium-low |
| COT r5 | Shell manway | Weight of 4 × 600 manholes | p.8456 "600 4 AS PER CODE SHELL MANHOLE+COVER+DAVIT" | raster MDS | no (count only) | API 650 manhole table not in pack | — |
| COT r6 | Shell nozzle | Nozzle weights | p.8456 schedule; many sizes "⊛ BY FABRICATOR" | raster | no | sizes are holds | — |
| COT r7 | Clean-out door | 4 × 900×1200 COD | p.8456 "900x1200 4 … CLEAN OUT DOOR"; p.8458 note 23 "BOTTOM REINFOREMENT PLATE 40THK" | raster | rough only | reinforcement-plate size not given | low |
| COT r11 | Spiral stairway | Stair weight | std 7-13-0040, scanned pp.5096–5103 (details only) | scan | rough only | take-off from standard | low |
| COT r13 | Gauger's platform | — | nothing found | — | no | not in pack | — |
| COT r15 | Pipe davit | — | p.8456 "HOLDS … 1) SIZE & CAPACITY OF PIPE DAVIT" | raster | no | HOLD | — |
| COT r22 | Pontoon / access manhole | — | p.8456 "500 ⊛ … MANWAY IN EACH PONTOON" (quantity by fabricator) | raster | no | — | — |
| FWT r4 | Shell plate | 10 courses | DS-3004 p.8454: 2000 × 16/16/14/14/12/10/10/8/6/6, 22000 ID | raster | yes | calc **121.6 t** | high |
| FWT r3 | Bottom plate | — | p.8454 "12THK. ANNULAR … 840MM WIDE", "10 THK. BOTTOM PLT." | raster | yes | calc **31.4 t** | medium |
| FWT r5 | Roof plate | 6 thk cone at 1:12 | p.8454 "ROOF PLATE 6THK." | raster | yes | calc **18.1 t** | medium-high |
| FWT r6 | Roof structure | — | std 7-68-0670 p.5133 "23.0 m Ø TANK=15.02 T" | scan, stated | yes (stated) | direct read (figure is for 23 m; the tank is 22 m) | medium |
| SRT r8 | Shell plate | 6 courses | DS-3003 p.3249: 2000 × 12/8/6/6/6 + 2100 × 6 | raster | yes | calc **35.0 t** (Sheet1 BID shell total 33.0, NOW 34.5) | high |
| SRT r7 | Bottom plate | — | p.3249 "12THK. ANNULAR … 800MM WIDE" | raster | yes | calc **16.8 t** (BID 16.2, NOW 19.6) | medium |
| SRT r9 | Roof plate | — | p.3249 "ROOF PLATE 6THK." | raster | yes | calc **9.6 t** (BID 9.84, NOW 10.71) | medium-high |
| SRT r5 | Roof structure | — | std 7-68-0668 p.5131 "17.0 m Ø TANK= 6.50 T" | scan, stated | yes (stated) | direct read (BID 4.45, NOW 9.20) | medium |
| CWDT r16 | Roof structure | — | std 7-68-0669 p.5132 "20.0 m Ø TANK= 8.78 T" | scan, stated | yes (stated) | direct read (BID 5.52, **NOW 17.37**) | medium |
| CWDT r4 | Shell plate | 7 courses | DS-3002 p.3251: 2000 × 14/10/10/8/6/6 + 1300 × 6 | raster | yes | calc **57.1 t** (BID 54.8, NOW 60.2) | high |
| CWDT r6 / r8 | Clean-out door, grounding lug / drip ring / name plate | — | COD 900×1200 × 1 on p.3251; nothing else | raster | no / rough | — | — |
| All 4 totals | Total weight | Sum of the rows | p.3233 and the MDS "APPROX. EMPTY WEIGHT" 1480000 / 200000 / 77000 / 123000 | vector + raster | cross-check only | the total should be a SUM of the rows; EIL's figure is explicitly approximate | — |

**Sheet1 BID vs NOW, checked against the pack:**
- **BID** comes from the pack's own bid-stage data with the same formula:
  - CWDT shell rows: 9870 / 9870 / 7895 / 5921 match my calculation to the kg.
  - SRT: 9478 / 6317 / 4737 match.
  - Curb angles: CWDT 695 = π·20.1·11.0 (75×75×10 per ET); SRT 230 ≈ π·16.1·4.5 (50×50×6 per ET).
  - However, BID uses the older heights of 12.5 m (CWDT) and 11.25 m (SRT): the top courses are 1500/1000 and 1250. The pack's rev D MDS and the ET give 13.3 m and 12.1 m.
- **NOW** comes from the contractor's "latest GAD" (2500-wide upper courses on COT, e.g. E9 = 81,407.6, which is the 20-thk course at 2.5 m). Only the courses that did not change can be reproduced from the pack. There is **no NOW evidence** in the pack.
- Totals:
  - COT: BID sum 1,414,596 (0.956 × the EIL empty weight); NOW sum 1,480,947 (1.001 ×).
  - CWDT: BID 111,068 (0.90 ×); NOW 135,177 (1.10 ×).
  - SRT: BID 67,736 (0.88 ×); NOW 95,166 (1.24 ×).

## 4. Estimate for the 65 per-drawing weight cells (plus 4 totals)

| Class | Rows | % | Expected accuracy |
|---|---|---|---|
| **Stated in the pack** (roof-structure weight in the EIL standards, FWT/SRT/CWDT) | 3 | 5% | Exact as stated, but the figures are for 17 m, 20 m and 23 m tanks under the standard, not fabrication weights: −30% to −50% against NOW for SRT and CWDT |
| **Computable, good** (shell × 4, bottom/annular × 4, cone-roof plate × 3, COT top and bottom deck × 2) | 13 | 20% | ±2% (shell) to ±10–15% (bottom and roof, because laps, sketch plates and overhang are not modelled) against pack-basis values. Against NOW: within about 10% for 10 of 13; the COT and CWDT shells differ more where the later GAD changed course widths |
| **Computable, rough** (COT wind girder, legs, rims/bulkheads, rafters; stairways × 4; peripheral handrail × 3; clean-out doors × 3) | ~14 | ~22% | ±25–40%, with assumed lengths and counts; only worth filling if labelled as an estimate |
| **Absent** (manways × 7, shell and roof nozzles × 6, name plate and grounding lug × 4, pipe davit × 3 (HOLD), roof platforms × 3, rolling ladder, gauger's platform, spray-ring support, foam support, foam board, anode supports, pontoon manhole, FR vent, deck drain, stilling well) | ~35 | ~54% | `not_found` |
| Totals (4) | 4 | — | Fill as a SUM of the rows; EIL's approximate empty weight serves as a cross-check |

- **Fillable with evidence: about 25%** (16/65) at good confidence, or **about 45%** if rough estimates are accepted. **About 55% must stay `not_found`.**
- **Expected correctness** of the filled values: against the pack basis, about 90% fall within 10%. Against the client's NOW (post-bid GAD) figures, about 60% fall within 10%. The rest differ because the GAD changed geometry, and the roof-structure standards give lower weights.
- **Sheet1:** 0 new cells are needed. BID is about 70% reproducible from the pack (shell, curb, roof plate and bottom rows; the lump sums such as "Floating roof 350000" and "Nozzles 1000" are allowances). NOW is about 0% evidenced, because its source document is not in the pack.

## 5. Risks / pitfalls

1. **The rows are post-order vendor drawings.** The VDR (p.3176–3177) lists shell, bottom and roof layouts, roof structure and floating-roof assembly as POST ORDER deliverables. A tender pack cannot contain their weights, so the sheet titles must not be matched to pack "drawings" by tag (020-T-…): the tag only identifies the tank.
2. **Revision drift.** BID uses CWDT 12.5 m and SRT 11.25 m; the pack's rev D MDS (06.10.2022) and the ET say 13.3 m and 12.1 m. NOW uses the later contractor GAD (2500 widths). A calculation from the pack will match neither column for the changed courses. Each filled value must carry its MDS revision.
3. **Raster MDS.** The tank data sheets are images. Extraction captured only the title block on p.8456 and p.3251, so shell-course tables and empty weights need vision or ET-0001's text layer. Vision misreads of small thickness and width figures would directly corrupt the weights.
4. **Approximate weights.** The EIL empty and erection weights are "approximate and shall not form basis of quotation" (p.3235). Do not copy them into the "Total" cells as if they were sums. The roof-structure weights in the standards are for the upper bound of each diameter range.
5. **Units and quantity.** The sheets are for one tank (COT qty 12, FWT qty 2); Sheet1 multiplies by quantity. Use t vs kg consistently: the standards state "T", the workbook uses kg. Use density 7850 and the mean diameter (ID + t), which matches the BID convention exactly.
6. **Workbook defects to flag:** K23 `#REF!`; E12 and E13 implausible; C17 and C28 totals empty, so K49 and K74 return 0; no Sheet1 block for FWT; column-A labels disagree with the ET curb-angle sizes.

**What would raise accuracy:**
- Request the contractor's post-bid GADs and the detail drawings listed in the VDR (shell, bottom, roof layouts; floating-roof assembly; roof structure; stairway; COD and manway details), ideally with their BOM and weight tables.
- Request the vendor weight summary or the DCI.
- Pipeline:
  - vision extraction of MDS shell-course tables;
  - a deterministic "geometric weight" calculator (shell, annulus, disc, cone) that records the evidence for each input;
  - a reader for the "WT. OF ROOF STR." boxes in the 7-68-06xx standards;
  - revision awareness when several MDS revisions or GADs exist.
