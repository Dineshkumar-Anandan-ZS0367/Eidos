# ELECTRICAL — evidence audit (HRRL BOQ vs Afcon pack 38ef30e8…)

Workbook: `HRRL_BOQ Template/ELECTRICAL/XXXX-XX-EL-MTO-XXX-XXXX-RX_Electrical BOQ_MTO.xlsx`
Method: openpyxl dump; SQL on `pages`/`toc_nodes`/`entities`; regex over `full_text`; page renders viewed
(7786, 7799, 7245, 6548, 1068). **The Eidos API on :8600 was not running** (curl → HTTP 000; nothing listening),
so no hybrid/visual evidence searches were made. SQL full-text search over all 10,706 pages was used instead.
OCR text of the scanned EIL standards is present in `full_text` (`scan_text` family) and was searched too.

## 1. Workbook

- One sheet, `Sheet1`, dimension **A1:K306** (not L). Header row 5: A Sr No | B DESCRIPTION | C UNIT | **D Qty** |
  E SCOPE OF SUPPLY | G–I prices (unit rate, in words, total) | J CONTINGENCY | K REMARKS. 15 merged ranges.
- **Target column: D (Qty) only.** **239 target rows** (rows whose unit column C has a value), rows 11–306.
  Units: `Nos.` 149, `No` 15 → **164 counts**; `Mtrs.` 45, `Mtr` 11 → **56 lengths (m)**; `Weight` **16**
  (tray-support steel sections, rows 224–239, unit given only as "Weight", no kg/MT); `Set` 2; `Cum` 1 (fire blocks, row 159).
- **D–K are completely empty: no values and no formulas** anywhere. Nothing to keep except the template text.
- Value meaning by section: LCS counts (rows 11–17, 7 rows); earth pits / links (20–24); earthing strip, Cu
  earthing cable, wire rope, GI wire in m (26–36, 42); earth bus bars, test links (38–41); HV/MV/LV/control/lighting
  cable lengths in m (45–85, 31 rows); single- and double-compression glands (87–113, 26 rows); lugs (115–150,
  33 rows, sub-headed "Control Cable Glands"/"Lighting Cable Glands" although parent item 8 says lugs);
  HV terminations (153, 155); trefoil clamps (156–157); fire blocks m³ (159); cable trays m (162–169),
  tray fittings Nos (172–219), tray cover m (221–222), support steel by weight (224–239); street-light poles
  (241); 9 LED fixture types (243–259); sockets/switches (261–266); lighting JBs (268–270); DBs (272–274);
  substation safety/tools/statutory items (277–306).
- Structure pitfalls (measured):
  - **15 serial-number collisions** (float storage): 2.1 (rows 20, 31), 5.1 (51, 60), 5.2 (52, 70), 5.3 (53, 82),
    6.1 (87, 96), 7.1 (101, 110), 8.1 (115, 124), 8.2 (116, 134), 8.3 (117, 146), 12.1 (162, 172),
    12.2 (163, 184), 12.3 (164, 196), 12.4 (165, 208), 12.5 (166, 221), 12.6 (167, 232). Also float noise
    (A68 = 5.18000000000001 …) and a text serial `'12..51'` (A222). **Key rows by row number, not by serial.**
  - **9 unit rows have no serial**: the LED fixture rows 243…259. The serial and type code ("LED-3:") are on
    the label row above and the unit sits on the description row below.
  - The same description appears under different parents: "100 X 10 mm GI strip" Outdoor (r26) vs Indoor (r28);
    every LV cable size appears 3× (cable m in section 5, lugs Nos in section 8, and glands by size in 6/7);
    lighting cable sizes in rows 81–85 (m) and 146–150 (Nos); "33000 Volts" under caution boards (r293) and
    under gloves (r298). Parent context is needed to tell them apart.
  - Template defects: r205 "300mm X mm X mm UNEQUAL TEE" (incomplete); r157 trefoil "33 kV (UE), A2XWaY" vs
    r45 "33 kV (E), A2XFY"; r272/273 "XX A" placeholders; r305 names substation "ESS-043", which appears
    **nowhere in the pack** (0 pages).

## 2. Evidence inventory (electrical, in the pack)

All electrical documents are **tender / FEED-level**. Electrical is EIL department **50** (filed under 16-50-…). It is not 17.

| Doc | Pages | Kind | Use for quantities |
|---|---|---|---|
| B224-020-16-50-SOW-9900 Scope of supply & work (Electrical) | 2151–2165 (15, text) | spec text | **Key document.** It says the contractor designs and sizes everything. It also gives one cable-tray estimate (see r165). |
| B224-020-16-50-SP-9900/9901/9902 job specs | 2172–2207 (text) | spec | design rules only |
| B224-020-16-50-LL-01/02 lists of std specs / installation stds | 2166–2171 | list | index only |
| B224-000-16-50-DS-1002…1039, -9890…9893, -0480 data sheets (HV/MV swbd, transformers, bus duct, cables, UPS, charger, motors, VFD, heat tracing, FA, PA, DG) | 7202–7263, 7625–7642, 7771–7808, 7975–8051 | data sheets (vector text) | ratings only. Fields such as "As per tender" and "____A (by Contractor)" hold **no quantities** |
| DS-1021 LED lighting fixture schedule | 8000–8009 | type catalogue | defines LED-3, IND-1, FLP IIC, ExnR-5, ST-4, FD-3 … (matches BOQ r242–259). **No counts.** |
| DS-1020 Electric Load Data | 7205–7206 | **blank format** | column headers only, no rows |
| DS-1022 HV swbd feeder details | 7998–7999 | blank feeder table | none |
| DS-B 1026 / 1027 MV/HV switchboard "hardware data sheets" | 7786–7808 (23 raster pages) | typical feeder schemes (viewed 7786, 7799) | per-feeder device lists, not a plant SLD |
| DS-5512 "Key single line diagram" | 7245 (raster, viewed) | DG-set SLD only | none |
| DS-1033 typical ECS I/O list | 7777–7785 | typical signals per feeder type | none |
| B224-999-16-50-DB-1001 Electrical Design Basis (selected options) | 8356–8401 (text) | design basis | rules (e.g. "LDB at each substation: Yes", earth electrode GI pipe) |
| Electrical design basis + amendment (B068 refinery, scanned) | 8196–8209 | scan | rules; mentions refinery SS-03, 10, 12 … (other project) |
| EIL std specs 6-51-00xx (cables, earthing 6-51-0084, lighting 6-51-0083, cable inst. 6-51-0082 …) | 3267–8648, scattered | scanned spec text | rules only |
| EIL std drawings 7-51-01xx / 02xx / 03xx (earthing, lighting, tray, motor cabling typicals) | 5585–7070 (1 page each, scanned) | typical details | rules. **7-51-0108 Table-A** maps tank diameter to the number of earthing connections (p6548, viewed). |
| BDEP equipment list B068-020-02-EL-1001 | 7344–7345 | equipment list | motor-driven equipment for COT (pumps, compressors, mixers) |
| ETP equipment list B224-020-17-42-EL-1001 | 2847–2855 | equipment list | ETP pumps, mixers, skimmers with "Nos." |
| Tank table (civil/tank scope) | 1700, 3183 | spec table | tank diameters (66 m ×12, 20, 16, 22 ×2) |
| B224-020-83-41-10034 equipment layout (RT pigging/pump house) | 1068 (vector, viewed) | indicative layout, 1:200 | no electrical; note says "TYPICAL/INDICATIVE … EPC contractor shall develop final layout" |

**Not in the pack, though the BOQ needs it** (checked by number and by full-text search):
- **COT Key SLD B224-020-16-50-00001 Rev B and overall area-classification drawing B224-020-16-50-06010 Rev D.**
  SOW p2164 lists both as attachments, but no page in the pack carries either number. SK-9900/9901/9902 block diagrams are also missing.
- **No cable schedule, drum schedule, load list with rows, earthing layout, lightning-protection layout, lighting
  layout, cable tray/trench route layout, electrical plot plan, or substation layout.** The SOW makes all of
  these contractor deliverables: p2160 "o. Preparation of electrical layouts such as … lighting layouts,
  cabling layouts, earthing layouts"; p2161 "y. Cable Schedules, drum schedules" and "preparation of bill of
  materials for cabling, lighting, earthing". The VDR (p7638–7639) lists "Cable schedule-Power, control…" and
  "Overall electrical cable tray/trench layout" as documents to be submitted after award.
- Equipment ratings and quantities are left to the contractor: SOW p2152 repeats "____A (current rating by contractor)" and
  "____KVA (power rating by Contractor)". p2154 adds "Contractor scope also includes measurement of soil resistivity at
  site and design of earthing system". p2162: the bid drawings are "based on preliminary electric load data and for
  guidance purpose only".

## 3. Row sample (25 rows)

| row | item | needed | evidence found (doc, page) | type | fillable? | how | conf. |
|---|---|---|---|---|---|---|---|
| 11 | LCS E2 FLP for HT motor | count of HV motors with LCS | SOW p2155: "VFD Input Feeder for 4 HT-0101 … mainline pump motors". These are "Owner's use" feeders in the P/L pump house. | spec text | partial | count HV motors = 4, but whether these LCS are in COT scope is unclear | low |
| 12 | LCS E2 FLP for LT motor | LV motors in hazardous area | BDEP EL p7345: "020-P-1001 A/B/C … 2W+1S", P-1004/1005/1006 A/B. Mixers "020-MX-1001 TO 1012 … *Nos. to be finalized". Area-classification drawing absent. | equipment list | partial | count motor tags (≥9 pumps + mixers TBD + ETP pumps). FLP vs industrial split not possible | low |
| 14 | LCS E2 industrial (L/R) | safe-area LV motors | same, no area classification | — | no | type split absent | — |
| 16 | LCP for air compressor | count | p7345 "020-K-1001A/B INSTRUMENT AIR COMPRESSORS (1W+1S) Part of 020-LZ-1001" | equipment list | yes (assumption) | 1 package (or 2 compressors) | low–med |
| 17 | LCS A1 for transformer | number of transformers | p2152 "____KVA (power rating by Contractor) … transformers". No count given. | spec | no | not in pack | — |
| 20 | Safety earth pits | count | p2154 "design of earthing system" by the contractor. No earthing layout. | — | no | not in pack | — |
| 24 | Additional earth pits for tanks | count | Std 7-51-0108 Table-A p6548 (D 65–75 m → "8 AT 45°", <15 → 2, 15–25 → 3). Tank diameters p3183/p1700: T-1001–1012 66 m, T-2001 20 m, T-3001 16 m, T-4001/4002 22 m. | scanned std + spec table | computable | 12×8 + 3 + 3 + 2×3 = **108 earthing connections**. The table gives connections, not pits, so "pits = connections" is an assumption. ETP tanks are excluded. | low–med |
| 26 | 100×10 GI strip, outdoor (m) | grid length | none | — | no | needs earthing layout | — |
| 32 | 1×70 Cu earthing cable (m) | length | std 7-51-0116 equipment earthing schedule p6551 (sizes only) | scanned std | no | rule only | — |
| 42 | 25×3 strip, lightning (m) | length | none (no LP layout) | — | no | not in pack | — |
| 45 | 1C×630 33 kV cable (m) | route length × runs | SOW p2162 "Exclusions 2.1 Supply, laying … of 33 KV incomer power cables up to 33 KV owner's land battery limit". The battery-limit-to-substation length is not given anywhere. | spec | no | not in pack | — |
| 48 | 3C×240 6.6 kV cable (m) | feeder lengths | Key SLD missing. Cable DS-1009 p8030 says "As per tender". | data sheet | no | not in pack | — |
| 51 | 3.5C×300 LV cable (m) | cable schedule | none | — | no | not in pack | — |
| 74 | 4C×2.5 control cable (m) | cable schedule | none | — | no | not in pack | — |
| 81 | 4C×25 lighting cable (m) | lighting layout | none | — | no | not in pack | — |
| 87 | M20 single-compression gland | 2 × cable ends | none (no cable schedule) | — | no | not in pack | — |
| 115 | lugs 3.5C×300 | cores × ends | none | — | no | not in pack | — |
| 153 | 33 kV termination 1C×630 | number of runs × ends | none (sizing by contractor) | — | no | not in pack | — |
| 159 | fire blocks (Cum) | cut-out volume | SOW p2157 "fire stops … for cable cut-outs in substation cellar" | spec | no | not in pack | — |
| 165 | 750 mm ladder tray (m) | total tray length | SOW p2162: "estimated length of cable trays shall be 650M approx. from COT substation to P/L PH". On the pipe rack, 750 mm trays: HT 2 + PCC/PMCC 5 + ASB/LDB/ELDB 3 nos. | spec text | partial | the stated 650 m is direct. 10 tiers × 650 m ≈ 6,500 m is a lower bound for one route (space for the pump-house contractor's cables). Plant-wide trays are absent. | low |
| 224 | ISMC 75 support steel (weight) | kg | none | — | no | not in pack | — |
| 243 | LED-3 fixture (Nos) | count | DS-1021 p8001 defines the type ("LED IND-1 … minimum rating of 20 Watts"). No quantity. | data sheet | no | type confirmed, count absent | — |
| 257 | LED ST-4 street light | count | DS-1021 (type only). Design basis p8392: street lighting control "Auto/Manual/Local". | data sheet | no | not in pack | — |
| 272 | Normal lighting DB | count | Design basis p8392 "LDB at each substation: Yes". SOW p2162 names one "COT substation". | design basis | partial | 1 (assumes one substation, and that the BOQ "DB" means the LDB rather than field lighting panels) | low |
| 289 | CO2 extinguisher 4.5 kg | count | SOW p2204 "portable type CO2 extinguishers, sand buckets … as per statutory regulations" | spec | no | statutory rule, no number | — |
| 302 | rubber mats, 33 kV panels | count | BOQ text: "in front of all HV & MV switchboards". The panel count is sized by the contractor. | — | no | not in pack | — |
| 305 | Illuminated SLD board | count | SOW p2155 lists "Illuminated SLD" under tools & tackles. One COT substation (p2162). | spec text | yes (inferred) | 1 | medium |

Sample result: 25 rows. **0 rows are stated directly as a quantity.** 6 rows have partial or computable evidence
(r11, r12, r16, r24, r165, r272, r305 are the candidates: 1 inferred at medium confidence, 5 at low or low–medium).
**18 or more rows: not in the pack.**

## 4. Estimate for the whole workbook (239 target cells)

| Class | Rows (est.) | % | Basis |
|---|---|---|---|
| **Stated in the pack** (a number that answers the row directly) | 0–1 | **≈0 %** | Not one BOQ quantity is written in any electrical document. The nearest is the 650 m tray estimate on p2162, which covers one route and needs interpretation. |
| **Computable from pack data plus a design rule or assumption** | ~10–14 | **≈4–6 %** | LCS rows r11–r16 (motor-tag counts from the BDEP/ETP equipment lists; type split unknown), r24 tank earthing (std 7-51-0108 × tank diameters), r165 (tray lower bound), r272–274 LDB/ELDB (1 per substation), r305 illuminated SLD (1), maybe r16 LCP. |
| **Absent** | ~225–229 | **≈94–96 %** | All 56 length rows (cables, strip, tray), all glands/lugs/terminations (≈61 rows), all 16 weight rows, fixtures, sockets, JBs, the earthing counts, and most statutory/safety items. They need a cable schedule, layouts and the Key SLD, which are contractor deliverables and are not in the pack. |

- **Expected correctness of the filled values: ~30–50 %.** None of them is read directly. Each rests on an assumption
  (one LCS per motor and its area type; connections = pits; one substation; the tray tier count for one route).
  Mixer counts are "to be finalized" in the BDEP itself. The 6.6 kV and HV motor scope is split with the pipeline contractor.
- **Fill ≈5 % of cells, correctness ≈40 %, not_found ≈95 %.** This domain is structurally unfillable from a tender pack.
  The tender says outright that the quantities are the contractor's job.

## 5. Risks and pitfalls

1. **Tender vs detailed engineering.** The SOW tells the bidder to develop the layouts, cable schedules and BOM (p2160–2161).
   Any number the pipeline produces for cables, glands, lugs or trays is an estimate. It should be flagged
   `not_found` unless a rule-based estimate is explicitly requested.
2. **False positives from data sheets.** Data sheets are full of numbers (40 kA, 33 kV, 48.2 °C, "3 nos. UPS
   power supply points", "2 nos. per substation" trolleys). None of them is a BOQ quantity. Feeder-type sheets
   (DS-1025, 1026/1027) list "QTY 1/2/3" per device per feeder. That is not a plant count.
3. **Wrong project or unit context.** The electrical design basis and its amendment are refinery documents (B068-999, substations
   SS-03, 10, 12, 23 …). Pages 7232 and 7625 are "Unit COMMON" (000). Mainline pump HV motors and feeders belong to the pipeline
   pump house ("Owner's use"). Do not count them into COT without a scope check.
4. **Scanned standards.** The relevant EIL standards (7-51-01xx earthing, 6-51-0084) are image-only with poor OCR, e.g.
   p6548 OCR lost Table-A entirely. A vision read is required to use the rule tables.
5. **Row identity.** 15 duplicated serials, unnumbered LED rows, and descriptions repeated across sections (cable m vs lug
   Nos vs gland Nos). A filler keyed on serial or description will write into the wrong row. Key on row number plus parent section.
6. **Units.** "Weight" has no unit (kg or MT). Lengths and counts are mixed under the same description strings.
7. **Double counting.** If layouts arrive later, avoid summing the same cable from both the cable schedule and the tray-fill
   or drum schedules. Glands and lugs are 2 per cable run (×cores for lugs). They should be derived from the cable schedule, not counted separately.

**What would raise accuracy (request from the client / Afcon):**
COT Key SLD B224-020-16-50-00001 Rev B; overall area classification B224-020-16-50-06010 Rev D; the electrical load list
(the filled DS-1020); and, if available from the EPC stage, the cable schedule and drum schedule, earthing and lightning
layouts, the lighting layout with fixture schedule counts, the cable tray/trench layout, the substation layout, and the
electrical plot plan with scale. With the cable schedule and layouts, about 70–80 % of rows become directly countable or summable. Pipeline features worth adding: rule-based derivation of glands and lugs from cable-schedule rows; a "design-rule estimate" output class kept separate from "stated"; and vision reading of scanned standard tables.
