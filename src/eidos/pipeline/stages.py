"""Stage contract + registry. Every processing step is a named, independently retryable stage.

A stage module registers itself:

    from eidos.pipeline.stages import stage, StageContext, StageResult

    @stage("triage", order=30, label="Preparing pages")
    def run(ctx: StageContext) -> StageResult:
        for page in ctx.pages():          # respects --pages filter
            with ctx.page_job(page) as job:   # processing_jobs row, per-page fault isolation
                ...
        return StageResult(ok=True, counts={...})

Rules for stages
- Idempotent: re-running a stage for a page replaces that stage's previous outputs (delete-then-insert by
  (page_id, extraction_run stage) or deterministic ids) - never duplicates.
- One failing page must not stop the stage: page_job() records the failure and continues.
- Record an ExtractionRun (ctx.start_run) for anything produced by an extractor/model, with config snapshot.
- Read behaviour (thresholds, rules, prompts, providers) from the registry (eidos.registry), never constants.
"""

from __future__ import annotations

import os
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from eidos.db.models import DocumentVersion, ExtractionRun, Page, ProcessingJob
from eidos.db.session import session_scope
from eidos.storage import FileStorage, get_storage


# ------------------------------------------------------------------------------------------- run hooks
class RunInterrupt(BaseException):
    """Raised at a checkpoint when the run's control_request is pause or kill (or the worker got SIGTERM).

    BaseException on purpose: the stages' `except Exception` blocks (and page_job's failure isolation) must not
    swallow it, and concurrent.futures re-raises it from futures."""

    def __init__(self, request: str):
        super().__init__(request)
        self.request = request  # pause | kill


_CONTROL_CACHE: dict[str, tuple[float, str | None]] = {}
_CONTROL_LOCK = threading.Lock()
_TERMINATE = threading.Event()  # set by the run worker's SIGTERM handler


def request_terminate() -> None:
    """Called from the worker's SIGTERM handler: the next checkpoint raises RunInterrupt('kill')."""
    _TERMINATE.set()


def _control_ttl() -> float:
    try:
        return float(os.environ.get("EIDOS_RUN_CHECKPOINT_TTL_S", "1.0"))
    except ValueError:
        return 1.0


def control_request(run_id) -> str | None:
    """The run's control_request (pause | kill | None), read at most every ~1 s per process (cached).
    A run row that no longer exists reads as kill."""
    key = str(run_id)
    now = time.monotonic()
    with _CONTROL_LOCK:
        hit = _CONTROL_CACHE.get(key)
        if hit is not None and now - hit[0] < _control_ttl():
            return hit[1]
    with session_scope() as s:
        row = s.execute(text("SELECT control_request FROM pipeline_runs WHERE id = :id"),
                        {"id": uuid.UUID(key)}).first()
    value = "kill" if row is None else row[0]
    with _CONTROL_LOCK:
        _CONTROL_CACHE[key] = (time.monotonic(), value)
    return value


def checkpoint(run_id) -> None:
    """Raise RunInterrupt when a pause / kill was requested for this run (no-op outside a run)."""
    if _TERMINATE.is_set():
        raise RunInterrupt("kill")
    if run_id is None:
        return
    req = control_request(run_id)
    if req in ("pause", "kill"):
        raise RunInterrupt(req)


@dataclass
class StageResult:
    ok: bool = True
    counts: dict = field(default_factory=dict)
    failed_pages: list[int] = field(default_factory=list)
    message: str = ""


@dataclass
class StageDef:
    name: str
    order: int
    label: str  # engineer-friendly status label
    fn: Callable[[StageContext], StageResult]
    # background = an add-on over an already processed version (Evidence RAG: visual index, domain classes,
    # knowledge base). Never part of the default / `full` / `retry` runs (preset `evidence` runs them), never
    # changes version.status (chat keeps the document usable), and its failed pages do not mark the version
    # needs_review. A background stage should return ok=True and list failures in failed_pages.
    background: bool = False


_REGISTRY: dict[str, StageDef] = {}


def stage(name: str, order: int, label: str, background: bool = False):
    def deco(fn):
        _REGISTRY[name] = StageDef(name, order, label, fn, background)
        return fn

    return deco


def background_stage_names() -> list[str]:
    return [d.name for d in registered_stages() if d.background]


def registered_stages() -> list[StageDef]:
    import eidos.pipeline.all_stages  # noqa: F401  (imports every stage module so they self-register)

    return sorted(_REGISTRY.values(), key=lambda s: s.order)


@dataclass
class StageContext:
    document_version_id: uuid.UUID
    stage_name: str
    page_numbers: list[int] | None = None  # None = all pages
    force: bool = False
    workers: int = 4
    storage: FileStorage = field(default_factory=get_storage)
    options: dict = field(default_factory=dict)
    run_id: uuid.UUID | str | None = None  # set when executed by a background run (eidos.runs)

    def checkpoint(self) -> None:
        """Stop point for pause / kill: raises RunInterrupt when requested (cached read, <= ~1 s old).
        page_job() calls it before each page; the runner before each stage."""
        checkpoint(self.run_id)

    # --- helpers -------------------------------------------------------------------------------------
    def session(self):
        return session_scope()

    def version(self, s: Session) -> DocumentVersion:
        return s.get(DocumentVersion, self.document_version_id)

    def pages(self, s: Session | None = None) -> list[Page]:
        def q(sess):
            stmt = select(Page).where(Page.document_version_id == self.document_version_id)
            if self.page_numbers:
                stmt = stmt.where(Page.page_number.in_(self.page_numbers))
            return list(sess.scalars(stmt.order_by(Page.page_number)))

        if s is not None:
            return q(s)
        with session_scope() as sess:
            return q(sess)

    def start_run(self, s: Session, *, provider: str, model_name: str | None = None,
                  config: dict | None = None, page_id=None, region_id=None,
                  prompt_version_id=None) -> ExtractionRun:
        v = self.version(s)
        run = ExtractionRun(
            document_id=v.document_id, document_version_id=v.id, page_id=page_id, region_id=region_id,
            stage=self.stage_name, provider=provider, model_name=model_name,
            configuration_snapshot=config or {}, prompt_version_id=prompt_version_id, status="running",
        )
        s.add(run)
        s.flush()
        return run

    @contextmanager
    def page_job(self, page: Page) -> Iterator[ProcessingJob]:
        """Per-page job row with failure isolation. Exceptions are recorded, not raised.

        Checkpoint first: a pause / kill request stops here, before the page starts (pages already done stay
        done). A RunInterrupt raised inside the page marks the job failed ("interrupted") and propagates."""
        self.checkpoint()
        with session_scope() as s:
            job = ProcessingJob(
                document_id=page.document_id, document_version_id=page.document_version_id,
                page_id=page.id, stage=self.stage_name, status="running", attempt_count=1,
                started_at=datetime.now(UTC),
                input_reference={"run_id": str(self.run_id)} if self.run_id else {},
            )
            s.add(job)
            s.flush()
            job_id = job.id
        try:
            yield job
        except Exception as e:  # noqa: BLE001 - isolate page failures
            with session_scope() as s:
                j = s.get(ProcessingJob, job_id)
                j.status = "failed"
                j.error_details = {"error": repr(e), "trace": traceback.format_exc()[-4000:]}
                j.completed_at = datetime.now(UTC)
                p = s.get(Page, page.id)
                p.stage_status = {**(p.stage_status or {}), self.stage_name: "failed"}
            return
        except BaseException as e:  # RunInterrupt / KeyboardInterrupt: the page is not done; redo on resume
            with session_scope() as s:
                j = s.get(ProcessingJob, job_id)
                if j is not None:
                    j.status = "failed"
                    j.error_details = {"error": "interrupted", "detail": repr(e)[:500]}
                    j.completed_at = datetime.now(UTC)
            raise
        with session_scope() as s:
            j = s.get(ProcessingJob, job_id)
            j.status = "done"
            j.completed_at = datetime.now(UTC)
            p = s.get(Page, page.id)
            p.stage_status = {**(p.stage_status or {}), self.stage_name: "done"}


def mark_version_stage(version_id, stage_name: str, result: StageResult) -> None:
    with session_scope() as s:
        v = s.get(DocumentVersion, version_id)
        v.stage_status = {
            **(v.stage_status or {}),
            stage_name: {"ok": result.ok, "counts": result.counts, "failed_pages": result.failed_pages[:200],
                         "message": result.message, "at": datetime.now(UTC).isoformat()},
        }
