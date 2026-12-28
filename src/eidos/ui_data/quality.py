"""Quality tab read model: page coverage heatmap (binned so 10K pages stay a few hundred columns), low-coverage
pages and the review queue (review_items)."""

from __future__ import annotations

import math

import pandas as pd

from eidos.ui_data.graph_explorer import ui_settings
from eidos.ui_data.read import _rows, _scalar

STATE_RANK = {"failed": 0, "partial": 1, "skipped": 2, "missing": 3, "complete": 4}


def coverage_stages(version_id: str) -> list[str]:
    return [r["stage"] for r in _rows("""SELECT DISTINCT stage FROM page_coverage WHERE document_version_id = :version_id
                                         ORDER BY stage""", version_id=version_id)]


def coverage_metrics(version_id: str) -> list[str]:
    return [r["k"] for r in _rows("""SELECT DISTINCT m.key AS k FROM page_coverage c, jsonb_each(c.metrics) m
                                     WHERE c.document_version_id = :version_id AND jsonb_typeof(m.value) = 'number'
                                     ORDER BY 1""", version_id=version_id)]


def coverage_heatmap(version_id: str, metric: str | None = None, max_columns: int | None = None) -> pd.DataFrame:
    """One row per (page bin, stage): pages, counts per state, worst state, mean metric. Pages without a row for a
    stage count as 'missing'. Columns: bin, first_page, last_page, stage, pages, complete, partial, failed,
    skipped, missing, worst_state, metric_mean."""
    cfg = ui_settings()
    metric = metric or cfg["coverage_metric"]
    n_pages = int(_scalar("SELECT count(*) FROM pages WHERE document_version_id = :version_id",
                          version_id=version_id) or 0)
    if not n_pages:
        return pd.DataFrame(columns=["bin", "first_page", "last_page", "stage", "pages", "complete", "partial",
                                     "failed", "skipped", "missing", "worst_state", "metric_mean"])
    size = max(1, math.ceil(n_pages / int(max_columns or cfg["heatmap_max_columns"])))
    rows = _rows("""
        WITH st AS (SELECT DISTINCT stage FROM page_coverage WHERE document_version_id = :version_id),
             grid AS (SELECT p.id AS page_id, p.page_number, st.stage FROM pages p CROSS JOIN st
                      WHERE p.document_version_id = :version_id)
        SELECT (g.page_number - 1) / :size AS bin, min(g.page_number) AS first_page, max(g.page_number) AS last_page,
               g.stage, count(*) AS pages,
               count(*) FILTER (WHERE c.state = 'complete') AS complete,
               count(*) FILTER (WHERE c.state = 'partial') AS partial,
               count(*) FILTER (WHERE c.state = 'failed') AS failed,
               count(*) FILTER (WHERE c.state = 'skipped') AS skipped,
               count(*) FILTER (WHERE c.id IS NULL) AS missing,
               avg(CASE WHEN jsonb_typeof(c.metrics->:m) = 'number' THEN (c.metrics->>:m)::float END) AS metric_mean
        FROM grid g LEFT JOIN page_coverage c ON c.page_id = g.page_id AND c.stage = g.stage
        GROUP BY 1, g.stage ORDER BY g.stage, 1""", version_id=version_id, size=size, m=metric)
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=["bin", "first_page", "last_page", "stage", "pages", "complete", "partial",
                                     "failed", "skipped", "missing", "worst_state", "metric_mean"])
    for c in ("complete", "partial", "failed", "skipped", "missing", "pages"):
        df[c] = df[c].astype(int)
    df["worst_state"] = df.apply(lambda r: next((s for s in ("failed", "partial", "skipped", "missing") if r[s] > 0),
                                                "complete"), axis=1)
    df["metric_mean"] = df["metric_mean"].astype(float)
    df.attrs.update(bin_size=size, metric=metric, n_pages=n_pages)
    return df


def low_coverage_pages(version_id: str, metric: str | None = None, threshold: float | None = None,
                       stage: str | None = None, limit: int = 200) -> list[dict]:
    """Pages whose metric is below threshold or whose state is partial/failed (worst first)."""
    cfg = ui_settings()
    metric = metric or cfg["coverage_metric"]
    thr = float(cfg["low_coverage"] if threshold is None else threshold)
    stage_cond = "AND c.stage = :stage" if stage else ""
    return _rows(f"""
        SELECT p.id AS page_id, p.page_number, p.pack_page_number, p.printed_label, p.page_family, c.stage, c.state,
               CASE WHEN jsonb_typeof(c.metrics->:m) = 'number' THEN (c.metrics->>:m)::float END AS value,
               c.metrics, c.gaps, c.review_count
        FROM page_coverage c JOIN pages p ON p.id = c.page_id
        WHERE c.document_version_id = :version_id {stage_cond}
          AND (c.state IN ('partial', 'failed')
               OR (jsonb_typeof(c.metrics->:m) = 'number' AND (c.metrics->>:m)::float < :t))
        ORDER BY value NULLS FIRST, p.page_number, c.stage LIMIT :lim""",
                 version_id=version_id, m=metric, t=thr, stage=stage, lim=int(limit))


def review_facets(version_id: str) -> dict:
    rows = _rows("""SELECT issue_type, severity, state, target_kind, count(*) AS n FROM review_items
                    WHERE document_version_id = :version_id GROUP BY 1, 2, 3, 4""", version_id=version_id)
    return {"issue_type": sorted({r["issue_type"] for r in rows}), "severity": sorted({r["severity"] for r in rows}),
            "state": sorted({r["state"] for r in rows}), "target_kind": sorted({r["target_kind"] for r in rows}),
            "open": sum(int(r["n"]) for r in rows if r["state"] == "open")}


def review_queue(version_id: str, state: str = "open", issue_types: list[str] | None = None,
                 severities: list[str] | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
    """Review items with page number and, for edges, the edge's type / tier / status / endpoints."""
    conds = ["r.document_version_id = :version_id"]
    if state:
        conds.append("r.state = :state")
    if issue_types:
        conds.append("r.issue_type = ANY(:it)")
    if severities:
        conds.append("r.severity = ANY(:sev)")
    return _rows(f"""
        SELECT r.id AS review_id, r.issue_type, r.severity, r.state, r.target_kind, r.target_id, r.summary,
               r.details, r.stage, r.resolution, r.created_at, r.updated_at, r.page_id, p.page_number,
               p.pack_page_number, g.rel_type AS edge_rel_type, g.tier AS edge_tier, g.status AS edge_status,
               g.method AS edge_method, g.src_kind AS edge_src_kind, g.src_id AS edge_src_id,
               g.tgt_kind AS edge_tgt_kind, g.tgt_id AS edge_tgt_id
        FROM review_items r LEFT JOIN pages p ON p.id = r.page_id
        LEFT JOIN graph_edges g ON r.target_kind = 'edge' AND g.id = r.target_id
        WHERE {' AND '.join(conds)}
        ORDER BY CASE r.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, r.issue_type,
                 p.page_number NULLS LAST, r.id
        LIMIT :lim OFFSET :off""", version_id=version_id, state=state, it=issue_types, sev=severities,
                 lim=int(limit), off=int(offset))
