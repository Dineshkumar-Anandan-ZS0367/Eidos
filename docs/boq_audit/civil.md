# CIVIL audit: CSA BOQ_STD_Format-R4.xlsx vs the Afcon pack (version 38ef30e8…)

Read-only audit. Sources: the workbook (opened with openpyxl, data_only=False), the Postgres `pages`/`toc_nodes` tables, per-page `words.json`, and page renders that I looked at (pp. 988, 1002, 1005, 1007, 3254, 3259). **The evidence-search API on :8600 was down for the whole audit (HTTP 000, connection refused)**, so I used SQL `ILIKE` over `pages.full_text` and the words.json files in its place.

---

## 1. Workbook

| Sheet | Range | Structure |
|---|---|---|
| **General Civil** | A1:BP169 | Header row 4. Rows 7–149 are items. Column C = unit. **Location columns D…BL = 61**. BM = Quantity, BN = "Units" (stray "MTR" in BN19–BN22 only), BO = Rate, BP = Amount (only BP19 has `=+BM19*BO19`). Row 6 holds column numbers (formula chain `=D6+1`…). |
| **GI** (ground improvement) | A1:W13 | 8 items (rows 6–13). Location columns C…S = 17 (16 named: TFA1–TFA5, Pump House, **Jetty**, Utilities, Fire Water, Foam Pump House, Control Room, Sub Station Building, Pipe Sleepers, Roads, Pipe Rack & Supports, Wall; S has no name). T = `=+SUM(Cn:Sn)` on rows 8–13, U = "MTR" on rows 8–13. Rows 6–7 (mobilisation, confirmatory soil investigation) have no unit or total, so they are lump sums. |
| **SOR_Note** | A1:J802 | Notes only, e.g. "The specs are indicative only, DCE needs to provide the specs as per the **Mecon**, TS". This is a generic template. GI's "Jetty" and "TFA1–5" columns and the pile diameters of 750/1000 mm come from another project and do not match this pack, which specifies 500 mm piles. |

**Target counts (I counted them):**
- General Civil: 105 rows have a unit in C (102 of them have description + unit; rows 99, 101, 104 and 137 have a unit but a blank description). 30 rows are description-only section headers. **Targets: 105 × 61 = 6,405 cells.** BM (Qty) for each row is a derived roll-up, not an independent target.
- GI: **8 × 17 = 136 cells** (or 6 × 17 = 102 if the two lump-sum rows are excluded).
- **Total: about 6,541 cells.** Most (row, location) pairs are logically not applicable, e.g. "WC" × "CULVERTS" or "Pile" × "GATES".
- What a value means: the unit in C. Units are Sq.m / Cub.m / m / Rm / MT / Nos.: areas (finishes, formwork, roofing), volumes (earthwork, concrete, blockwork), lengths (roads, fencing, pipes, piles), weights (reinforcement, structural steel, anchor bolts) and counts (doors, windows, sanitary fittings, furniture).
- **The only existing value is I63** (FBE TMT reinforcement × WARE HOUSE) `=94+75+102+82+77` (= 430 MT). Keep it. It is implausible for a 30×15 m PEB warehouse and looks like a scratch calculation. Also keep the row-6 numbering formulas, BP19 and GI T8:T13.

## 2. Evidence inventory (CIVIL)

**Key fact: of the 229 dept-81 "drawing" pages, 205 belong to the geotechnical report B224-020-81-47-GTD-9900 (pp. 1698–2150).** 204 of those carry fewer than 200 characters of text: they are raster borelog, CPT and resistivity plots. Only about 24 dept-81 pages are actual civil, structural or architectural drawings, and most of those are typical or P&ID sheets.

| Doc / pages | Kind | Useful for |
|---|---|---|
| **B224-020-17-44-10002 Overall Plot Plan, rev 2 (25.11.20), p.988**, 1:3500, vector. Building labels are vector outlines, not in the text layer, so they can only be read by vision. | Plot plan | Footprints: SUB STN 74×33, ADMIN BLDG/LAB 42×16.5, WARE HOUSE 30×15, CONT. ROOM 38×36, FIRE STN 16×16, FWPH 49.5×12, IA 10×10, ETP 50×72, GATE CABIN 4×5.25, PIGGING PUMP HOUSE 41×23.5, fire drill area 40×30. Also the tank list (12×66 m crude, 1×20 m CRWD, 1×16 m surge relief, 2×22 m fire water), watch towers WT-1…WT-11, high-mast symbols, roads, boundary dims (1596.1, 1085.4, 679.4, 241.9 m…) and "TOTAL LAND AREA AVAILABLE = 375.00 ACRE". |
| **B224-020-81-41-14401 Site Grading, Roads & Storm Water Drainage, rev A (25.09.20), p.1002**, 1:3500 | Layout | Road network with FGL/RTL spot levels (7.50 / 8.00), rectangular and trapezoidal drains, PC/BC culvert symbols, boundary wall. Note 3: "GRADED SITE (GRADE LEVEL ~7.5M ABOVE CD) WILL BE HANDED OVER". Note 10: "DRAIN LAYOUT … IS TENTATIVE". **Its building sizes are older than the plot plan's** (ADMIN 56×30, CONT. ROOM 44×36, GATE CABIN 4×3). |
| Building GA "PLANS, ELEVATIONS & SECTION(S)" 1:100, vector with text: **3253** Watch Tower (02151), **3254** Ware House (02111), **3255** Sub-station (02131), **3256** Fire Station (12121), **3257** Fire Water Pump House (02861), **3258** Control Room (02101), **3259** Gate House (02161). **2827** Admin/Lab bldg (02141, reduced to A4, classed "table"). | GA drawings with ARCHITECTURAL FINISHES SCHEDULE, door/window marks (FD/SD/ALD/PD/WD/RS/W/V), grid dimensions | Floor/wall/ceiling finish **type** per room, plus areas measurable from the grid dimensions. Door and window tags are countable. Every sheet carries the note: "THIS DRAWING IS GUIDE DRAWING … CONTRACTOR SHALL MAKE DESIGN IMPROVEMENTS OR REDESIGN"; "WINDOWS/ VENTILATORS SIZE, LOCATION & NOS. SHALL BE AS/ APPROVED". |
| B224-020-81-41-04552 p.1005 "Crude oil tanks – preliminary det. of tank fdn" | Indicative drawing | Pile raft concept with "XX" placeholders. "PILE LAYOUT IS FOR INDICATIVE ONLY"; "PILE DETAILS … SHALL BE DESIGNED BY THE EPCC CONTRACTOR". |
| B224-020-81-41-34754 p.1007 chain-link fencing with steel post | Typical detail | Post spacing 3.0 m, PCC M20 600×750×450 pads. Detail only, no length. |
| B224-020-81-41-04543 p.1006 evaporation pond lining; p.992 reservoir & pump house; pp.993–1004 water, sewer, CRWS and OWS distribution **P&IDs** | P&ID / typical | Show that sumps and pumps exist (and the pump counts in the 81-41-DS data sheets, pp.987–1017). No civil dimensions or quantities. |
| B224-020-81-47-GTD-9900 pp.1698–1704 (+ raster annexure to 2150) | Geotechnical data | Pile type: BCIS 500 mm, 70 MT, ≥25 m below COL (p.1701/1702). "Ground improvement by Stone columns method may be considered" (p.1700). Liquefaction to 15–18 m; GWT 0.5–3.2 m. **No pile counts, no stone-column metres, no GI layout.** |
| EDB B224-999-81-41-EDB-1002 pp.2218–2295; SOW (structural) 81-41-SOW-9900 pp.2312–2317; civil Scope of Work 81-45-SW-9900 pp.905–928; PEB spec pp.2296–2311 | Spec text | List of buildings (p.2262: "Admin building…, Control Rooms, Substation, Ware house, DG shed, Gate House, Parking shed, Fire Station, Firewater Pump House, … Watch Towers…"). Material grades (Fe500D, M35/M40). The SOW structure list (p.2313–2314) gives tank foundations as "Piling with RCC Pile Cap". **No quantities.** |
| Topographic survey pp.955–956 (huge text layer of spot levels) | Survey | In theory supports a cut/fill calculation, but grading is handed over pre-graded. |

**Not in the pack (what the rows would need):** a BOQ or schedule of quantities for civil work (searched: "schedule of quantit", "bill of quantit", "plinth area", "door schedule", "window schedule", "area statement", "number of piles", none relevant). Also missing: foundation drawings for any building or equipment, piling layouts, bar-bending schedules or reinforcement tonnage, structural steel or PEB tonnage, MTOs, door/window schedules with counts, plumbing and sanitary layouts, cable-trench, pipe-sleeper, crossover and pipe-support layouts, culvert and drain schedules, a ground-improvement design or layout, dyke-wall sections, and drawings for MCC room, chemical house, centrifuge shed, DG shed, parking shed, IA shed, ETP, manifolds, foam system, HVLR and others. The pack is a **tender / basic-design set**: guide drawings plus specs, no IFC civil drawings.

### Location coverage (the key number), 61 General Civil columns

| Coverage | Count | Columns |
|---|---|---|
| **Own GA drawing (dimensioned plan/elevation, finishes schedule)** | **8 / 61 (13 %)** | D ADMIN BLDG (p.2827), E SUBSTATION (3255), F CONTROL BLDG (3258), H FIRE STATION (3256), I WARE HOUSE (3254), K FIRE WATER PUMP HOUSE (3257), O GATE HOUSE (3259), W WATCH TOWERS (3253 + count on p.988) |
| **Only footprint, symbol, layout line, tank-list row or typical detail** (p.988/1002/1068/1005/1007, P&IDs, GTD text) | **30 / 61 (49 %)** | J RWPH, L IA comp. shed (10×10), P parking shed, Q ETP (50×72), S pigging pump (p.1068 layout), T FW jockey pumps (inside FWPH GA), V metering area (p.1068), X high mast (symbols, "indicative"), Y CBD sump, AB culverts (PC/BC symbols), AE pipe sleepers ("indicative"), AG fire-fighting support, AL hydrant road crossing, AM/AN OWS trench, AQ storm-water drain (tentative), AR receiver/launcher (p.1068), AU OWS-2, AV CRWS-1, AW CRWS-2+OWS-1 (P&IDs), BB DG shed (outline), BC GI tanks (GTD text), BD crude tanks (p.1005 + list), BF "sludge" (= surge) relief tank, BG CRWD tank, BH fire water tanks, BI bund/dyke wall (TF outlines, dims), BJ roads, BK fencing (p.1007 + boundary), BL gates (entries on p.988) |
| Uncertain (not verified) | 2 | AK HVLR support fdn, AX DG foundation |
| **No drawing at all** | **21 / 61 (34 %)** | G MCC room, M IA compressor fdn, N blending & static mixer, R raw water pump fdn, U diesel day tanks, Z crude water drain pumps, AA surge relief pumps, AC elec. cable trench, AD instr. cable trench, AF pipe crossovers, AH foam transfer pump fdn, AI foam concentrate tank, AJ main foam pump fdn, AO expansion loop fdn, AP cable tray support fdn, AS/AT pipe-support operating platforms, AY chemical house, AZ centrifugal shed, BA manifold fdns, BE equalizer tanks |

GI sheet: 0 of 17 locations have any GI quantity or layout. TFA1–5 and Utilities have tank or area outlines only; "Jetty" is not part of this pack's COT scope.

## 3. Row sample (24 rows, General Civil unless marked GI)

| row | item | location | what is needed | evidence found (doc, page) | evidence type | fillable? | how | confidence |
|---|---|---|---|---|---|---|---|---|
| 7 | Site grading / clearing (Sq.m) | ROADS / overall | plot area to clear | p.988 "TOTAL LAND AREA AVAILABLE = 375.00 ACRE"; p.1002 note "GRADED SITE … WILL BE HANDED OVER" | stated text on drawing | partial (one total, not per location) | direct read + unit conversion; scope doubtful | low |
| 10 | Excavation 0–1.5 m (Cub.m) | WARE HOUSE | foundation plan + depths | none; foundations are contractor-designed (p.1005 note 9; SOW p.2314) | — | no | not in pack | — |
| 16 | Backfill in foundations (Cub.m) | SUBSTATION | foundation geometry | GTD p.1703 only gives the method ("compacted in layers not exceeding 200mm") | spec text | no | not in pack | — |
| 22 | 500 mm granular blanket | CRUDE TANKS | pad area × 0.5 | p.988 tank list "020-T-1001 TO 1012 … 66" m dia, 12 nos; GTD p.1701 "sand pad foundation" | stated dims | partial | compute π/4·66²·12 ×0.5 (assumes blanket = full pad; unit blank in C) | low |
| 28 | Vibro stone columns | GROUND IMPROVEMENT-TANKS | metres of columns | GTD p.1700 "Ground improvement by Stone columns method may be considered" | spec text | no | not in pack | — |
| 30 | Road 7.5 m wide (m) | ROADS | centre-line length | p.1068 "7.5 M WIDE ROAD (FOR DETAILS REFER PLOT PLAN)"; network on p.988/1002 | vector layout, coordinates | yes (estimate) | measure polylines on p.988 at 1:3500; width per segment by vision | low–med |
| 31 | Road 6 m wide (m) | ROADS | length | p.1068 "6 M WIDE PROPOSED ROAD" | vector layout | yes (estimate) | measure | low |
| 52 | Pile Ø750, 25–28 m (m) | CRUDE TANKS | pile count × length | GTD p.1701 "Bored Cast In Situ RCC Piles 500" mm; p.1005 "PILE LAYOUT IS FOR INDICATIVE ONLY" | spec text + indicative drawing | no (diameter mismatch, no count) | not in pack | — |
| 55 | RCC M35 (Cub.m) | CONTROL BLDG | structural drawings | EDB/GTD give grade only; no structural GA | spec text | no | not in pack | — |
| 63 | FBE TMT (MT) | WARE HOUSE | BBS / tonnage | existing I63 `=94+75+102+82+77`; pack has only "Fe500D" (EDB p.2253) | — | keep existing | keep | — |
| 67 | Structural steel Fy355 (MT) | WARE HOUSE | PEB tonnage | p.3254 shows a PEB portal frame; PEB spec pp.2296–2311 has no tonnage | GA + spec | no | not in pack (a rule-of-thumb kg/m² would be a guess) | — |
| 72 | Blockwork superstructure (Cub.m) | GATE HOUSE | wall length × height × 0.2 | p.3259 legend "200 THK AAC BLOCK WALL"; bays 5000/4000/2150; heights 3000/4000 in section | vector GA | yes | measure from plan + section | med-low |
| 74 | Internal plaster (Sq.m) | SUBSTATION | wall areas | p.3255 finishes "CEMENT PLASTER, POP & PLASTIC EMULSION PAINT"; overall 33000 grid | vector GA | yes | measure (many rooms; openings deducted) | low |
| 86 | Vitrified tiles (Sq.m) | GATE HOUSE | room floor areas | p.3259 "VITRIFIED TILE FLOORING" for punching/CCTV/security rooms; room grids 5000×6000, 4000×6000… | GA + finishes schedule | yes | measure room rectangles | medium |
| 89 | VDF/Trimix floor (Sq.m) | WARE HOUSE | floor area | p.3254 "WAREHOUSE HEAVY DUTY FLOORING"; 30000 × 15000 (matches p.988 "30x15") | GA + schedule | yes | measure 450 m² (+60 m² platform); assumes heavy duty = VDF | medium |
| 91 | Kota stone (Sq.m) | SUBSTATION | stair/entrance areas | p.3255 "STAIRCASE KOTA STONE FLOORING", "ENTRANCE STEPS, RAMPS KOTA STONE FLOORING" | GA + schedule | yes | measure | low–med |
| 93 | Mineral-fibre false ceiling (Sq.m) | CONTROL BLDG | FC room areas | p.3258 "GYPSUM BOARD PANEL AND MINERAL FIBER TILE FALSE CEILING"; FC/AC room tags | GA + schedule | yes | measure rooms tagged FC, split gypsum vs mineral fibre (ambiguous) | low |
| 96 | Pressed-steel fire door (Nos.) | SUBSTATION | door count | p.3255 legend "FD - 2 HRS FIRE RATED DOOR"; 8 "FD" tokens on sheet (includes legend and elevations) | vector tags | yes | count tags in plan view only | medium |
| 102 | Rolling shutter (Nos.) | WARE HOUSE | count | p.3254 "RS1" ×2 in ground floor plan | vector tags | yes | count tags | med-high |
| 106 | Chain-link fencing (Rm) | FENCING | fence length | p.1007 typical "CHAINLINK FENCING (WITH STEEL POST)"; p.988 boundary dims 1596.1 / 1085.4 / 679.4 / 241.9 m; legend has both "BOUNDARY WALL" and "CHAIN LINK FENCING" | typical + layout | partial | measure the chain-link lines; boundary is RCC/RR compound wall (SOW p.2313), so do not double count | low |
| 108 | Aluminium windows (Nos.) | GATE HOUSE | count | p.3259 "W" tags (9 tokens) | vector tags | yes (caveated) | count in plan; note "WINDOWS/ VENTILATORS … NOS. SHALL BE AS/ APPROVED" | med-low |
| 122 | European WC (Nos.) | GATE HOUSE | fixture count | p.3259 gents/ladies toilet with "WC", "BATH" symbols | vector symbols | yes | vision count | med-low |
| 141 | Profiled sheet roofing/cladding (Sq.m) | WARE HOUSE | roof + wall areas | p.3254 "PRECOATED GALVALUME SHEET ROOFING", roof plan 30000 × 15000, eaves 6500 | GA | yes | measure (pitch from section) | medium |
| GI-12 | BCIS 500 mm piles (MTR) | TFA1 | pile count × length | GTD p.1701 "500 … 25" m below COL; p.1005 indicative layout | spec + indicative | no (count only from an indicative layout) | not in pack | — |

Sample tally (24 rows): **13 fillable by measure/count from drawings, 3 partial (one total or a dubious mapping), 7 not in pack, 1 keep-existing. 0 rows have a quantity stated in the pack.** The sample is biased toward the 8 GA buildings. Across all 61 locations the picture is much thinner (see §4).

## 4. Estimate for the whole workbook

These are estimates. Their basis is the counts above.

- **Stated in the pack: about 0 %.** No BOQ, MTO or quantity tables exist for civil work. The only stated numbers are land area, tank count and diameters, building footprints, and pile type and length per pile. None of these is a BOQ cell value as written.
- **Computable from drawings (measure/count): about 190–260 cells ≈ 3–4 % of 6,541.**
  - 8 GA buildings × about 20–28 architectural rows (floors, ceilings, plaster/paint, doors, windows, rolling shutters, roofing/cladding, blockwork, sanitary, waterproofing): about 160–220 cells.
  - Site-wide layout items (roads ×3 widths, fencing, gates, storm-water drain, culvert count, dyke wall, tank pad blanket, site clearing): about 20–40 cells.
- **Must stay `not_found`: about 96 % of all cells.** That includes every earthwork, concrete, formwork, reinforcement, structural-steel, anchor-bolt and piling row (rows 10–69, about 40 unit rows) in every location, all 21 locations with no drawing, the 30 footprint-only locations for anything except their outline, all 136 GI cells, furniture (rows 110–116), and plumbing pipe runs.
- Relative to the cells that are *plausibly applicable* (my rough estimate is 1,200–1,500 non-N/A pairs), the fillable share is about 15 %.
- **Expected correctness of filled values:** finished-floor, roof and ceiling areas from GA grids are about 70–85 % within ±10 % of the drawing. Door, shutter and WC counts from tags are about 60–75 % exact, because legends and elevations repeat tags. Plaster, paint and blockwork areas (many openings, heights) are about 40–55 % within ±15 %. Road, fence and drain lengths measured at 1:3500 are about 50 % within ±15 %. **Against the contractor's eventual BOQ, accuracy is lower:** every GA says "GUIDE DRAWING … CONTRACTOR SHALL … REDESIGN", so treat the values as tender-stage indicative quantities. Overall: **about 55–65 % of filled cells within ±15 % of what the drawings imply.**

## 5. Risks and pitfalls (CIVIL)

1. **Revision conflicts between layout drawings.** p.1002 (site grading, rev A, 25.09.20) shows ADMIN 56×30, CONT. ROOM 44×36, GATE CABIN 4×3. p.988 (plot plan, rev 2, 25.11.20) shows ADMIN 42×16.5, CONT. ROOM 38×36, GATE CABIN 4×5.25, and the warehouse sits in a different position. Always prefer the GA sheets (Control Room GA = 38×36, which agrees with p.988) and the latest plot-plan revision. The pipeline must pick revisions, not union them.
2. **Guide drawings, not IFC.** All building GAs carry "THIS DRAWING IS GUIDE DRAWING". Window and ventilator numbers are explicitly "AS/APPROVED". Foundations and piles are contractor-designed (p.1005 note 9, GTD §2.1). Values are indicative and must be labelled so.
3. **The template does not match this project.** The SOR_Note mentions Mecon. GI columns include "Jetty" and "TFA1–5". Pile rows ask for Ø750/Ø1000 while the pack specifies Ø500, 25 m below COL. Column BF "SLUGE RELIEF TANKS" is really the *surge* relief tank 020-T-3001. Column labels must be normalised before mapping.
4. **Plot-plan labels are vector outlines, not text.** "SUB STN. (74x33)", WT-x and similar appear nowhere in words.json for p.988/1002, so only vision (VLM at ≥200 dpi crops) recovers them. Text-only extraction will report zero locations.
5. **"229 civil drawing pages" is misleading.** 205 of them are raster geotechnical plots (81-47). The real civil and architectural drawings number about 10 (plot plan, grading/roads/SWD, tank fdn, fencing, evaporation pond, and the 8 building GAs). The sewer, water, CRWS and OWS sheets are P&IDs.
6. **Tag-counting double counts.** Door and window tags occur in the legend, in plans and in elevations; for example FWPH shows 38 "W1" tokens. Count in plan-view regions only and exclude legend boxes.
7. **Mapping finish terms to BOQ items is an assumption.** Examples: "HEAVY DUTY FLOORING" → VDF/Trimix; "OVERDECK INSULATION CUM WATER PROOFING" → APP membrane; "gypsum + mineral fibre" ceiling split. Record the mapping in the cell evidence.
8. **Boundary wall vs chain-link fence.** The SOW calls for an RCC-framed RR masonry compound wall, while the workbook only has a chain-link row. Fence lengths could be double counted or mis-assigned.
9. **Units.** Drawings are in mm, the plot plan in m at 1:3500, and the land area in acres. BN has stray "MTR" units that disagree with C ("Cub.m").
10. **Existing I63 = 430 MT** for warehouse FBE rebar is not supported by any evidence and is implausible. Keep it, but flag it.

**What would raise accuracy (documents to request from the client):** a civil BOQ/SOQ or the EIL estimate; IFC structural drawings and foundation layouts with BBS; the PEB design (tonnage); the piling layout and ground-improvement design (stone-column layout and lengths); door/window schedules; the plumbing layout; cable-trench, pipe-sleeper and pipe-support layouts; the final plot plan; and GAs for the 21 locations with no drawing (MCC, chemical house, DG shed, ETP, parking shed, IA shed, pump and foam foundations…).

**Pipeline features that would help:** a VLM read of vector-outline labels on plot plans; a revision-aware choice of layout drawings; a measurement tool for scaled vector geometry (polyline length/area at known scale, room rectangles from grid dims); tag counting restricted to plan views; and a finishes-schedule → BOQ-item mapping table with explicit assumptions.
