# Evidence audit: INSTRUMENTATION BOQ/MTO vs Afcon pack (v 38ef30e8…)

Read-only audit. Every count below comes from the stored words.json text layer, the DB, or a page render I looked at. Estimates are marked as estimates.
Note: the Eidos API on port 8600 was **down** during this audit (`curl` exit 7). I used DB `pages.full_text` ILIKE searches and words.json in place of `/api/evidence/search`.

## 1. Workbook

- File: `HRRL_BOQ Template/INSTRUMENTATION/XXXX-XX-IN-MTO-XXX-XXXX-RX_Instrumentation BOQ_MTO.xlsx`
- One sheet, `Instrumentation-BOQ_MTO`, dims A2:J301, **299 merged ranges** (confirmed). Header is on row 5: A Sr No, B Description, E UoM, **F = Quantity COT Area, G = Quantity RT Area**, H Remarks. Columns I and J are empty.
- **231 rows have a unit**, so there are **462 target cells** (F+G). UoM mix: Nos. 175, Meters 33, M 12, Mtrs. 8, Sets 3. About 175 rows are counts and about 56 are lengths (cable, tubing, tray, duct, steel, earthing, conduit).
- **No formulas.** The only existing values are rows 34–36 (2.1.1 Density meter, 2.1.2 Viscosity meter, 2.1.3 PI with diaphragm seal) = 1/1. They agree with the pack: COT `020-DT/DI-1801` (p.7538) and RT `010-DI/DX-1201` (p.7709). That leaves **456 cells to fill**.
- Remarks carry constraints. H19: "count … excludes the Loop powered indicator pertaining to the TFMS system". H22: "5 wireless antennas and 16 wireless transmitters have been considered". H34–H63: "mounted on SKID … in scope of Ms. Emerson". H119: panels supplied by MEIL.
- Hierarchy quirks:
  - Row 1.9.4 (skin TE) and row 20.5 (450 mm tray) have no unit.
  - Sr "3" is used twice (rows 64 and 66). There is no section 5. Section 4 has items numbered 4.1.x with no 4.1 parent.
  - The same item appears under different parents (RADAR LEVEL at 1.6 and at 1.14.1; PRESSURE INSTRUMENTS at 1.2 and at 1.14.2; LOOP POWER INDICATOR at 1.10 and at 1.14.4; JB at 1.14.7, 2.x and 14.x).
- Descriptions are installation scope ("Receiving and transportation … Installation of …"). A value means **number of items or metres to install**, not supply.

Unit rows per section: 1 Field instruments 22 · 2 Analyser skids 26 · 3 Gas detection 8 · 4 FAS 13 · 6 Misc 5 · 7 CCTV/PIDS 8 · 8 IA manifold 1 · 9 PLC 6 · 10 Panels 2 · 11 Valves 7 · 12 Hook-up 23 · 13 Tubing 1 · 14 JBs 4 · 15 Cables 28 · 16 OFC 4 · 17 Conduit 1 · 18 Earthing 3 · 19 Steel 14 · 20 Trays 7 · 21 Canopies 5 · 22 Glands 8 · 23 MCT 8 · 24 VHF 5 · 25 ACS 6 · 26 CCTV 9 · 27 Paging 7.

## 2. Evidence inventory

| Source | Pages | Kind | Use for this BOQ |
|---|---|---|---|
| SPCBDEP-002 "HRRL COT MUNDRA" (unit **020**, job B068): instrument **process data sheets** for PI/PT, TE, LT, ROSOV, PSV, MOV, gas detector, density, flame arrestor, flow, control valve | 7390–7548 | vector text, PDSIS-generated tables, tags per column | **Main source.** Tag counts per type for COT. |
| Data-sheet indexes DSI-2000…2012 | 7390, 7410, 7421, 7441, 7455, 7470, 7501, 7537, 7540, 7542, 7546 | vector table | List **data-sheet numbers + number of sheets**, **not tags**. |
| BDEP-001 "HRRL COT MUNDRA-RT" (unit **010**): PI/PT, TE, FE/FT, SRV, PSV, gas, density, MOV data sheets | 7690–7719 | vector text | RT counts. There is **no index** and **no level, ROSOV or control-valve data sheets** in RT. |
| P&IDs COT (B068-02-42-020-11xx) | 7377–7389 | vector drawings with **text outlined (no text layer, 8–20 words/page)**. Legible at 200 dpi (I checked p.7380: "AE/AT 1205", "MOV 1209", "PSV 1202" are clear) | Vision/OCR only. Would be the cross-check source for TI, thermowells, manifolds and any untagged items. |
| P&IDs RT (B224-02-42-010-11xx) | 7675–7680 | same | same |
| B224-020-16-51-MD-9900 typical drawings, incl. **TFMS system configuration "typical for one tank"** (SK-12) and wireless architecture | 2496–2504 | vector drawing | Per-tank multipliers for 1.14.x. |
| B224-020-16-51-DS-9900 PLC data sheet | 2505–2529 | form | Cabinet QTY column is **blank** (for the bidder). Says "One number of Printer". |
| SOW-9900 (Instr. Part-I), SOW-9900A (RT pipeline instr.), SOW-9900B (Telecom), SOW-9900C (PSS) | 2692–2751 | spec text | A few stated numbers (VHF 25, static radio 2, portable HC detectors 5). The PSS "INDICATIVE BILL OF MATERIAL" has an empty QUANTITY column. |
| SP-9900 job spec Part-I (169 pp.), SP-9900D/E/F density / SRV / autosampler specs, SL-9900 spare philosophy | 2318–2562 | spec text | Technical requirements only, no quantities. |
| FAS data sheet B224-000-16-50-DS-0480 | 8472–8476 | form | Device types only, no counts. |
| Annexure-01 BDEP-001 change list (HAZOP) | 7652 | table | Rev deltas for RT (alarms, pigging pump added). |

**Not in the pack.** These are all listed as *contractor deliverables* in the SP-9900 / VDR-9900 / SOW pages (2369–2372, 2712–2713, 2727, 2740):
- instrument index
- I/O list ("Contractor shall prepare the I/O list based on the approved P&IDs", p.2713)
- instrument cable schedule
- JB / tubing schedules
- instrument location plans
- cable tray/duct layouts
- hook-up drawings and BOM
- loop diagrams
- FAS / CCTV / paging / ACS layouts with device counts

Searching `full_text` for "JB schedule" and "cable tray layout" returns 0 hits. "cable schedule" (22 pages) and "instrument index" (5 pages) appear only as requirement text.

## 3. Row sample (24 rows)

Counting method: unique tags in the data sheets per unit (020 → COT, 010 → RT), classified by function letters, with **DELETED columns excluded** (see Risks).
Confidence = how sure I am that the number is what the evidence supports. Section 4 covers how close that is to the final BOQ truth.

| row | item | needed | evidence found (doc, page) | type | fillable? | how | COT / RT | conf. |
|---|---|---|---|---|---|---|---|---|
| 6 (1.1) | Pressure gauges | count of local PI | DS-2016…2023 pp.7396–7407 (COT); DS-2011/2013 pp.7690–7694 (RT); e.g. "020-PI-2201 INSTRUMENT AIR" | vector DS | yes | count tags = PI only | **31 / 6** (lead verified) | high (vs pack) |
| 7 (1.2) | Pressure instruments (PT) | PT excluding TFMS tank PTs | COT PT/PI ×18 (pp.7396–7403); RT PT, PT/PI(+PAL/PAH/PALL/PAHH) ×16 (pp.7690–7694) | vector DS | yes | count tags | **18 / 16** | med-high |
| 8 (1.3) | DP instruments | PDT | COT 020-PDT/PDI/PDAH-1627…1630, 2009, 2010; RT 010-PDT-1301/1302 (p.7695) | vector DS | yes | count | **6 / 2** | high |
| 9 (1.4) | DP (flow) transmitters | orifice FT | DS-2316 p.7543 "ORIFICE", 020-FE/FT/FIC-1601…1603 | vector DS | yes | count + type note | **3 / 0** | med-high |
| 10 (1.5) | Ultrasonic flowmeter | USM | DS-2318 p.7544 "ULTRASONIC" FE/FT/FIC-1801/1802/1804; RT DS-2312 pp.7699–7700 FE/FT/FQ-1201…1203 | vector DS | yes | count + type | **3 / 3** | high |
| 11 (1.6) | Radar level (non-TFMS) | radar LT not on TFMS tanks | DS-2223 p.7438 020-LT-2301/2302 on V-1001, "RADAR TYPE LEVEL INSTRUMENT" | vector DS | yes | count | **2 / 0** | medium (split vs 1.14.1 is a judgement) |
| 12 (1.7) | Level switch tuning fork | LSHHH/LAHH | p.7422 "INDEPENDENT HARD WIRED LEVEL SWITCH TUNING FORK TYPE"; 020-LSHHH-1101a…1403a (12) + 020-LAHH-1901a | vector DS | yes | count | **13 / 0** | med-high |
| 13 (1.8) | Level gauges reflex/transparent | LG | none in BDEP. DS-0001 p.7668 is a generic "Gage Glasses & Cocks" form without tags | – | no | P&ID vision only | – | – |
| 15 (1.9.1) | Bimetallic TI with thermowell | local TI | RT 010-TI-1103 (p.7696); COT: no TI-only tag | vector DS | partial | count | **0? / 1** | low for COT (local TIs are probably on the P&IDs without a DS) |
| 16 (1.9.2) | Test thermowell | TW | nothing tagged | – | no | P&ID vision | – | – |
| 17 (1.9.3) | Temperature element | TE | RT 010-TE-1201…1206 (p.7697); COT 020-TE/TI-1801 on P-1804 (p.7416) | vector DS | yes | count | **1 / 6** | medium |
| 18 (1.9.4) | Skin TE (no unit in workbook) | – | p.7696 "SKIN TEMPERATURE MEASUREMENT" for 010-TT/TE/TI-1102 | vector DS | n/a (no unit) | – | (0 / 1) | – |
| 19 (1.10) | Loop power indicator | LPI | no tags. Remark says it excludes TFMS | – | no | – | – | – |
| 20 (1.11) | Temperature transmitters | TT | RT 010-TT/TE/TI-1101, 1102, 1207 (pp.7696–7698); COT none | vector DS | yes | count | **0 / 3** | medium |
| 21 (1.12) | Wireless instrument | WT count | only architecture (p.2501): "NUMBER OF GATEWAYS SHALL BE AS PER VENDOR DESIGN". Remark H22 says 16 | – | no | not in pack | – | – |
| 24 (1.14.1) | TFMS radar level | primary + secondary LT per tank | pp.7422–7437: 12 crude tanks T-1001…1012 × 2 + T-2001 × 2 + T-3001 × 2; SK-12 p.2503 "PRIMARY / SECONDARY LEVEL GAUGE (TYPICAL FOR ONE TANK)" | vector DS + drawing | yes | count | **28 / 0** | med-high |
| 25 (1.14.2) | TFMS pressure | tank PT | DS-2011…2014 pp.7391–7394: 020-PT-1101…1403 on T-1001…1012 (PT-1501/2401/2501 DELETED) | vector DS | yes | count | **12 / 0** | high |
| 26 (1.14.3) | Multipoint TE | tank MTE | p.7411 "MULTI POINT RTD TEMPERATURE SENSOR … WATER CUT PROBE": TE/TI-1101…1403 (12) + 1901 (T-2001) + 2001 (T-3001) | vector DS | yes | count | **14 / 0** | med-high |
| 27–28 (1.14.4/5) | TFMS TSI / power isolation switch | per gauge | SK-12 p.2503: one TSI + one power switch per primary and per secondary gauge; "POWER SWITCH AND TSI … AT GRADE FOR EACH TANK" | vector drawing (typical) | derived | typical × gauges | **28 / 0** each | low-med |
| 30 (1.14.7) | TFMS JBs | JB count | SK-12: per-gauge JB + PJB/IJB "ACTUAL NO. OF RIU … DECIDED BY TFMS VENDOR" | typical | weak | – | – | low |
| 66 (3) | HC point detectors | AE/AT | DS-2711…2723 pp.7502–7534: 35 tags − 3 DELETED; RT DS-2704…2706 010-GE/GAH ×3 | vector DS | yes | count | **32 / 3** | high |
| 73 (3.7) | Portable HC detectors | count | SOW-9900 p.2742 "5 nos. portable HC gas detectors with battery chargers" | spec text | yes | direct read | **5 / –** | medium (area split not stated) |
| 76–88 (4.x) | FAS devices | counts | DS-0480 pp.8472–8476 lists device *types* only | form | no | not in pack | – | – |
| 122 (11.1) | MOV gate | MOV | DS-2811…2816 pp.7471–7489 "MOV SHALL BE GATE VALVE TYPE": 80 tags − 16 DELETED | vector DS | yes | count | **64 / 0** | high |
| 123 (11.2) | MOV ball | MOV | RT DS-2801…2803 pp.7710–7719 "TYPE : BALL VALVE", 010-MOV ×26 | vector DS | yes | count | **0 / 26** | high |
| 125 (11.4) | Control valve globe | FV | DS-2416/2418 p.7547: 020-FV-1601… ×5 (pump minimum-flow). Body type not stated | vector DS | yes | count | **5 / 0** | medium |
| 126 (11.5) | On-off (ball & butterfly) | ROSOV | p.7442 "ROSOVs SHALL BE TRIPLE OFFSET BUTTERFLY VALVES": 16 tags − 3 DELETED | vector DS | yes | count | **13 / 0** | high |
| 127 (11.6) | PSV | PSV | COT DS-2511…2525: 30 − 3 DELETED; RT DS-2511…2513 ×10 | vector DS | yes | count | **27 / 10** | high |
| 128 (11.7) | Surge relief valve | SRV | RT DS-2501 p.7701 010-SRV ×1 | vector DS | yes | count | **0 / 1** | high |
| 156 (13.1) | IA tubing ½" | metres | nothing (tubing schedule is a contractor deliverable) | – | no | not in pack | – | – |
| 159 (14.1) | JB Ex'e 24T | count | nothing (JB schedule absent) | – | no | not in pack | – | – |
| 165 (15.1.1) | IS 1P×1.5 cable | metres | p.2371 "instrument cable schedule shall show all instrument cables" (a requirement only) | – | no | not in pack | – | – |
| 229 (20.2) | Duct 800×300 | metres | "cable tray layout" 0 hits | – | no | not in pack | – | – |
| 266–267 (24.1/24.2) | VHF handheld / static radio | count | SOW-9900B p.2703 "Intrinsically Safe VHF Handhelds (25 Nos.)", "Static Radio (2 Nos.)" | spec text | yes | direct read | **25 / – ; 2 / –** | medium (area split) |
| 274 (25.2) | Full-height turnstile | count | p.2705 "Full Height Turnstile one each for Entry & Exit at Gatehouse" | spec text | yes | direct read | **2 / –** | low-med |
| 282 (26.1) | PTZ CCTV | count | p.2704: cameras by area, "exact location … decided during detailed engineering" | spec text | no | not in pack | – | – |
| 112 (9.3) | Colour printer | count | PLC DS p.2524 "One number of Printer shall be provided … DHDS-SRR" (wording copied from another project) | form | weak | direct read | 1 / – | low |

**Index vs data sheets (the check asked for):** the DSI indexes list **data-sheet numbers and sheet counts, not tag numbers**. So an index cannot give instrument counts; the tags are only in the data-sheet columns.
- Sheet counts match the pages in the pack, with two exceptions:
  - **DS-2016**: index says 6 sheets; the pack has 5 pages (pp.7396–7400, marked "1 of 5").
  - **DS-2219**: index says 1 sheet; the pack has 2 identical pages (7435 and 7436). This is a duplicate, and counting it naively double-counts 3 level tags.
- DS-2723 is used both for a gas detector sheet (p.7534) and for a density sheet (p.7539, "020-DI-2301 … DELETED").
- RT (BDEP-001) has **no index at all**.

## 4. Estimate for the whole workbook (456 open cells)

Derived from the section-by-section check above. Each row is assigned from what the sample showed for its section.

| Bucket | Cells | % of 456 | Rows |
|---|---|---|---|
| **Stated in the pack** (a number written in text) | ~6 | 1 % | 3.7, 24.1, 24.2, 25.2, 9.3 (COT only) |
| **Computable by counting tags in vector data sheets** (incl. ~12 justified "0" cells, e.g. RT has no tanks/ROSOV/CV) | ~42 | 9 % | 1.1–1.7, 1.9.1, 1.9.3, 1.11, 1.14.1–1.14.3, 3 (HC), 11.1–11.7 |
| **Derivable from typical drawing × count** | ~4 | 1 % | 1.14.4, 1.14.5 |
| **Computable only by vision on outlined-text P&IDs** (not done by the pipeline today) | ~10 | 2 % | 1.8, 1.9.2, 1.10, 1.12 (partly), 6.4/6.5 manifolds (≈1 per PT/DPT) |
| **Absent: must stay `not_found`** | ~394 | ~86 % | all bulk/length rows (12, 13, 15–20, 22, 23: 106 rows), JBs (14, 1.14.7, 26.4–26.6), skid internals (2.1.4–2.3.11, vendor scope), FAS (4), CCTV/PIDS (7, 26), paging (27), most ACS/VHF, PLC panels (9), canopies (21), misc (6) |

- **Fill rate with evidence:** ≈ **11 %** (~52 cells), or ≈ 13 % if P&ID vision is added. These are concentrated where the money is per item: field instruments and valves, which make up 34 of the 52.
- **Expected correctness of the filled cells, against the final BOQ:**
  - Valves and gas detectors: ~80–90 %. They are explicitly typed, and the DELETED columns are handled.
  - Pressure, level, flow and TFMS: ~65–75 % exact. This is the BDEP rev 0/1 (2020) tender basis; detailed engineering and HAZOP add or remove loops (p.7652 already adds a pigging pump for RT). Row split choices (1.6 vs 1.14.1, 1.2 vs 1.14.2, TE/TI as gauge vs element) are judgement calls.
  - Typical-derived rows (TSI, power switch): ~50 %.
  - Overall about **70 % exact**, and about 85 % within ±20 %.
- **Must stay `not_found`:** ≈ **86–89 %** of cells. The pack is a tender/BDEP set and does not contain the detailed-engineering MTO inputs (instrument index, I/O list, cable/JB/tubing schedules, layouts, hook-up BOMs). The pack itself says the contractor must produce them.

## 5. Risks / pitfalls (instrumentation-specific)

1. **DELETED columns.** Whole series 1501, 2401 and 2501 are DELETED in every COT data-sheet type (PT, TE, LT, ROSOV, PSV, MOV, AE). MOV 1901–1908 and 2001–2005 are also deleted. A tag regex over the data sheets overcounts:
   - MOV 80 → 64
   - PSV 30 → 27
   - AE 35 → 32
   - ROSOV 16 → 13
   - PT 15 → 12

   The pipeline must read column status, not just tags.
2. **Composite tags.** `020-PT/PI-1601` is one transmitter, not one PT plus one PI. The DB `entities` table already splits these wrongly. For pages 7390–7548 and 7683–7719 it holds 20 bare "PI-xxxx" entities, which are really PT/PI transmitters, plus 19 "TI", 6 "FIC", 7 "PDAH" and 10 "LAHH" fragments. Composite tags like AE/AT, TE/TI, LT and ROSOV are **missing** as unit-prefixed entities. A naive entity count for "pressure gauges" would be wrong. Classify on the full function string: PI-only means a gauge.
3. **Truncated tags in the data-sheet cells.** Level tags are cut off by the cell width, e.g. "020-LT/LI/LAL/LAH/LAHH/ILT/I" with "LI-1101" on the next line. A regex misses them. Count per column using LOCATION/SERVICE, or rebuild the tag across lines.
4. **Duplicate pages and number collisions.** DS-2219 appears twice (p.7435 and p.7436). DS-2723 is used for both gas and density sheets. Index sheet counts disagree with the pages (DS-2016). Dedupe by tag, not by page.
5. **Same item under different parents.** Radar at 1.6 and 1.14.1, PT at 1.2 and 1.14.2, LPI at 1.10 and 1.14.4 (remark H19 says it excludes TFMS). Tank-mounted instruments on TFMS tanks belong in 1.14.x, so each tag must be allocated once.
6. **Area mapping.** Unit 020 = COT and unit 010 = RT works for the BDEPs. The spec-text counts (VHF 25, portable detectors 5, turnstiles) give no area, so they are COT by inference only. RT zeros (no tanks, ROSOV or CV data sheets) are inferred from absence, which is weaker than a positive statement.
7. **BDEP vs detailed engineering.** The data sheets are basic-design "process data sheets". Untagged items such as gauges on instrument-air headers, test thermowells and local TIs live on the P&IDs. Those P&IDs are vector drawings with outlined text, so the pipeline sees no tags (DB summary: "0 tagged items"). They are legible at 200 dpi, so OCR/vision on pp.7377–7389 and 7675–7680 is the cheapest accuracy gain.
8. **Skid scope.** Section 2 items are vendor-skid internals (remark "in scope of Ms. Emerson"). The pack's density, SRV and autosampler specs (2530–2562) give no component counts. The existing 1/1 values are correct at the skid level only.

**To raise accuracy, request from the client/contractor:**
- instrument index (with area/unit)
- I/O list
- instrument cable schedule and JB schedule
- instrument and cable-tray layouts
- hook-up drawings with BOM
- FAS / CCTV / paging / ACS device layouts
- IFC-revision P&IDs
- the TFMS vendor's RIU/IJB/PJB configuration

**Pipeline features that would help:**
- read data-sheet columns with DELETED detection
- treat a composite tag as one instrument
- read type notes per sheet (gate/ball/butterfly, orifice/ultrasonic, radar, tuning fork)
- OCR the outlined-text P&IDs
- multiply typical drawings by count (TFMS per-tank typicals)
