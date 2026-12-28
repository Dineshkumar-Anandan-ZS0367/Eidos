"""Unified graph layer over the typed PostgreSQL tables.

    from eidos.graph import add_edge, Edge, add_review_item, clear_edges, neighbors, edge_types

Stored edges live in graph_edges (+ graph_edge_evidence); FK-implied structural edges come from the SQL view
graph_edges_all (eidos.graph.sql). See config/seed/graph/edges.yaml for the vocabulary and policy.
"""

from eidos.graph.api import (
    NODE_KINDS,
    EdgeEvidence,
    add_edge,
    add_review_item,
    clear_edges,
    clear_review_items,
    edge_types,
    graph_params,
    neighbors,
    prune_dangling_edges,
    snap_confidence,
    upsert_coverage,
)

__all__ = ["NODE_KINDS", "EdgeEvidence", "add_edge", "add_review_item", "clear_edges", "clear_review_items",
           "edge_types", "graph_params", "neighbors", "prune_dangling_edges", "snap_confidence",
           "upsert_coverage"]
