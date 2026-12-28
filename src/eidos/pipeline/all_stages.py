"""Imports every stage module so it self-registers. Order of execution is the `order` given in @stage.

Agreed stage names / orders / owners (keep in sync with docs/BUILD_PLAN.md):
  10 register_pages   eidos.ingest.stages        page manifest, stamps, per-page fault isolation
  20 render           eidos.ingest.stages        page PNG + thumbnail
  30 triage           eidos.ingest.stages        page family, text-layer quality, scan detection, boilerplate
  40 toc              eidos.toc.stages           Stage 1: printed TOC via Docling -> toc_nodes tree
  45 toc_assign       eidos.toc.stages           ranges -> pages.toc_node_id, verification vs pages
  50 docling_extract  eidos.extract.docling_stage  Stage 2: Docling for text/spec/table documents (per TOC doc)
  55 drawing_extract  eidos.extract.drawing_stage  Stage 2: drawings + datasheets from text/vector layer
  57 toc_refine       eidos.toc.refine           nested TOCs inside documents, heading-derived subsections
  60 vlm_diagrams     eidos.extract.vlm_stage      routed diagram regions -> remote VLM (DB prompts)
  70 references       eidos.extract.graph_stage    document references -> toc_nodes
  75 entities         eidos.extract.graph_stage    entity + relationship candidates, resolution
  80 toc_enrich       eidos.index.stages         TOC node summary/key_terms from extracted content
  85 coverage         eidos.coverage.stage       word/item accounting, residual_text objects, page_coverage roll-up
  90 index            eidos.index.stages         embeddings -> Qdrant (+ vector_index_references)
  95 validate         eidos.index.stages         coverage + consistency report
  -- background add-ons (preset `evidence`; never in full/retry; do not change version.status) --
  96 visual_index     eidos.rag.visual_stage     ColQwen page images + drawing view crops -> Qdrant eidos_visual
  97 domain_classify  eidos.domain.stage         Piping / Instrumentation / Civil / Electrical (rules, opt. <=9B)
  98 kb_build         eidos.kb.stage             reusable legends / abbreviations / concepts with sources
"""

import importlib
import logging

_log = logging.getLogger(__name__)

for _mod in (
    "eidos.ingest.stages",
    "eidos.toc.stages",
    "eidos.extract.docling_stage",
    "eidos.extract.drawing_stage",
    "eidos.extract.vlm_stage",
    "eidos.extract.graph_stage",
    "eidos.toc.refine",
    "eidos.coverage.stage",
    "eidos.index.stages",
    "eidos.rag.visual_stage",
    "eidos.domain.stage",
    "eidos.kb.stage",
):
    try:
        importlib.import_module(_mod)
    except ModuleNotFoundError as e:  # module not built yet (a missing *dependency* inside it is re-raised)
        if not (e.name and (_mod == e.name or _mod.startswith(e.name + "."))):
            raise
        _log.debug("stage module %s not available: %s", _mod, e)
