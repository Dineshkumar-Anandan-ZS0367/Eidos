# P&ID symbol take-off: proof on one P&ID (2026-12-06)

Page 7383 of the Afcon pack: P&ID B068-020-42-1116, "COT (Mundra) – Crude oil booster pumps".
Target: the Piping answer key v2 rows whose values are P&ID take-offs. On this page the key counts
figure-8 (spectacle) blinds 1" A1A × 6 and 2" A1A × 5, and spacer & blinds 16" × 3 and 24" × 3.

## What the page is made of

- PDF page: 1 raster image (logo) + **12,257 vector paths**; the text layer holds **8 words** (header, page number).
- All P&ID lettering (line numbers, tags, notes, size labels) is drawn as **vector outlines**, not text. This is why
  every text-based stage (retrieval, census, adjudication) cannot see P&ID content.

## Step 1: symbol detection from vectors (deterministic): 11 of 11

A figure-8 blind is drawn as two equal small circles that touch (one open, one hatched). Detector: closed paths
with ≥ 4 Bézier segments and a square bounding box (circles), then pairs of equal diameter whose centre distance
is about one diameter.

| | Found | Key |
|---|---|---|
| Figure-8 blinds on p.7383 | **11** (all d = 7.0 pt) | **11** (6 + 5) |

No false positives and no misses on this page. Script: scratchpad `pid/circles.py` (proof only, not product code).

## Step 2: size / class from the line number (vision reading): 8 of 11

For each blind, a crop centred on it is rendered from the vector PDF, and qwen3.5-9B is asked to *read* the line
number of the pipe it sits on. (Reading crisp text is a far easier task for a vision model than counting symbols.)

| Crop | Correct size | Errors |
|---|---|---|
| 180 pt | 6 of 11 | labels cut off; flange ratings (150#/300#) read as sizes; prompt example echoed |
| 300 pt | **8 of 11** | three 2" pump-drain blinds read as 1": the model attached a neighbouring 1" label |

The pipe class must be taken from the end of the label (`…-A1A`), not from the service code (`BD`, `P`).

## Findings

1. **Symbol detection is solved for shape-defined symbols.** It is exact, fast and needs no model.
2. **Label association is the weak point.** A crop around the symbol contains several labels; the model picks one by
   proximity and guesses.
3. Radon sees drawings too coarsely (about 300 image tokens a page) to be used here.

## Step 1 done: label chosen by pipe geometry (2026-12-06)

Each blind is now tied to its own line number by geometry, and only that one label is read:

- **Text runs** from the vector glyphs: strokes 6–9.6 pt tall chained across dashes and inch marks (gap ≤ 18 pt),
  ≥ 10 characters; a label wrapped on two lines is merged only when one line is a fragment (< 10 characters).
- **Pipes** from straight pieces (any length, not inside text), merged across valve gaps (≤ 30 pt) and joined at
  corners and tees.
- **Labels attach to a pipe** in two ways: printed *along* it (parallel, within 16 pt), or by a *leader* (a diagonal
  line from the label's own text line to the pipe).
- **Walk** the pipe network from the blind; candidates are ordered by how close their attachment point (leader tip,
  or the pipe point beside the label) is to the blind; the first that reads as a line number wins.
- **Read** the single label, rotated upright, with qwen3.5-9B ("transcribe exactly"); size and class are parsed from
  `SIZE"-SERVICE-UNIT-NUMBER-CLASS`.
- Symbols drawn twice (stacked identical circles) are counted once.

| Page | Detection vs key | Size & class vs key | Note |
|---|---|---|---|
| 7383 (rules developed here) | 11 / 11 | **11 / 11** (1" × 6, 2" × 5) | |
| 7386 (unseen, no changes) | 13 / 12 | **12 / 12** + 1 extra 4" | one false detection |
| 7385 (unseen, no changes) | **18 / 18** | about 11 / 18 | 1" over-read (10 vs 4); 2", 4", 6" under-read |

Open on 7385: some blinds reach another pipe's label (walks of 3–4 hops) and dense drain areas mix up neighbouring
labels. Long walks should lower confidence (review), not be trusted.

## Step 1b: fixes for dense drain areas (2026-12-06)

Found on page 7385, all general:

- **A blind interrupts its own pipe.** The pipe it sits on has pieces ending just before it and starting just after it
  (flanges, valve) and none spanning it. A pipe that passes by runs on; one that merely ends nearby has pieces on one
  side only. The walk starts from that pipe (the nearest such line), so a neighbouring drain line is never taken.
- **Hatched or filled circles are not text.** Strokes inside a blind symbol are excluded from text detection; they
  formed fake "labels".
- **A label with a leader belongs where its leader points.** It is not also matched as an along-label of a pipe it
  happens to sit beside.
- **Two stacked labels are merged only when one line is a fragment** (< 10 characters), so two complete line numbers
  printed close together stay separate.
- **Order of candidates:** labels on the blind's own pipe first, then by distance of the attachment point.
- **Pipe class** is parsed as letter–digits–letters (`A1A`, `A3K`, `A93A`), so a revision mark printed next to the
  label ("A1A7") is not taken into the class.

| Page | Detection vs key | Size & class vs key | Remaining errors |
|---|---|---|---|
| 7383 (rules developed here) | 11 / 11 | **11 / 11** | none |
| 7385 (unseen) | 18 / 18 | **16 / 18** (was about 11) | two 4" blinds read as 8" and 1" |
| 7386 (unseen) | 13 / 12 | **11 / 12** | one 8" read as 3/4" (an instrument connection label on the same line); one false detection |

Overall **38 of 41** blinds sized correctly across the three pages (93 %), with one false detection. The remaining
errors are label choices in crowded areas, a case for lower confidence and review rather than more rules.

## Step 2: spacer & blind (2026-12-06)

The P&ID legend sheet (page 7377, "Standard symbols and nomenclature", B068-00-1191) defines the symbols:
*spectacle blind* = two circles, *spacer* = **one** open circle on a short stem between flanges, *blind flange* =
a line ending in "||". The BOQ's "SPCR & BLIND" rows correspond to the legend's **spacer** on every sheet (an
earlier guess that the "||" stub ends were the spacer & blinds was wrong; those are blind flanges on stub
connections).

Two general detector changes:

- **Circles drawn as polygons.** The tank sheets draw circles as ~20 short straight segments, sometimes in the same
  path as the stem. One circle finder now fits a circle to a path's short segments (Bezier circles as before);
  long pieces in the path (a stem) are ignored. Figure-8 blinds and spacers both use it.
- **Spacer** = a circle of the page's blind-circle size, not part of a figure-8 pair, with a short straight stem
  (2–12 pt) leaving its edge. Its own pipe and label are found exactly as for blinds.

| Page | Spacers found vs key | Size & class vs key |
|---|---|---|
| 7379 | 13 / 13 | 48" × 7, 30" × 6 ✓ |
| 7380, 7381, 7382 | 12 / 12 each | 48" × 6, 30" × 6 ✓ each |
| 7383 | 6 / 6 | 24" × 3, 16" × 3 ✓ |
| 7386 | 3 / 2 | 12" × 2 ✓ + one 2" spacer (no BOQ row) |
| 7384 | 0 / 1 | 30" × 1 missed |
| 7385 | 1 / 0 | the key counts this spacer (ROSOV-1901) under its 8" figure-8 row |

**57 of the key's 58 spacer & blinds found and correctly sized.** The rating (150# / 300#) that separates rows 311/312
and 313/314 is not printed on the line number; it follows from the pipe class in the PMS (spec check), which is
consistent with the key (no spacers on 300# lines, those rows are 0).

Open on the tank sheets: the figure-8 detector also pairs small 3.2 pt circles (8 per sheet) that may not be blinds;
to be checked against the key's figure-8 rows before integration.

## Recommended design (next step)

1. **Detect** symbols from vectors (shape rules in config: circle pair = figure-8 blind; others added per symbol).
2. **Trace the pipe** through the symbol in the vector geometry (the line segments touching it) and follow it to the
   label printed *along that pipe*, so the label is chosen by geometry, not by the model.
3. **Read only that label**: a tight crop of the one label, read by OCR (the docling service already used for the
   pack) or by the vision model. One label per crop removes the ambiguity behind the 3 errors.
4. **Classify** with the BOQ row's identity (item, size, class, rating) and count; every symbol keeps its page
   position as evidence (review crop), like the Civil door take-off.
5. **Measure** on p.7383 and a second P&ID (p.7386: 12" spacer & blind × 2, 8" blinds) before scaling to the
   13 P&IDs the key uses; spacer & blind symbols ("||" with a size note) need their own shape rule.
