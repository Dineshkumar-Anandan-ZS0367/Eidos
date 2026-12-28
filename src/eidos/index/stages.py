"""Stages 80 toc_enrich, 90 index, 95 validate.

Per-call overrides (tests, UI, CLI) come through ctx.options:
    {"toc_enrich": {...}, "index": {...}, "validate": {...}, "embedder": <Embedder instance>}
"""

from __future__ import annotations

from eidos.index.enrich import enrich_version
from eidos.index.indexer import run_index
from eidos.index.validate import run_validate
from eidos.pipeline.stages import StageContext, StageResult, stage


@stage("toc_enrich", order=80, label="Preparing search index")
def toc_enrich(ctx: StageContext) -> StageResult:
    return enrich_version(ctx.document_version_id, overrides=ctx.options.get("toc_enrich"))


@stage("index", order=90, label="Preparing search index")
def index(ctx: StageContext) -> StageResult:
    return run_index(ctx.document_version_id, page_numbers=ctx.page_numbers, force=ctx.force,
                     overrides=ctx.options.get("index"), embedder=ctx.options.get("embedder"))


@stage("validate", order=95, label="Quality checks")
def validate(ctx: StageContext) -> StageResult:
    return run_validate(ctx.document_version_id, storage=ctx.storage, overrides=ctx.options.get("validate"),
                        index_overrides=ctx.options.get("index"))
