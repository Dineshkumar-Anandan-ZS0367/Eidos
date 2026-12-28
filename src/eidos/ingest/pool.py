"""Chunked page work over a process pool (spawned workers, each opens the PDF itself).

A worker crash (e.g. a native fault on one malformed page) breaks the whole pool; the unfinished chunks
are then retried page-by-page in a fresh pool, so only the offending page(s) end up failed.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor, as_completed

log = logging.getLogger("eidos.ingest.pool")


def _failed(items: list[dict], err: str) -> list[dict]:
    return [{"index": it["index"], "page_number": it["page_number"], "ok": False, "error": err} for it in items]


def run_chunks(fn: Callable[..., list[dict]], path: str, items: list[dict], *, workers: int, chunk: int,
               inline_max: int, args: tuple = (), max_rounds: int = 3) -> Iterator[dict]:
    """Yield one result dict per item (any order)."""
    items = list(items)
    if not items:
        return
    chunk = max(1, int(chunk))
    if workers <= 1 or len(items) <= inline_max:
        for i in range(0, len(items), chunk):
            part = items[i:i + chunk]
            try:
                yield from fn(path, part, *args)
            except Exception as e:  # noqa: BLE001 - e.g. the document cannot be opened at all
                yield from _failed(part, f"{type(e).__name__}: {e}")
        return

    pending = [items[i:i + chunk] for i in range(0, len(items), chunk)]
    last_err = ""
    for rnd in range(max_rounds):
        if not pending:
            return
        retry: list[dict] = []
        ctx = mp.get_context("spawn")
        with ProcessPoolExecutor(max_workers=max(1, min(workers, len(pending))), mp_context=ctx) as ex:
            futs = {ex.submit(fn, path, part, *args): part for part in pending}
            for f in as_completed(futs):
                part = futs[f]
                try:
                    res = f.result()
                except Exception as e:  # noqa: BLE001 - BrokenProcessPool / worker crash
                    last_err = f"{type(e).__name__}: {e}"
                    retry.extend(part)
                    continue
                yield from res
        if retry:
            log.warning("round %d: %d pages to retry after worker failure (%s)", rnd + 1, len(retry), last_err)
        pending = [[it] for it in retry]
    for part in pending:
        yield from _failed(part, f"worker crashed: {last_err}")
