# Evidence audit brief — HRRL BOQ workbooks vs the processed Afcon pack (READ-ONLY)

Goal: for ONE workbook (your domain), decide with real evidence how many of its target cells can be filled
from the processed document pack, and how accurately. You check the pack yourself; you do not guess.

## Hard rules
- READ-ONLY. Never write to the database, Qdrant, storage or the workbooks. Never modify files outside
  your own output file. Never run `eidos` CLI commands that write (seed, migrate, process, run…).
- Never print secrets: read the DB URL from `.env` into a shell variable, never echo it.
- Client data: the workbooks and the pack may be read locally. Do not send them anywhere except the local
  Eidos API (below). No web access needed.
- Keep it bounded: about 40–60 tool calls. Sample, don't enumerate everything.

## Where things are
- Eidos app (live, port 8600): `~/Workspace/Intics/Invest/drawing-analysis/Eidos` (python: `uv run --no-sync python`
  from that directory; pymupdf, openpyxl, psycopg available).
- DB URL: `URL=$(grep -E '^(EIDOS_)?DATABASE_URL=' .env | head -1 | cut -d= -f2- | sed 's/+psycopg//; s/+psycopg2//')`
  then `psql "$URL" -X ...`.
- The pack = document version `38ef30e8-9839-44bf-90df-b5f2e2d86748` ("Afcon-File", 10,706 pages).
- Workbooks (read with openpyxl, `data_only=False` to see formulas):
  `~/Workspace/Intics/Clients/Afcon/HRRL_BOQ Template/<DOMAIN>/…xlsx`
- Per-page stored words (PDF text layer, displayed orientation, top-left points):
  `Eidos/data/store/versions/38ef30e8-9839-44bf-90df-b5f2e2d86748/pages/<page:05d>/words.json`
  → `{"page_w","page_h","rotation","words":[[x0,y0,x1,y1,text,block,line,word]...]}`. Pages with < ~15 words
  are images (scans or raster drawings) — their content is only reachable by vision.
- Page render (72 dpi, low-res): same folder `render.png`. For a sharp look at a region, render from the PDF:
  `pymupdf.open("data/store/versions/<v>/source.pdf")[page_number-1].get_pixmap(clip=Rect in page.rect coords, dpi=200)`
  and save the PNG to YOUR scratch folder, then view it with the Read tool (you can see images).
- Evidence search (hybrid text + visual, read-only; calls the ColQwen server):
  `curl -s -X POST localhost:8600/api/evidence/search -H 'Content-Type: application/json' -d '{"query":"...","version_ids":["38ef30e8-9839-44bf-90df-b5f2e2d86748"],"top_k":15}'`
  → `{"results":[{page_number, channels, title, text...}], "trace":...}`. Use at most ~10 searches.

## Schema notes (columns that exist)
- `pages(id, document_version_id, page_number, page_family[text|table|drawing|datasheet|scan_text…], is_scanned,
  rotation, toc_node_id, full_text, summary, printed_label)`
- `toc_nodes(id, title, doc_number, parent_id, …)` — page → its document via pages.toc_node_id.
- `regions(id, page_id, region_type[view|table|notes|title_block|text|…], label, bbox_normalized, metadata)`
- `information_objects(id, page_id, document_version_id, object_type[table|paragraph|drawing_view|note|
  diagram_component|residual_text|title_block|revision|…], title, content_text, structured_content, extraction_method[docling|vlm|…])`
- `extracted_tables` (join via information_objects), `entities(id, document_version_id, entity_type[instrument|
  valve|line|equipment|structure|electrical_equipment|pump|vessel|…], canonical_identifier, occurrence_count)`,
  `object_entities(information_object_id, entity_id)`.
- Docs are EIL-numbered `B224-020-<dept>-…`; dept codes seen: 81 civil/structural/architecture (229 drawing
  pages), 16 instrumentation (+ electrical items), 17 fire & safety / electrical data sheets, 80 mechanical/tanks
  (15 drawings), 83 piping/layout specs, 20/10/06/01-07 EIL standard drawings & specs (mostly scanned),
  00 = EIL standards (3,343 pages, 90 % scanned), 86 = project procedures. Basic design packages:
  "HRRL COT MUNDRA" (SPCBDEP-002, pp. 7319–7624, unit 020 = COT) and "HRRL COT MUNDRA-RT" (BDEP-001,
  pp. 7670–7754, unit 010 = RT). Tank drawings are titled 020-T-1001…, 020-T-2001, 020-T-3001, 020-T-4001-4002.
- Known: the pack looks like a TENDER / basic-design set (specs, data sheets, design basis, standards, some GA
  drawings), not an IFC construction set (no obvious isometrics, cable schedules, BBS). Verify for your domain.

## What to produce
Write ONE markdown file: `<scratchpad>/audit/<domain>.md` (path given in your task) with:
1. **Workbook**: sheets, target columns, number of target rows/cells (count them), what a value means
   (count / length / weight / volume…), existing values and formulas to keep.
2. **Evidence inventory for this domain**: the documents/pages in the pack that could feed these rows
   (doc numbers, page ranges, kind: vector drawing / scanned drawing / data sheet / schedule / spec text /
   BOM table), and what is NOT in the pack that the rows would need.
3. **Row sample (15–25 target rows, spread over the sheet)** — a table:
   `row | item | what is needed | evidence found (doc, page) | evidence type | fillable? | how (direct read /
   count tags / sum table / measure from drawing / not in pack) | confidence`. Look up each one for real
   (SQL / words.json / search / viewing an image). Quote short evidence snippets (≤ 15 words).
4. **Estimate** for the whole workbook, derived from the sample: % of target cells fillable with evidence,
   expected correctness of filled values, the % that must stay `not_found`, with the reasoning. Separate
   "stated in the pack" from "computable from drawings (measure/count)" from "absent".
5. **Risks / pitfalls** specific to this domain (e.g. tags vs transmitters, BDEP vs detailed engineering,
   scanned drawings, units, double counting across revisions/areas) and what would raise accuracy
   (documents to request from the client, pipeline features).
Be factual: every number either measured by you or clearly labelled as an estimate with its basis.
Return a 10-line summary as your final message (fill %, correctness %, top 3 findings).
